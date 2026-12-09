import asyncio
import time
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.dashboard_ui import DashboardLinkView
from utils.i18n import format_duration, get_context_language, t
from utils.interaction_responses import send_interaction_error, send_interaction_message
from utils.views import ExecutorView
from services.image_service import render_weekly_leaderboard, render_weekly_recap


class WeeklyConfigConfirmView(ExecutorView):
    def __init__(self, cog, author_id, channel, enable, lang: str = "id"):
        super().__init__(author_id=author_id, timeout=60, lang=lang)
        self.cog, self.channel, self.enable = cog, channel, enable
        self.confirm.label = t(lang, "common.confirm")
        self.cancel.label = t(lang, "common.cancel")

    @discord.ui.button(label="Konfirmasi", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction, button):
        self.stop()
        if self.enable:
            await self.cog.db.set_weekly_config(
                interaction.guild_id,
                recap_channel_id=self.channel.id,
                is_enabled=1,
                # A newly enabled recap starts with the next completed week.
                last_posted_week_key=self.cog.db.get_current_week_key(),
            )
            text = t(self.lang, "weekly.confirm_enable", channel=self.channel.mention)
        else:
            await self.cog.db.set_weekly_config(interaction.guild_id, is_enabled=0)
            text = t(self.lang, "weekly.confirm_disable")
        await interaction.response.edit_message(content=text, view=None)

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content=t(self.lang, "weekly.confirm_cancel"), view=None)


class WeeklyStats(commands.Cog):
    def __init__(self, bot, db):
        self.bot, self.db = bot, db

    async def cog_load(self):
        self.weekly_recap_loop.start()

    def cog_unload(self):
        self.weekly_recap_loop.cancel()

    @staticmethod
    def _format_voice_duration(minutes: int, lang: str = "id") -> str:
        """Format duration consistently with image cards (Xj Ym or Xh Ym / Xm)."""
        return format_duration(minutes, lang)

    @classmethod
    def _build_runner_up_embed(cls, guild, rows, week_key: str, lang: str = "id") -> discord.Embed | None:
        """Build compact embed for ranks #6-#10 to appear below the PNG image."""
        if not rows or len(rows) <= 5:
            return None
        lines = []
        for pos, row in enumerate(rows[5:], 6):
            member = guild.get_member(row["user_id"])
            name = member.display_name if member else f"User-{row['user_id']}"
            dur = cls._format_voice_duration(row["weekly_voice_mins"], lang)
            lines.append(t(lang, "weekly.runner_up_line", pos=pos, name=name, duration=dur, xp=row["weekly_xp"]))
        embed = discord.Embed(
            title=t(lang, "weekly.runner_up_title"),
            description="\n".join(lines),
            color=discord.Color(0x6366F1),
        )
        embed.set_footer(text=t(lang, "weekly.period_footer", week_key=week_key))
        return embed

    @staticmethod
    def _next_recap_time(now=None):
        now = now or datetime.now(timezone.utc)
        days = (7 - now.weekday()) % 7
        result = (now + timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
        return result + timedelta(days=7) if result <= now else result

    @app_commands.command(name="weekly_leaderboard", description="Aktivitas member dan server selama minggu UTC ini.")
    async def weekly_lb(self, interaction: discord.Interaction):
        try:
            await interaction.response.defer(thinking=True)
        except discord.InteractionResponded:
            pass
        except Exception as error:
            self.bot.logger.error("INTERACTION_FAIL", "Gagal menyiapkan leaderboard mingguan", error_obj=error)
            return
        started_at, guild = time.time(), interaction.guild
        if guild is None:
            await send_interaction_error(interaction, t("en", "common.guild_only"))
            return
        lang = await get_context_language(self.db, guild.id)
        week = self.db.get_current_week_key()
        try:
            totals = await self.db.fetch_one("""SELECT COALESCE(SUM(weekly_voice_mins),0) AS voice, COALESCE(SUM(weekly_chat_xp),0) AS chat, COALESCE(SUM(weekly_xp),0) AS xp FROM weekly_stats WHERE guild_id = ? AND week_key = ?""", (guild.id, week))
            rows = await self.db.fetch_all("""SELECT user_id, weekly_voice_mins, weekly_xp, weekly_chat_xp FROM weekly_stats WHERE guild_id = ? AND week_key = ? ORDER BY weekly_voice_mins DESC, weekly_xp DESC, user_id ASC LIMIT 10""", (guild.id, week))
            rank, servers = await self.db.get_guild_weekly_rank(guild.id, week)
        except Exception as error:
            self.bot.logger.error("WEEKLY_LEADERBOARD_READ_FAIL", "Tidak dapat membaca leaderboard mingguan", error_obj=error, guild_id=guild.id)
            await send_interaction_error(interaction, t(lang, "weekly.lb_read_fail"))
            return
        if not rows:
            await send_interaction_message(interaction, content=t(lang, "weekly.lb_empty"))
            return
        lb_entries = []
        for row in rows[:5]:
            m = guild.get_member(row["user_id"])
            lb_entries.append({
                "name": m.display_name if m else f"User-{row['user_id']}",
                "avatar_url": m.display_avatar.url if m else None,
                "voice_mins": row["weekly_voice_mins"],
                "chat_xp": row["weekly_chat_xp"],
                "xp": row["weekly_xp"],
            })
        img_buf = await render_weekly_leaderboard(
            total_voice_mins=totals["voice"],
            total_chat_xp=totals["chat"],
            global_rank=rank,
            entries=lb_entries,
            lang=lang,
        )
        if img_buf is not None:
            runner_up_embed = self._build_runner_up_embed(guild, rows, week, lang=lang)
            self.bot.logger.info("BENCHMARK", f"Weekly Leaderboard selesai dalam {time.time() - started_at:.4f} detik")
            try:
                send_kwargs = {"content": None, "file": discord.File(img_buf, filename="weekly_leaderboard.png")}
                if runner_up_embed is not None:
                    send_kwargs["embed"] = runner_up_embed
                await interaction.followup.send(**send_kwargs)
                return
            except (discord.NotFound, discord.HTTPException) as error:
                self.bot.logger.error("WEEKLY_CMD_FAIL", "Gagal mengirim gambar leaderboard mingguan", error_obj=error)
                return

        medals = ["🥇", "🥈", "🥉"]
        lines = [
            t(lang, "weekly.lb_fallback_header", voice=totals["voice"], chat=totals["chat"], xp=totals["xp"]),
            "",
            t(lang, "weekly.lb_fallback_top10"),
        ]
        for position, row in enumerate(rows, 1):
            member = guild.get_member(row["user_id"])
            name = member.display_name if member else f"User-{row['user_id']}"
            prefix = medals[position - 1] if position <= 3 else f"#{position}"
            lines.append(t(lang, "weekly.lb_fallback_row", prefix=prefix, name=name, voice_mins=row["weekly_voice_mins"], chat_xp=row["weekly_chat_xp"], xp=row["weekly_xp"]))
        if rank > 0:
            lines += [
                "",
                t(lang, "weekly.lb_fallback_rank", rank=rank, servers=servers),
                t(lang, "weekly.lb_fallback_global_hint"),
            ]
        embed = discord.Embed(title=t(lang, "weekly.lb_fallback_title", week=week), description="\n".join(lines), color=discord.Color.gold())
        embed.set_footer(text=t(lang, "weekly.lb_fallback_footer"))
        self.bot.logger.info("BENCHMARK", f"Weekly Leaderboard selesai dalam {time.time() - started_at:.4f} detik")
        try:
            await interaction.followup.send(embed=embed)
        except (discord.NotFound, discord.HTTPException) as error:
            self.bot.logger.error("WEEKLY_CMD_FAIL", "Gagal mengirim leaderboard mingguan", error_obj=error)

    weekly_group = app_commands.Group(name="weekly", description="Atur pengiriman rekap aktivitas mingguan.")
    global_group = app_commands.Group(name="global", description="Lihat statistik anonim lintas server.")

    @global_group.command(name="leaderboard", description="10 server anonim dengan voice terbanyak minggu ini.")
    async def global_lb(self, interaction: discord.Interaction):
        await interaction.response.defer()
        lang = await get_context_language(self.db, interaction.guild_id)
        week = self.db.get_current_week_key()
        try:
            rows = await self.db.fetch_all("""SELECT guild_id, SUM(weekly_voice_mins) AS total_voice FROM weekly_stats WHERE week_key = ? GROUP BY guild_id HAVING total_voice > 0 ORDER BY total_voice DESC LIMIT 10""", (week,))
        except Exception as error:
            self.bot.logger.error("GLOBAL_LEADERBOARD_READ_FAIL", "Tidak dapat membaca leaderboard global", error_obj=error)
            await send_interaction_error(interaction, t(lang, "weekly.global_read_fail"))
            return
        if not rows:
            await interaction.followup.send(t(lang, "weekly.global_empty"), ephemeral=True)
            return
        medals, lines = ["🥇", "🥈", "🥉"], []
        for position, row in enumerate(rows, 1):
            if interaction.guild and row["guild_id"] == interaction.guild_id:
                name = t(lang, "weekly.global_this_server", name=interaction.guild.name)
            else:
                name = t(lang, "weekly.global_other_server", code=f"{row['guild_id'] % 1000:03d}")
            prefix = medals[position - 1] if position <= 3 else f"#{position}"
            lines.append(t(lang, "weekly.global_row", prefix=prefix, name=name, voice=row["total_voice"]))
        embed = discord.Embed(title=t(lang, "weekly.global_title", week=week), description=t(lang, "weekly.global_desc", lines="\n".join(lines)), color=discord.Color.blue())
        embed.set_footer(text=t(lang, "weekly.global_footer"))
        await interaction.followup.send(embed=embed)

    @weekly_group.command(name="enable", description="Pilih channel dan aktifkan rekap mingguan.")
    @app_commands.describe(channel="Channel tujuan rekap mingguan")
    @app_commands.checks.has_permissions(administrator=True)
    async def weekly_enable(self, interaction: discord.Interaction, channel: discord.TextChannel):
        lang = await get_context_language(self.db, interaction.guild_id)
        view = WeeklyConfigConfirmView(self, interaction.user.id, channel, enable=True, lang=lang)
        await interaction.response.send_message(t(lang, "weekly.enable_prompt", channel=channel.mention), ephemeral=True, view=view)
        view.message = await interaction.original_response()

    @weekly_group.command(name="disable", description="Matikan pengiriman rekap; channel tetap tersimpan.")
    @app_commands.checks.has_permissions(administrator=True)
    async def weekly_disable(self, interaction: discord.Interaction):
        lang = await get_context_language(self.db, interaction.guild_id)
        config = await self.db.get_weekly_config(interaction.guild_id)
        if not config or not config["is_enabled"]:
            await send_interaction_message(interaction, content=t(lang, "weekly.disable_already"))
            return
        view = WeeklyConfigConfirmView(self, interaction.user.id, None, enable=False, lang=lang)
        await interaction.response.send_message(t(lang, "weekly.disable_prompt"), ephemeral=True, view=view)
        view.message = await interaction.original_response()

    @weekly_group.command(name="status", description="Lihat konfigurasi, jadwal, dan kesehatan rekap mingguan.")
    @app_commands.checks.has_permissions(administrator=True)
    async def weekly_status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild, week = interaction.guild, self.db.get_current_week_key()
        lang = await get_context_language(self.db, guild.id if guild else None)
        config = await self.db.get_weekly_config(guild.id)
        activity = await self.db.fetch_one("""SELECT COUNT(*) AS participants, COALESCE(SUM(weekly_voice_mins),0) AS minutes FROM weekly_stats WHERE guild_id = ? AND week_key = ?""", (guild.id, week))
        top_user = await self.db.fetch_one("""SELECT user_id, weekly_voice_mins, weekly_xp FROM weekly_stats WHERE guild_id = ? AND week_key = ? ORDER BY weekly_voice_mins DESC, weekly_xp DESC LIMIT 1""", (guild.id, week))
        delivery = await self.db.fetch_one("""SELECT status, posted_at, last_error FROM weekly_recap_deliveries WHERE guild_id = ? ORDER BY COALESCE(posted_at, claimed_at) DESC LIMIT 1""", (guild.id,))
        last_success = await self.db.fetch_one("""SELECT week_key, posted_at FROM weekly_recap_deliveries WHERE guild_id = ? AND status = 'posted' AND posted_at IS NOT NULL ORDER BY posted_at DESC LIMIT 1""", (guild.id,))
        enabled = bool(config and config["is_enabled"])
        channel = guild.get_channel(config["recap_channel_id"]) if config else None
        if enabled and channel:
            state, color, recovery, channel_text = t(lang, "weekly.status_active"), discord.Color.green(), t(lang, "weekly.status_active_recovery"), channel.mention
        elif enabled:
            state, color, recovery, channel_text = t(lang, "weekly.status_attention"), discord.Color.orange(), t(lang, "weekly.status_attention_recovery"), t(lang, "weekly.status_attention_channel")
        else:
            state, color, recovery, channel_text = t(lang, "weekly.status_inactive"), discord.Color.light_grey(), t(lang, "weekly.status_inactive_recovery"), channel.mention if channel else t(lang, "weekly.status_inactive_channel")
        if last_success:
            last = t(lang, "weekly.status_last_success", dt=discord.utils.format_dt(datetime.fromtimestamp(last_success['posted_at'], timezone.utc), style='R'), week_key=last_success['week_key'])
        else:
            last = t(lang, "weekly.status_no_success")
        if delivery and delivery["status"] == "failed":
            latest_attempt = t(lang, "weekly.status_attempt_failed")
            recovery = t(lang, "weekly.status_attempt_failed_recovery")
        elif delivery and delivery["status"] == "pending":
            latest_attempt = t(lang, "weekly.status_attempt_pending")
            recovery = t(lang, "weekly.status_attempt_pending_recovery")
        elif delivery and delivery["status"] == "empty":
            latest_attempt = t(lang, "weekly.status_attempt_empty")
        else:
            latest_attempt = t(lang, "weekly.status_attempt_ok")
        if top_user:
            member = guild.get_member(top_user["user_id"])
            name = member.display_name if member else f"User-{top_user['user_id']}"
            preview = t(lang, "weekly.status_preview_data", participants=activity['participants'], minutes=activity['minutes'], name=name)
        else:
            preview = t(lang, "weekly.status_preview_empty")
        next_check = self.weekly_recap_loop.next_iteration
        next_check_text = discord.utils.format_dt(next_check, style="R") if next_check else t(lang, "weekly.status_waiting_loop")
        embed = discord.Embed(title=t(lang, "weekly.status_title"), color=color)
        embed.add_field(name=t(lang, "weekly.status_field_status"), value=t(lang, "weekly.status_field_status_val", state=state, channel=channel_text), inline=False)
        embed.add_field(name=t(lang, "weekly.status_field_schedule"), value=t(lang, "weekly.status_field_schedule_val", next_recap=discord.utils.format_dt(self._next_recap_time(), style='R'), next_check=next_check_text), inline=False)
        embed.add_field(name=t(lang, "weekly.status_field_last"), value=last, inline=False)
        embed.add_field(name=t(lang, "weekly.status_field_attempt"), value=latest_attempt, inline=False)
        embed.add_field(name=t(lang, "weekly.status_field_activity"), value=preview, inline=False)
        embed.add_field(name=t(lang, "weekly.status_field_help"), value=recovery, inline=False)
        await interaction.followup.send(
            embed=embed,
            view=DashboardLinkView(interaction.guild_id, lang=lang),
            ephemeral=True,
        )

    @weekly_group.command(name="preview", description="Pratinjau kartu rekap mingguan secara privat.")
    @app_commands.checks.has_permissions(administrator=True)
    async def weekly_preview(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send(t("en", "common.guild_only"), ephemeral=True)
            return
        lang = await get_context_language(self.db, guild.id)
        week = self.db.get_current_week_key()
        rows = await self.db.fetch_all(
            """SELECT user_id, weekly_voice_mins, weekly_xp FROM weekly_stats WHERE guild_id = ? AND week_key = ? ORDER BY weekly_voice_mins DESC LIMIT 10""",
            (guild.id, week),
        )
        if not rows:
            await interaction.followup.send(t(lang, "weekly.preview_empty"), ephemeral=True)
            return
        rank, total = await self.db.get_guild_weekly_rank(guild.id, week)
        recap_entries = []
        for row in rows[:5]:
            m = guild.get_member(row["user_id"])
            recap_entries.append({
                "name": m.display_name if m else f"User-{row['user_id']}",
                "avatar_url": m.display_avatar.url if m else None,
                "voice_mins": row["weekly_voice_mins"],
                "chat_xp": 0,
                "xp": row["weekly_xp"],
            })
        img_buf = await render_weekly_recap(
            week_period=week,
            server_rank=rank,
            total_active_servers=total,
            entries=recap_entries,
            lang=lang,
        )
        if img_buf is not None:
            runner_up_embed = self._build_runner_up_embed(guild, rows, week, lang=lang)
            send_kwargs = {
                "content": None,
                "file": discord.File(img_buf, filename="weekly_recap_preview.png"),
                "ephemeral": True,
            }
            if runner_up_embed is not None:
                send_kwargs["embed"] = runner_up_embed
            await interaction.followup.send(**send_kwargs)
            return

        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for position, row in enumerate(rows, 1):
            member = guild.get_member(row["user_id"])
            name = member.display_name if member else f"User-{row['user_id']}"
            prefix = medals[position - 1] if position <= 3 else f"#{position}"
            lines.append(t(lang, "weekly.preview_fallback_row", prefix=prefix, name=name, voice_mins=row["weekly_voice_mins"], xp=row["weekly_xp"]))
        if rank > 0:
            lines += ["", t(lang, "weekly.preview_fallback_rank", rank=rank, total=total)]
        embed = discord.Embed(title=t(lang, "weekly.preview_fallback_title", week=week), description=t(lang, "weekly.preview_fallback_desc", lines="\n".join(lines)), color=discord.Color.fuchsia())
        await interaction.followup.send(
            embed=embed,
            view=DashboardLinkView(interaction.guild_id, lang=lang),
            ephemeral=True,
        )

    @tasks.loop(minutes=30)
    async def weekly_recap_loop(self):
        if not self.bot.is_ready(): return
        try:
            for config in await self.db.fetch_all("SELECT * FROM weekly_config WHERE is_enabled = 1"):
                try: await self._process_single_guild_recap(config, self.db.get_current_week_key())
                except Exception as error: self.bot.logger.error("WEEKLY_GUILD_FAIL", f"Gagal rekap untuk guild {config['guild_id']}", error_obj=error)
        except Exception as error:
            self.bot.logger.error("WEEKLY_FATAL", "Error di loop utama", error_obj=error)

    async def _process_single_guild_recap(self, config, current_week):
        guild_id, guild = config["guild_id"], self.bot.get_guild(config["guild_id"])
        checkpoint = config["last_posted_week_key"]
        if checkpoint and current_week <= checkpoint:
            return
        if not guild or not await self.db.claim_weekly_recap(guild_id, current_week): return
        channel = guild.get_channel(config["recap_channel_id"])
        if not channel:
            await self.db.execute("UPDATE weekly_config SET is_enabled = 0 WHERE guild_id = ?", (guild_id,))
            await self.db.finish_weekly_recap(guild_id, current_week, "failed", "recap channel unavailable")
            return
        lang = await get_context_language(self.db, guild_id)
        previous_week = self.db.get_week_key_for_date(datetime.now(timezone.utc) - timedelta(days=7))
        rows = await self.db.fetch_all("""SELECT user_id, weekly_voice_mins, weekly_xp FROM weekly_stats WHERE guild_id = ? AND week_key = ? ORDER BY weekly_voice_mins DESC LIMIT 10""", (guild_id, previous_week))
        if not rows:
            await self.db.finish_weekly_recap(guild_id, current_week, "empty")
            return
        medals, lines, cache = ["🥇", "🥈", "🥉"], [], {}
        for position, row in enumerate(rows, 1):
            member = guild.get_member(row["user_id"]); name = member.display_name if member else f"User-{row['user_id']}"
            prefix = medals[position - 1] if position <= 3 else f"#{position}"
            lines.append(t(lang, "weekly.preview_fallback_row", prefix=prefix, name=name, voice_mins=row["weekly_voice_mins"], xp=row["weekly_xp"]))
            if row["weekly_voice_mins"] > 60: await self.db.unlock_badge(row["user_id"], guild_id, "badge_voice_order")
            if row["user_id"] not in cache:
                result = await self.db.fetch_one("""SELECT COUNT(DISTINCT week_key) AS weeks_count FROM weekly_stats WHERE user_id = ? AND guild_id = ? AND weekly_voice_mins >= 60""", (row["user_id"], guild_id))
                cache[row["user_id"]] = result["weeks_count"] if result else 0
            if cache[row["user_id"]] >= 4 and await self.db.unlock_badge(row["user_id"], guild_id, "badge_common_path"):
                await self.db.unlock_title(row["user_id"], guild_id, "title_fellow_path")
        rank, total = await self.db.get_guild_weekly_rank(guild_id, previous_week)
        recap_entries = []
        for row in rows[:5]:
            m = guild.get_member(row["user_id"])
            recap_entries.append({
                "name": m.display_name if m else f"User-{row['user_id']}",
                "avatar_url": m.display_avatar.url if m else None,
                "voice_mins": row["weekly_voice_mins"],
                "chat_xp": 0,
                "xp": row["weekly_xp"],
            })
        img_buf = await render_weekly_recap(
            week_period=previous_week,
            server_rank=rank,
            total_active_servers=total,
            entries=recap_entries,
            lang=lang,
        )
        if img_buf is not None:
            runner_up_embed = self._build_runner_up_embed(guild, rows, previous_week, lang=lang)
            try:
                send_kwargs = {"content": None, "file": discord.File(img_buf, filename="weekly_recap.png")}
                if runner_up_embed is not None:
                    send_kwargs["embed"] = runner_up_embed
                await channel.send(**send_kwargs)
                await self.db.finish_weekly_recap(guild_id, current_week, "posted")
                return
            except Exception as error:
                self.bot.logger.error("WEEKLY_SEND_FAIL", f"Gagal mengirim rekap ke {channel.id}", error_obj=error)
                await self.db.finish_weekly_recap(guild_id, current_week, "failed", str(error))
                return

        if rank > 0: lines += ["", t(lang, "weekly.preview_fallback_rank", rank=rank, total=total)]
        embed = discord.Embed(title=t(lang, "weekly.recap_fallback_title", week=previous_week), description=t(lang, "weekly.recap_fallback_desc", lines="\n".join(lines)), color=discord.Color.fuchsia())
        embed.set_footer(text=t(lang, "weekly.recap_fallback_footer"))
        try:
            await channel.send(embed=embed); await self.db.finish_weekly_recap(guild_id, current_week, "posted")
        except Exception as error:
            self.bot.logger.error("WEEKLY_SEND_FAIL", f"Gagal mengirim rekap ke {channel.id}", error_obj=error)
            await self.db.finish_weekly_recap(guild_id, current_week, "failed", str(error))

    @weekly_recap_loop.error
    async def weekly_recap_error(self, error):
        if self.bot.is_shutting_down: return
        self.bot.logger.error("WEEKLY_LOOP_CRASH", "Loop rekap mingguan berhenti", error_obj=error)
        await asyncio.sleep(10)
        if not self.bot.is_closed() and not self.weekly_recap_loop.is_running():
            try: self.weekly_recap_loop.start()
            except RuntimeError as restart_error: self.bot.logger.error("WEEKLY_RESTART_FAIL", "Gagal menjalankan kembali loop rekap", error_obj=restart_error)

    @weekly_recap_loop.before_loop
    async def before_recap(self):
        await self.bot.wait_until_ready()

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        lang = await get_context_language(self.db, interaction.guild_id)
        if isinstance(error, app_commands.MissingPermissions):
            await send_interaction_error(interaction, t(lang, "weekly.permission_denied"))
            return
        self.bot.logger.error("WEEKLY_COMMAND_FAIL", "Perintah rekap mingguan gagal", error_obj=error, guild_id=interaction.guild_id)
        await send_interaction_error(interaction, t(lang, "weekly.command_error"))


async def setup(bot):
    await bot.add_cog(WeeklyStats(bot, bot.db))

# cogs/admin_config.py
import discord
from discord import app_commands
from discord.ext import commands

from utils.dashboard_ui import DashboardLinkView
from utils.i18n import get_context_language, t
from utils.views import ExecutorView 
from utils.interaction_responses import send_interaction_error

class ResetConfirmView(ExecutorView):
    def __init__(self, db, guild_id, author_id, lang: str = "id"):
        super().__init__(author_id=author_id, timeout=30, lang=lang)
        self.db = db
        self.guild_id = guild_id
        self.value = None
        self._finished = False 
        self.confirm.label = t(lang, "leveling.admin.btn_reset_xp")
        self.cancel.label = t(lang, "leveling.admin.btn_cancel")

    @discord.ui.button(label="Reset XP", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self._finished: return
        self._finished = True

        for child in self.children: child.disabled = True
        
        count = await self.db.reset_guild_xp(self.guild_id)
        
        embed = discord.Embed(
            description=t(self.lang, "leveling.admin.reset_all_done", count=count),
            color=discord.Color.green()
        )
        await interaction.response.edit_message(content=None, embed=embed, view=None)
        
        self.value = True
        self.stop()

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self._finished: return
        self._finished = True

        for child in self.children: child.disabled = True
            
        await interaction.response.edit_message(
            content=t(self.lang, "leveling.admin.reset_all_cancelled"),
            embed=None, 
            view=None
        )
        self.value = False
        self.stop()


class ResetUserConfirmView(ExecutorView):
    def __init__(self, db, guild_id, author_id, member: discord.Member, lang: str = "id"):
        super().__init__(author_id=author_id, timeout=30, lang=lang)
        self.db = db
        self.guild_id = guild_id
        self.member = member
        self._finished = False
        self.confirm.label = t(lang, "leveling.admin.btn_reset")
        self.cancel.label = t(lang, "leveling.admin.btn_cancel")

    @discord.ui.button(label="Reset", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self._finished:
            return
        self._finished = True
        affected_rows = await self.db.reset_user_xp(self.guild_id, self.member.id)
        if affected_rows:
            content = t(self.lang, "leveling.admin.reset_user_done", member=self.member.mention)
        else:
            content = t(self.lang, "leveling.admin.reset_user_empty", member=self.member.mention)
        await interaction.response.edit_message(content=content, embed=None, view=None)
        self.stop()

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self._finished:
            return
        self._finished = True
        await interaction.response.edit_message(content=t(self.lang, "leveling.admin.reset_user_cancelled"), embed=None, view=None)
        self.stop()


class FilterResetView(ExecutorView):
    def __init__(self, db, guild_id, author_id, lang: str = "id"): 
        super().__init__(author_id=author_id, timeout=30, lang=lang)
        self.db = db
        self.guild_id = guild_id
        self.confirm.label = t(lang, "leveling.admin.btn_reset_filter")
        self.cancel.label = t(lang, "leveling.admin.btn_cancel")

    @discord.ui.button(label="Reset filter", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.db.reset_guild_filters(self.guild_id)
        button.disabled = True
        for child in self.children:
            child.disabled = True
            
        await interaction.response.edit_message(content=t(self.lang, "leveling.admin.filter_reset_done"), view=self, embed=None)
        self.stop()

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        button.disabled = True
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content=t(self.lang, "leveling.admin.filter_reset_cancelled"), view=self, embed=None)
        self.stop()
        
        
class AdminConfig(commands.GroupCog, name="xp"):
    def __init__(self, bot, db):
        self.bot = bot
        self.db = db
        
        self.failed_roles_cache = {} 
        self.reward_roles_cache = {} 
        
        super().__init__()

    role_group = app_commands.Group(name="role", description="Atur role yang diizinkan/dilarang")

    @role_group.command(name="allow", description="Izinkan role tertentu untuk mulai mendapatkan XP.") 
    @app_commands.describe(role="Role yang akan dimasukkan ke Whitelist")
    @app_commands.checks.has_permissions(administrator=True)
    async def role_allow(self, interaction, role: discord.Role):
        lang = await get_context_language(self.db, interaction.guild_id)
        await self.db.remove_filter(interaction.guild_id, role.id)
        await self.db.add_filter(interaction.guild_id, role.id, 'role', 'allow')
        await interaction.response.send_message(t(lang, "leveling.admin.role_allow", role=role.mention))

    @role_group.command(name="disallow", description="Larang role tertentu agar tidak bisa mendapatkan XP.")
    @app_commands.checks.has_permissions(administrator=True)
    async def role_disallow(self, interaction: discord.Interaction, role: discord.Role):
        lang = await get_context_language(self.db, interaction.guild_id)
        await self.db.remove_filter(interaction.guild_id, role.id)
        await self.db.add_filter(interaction.guild_id, role.id, 'role', 'exclude')
        await interaction.response.send_message(t(lang, "leveling.admin.role_disallow", role=role.mention))

    reward_group = app_commands.Group(name="reward", description="Atur hadiah role per level")

    @reward_group.command(name="add", description="Tambah hadiah role untuk level 1 sampai 2.147.483.647.")
    @app_commands.describe(level="Level positif, dari 1 sampai 2.147.483.647", role="Role yang diberikan saat level tercapai")
    @app_commands.checks.has_permissions(administrator=True)
    async def add_reward(self, interaction: discord.Interaction, level: int, role: discord.Role):
        lang = await get_context_language(self.db, interaction.guild_id)
        bot_member = interaction.guild.me

        if level < 1 or level > 2_147_483_647:
            await interaction.response.send_message(t(lang, "leveling.admin.reward_invalid_level"), ephemeral=True)
            return
        
        if role.position >= bot_member.top_role.position:
            embed = discord.Embed(
                title=t(lang, "leveling.admin.reward_role_too_high_title"),
                description=t(lang, "leveling.admin.reward_role_too_high_desc", role=role.mention),
                color=discord.Color.red()
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        if role.is_default() or role.managed:
            await interaction.response.send_message(t(lang, "leveling.admin.reward_role_invalid"), ephemeral=True)
            return

        await self.db.add_reward(interaction.guild_id, level, role.id)
        await interaction.response.send_message(t(lang, "leveling.admin.reward_added", level=level, role=role.mention))

    @reward_group.command(name="list", description="Lihat daftar role reward yang sudah diset.")
    @app_commands.checks.has_permissions(administrator=True)
    async def list_rewards(self, interaction: discord.Interaction):
        lang = await get_context_language(self.db, interaction.guild_id)
        rewards = await self.db.fetch_all(
            "SELECT level_required, role_id FROM rewards WHERE guild_id = ? ORDER BY level_required ASC",
            (interaction.guild_id,)
        )

        if not rewards:
            embed = discord.Embed(
                description=t(lang, "leveling.admin.reward_list_empty"),
                color=discord.Color.light_gray()
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        description = ""
        bot_top_role = interaction.guild.me.top_role

        for row in rewards:
            level = row['level_required']
            role_id = row['role_id']
            role = interaction.guild.get_role(role_id)

            if role:
                status = t(lang, "leveling.admin.reward_status_safe") if role.position < bot_top_role.position else t(lang, "leveling.admin.reward_status_high")
                role_text = role.mention
            else:
                status = t(lang, "leveling.admin.reward_status_missing")
                role_text = t(lang, "leveling.admin.reward_deleted_role", role_id=role_id)

            description += t(lang, "leveling.admin.reward_list_entry", level=level, role_text=role_text, status=status)

        embed = discord.Embed(
            title=t(lang, "leveling.admin.reward_list_title", guild_name=interaction.guild.name),
            description=description,
            color=discord.Color.blue()
        )
        
        await interaction.response.send_message(
            embed=embed,
            view=DashboardLinkView(interaction.guild_id, lang=lang),
        )

    @app_commands.command(name="setup" , description="Pengaturan cepat untuk admin yang sudah tahu channel dan nilai XP.")
    @app_commands.describe(
        channel_announcement="Channel untuk pengumuman level up",
        voice_xp="XP tiap menit voice (0 untuk menonaktifkan)",
        chat_xp="XP tiap pesan (0 untuk menonaktifkan)",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_config(self, interaction: discord.Interaction, 
                           channel_announcement: discord.TextChannel,
                           voice_xp: app_commands.Range[int, 0, 2147483647] = 10,
                           chat_xp: app_commands.Range[int, 0, 2147483647] = 5):
        lang = await get_context_language(self.db, interaction.guild_id)
        await self.db.update_config(interaction.guild_id, channel_announcement.id, voice_xp, chat_xp)
        await interaction.response.send_message(
            t(lang, "leveling.admin.setup_saved", chat_xp=chat_xp, voice_xp=voice_xp, channel=channel_announcement.mention)
        )

    @app_commands.command(name="announcement", description="Atur seberapa sering bot memberikan pengumuman level up.")
    @app_commands.choices(mode=[
        app_commands.Choice(name="Quiet (Tanpa Notifikasi / Silent)", value="quiet"),
        app_commands.Choice(name="Balanced (Role Reward only)", value="balanced"),
        app_commands.Choice(name="Loud (Setiap naik level / Every level up)", value="loud")
    ])
    @app_commands.checks.has_permissions(administrator=True)
    async def set_announcement_mode(self, interaction: discord.Interaction, mode: app_commands.Choice[str]):
        lang = await get_context_language(self.db, interaction.guild_id)
        await self.db.update_announcement_mode(interaction.guild_id, mode.value)
        desc = t(lang, f"leveling.admin.announcement_modes.{mode.value}")
        await interaction.response.send_message(t(lang, "leveling.admin.announcement_updated", mode=mode.name, desc=desc))

    @app_commands.command(name="status", description="Lihat status kesehatan dan konfigurasi sistem XP.")
    @app_commands.checks.has_permissions(administrator=True)
    async def show_status(self, interaction: discord.Interaction):
        guild = interaction.guild
        bot_member = guild.me
        lang = await get_context_language(self.db, guild.id)

        try:
            config = await self.db.get_guild_config(guild.id)
            filters = await self.db.get_filters(guild.id)
            rewards = await self.db.fetch_all(
                "SELECT level_required, role_id FROM rewards WHERE guild_id = ?",
                (guild.id,)
            )
        except Exception as e:
            self.bot.logger.error("XP_STATUS_DB_FAIL", "Tidak dapat membaca kesehatan konfigurasi XP", error_obj=e, guild_id=guild.id)
            embed = discord.Embed(
                title=t(lang, "leveling.admin.status_unavailable_title"),
                description=t(lang, "leveling.admin.status_unavailable_desc"),
                color=discord.Color.red(),
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        safe = warning = missing = 0
        for row in rewards:
            role = guild.get_role(row['role_id'])
            if not role:
                missing += 1
            elif role.position >= bot_member.top_role.position:
                warning += 1
            else:
                safe += 1

        def format_mentions(data_list, type_filter, category, fmt_pattern):
            ids = [f['target_id'] for f in data_list if f['type'] == type_filter and f['category'] == category]
            if not ids:
                return t(lang, "leveling.admin.status_none_allow") if category == 'allow' else t(lang, "leveling.admin.status_none")
            return ", ".join([fmt_pattern.format(id) for id in ids])

        role_allow_str = format_mentions(filters, 'role', 'allow', "<@&{}>")
        role_deny_str = format_mentions(filters, 'role', 'exclude', "<@&{}>")
        
        chan_allow_str = format_mentions(filters, 'channel', 'allow', "<#{}>")
        chan_deny_str = format_mentions(filters, 'channel', 'exclude', "<#{}>")

        chat_xp = config['chat_xp_val']
        voice_xp = config['voice_xp_val']
        chat_active = chat_xp > 0
        voice_configured = voice_xp > 0
        leveling = self.bot.get_cog("Leveling")
        loop_running = bool(leveling and leveling.voice_heartbeat.is_running())
        heartbeat = self.bot.voice_health.get("last_heartbeat_at")
        heartbeat_text = t(lang, "leveling.admin.status_no_heartbeat")
        heartbeat_age = None
        if heartbeat:
            from datetime import datetime, timezone
            heartbeat_dt = datetime.fromisoformat(heartbeat)
            heartbeat_age = (datetime.now(timezone.utc) - heartbeat_dt).total_seconds()
            heartbeat_text = t(lang, "leveling.admin.status_heartbeat_age", seconds=int(heartbeat_age))
        voice_ok = loop_running and heartbeat_age is not None and heartbeat_age <= 180 and self.bot.voice_health.get("guild_error", 0) == 0
        mode = config['announcement_mode'].capitalize()
        chat_status = t(lang, "leveling.admin.status_chat_active") if chat_active else t(lang, "leveling.admin.status_rate_zero")
        if not voice_configured:
            voice_status = t(lang, "leveling.admin.status_rate_zero")
        elif voice_ok:
            voice_status = t(lang, "leveling.admin.status_voice_healthy")
        else:
            voice_status = t(lang, "leveling.admin.status_voice_check")
        overall_color = discord.Color.green() if (chat_active or voice_ok) else discord.Color.red()

        embed = discord.Embed(
            title=t(lang, "leveling.admin.status_title"),
            color=overall_color
        )

        embed.add_field(name=t(lang, "leveling.admin.status_field_chat"), value=t(lang, "leveling.admin.status_field_chat_val", status=chat_status, xp=chat_xp), inline=True)
        embed.add_field(name=t(lang, "leveling.admin.status_field_voice"), value=t(lang, "leveling.admin.status_field_voice_val", status=voice_status, xp=voice_xp), inline=True)
        embed.add_field(name="\u200b", value="\u200b", inline=True)

        announce_val = (
            t(lang, "leveling.admin.status_announce_selected", mode=mode, channel_id=config['announce_channel_id'])
            if config['announce_channel_id']
            else t(lang, "leveling.admin.status_announce_unset", mode=mode)
        )
        embed.add_field(name=t(lang, "leveling.admin.status_field_announce"), value=announce_val, inline=True)
        embed.add_field(name=t(lang, "leveling.admin.status_field_voice_min"), value=t(lang, "leveling.admin.status_field_voice_min_val", count=config['min_members_voice']), inline=True)
        embed.add_field(
            name=t(lang, "leveling.admin.status_field_runtime"),
            value=t(
                lang,
                "leveling.admin.status_runtime_val",
                cog=t(lang, "leveling.admin.status_runtime_present") if leveling else t(lang, "leveling.admin.status_runtime_missing"),
                loop=t(lang, "leveling.admin.status_runtime_running") if loop_running else t(lang, "leveling.admin.status_runtime_stopped"),
                heartbeat=heartbeat_text,
                committed=self.bot.voice_health.get('committed_voice_events', 0),
            ),
            inline=False,
        )
        skip_counts = self.bot.voice_health
        embed.add_field(
            name=t(lang, "leveling.admin.status_field_skips"),
            value=t(
                lang,
                "leveling.admin.status_skips_val",
                min_m=skip_counts['below_min_members'],
                deaf=skip_counts['self_deaf_or_bot'],
                chan=skip_counts['channel_filter'],
                role=skip_counts['role_filter'],
                muted=skip_counts['muted_limit'],
                m_err=skip_counts['member_error'],
                g_err=skip_counts['guild_error'],
            ),
            inline=False,
        )

        embed.add_field(name=t(lang, "leveling.admin.status_field_role_allow"), value=role_allow_str, inline=True)
        embed.add_field(name=t(lang, "leveling.admin.status_field_role_deny"), value=role_deny_str, inline=True)
        embed.add_field(name="\u200b", value="\u200b", inline=False) # Spacer

        embed.add_field(name=t(lang, "leveling.admin.status_field_chan_allow"), value=chan_allow_str, inline=True)
        embed.add_field(name=t(lang, "leveling.admin.status_field_chan_deny"), value=chan_deny_str, inline=True)
        
        reward_stats = t(lang, "leveling.admin.status_rewards_val", total=len(rewards), safe=safe, warning=warning, missing=missing)
        embed.add_field(name=t(lang, "leveling.admin.status_field_rewards"), value=reward_stats, inline=False)

        if voice_configured and not voice_ok:
            embed.set_footer(text=t(lang, "leveling.admin.status_footer_voice_check"))
        elif not chat_active and not voice_configured:
            embed.set_footer(text=t(lang, "leveling.admin.status_footer_no_xp"))
        elif warning > 0 or missing > 0:
            embed.set_footer(text=t(lang, "leveling.admin.status_footer_rewards"))
        else:
            embed.set_footer(text=t(lang, "leveling.admin.status_footer_ready"))

        await interaction.response.send_message(
            embed=embed,
            view=DashboardLinkView(interaction.guild_id, lang=lang),
        )

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        lang = await get_context_language(self.db, interaction.guild_id)
        if isinstance(error, app_commands.MissingPermissions):
            msg = t(lang, "leveling.admin.permission_denied")
        else:
            self.bot.logger.error("XP_CONFIG_COMMAND_FAIL", "Perintah konfigurasi XP gagal", error_obj=error, guild_id=interaction.guild_id)
            msg = t(lang, "leveling.admin.command_error")
        await send_interaction_error(interaction, msg)

    
    @app_commands.command(name="reset", description="Reset XP semua member di server ini ke 0.")
    @app_commands.checks.has_permissions(administrator=True)
    async def reset_xp_all(self, interaction: discord.Interaction):
        lang = await get_context_language(self.db, interaction.guild_id)
        embed = discord.Embed(
            title=t(lang, "leveling.admin.reset_all_title"),
            description=t(lang, "leveling.admin.reset_all_desc", guild_name=interaction.guild.name),
            color=discord.Color.red()
        )
        
        view = ResetConfirmView(self.db, interaction.guild_id, interaction.user.id, lang=lang)
        
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        view.message = await interaction.original_response()
    
    @app_commands.command(name="reset_user", description="Minta konfirmasi sebelum mereset XP dan level satu member.")
    @app_commands.describe(member="Member yang akan di-reset XP-nya")
    @app_commands.checks.has_permissions(administrator=True)
    async def reset_user_xp_cmd(self, interaction: discord.Interaction, member: discord.Member):
        lang = await get_context_language(self.db, interaction.guild_id)
        if member.bot:
            await interaction.response.send_message(t(lang, "leveling.admin.reset_user_bot"), ephemeral=True)
            return

        embed = discord.Embed(
            title=t(lang, "leveling.admin.reset_user_title"),
            description=t(lang, "leveling.admin.reset_user_desc", member=member.mention),
            color=discord.Color.red(),
        )
        view = ResetUserConfirmView(self.db, interaction.guild_id, interaction.user.id, member, lang=lang)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        view.message = await interaction.original_response()
            
    @role_group.command(name="remove", description="Hapus role dari Whitelist/Blacklist (Jadikan Netral).")
    @app_commands.checks.has_permissions(administrator=True)
    async def role_remove(self, interaction: discord.Interaction, role: discord.Role):
        lang = await get_context_language(self.db, interaction.guild_id)
        await self.db.remove_filter(interaction.guild_id, role.id)
        await interaction.response.send_message(
            t(lang, "leveling.admin.role_remove", role=role.mention)
        )
        
    filter_group = app_commands.Group(name="filter", description="Manajemen Filter Global")

    @filter_group.command(name="reset", description="Hapus semua aturan whitelist dan blacklist.")
    @app_commands.checks.has_permissions(administrator=True)
    async def filter_reset_cmd(self, interaction: discord.Interaction):
        lang = await get_context_language(self.db, interaction.guild_id)
        embed = discord.Embed(
            title=t(lang, "leveling.admin.filter_reset_title"),
            description=t(lang, "leveling.admin.filter_reset_desc"),
            color=discord.Color.red()
        )
        
        view = FilterResetView(self.db, interaction.guild_id, interaction.user.id, lang=lang)
        
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        view.message = await interaction.original_response()
        
    channel_group = app_commands.Group(name="channel", description="Atur whitelist/blacklist channel untuk XP.")

    @channel_group.command(name="allow", description="Whitelist: hanya channel ini yang bisa mendapat XP.")
    @app_commands.describe(channel="Channel yang ingin diizinkan (Text/Voice)")
    @app_commands.checks.has_permissions(administrator=True)
    async def channel_allow(self, interaction, channel: discord.abc.GuildChannel):
        lang = await get_context_language(self.db, interaction.guild_id)
        await self.db.remove_filter(interaction.guild_id, channel.id) 
        await self.db.add_filter(interaction.guild_id, channel.id, 'channel', 'allow')
        await interaction.response.send_message(
            t(lang, "leveling.admin.channel_allow", channel=channel.mention)
        )

    @channel_group.command(name="disallow", description="Blacklist: matikan XP di channel ini.")
    @app_commands.describe(channel="Channel yang ingin dimatikan XP-nya")
    @app_commands.checks.has_permissions(administrator=True)
    async def channel_disallow(self, interaction: discord.Interaction, channel: discord.abc.GuildChannel):
        lang = await get_context_language(self.db, interaction.guild_id)
        await self.db.remove_filter(interaction.guild_id, channel.id)
        await self.db.add_filter(interaction.guild_id, channel.id, 'channel', 'exclude')
        await interaction.response.send_message(t(lang, "leveling.admin.channel_disallow", channel=channel.mention))

    @channel_group.command(name="remove", description="Hapus filter channel dan kembalikan ke status netral.")
    @app_commands.describe(channel="Channel yang akan dihapus aturannya")
    @app_commands.checks.has_permissions(administrator=True)
    async def channel_remove(self, interaction: discord.Interaction, channel: discord.abc.GuildChannel):
        lang = await get_context_language(self.db, interaction.guild_id)
        await self.db.remove_filter(interaction.guild_id, channel.id)
        await interaction.response.send_message(
            t(lang, "leveling.admin.channel_remove", channel=channel.mention)
        )

    @app_commands.command(name="refresh_cache", description="Muat ulang cache konfigurasi dan reward.")
    @app_commands.checks.has_permissions(administrator=True)
    async def refresh_cache(self, interaction: discord.Interaction):
        lang = await get_context_language(self.db, interaction.guild_id)
        self.db._config_cache.clear()
        self.db._filter_cache.clear()

        self.failed_roles_cache.clear()
        self.reward_roles_cache.clear()

        self.bot.logger.audit("CACHE_FLUSH", f"Admin {interaction.user.name} melakukan refresh cache manual.")

        await interaction.response.send_message(
            t(lang, "leveling.admin.refresh_cache_done"),
            ephemeral=True
        )

    # --- BADGE MAINTENANCE ---
    @app_commands.command(name="grant_tenure", description="Berikan badge 'Still Here' untuk member yang bergabung lebih dari 1 tahun.")
    @app_commands.checks.has_permissions(administrator=True)
    async def grant_tenure(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        lang = await get_context_language(self.db, interaction.guild_id)
        
        # Ambil semua member (Butuh Intent Members!)
        members = interaction.guild.members
        granted_count = 0
        now = discord.utils.utcnow()
        
        for member in members:
            if member.bot: continue
            
            # Cek Join Date
            if not member.joined_at: continue
            
            # Hitung selisih hari
            delta = now - member.joined_at
            
            if delta.days >= 365:
                # Coba unlock (Fail silent kalau sudah punya)
                if await self.db.unlock_badge(member.id, interaction.guild_id, "badge_still_here"):
                    granted_count += 1
        
        await interaction.followup.send(
            t(lang, "leveling.admin.grant_tenure_done", count=granted_count)
        )

async def setup(bot):
    """Fungsi inisialisasi global untuk discord.py agar bisa memuat Cog ini."""
    await bot.add_cog(AdminConfig(bot, bot.db))

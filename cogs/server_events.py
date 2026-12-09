import re
import string
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands

from utils.dashboard_ui import DashboardLinkView
from utils.i18n import get_context_language, t
from utils.interaction_responses import send_interaction_error, send_interaction_message
from utils.views import ExecutorView
from services.image_service import render_event_banner


EVENT_TYPES = [
    app_commands.Choice(name="Welcome (member masuk)", value="welcome"),
    app_commands.Choice(name="Leave (member keluar)", value="leave"),
    app_commands.Choice(name="Ban", value="ban"),
    app_commands.Choice(name="Boost Nitro", value="boost"),
]
PLACEHOLDERS = {"member", "username", "server", "member_count", "count", "boost_count"}
PLACEHOLDER_MAX_LENGTHS = {
    "member": 22,
    "username": 32,
    "server": 100,
    "member_count": 20,
    "count": 20,
    "boost_count": 20,
}
MAX_MESSAGE_LENGTH = 2000
MAX_TITLE_LENGTH = 256
MAX_DESCRIPTION_LENGTH = 4096
MAX_IMAGE_URL_LENGTH = 2000


class EventTestView(ExecutorView):
    def __init__(self, author_id, channel, content, embed, file_attachment=None, lang: str = "id"):
        super().__init__(author_id, lang=lang)
        self.channel = channel
        self.content = content
        self.embed = embed
        self.file_attachment = file_attachment
        self._finished = False
        self.confirm.label = t(lang, "events.buttons.send_test")
        self.cancel.label = t(lang, "events.buttons.cancel")

    @discord.ui.button(label="Kirim simulasi", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction: discord.Interaction, _button: discord.ui.Button):
        if self._finished:
            await send_interaction_error(interaction, t(self.lang, "events.test_view.already_processing"))
            return
        self._finished = True
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content=t(self.lang, "events.test_view.sending"), view=self)
        try:
            send_kwargs = {"content": self.content or None}
            if self.embed is not None:
                send_kwargs["embed"] = self.embed
            if self.file_attachment is not None:
                send_kwargs["file"] = self.file_attachment
            await self.channel.send(**send_kwargs)
        except discord.Forbidden:
            await interaction.edit_original_response(
                content=t(self.lang, "events.test_view.forbidden"), view=None
            )
        except discord.HTTPException as error:
            logger = getattr(interaction.client, "logger", None)
            if logger:
                logger.error("EVENT_TEST_SEND_FAIL", "Pengiriman simulasi event gagal", error_obj=error, guild_id=interaction.guild_id)
            await interaction.edit_original_response(
                content=t(self.lang, "events.test_view.failed"), view=None
            )
        else:
            await interaction.edit_original_response(content=t(self.lang, "events.test_view.sent", channel=self.channel.mention), view=None)
        self.stop()

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _button: discord.ui.Button):
        if self._finished:
            await send_interaction_error(interaction, t(self.lang, "events.test_view.already_processing"))
            return
        self._finished = True
        await interaction.response.edit_message(content=t(self.lang, "events.test_view.cancelled"), view=None)
        self.stop()


class EventResetView(ExecutorView):
    def __init__(self, author_id, cog, guild_id, event_type, event_name, lang: str = "id"):
        super().__init__(author_id, lang=lang)
        self.cog = cog
        self.guild_id = guild_id
        self.event_type = event_type
        self.event_name = event_name
        self.confirm.label = t(lang, "events.buttons.reset_event")
        self.cancel.label = t(lang, "events.buttons.cancel")

    @discord.ui.button(label="Reset event", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self.cog.db.clear_event_config(self.guild_id, self.event_type)
        await interaction.response.edit_message(
            content=t(self.lang, "events.reset_view.done", event_name=self.event_name), view=None
        )
        self.stop()

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await interaction.response.edit_message(content=t(self.lang, "events.reset_view.cancelled"), view=None)
        self.stop()


class ServerEvents(commands.Cog):
    DEFAULT_MESSAGES = {
        "welcome": "Selamat datang {member} di **{server}**!",
        "leave": "{username} telah meninggalkan **{server}**.",
        "ban": "{username} telah dikeluarkan dari **{server}**.",
        "boost": "Terima kasih {member} telah boost **{server}**!",
    }
    event_group = app_commands.Group(name="event", description="Atur pesan Welcome, Leave, Ban, dan Boost.")

    def __init__(self, bot, db):
        self.bot = bot
        self.db = db

    @classmethod
    def get_default_message(cls, event_type: str, lang: str = "id") -> str:
        key = f"events.defaults.{event_type}"
        resolved = t(lang, key)
        if resolved == key:
            return cls.DEFAULT_MESSAGES.get(event_type, "")
        return resolved

    @staticmethod
    def _validate_placeholders(value, label, lang: str = "id"):
        if value is None:
            return None
        try:
            fields = string.Formatter().parse(value)
            for _literal, field, format_spec, conversion in fields:
                if field is not None and (field not in PLACEHOLDERS or format_spec or conversion):
                    return t(lang, "events.validation.unknown_placeholder", field=field, label=label)
        except ValueError:
            return t(lang, "events.validation.invalid_braces", label=label)
        return None

    def _validate_text(self, value, label, maximum, lang: str = "id"):
        if value is not None and len(value) > maximum:
            return t(lang, "events.validation.max_length", label=label, maximum=maximum)
        error = self._validate_placeholders(value, label, lang=lang)
        if error or value is None:
            return error
        upper_bound = len(value)
        for _literal, field, _format_spec, _conversion in string.Formatter().parse(value):
            if field is not None:
                upper_bound += PLACEHOLDER_MAX_LENGTHS[field] - len(field) - 2
        if upper_bound > maximum:
            return t(lang, "events.validation.expanded_max_length", label=label, maximum=maximum)
        return None

    @staticmethod
    def _parse_color(color_hex, lang: str = "id"):
        if color_hex is None:
            return None, None
        if not re.fullmatch(r"#?[0-9a-fA-F]{6}", color_hex):
            return None, t(lang, "events.validation.invalid_hex")
        return int(color_hex.removeprefix("#"), 16), None

    @staticmethod
    def _validate_image_url(url, lang: str = "id"):
        if len(url) > MAX_IMAGE_URL_LENGTH:
            return t(lang, "events.validation.image_max_length", maximum=MAX_IMAGE_URL_LENGTH)
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return t(lang, "events.validation.image_invalid_url")
        return None

    def _format_text(self, text, member, guild):
        if not text:
            return ""
        return text.format(
            member=member.mention, username=member.name, server=guild.name,
            member_count=guild.member_count, count=guild.member_count,
            boost_count=guild.premium_subscription_count,
        )

    @staticmethod
    def _message_chunks(value, maximum=1900, lang: str = "id"):
        return [value[index:index + maximum] for index in range(0, len(value), maximum)] or [t(lang, "events.labels.empty")]

    def _build_event_payload(self, event_type, config, member, guild, lang: str = "id"):
        message_template = config["message_text"]
        if message_template is None:
            message_template = self.get_default_message(event_type, lang)
        content = self._format_text(message_template, member, guild)
        if len(content) > MAX_MESSAGE_LENGTH:
            raise ValueError(t(lang, "events.validation.payload_msg_too_long"))
        embed = None
        if config["use_embed"]:
            title = self._format_text(config["embed_title"], member, guild)
            description = self._format_text(config["embed_description"], member, guild)
            if len(title) > MAX_TITLE_LENGTH:
                raise ValueError(t(lang, "events.validation.payload_title_too_long"))
            if len(description) > MAX_DESCRIPTION_LENGTH:
                raise ValueError(t(lang, "events.validation.payload_desc_too_long"))
            embed = discord.Embed(
                title=title or None,
                description=description or None,
                color=discord.Color(config["embed_color"] or discord.Color.blue().value),
            )
            embed.set_thumbnail(url=member.display_avatar.url)
            if config["image_url"]:
                embed.set_image(url=config["image_url"])
        if not content and embed is None:
            raise ValueError(t(lang, "events.validation.payload_empty"))
        return content, embed

    def _get_channel_issue(self, guild, config, lang: str = "id"):
        if not config["channel_id"]:
            return None, t(lang, "events.issues.no_channel")
        channel = guild.get_channel(config["channel_id"])
        if channel is None:
            return None, t(lang, "events.issues.channel_missing")
        me = guild.me or guild.get_member(self.bot.user.id)
        permissions = channel.permissions_for(me)
        if not permissions.send_messages:
            return None, t(lang, "events.issues.no_send_perm")
        if config["use_embed"] and not permissions.embed_links:
            return None, t(lang, "events.issues.no_embed_perm")
        return channel, None

    async def _prepare_event_delivery(self, guild, member, event_type, config, lang: str | None = None):
        """Single source of truth for building event content, embed, and dynamic banner file."""
        if lang is None:
            guild_id = getattr(guild, "id", None)
            lang = await get_context_language(self.db, guild_id) if self.db is not None else "id"
        content, embed = self._build_event_payload(event_type, config, member, guild, lang=lang)
        file_attachment = None
        if event_type in ("welcome", "leave", "boost") and not config["image_url"]:
            avatar_url = member.display_avatar.url if getattr(member, "display_avatar", None) else None
            display_name = getattr(member, "display_name", str(member))
            member_count = guild.member_count or 0
            img_buf = await render_event_banner(
                variant=event_type,
                avatar_url=avatar_url,
                display_name=display_name,
                member_count=member_count,
                lang=lang,
            )
            if img_buf is not None:
                filename = f"{event_type}_banner.png"
                file_attachment = discord.File(img_buf, filename=filename)
                if embed is not None:
                    embed.set_image(url=f"attachment://{filename}")
        return content, embed, file_attachment

    async def _send_event(self, event_type, member, guild):
        lang = await get_context_language(self.db, guild.id)
        config = await self.db.get_event_config(guild.id, event_type)
        if not config or not config["is_enabled"]:
            return False, t(lang, "events.issues.not_enabled")
        channel, issue = self._get_channel_issue(guild, config, lang=lang)
        if issue:
            return False, issue
        try:
            content, embed, file_attachment = await self._prepare_event_delivery(guild, member, event_type, config, lang=lang)
        except ValueError as exc:
            logger = getattr(self.bot, "logger", None)
            if logger:
                logger.error("EVENT_PAYLOAD_INVALID", "Konfigurasi event melebihi batas Discord", error_obj=exc, event_type=event_type)
            return False, str(exc)
        try:
            send_kwargs = {"content": content or None}
            if embed is not None:
                send_kwargs["embed"] = embed
            if file_attachment is not None:
                send_kwargs["file"] = file_attachment
            await channel.send(**send_kwargs)
            return True, None
        except discord.Forbidden:
            return False, t(lang, "events.issues.send_forbidden")
        except discord.HTTPException as exc:
            logger = getattr(self.bot, "logger", None)
            if logger:
                logger.error("EVENT_SEND_FAIL", "Pengiriman event gagal", error_obj=exc, event_type=event_type)
            return False, t(lang, "events.issues.send_http_error")

    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self._send_event("welcome", member, member.guild)

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        await self._send_event("leave", member, member.guild)

    @commands.Cog.listener()
    async def on_member_ban(self, guild, user):
        class BannedUser:
            name = user.name
            mention = user.mention
            display_avatar = user.display_avatar
        await self._send_event("ban", BannedUser(), guild)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.premium_since is None and after.premium_since is not None:
            await self._send_event("boost", after, after.guild)

    @event_group.command(name="setup", description="Pilih channel tujuan dan aktifkan event.")
    @app_commands.describe(event_type="Tipe event", channel="Channel tujuan notifikasi")
    @app_commands.choices(event_type=EVENT_TYPES)
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_event(self, interaction, event_type: app_commands.Choice[str], channel: discord.TextChannel):
        lang = await get_context_language(self.db, interaction.guild_id)
        event_label = t(lang, f"events.types.{event_type.value}")
        await self.db.update_event_config(interaction.guild_id, event_type.value, {"channel_id": channel.id, "is_enabled": 1})
        await send_interaction_message(interaction, content=t(lang, "events.commands.setup_done", event_name=event_label, channel=channel.mention))

    @event_group.command(name="toggle", description="Nyalakan atau matikan event tanpa menghapus konfigurasi.")
    @app_commands.choices(event_type=EVENT_TYPES, status=[app_commands.Choice(name="Aktif / Enabled", value=1), app_commands.Choice(name="Nonaktif / Disabled", value=0)])
    @app_commands.checks.has_permissions(administrator=True)
    async def toggle_event(self, interaction, event_type: app_commands.Choice[str], status: app_commands.Choice[int]):
        lang = await get_context_language(self.db, interaction.guild_id)
        event_label = t(lang, f"events.types.{event_type.value}")
        await self.db.update_event_config(interaction.guild_id, event_type.value, {"is_enabled": status.value})
        state = t(lang, "events.commands.state_active") if status.value else t(lang, "events.commands.state_inactive")
        await send_interaction_message(interaction, content=t(lang, "events.commands.toggle_done", event_name=event_label, state=state))

    @event_group.command(name="message", description="Atur pesan teks event dan placeholder yang didukung.")
    @app_commands.describe(event_type="Tipe event", content="Maksimal 2.000 karakter; gunakan /help topik:placeholders")
    @app_commands.choices(event_type=EVENT_TYPES)
    @app_commands.checks.has_permissions(administrator=True)
    async def set_message(self, interaction, event_type: app_commands.Choice[str], content: str):
        lang = await get_context_language(self.db, interaction.guild_id)
        event_label = t(lang, f"events.types.{event_type.value}")
        error = self._validate_text(content, t(lang, "events.labels.message_text"), MAX_MESSAGE_LENGTH, lang=lang)
        if error:
            await send_interaction_error(interaction, error)
            return
        await self.db.update_event_config(interaction.guild_id, event_type.value, {"message_text": content})
        await send_interaction_message(interaction, content=t(lang, "events.commands.message_saved", event_name=event_label))

    @event_group.command(name="embed", description="Atur embed event dalam satu penyimpanan aman.")
    @app_commands.describe(event_type="Tipe event", use_embed="Gunakan embed", title="Opsional, maksimal 256 karakter", description="Opsional, maksimal 4.096 karakter", color_hex="Opsional, contoh #5865F2")
    @app_commands.choices(event_type=EVENT_TYPES)
    @app_commands.checks.has_permissions(administrator=True)
    async def set_embed(self, interaction, event_type: app_commands.Choice[str], use_embed: bool, title: str = None, description: str = None, color_hex: str = None):
        lang = await get_context_language(self.db, interaction.guild_id)
        event_label = t(lang, f"events.types.{event_type.value}")
        for value, label, maximum in (
            (title, t(lang, "events.labels.embed_title"), MAX_TITLE_LENGTH),
            (description, t(lang, "events.labels.embed_description"), MAX_DESCRIPTION_LENGTH),
        ):
            error = self._validate_text(value, label, maximum, lang=lang)
            if error:
                await send_interaction_error(interaction, error)
                return
        color, error = self._parse_color(color_hex, lang=lang)
        if error:
            await send_interaction_error(interaction, error)
            return
        values = {"use_embed": int(use_embed)}
        if title is not None:
            values["embed_title"] = title
        if description is not None:
            values["embed_description"] = description
        if color is not None:
            values["embed_color"] = color
        await self.db.update_event_config(interaction.guild_id, event_type.value, values)
        state = t(lang, "events.commands.state_active") if use_embed else t(lang, "events.commands.state_inactive")
        await send_interaction_message(interaction, content=t(lang, "events.commands.embed_saved", event_name=event_label, state=state))

    @event_group.command(name="image", description="Atur gambar atau GIF publik untuk embed.")
    @app_commands.describe(event_type="Tipe event", url="URL http/https langsung, maksimal 2.000 karakter")
    @app_commands.choices(event_type=EVENT_TYPES)
    @app_commands.checks.has_permissions(administrator=True)
    async def set_image(self, interaction, event_type: app_commands.Choice[str], url: str):
        lang = await get_context_language(self.db, interaction.guild_id)
        event_label = t(lang, f"events.types.{event_type.value}")
        error = self._validate_image_url(url, lang=lang)
        if error:
            await send_interaction_error(interaction, error)
            return
        await self.db.update_event_config(interaction.guild_id, event_type.value, {"image_url": url})
        await send_interaction_message(interaction, content=t(lang, "events.commands.image_saved", event_name=event_label))

    @event_group.command(name="clear", description="Hapus bagian konten event atau reset seluruh konfigurasi.")
    @app_commands.choices(event_type=EVENT_TYPES, section=[app_commands.Choice(name="Pesan teks / Text message", value="message"), app_commands.Choice(name="Konten embed / Embed content", value="embed"), app_commands.Choice(name="Gambar / Image", value="image"), app_commands.Choice(name="Reset seluruh event / Reset all", value="reset")])
    @app_commands.checks.has_permissions(administrator=True)
    async def clear_event(self, interaction, event_type: app_commands.Choice[str], section: app_commands.Choice[str]):
        lang = await get_context_language(self.db, interaction.guild_id)
        event_label = t(lang, f"events.types.{event_type.value}")
        section_label = t(lang, f"events.sections.{section.value}")
        if section.value == "reset":
            view = EventResetView(interaction.user.id, self, interaction.guild_id, event_type.value, event_label, lang=lang)
            await send_interaction_message(interaction, content=t(lang, "events.commands.clear_reset_prompt", event_name=event_label), view=view)
            view.message = await interaction.original_response()
            return
        values = {"message": {"message_text": ""}, "embed": {"use_embed": 0, "embed_title": None, "embed_description": None, "embed_color": 0}, "image": {"image_url": None}}[section.value]
        await self.db.update_event_config(interaction.guild_id, event_type.value, values)
        await send_interaction_message(interaction, content=t(lang, "events.commands.clear_section_done", section_name=section_label, event_name=event_label))

    @event_group.command(name="preview", description="Lihat hasil event secara privat sebelum dikirim.")
    @app_commands.choices(event_type=EVENT_TYPES)
    @app_commands.checks.has_permissions(administrator=True)
    async def preview_event(self, interaction, event_type: app_commands.Choice[str]):
        await interaction.response.defer(ephemeral=True)
        lang = await get_context_language(self.db, interaction.guild_id)
        event_label = t(lang, f"events.types.{event_type.value}")
        config = await self.db.get_event_config(interaction.guild_id, event_type.value)
        if not config:
            await interaction.followup.send(t(lang, "events.commands.not_configured", event_name=event_label), ephemeral=True)
            return
        try:
            content, embed, file_attachment = await self._prepare_event_delivery(interaction.guild, interaction.user, event_type.value, config, lang=lang)
        except ValueError as exc:
            await interaction.followup.send(t(lang, "events.commands.invalid_config", error=exc), ephemeral=True)
            return
        send_kwargs = {"content": content or None, "ephemeral": True}
        if embed is not None:
            send_kwargs["embed"] = embed
        if file_attachment is not None:
            send_kwargs["file"] = file_attachment
        await interaction.followup.send(**send_kwargs)

    @event_group.command(name="test", description="Kirim simulasi ke channel tujuan setelah konfirmasi.")
    @app_commands.choices(event_type=EVENT_TYPES)
    @app_commands.checks.has_permissions(administrator=True)
    async def test_event(self, interaction, event_type: app_commands.Choice[str]):
        await interaction.response.defer(ephemeral=True)
        lang = await get_context_language(self.db, interaction.guild_id)
        event_label = t(lang, f"events.types.{event_type.value}")
        config = await self.db.get_event_config(interaction.guild_id, event_type.value)
        if not config:
            await interaction.followup.send(t(lang, "events.commands.not_configured", event_name=event_label), ephemeral=True)
            return
        channel, issue = self._get_channel_issue(interaction.guild, config, lang=lang)
        if issue:
            await interaction.followup.send(issue, ephemeral=True)
            return
        try:
            content, embed, file_attachment = await self._prepare_event_delivery(interaction.guild, interaction.user, event_type.value, config, lang=lang)
        except ValueError as exc:
            await interaction.followup.send(t(lang, "events.commands.invalid_config", error=exc), ephemeral=True)
            return
        view = EventTestView(interaction.user.id, channel, content, embed, file_attachment=file_attachment, lang=lang)
        state = t(lang, "events.commands.state_active") if config["is_enabled"] else t(lang, "events.commands.state_inactive")
        await interaction.followup.send(t(lang, "events.commands.test_confirm_prompt", event_name=event_label, channel=channel.mention, state=state), view=view, ephemeral=True)
        view.message = await interaction.original_response()

    @event_group.command(name="show", description="Lihat status, isi, dan kesiapan pengiriman event.")
    @app_commands.choices(event_type=EVENT_TYPES)
    @app_commands.checks.has_permissions(administrator=True)
    async def show_event_config(self, interaction, event_type: app_commands.Choice[str]):
        lang = await get_context_language(self.db, interaction.guild_id)
        event_label = t(lang, f"events.types.{event_type.value}")
        config = await self.db.get_event_config(interaction.guild_id, event_type.value)
        if not config:
            await send_interaction_error(interaction, t(lang, "events.commands.not_configured", event_name=event_label))
            return
        channel, issue = self._get_channel_issue(interaction.guild, config, lang=lang)
        embed = discord.Embed(title=t(lang, "events.commands.show_title", event_name=event_label), color=discord.Color.teal())
        embed.add_field(name=t(lang, "events.commands.show_status"), value=t(lang, "events.commands.show_status_active") if config["is_enabled"] else t(lang, "events.commands.show_status_inactive"), inline=True)
        embed.add_field(name=t(lang, "events.commands.show_channel"), value=channel.mention if channel else t(lang, "events.commands.show_channel_missing"), inline=True)
        embed.add_field(name=t(lang, "events.commands.show_mode"), value=t(lang, "events.commands.show_mode_embed") if config["use_embed"] else t(lang, "events.commands.show_mode_text"), inline=True)
        if config["message_text"] is None:
            message_state = t(lang, "events.commands.show_msg_default")
        elif config["message_text"] == "":
            message_state = t(lang, "events.commands.show_msg_cleared")
        else:
            message_state = t(lang, "events.commands.show_msg_set")
        embed.add_field(name=t(lang, "events.labels.message_text"), value=message_state, inline=False)
        if config["use_embed"]:
            embed.add_field(name=t(lang, "events.labels.embed_title"), value=t(lang, "events.commands.show_set") if config["embed_title"] else t(lang, "events.commands.show_empty"), inline=False)
            embed.add_field(name=t(lang, "events.labels.embed_description"), value=t(lang, "events.commands.show_set") if config["embed_description"] else t(lang, "events.commands.show_empty"), inline=False)
            embed.add_field(name=t(lang, "events.commands.show_color"), value=f"#{(config['embed_color'] or discord.Color.blue().value):06X}", inline=True)
        if config["image_url"]:
            embed.add_field(name=t(lang, "events.commands.show_visual"), value=t(lang, "events.commands.show_visual_custom"), inline=False)
        elif event_type.value in ("welcome", "leave", "boost"):
            embed.add_field(name=t(lang, "events.commands.show_visual"), value=t(lang, "events.commands.show_visual_banner"), inline=False)
        else:
            embed.add_field(name=t(lang, "events.commands.show_visual"), value=t(lang, "events.commands.show_visual_none"), inline=False)
        if issue:
            embed.add_field(name=t(lang, "events.commands.show_needs_fix"), value=issue, inline=False)
        else:
            embed.add_field(name=t(lang, "events.commands.show_ready"), value=t(lang, "events.commands.show_ready_desc"), inline=False)
        await send_interaction_message(
            interaction,
            embed=embed,
            view=DashboardLinkView(interaction.guild_id, lang=lang),
        )
        raw_details = [
            (t(lang, "events.labels.message_text"), self.get_default_message(event_type.value, lang) if config["message_text"] is None else config["message_text"] or t(lang, "events.commands.show_cleared_detail")),
        ]
        if config["use_embed"]:
            raw_details.extend([
                (t(lang, "events.labels.embed_title"), config["embed_title"] or t(lang, "events.commands.show_empty")),
                (t(lang, "events.labels.embed_description"), config["embed_description"] or t(lang, "events.commands.show_empty")),
            ])
        for label, value in raw_details:
            for index, chunk in enumerate(self._message_chunks(value, lang=lang), start=1):
                suffix = f" ({index})" if len(value) > 1900 else ""
                await interaction.followup.send(content=f"{label}{suffix}:\n{chunk}", ephemeral=True)
        if config["image_url"]:
            await interaction.followup.send(content=config["image_url"], ephemeral=True)
        try:
            content, preview = self._build_event_payload(event_type.value, config, interaction.user, interaction.guild, lang=lang)
        except ValueError as exc:
            await interaction.followup.send(content=t(lang, "events.commands.preview_error", error=exc), ephemeral=True)
            return
        await interaction.followup.send(content=content or t(lang, "events.commands.preview_no_text"), embed=preview, ephemeral=True)

    async def cog_app_command_error(self, interaction, error):
        lang = await get_context_language(self.db, interaction.guild_id)
        if isinstance(error, app_commands.MissingPermissions):
            await send_interaction_error(interaction, t(lang, "events.commands.permission_denied"))
            return
        logger = getattr(self.bot, "logger", None)
        if logger:
            logger.error("EVENT_COMMAND_FAIL", "Perintah event gagal", error_obj=error)
        await send_interaction_error(interaction, t(lang, "events.commands.command_error"))


async def setup(bot):
    await bot.add_cog(ServerEvents(bot, bot.db))

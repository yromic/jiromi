import discord
from discord import app_commands
from discord.ext import commands

from utils.dashboard_ui import DashboardLinkView
from utils.i18n import get_context_language, t
from utils.interaction_responses import send_interaction_error


class HelpSystem(commands.Cog):
    def __init__(self, bot, db=None):
        self.bot = bot
        self.db = db

    def _get_embed(self, topic: str, lang: str = "id") -> discord.Embed:
        """Return the concise command guide for the selected help topic."""
        embed = discord.Embed(color=discord.Color.blue())
        valid_topics = {"main", "ai", "user", "profile", "setup", "xp", "event", "placeholders", "weekly", "owner"}
        resolved_topic = topic if topic in valid_topics else "main"
        embed.title = t(lang, f"help.pages.{resolved_topic}.title")
        embed.description = t(lang, f"help.pages.{resolved_topic}.description")
        if resolved_topic == "main":
            embed.add_field(
                name=t(lang, "help.ai_field_name"),
                value=t(lang, "help.ai_field_value"),
                inline=False,
            )
        embed.set_footer(text=t(lang, "help.footer"))
        return embed

    @app_commands.command(name="help", description="View Jiromi's usage guide / Lihat panduan Jiromi.")
    @app_commands.describe(topik="Select a guide section / Pilih bagian panduan.")
    @app_commands.choices(topik=[
        app_commands.Choice(name="Panduan utama / Main guide", value="main"),
        app_commands.Choice(name="AI Companion (Chatbot)", value="ai"),
        app_commands.Choice(name="Aturan XP / XP rules", value="user"),
        app_commands.Choice(name="Perintah member / Member commands", value="profile"),
        app_commands.Choice(name="Mulai konfigurasi / Getting started", value="setup"),
        app_commands.Choice(name="Kontrol XP / XP controls", value="xp"),
        app_commands.Choice(name="Event / Events", value="event"),
        app_commands.Choice(name="Placeholder event / Event placeholders", value="placeholders"),
        app_commands.Choice(name="Rekap mingguan / Weekly recap", value="weekly"),
        app_commands.Choice(name="Alat owner bot / Owner tools", value="owner"),
    ])
    async def help_command(self, interaction: discord.Interaction, topik: app_commands.Choice[str] = None):
        lang = await get_context_language(self.db, interaction.guild_id)
        selected_topic = topik.value if topik else "main"
        await interaction.response.send_message(
            embed=self._get_embed(selected_topic, lang=lang),
            view=DashboardLinkView(interaction.guild_id, lang=lang),
            ephemeral=True,
        )

    @app_commands.command(name="dashboard", description="Open Jiromi Web Dashboard / Buka Web Dashboard Jiromi.")
    async def dashboard_command(self, interaction: discord.Interaction):
        lang = await get_context_language(self.db, interaction.guild_id)
        embed = discord.Embed(
            title=t(lang, "dashboard.title"),
            description=t(lang, "dashboard.description"),
            color=discord.Color.from_rgb(99, 102, 241),
        )
        embed.set_footer(text=t(lang, "dashboard.footer"))
        await interaction.response.send_message(
            embed=embed,
            view=DashboardLinkView(interaction.guild_id, lang=lang),
            ephemeral=True,
        )

    @app_commands.command(name="language", description="Set the bot language for this server / Atur bahasa bot server ini.")
    @app_commands.describe(language="Select bot language / Pilih bahasa bot")
    @app_commands.choices(language=[
        app_commands.Choice(name="Bahasa Indonesia", value="id"),
        app_commands.Choice(name="English", value="en"),
    ])
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def language_command(self, interaction: discord.Interaction, language: app_commands.Choice[str]):
        if interaction.guild_id is None or interaction.guild is None:
            await send_interaction_error(interaction, t("en", "common.guild_only"))
            return

        perms = getattr(interaction.user, "guild_permissions", None)
        if perms is not None and not (perms.manage_guild or perms.administrator):
            curr_lang = await get_context_language(self.db, interaction.guild_id)
            await send_interaction_error(interaction, t(curr_lang, "language.permission_denied"))
            return

        new_lang = language.value
        await self.db.set_guild_language(interaction.guild_id, new_lang)
        await interaction.response.send_message(
            t(new_lang, "language.updated"),
            ephemeral=True,
        )

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        lang = await get_context_language(self.db, interaction.guild_id)
        if isinstance(error, app_commands.MissingPermissions):
            await send_interaction_error(interaction, t(lang, "language.permission_denied"))
            return
        logger = getattr(self.bot, "logger", None)
        if logger:
            logger.error("HELP_LANGUAGE_CMD_FAIL", "Utility/language command failed", error_obj=error, guild_id=interaction.guild_id)
        await send_interaction_error(interaction, t(lang, "language.error"))


async def setup(bot):
    await bot.add_cog(HelpSystem(bot, bot.db))

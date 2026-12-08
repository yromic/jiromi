"""Centralized UI helpers and deep links for the Jiromi Web Dashboard."""

from __future__ import annotations

import os
from typing import Optional

import discord

DEFAULT_DASHBOARD_URL = "https://jiromi.vercel.app"
PREFERRED_CHANNEL_KEYWORDS = ("general", "chat", "bot")
AVOID_CHANNEL_KEYWORDS = ("rule", "announce", "info", "log")


def get_dashboard_base_url() -> str:
    """Return configured DASHBOARD_URL without a trailing slash."""
    raw = os.getenv("DASHBOARD_URL", DEFAULT_DASHBOARD_URL).strip().rstrip("/")
    return raw or DEFAULT_DASHBOARD_URL


def get_dashboard_url(guild_id: Optional[int] = None) -> str:
    """Build deep-link URL to the Jiromi Web Dashboard."""
    base = get_dashboard_base_url()
    if guild_id is not None:
        return f"{base}/dashboard/{guild_id}"
    return base


def make_dashboard_button(
    guild_id: Optional[int] = None,
    label: str = "Buka Web Dashboard",
    row: Optional[int] = None,
) -> discord.ui.Button:
    """Create a Discord link button pointing to the Web Dashboard."""
    kwargs = {
        "label": label,
        "style": discord.ButtonStyle.link,
        "url": get_dashboard_url(guild_id),
    }
    if row is not None:
        kwargs["row"] = row
    return discord.ui.Button(**kwargs)


class DashboardLinkView(discord.ui.View):
    """Stateless view containing a single link button to the Web Dashboard."""

    def __init__(self, guild_id: Optional[int] = None, label: str = "Buka Web Dashboard"):
        super().__init__(timeout=None)
        self.add_item(make_dashboard_button(guild_id=guild_id, label=label))


def _can_send_embed(channel: object, me: object) -> bool:
    if channel is None or me is None:
        return False
    perms = channel.permissions_for(me)
    return bool(getattr(perms, "send_messages", False) and getattr(perms, "embed_links", False))


def find_welcome_channel(guild: discord.Guild):
    """Select the safest writable text channel for the guild-join welcome embed."""
    me = getattr(guild, "me", None)
    if me is None:
        return None

    sys_ch = getattr(guild, "system_channel", None)
    if _can_send_embed(sys_ch, me):
        return sys_ch

    writable = [ch for ch in getattr(guild, "text_channels", []) if _can_send_embed(ch, me)]
    if not writable:
        return None

    preferred = [
        ch for ch in writable
        if any(k in ch.name.lower() for k in PREFERRED_CHANNEL_KEYWORDS)
        and not any(a in ch.name.lower() for a in AVOID_CHANNEL_KEYWORDS)
    ]
    if preferred:
        return preferred[0]

    neutral = [
        ch for ch in writable
        if not any(a in ch.name.lower() for a in AVOID_CHANNEL_KEYWORDS)
    ]
    if neutral:
        return neutral[0]

    return writable[0]


def build_guild_join_embed(guild: discord.Guild) -> discord.Embed:
    """Create a friendly welcome embed for newly joined servers."""
    embed = discord.Embed(
        title="Halo! Terima kasih sudah mengundang Jiromi",
        description=(
            f"Jiromi siap membantu meramaikan **{guild.name}** dengan fitur komunitas:\n\n"
            "• **Welcome, Leave & Boost Banner** — Kartu sambutan otomatis dengan desain dinamis.\n"
            "• **Leveling & Role Rewards** — XP chat & voice anti-farm dengan hadiah role otomatis.\n"
            "• **Weekly Recap & Leaderboard** — Ringkasan aktivitas mingguan otomatis.\n\n"
            "Admin dapat mengatur semua fitur di atas dengan mudah melalui Web Dashboard atau `/setup`."
        ),
        color=discord.Color.from_rgb(99, 102, 241),
    )
    embed.set_footer(text="Gunakan /dashboard atau /help untuk melihat panduan lengkap.")
    return embed

import os
import unittest
from types import SimpleNamespace

import discord

from utils.dashboard_ui import (
    DashboardLinkView,
    build_guild_join_embed,
    find_welcome_channel,
    get_dashboard_url,
    make_dashboard_button,
)


def _mock_channel(name: str, send: bool = True, embed: bool = True):
    return SimpleNamespace(
        name=name,
        permissions_for=lambda _m: SimpleNamespace(send_messages=send, embed_links=embed),
    )


class TestDashboardUI(unittest.IsolatedAsyncioTestCase):
    def test_get_dashboard_url_default_and_trailing_slash(self):
        old = os.environ.pop("DASHBOARD_URL", None)
        try:
            self.assertEqual(get_dashboard_url(), "https://jiromi.vercel.app")
            self.assertEqual(get_dashboard_url(123456), "https://jiromi.vercel.app/dashboard/123456")

            os.environ["DASHBOARD_URL"] = "https://custom.example.com///"
            self.assertEqual(get_dashboard_url(), "https://custom.example.com")
            self.assertEqual(get_dashboard_url(987654), "https://custom.example.com/dashboard/987654")
        finally:
            os.environ.pop("DASHBOARD_URL", None)
            if old is not None:
                os.environ["DASHBOARD_URL"] = old

    async def test_dashboard_link_view_and_button(self):
        view = DashboardLinkView(guild_id=55555, label="Atur Web")
        self.assertIsNone(view.timeout)
        self.assertEqual(len(view.children), 1)
        btn = view.children[0]
        self.assertEqual(btn.style, discord.ButtonStyle.link)
        self.assertEqual(btn.label, "Atur Web")
        self.assertTrue(btn.url.endswith("/dashboard/55555"))

        btn2 = make_dashboard_button(None)
        self.assertEqual(btn2.style, discord.ButtonStyle.link)
        self.assertEqual(btn2.url, get_dashboard_url(None))

    def test_find_welcome_channel_priority_and_safety(self):
        me = SimpleNamespace(id=1)

        # Priority 1: system_channel when writable
        sys_ch = _mock_channel("system-welcome", True, True)
        gen_ch = _mock_channel("general", True, True)
        g1 = SimpleNamespace(me=me, system_channel=sys_ch, text_channels=[gen_ch, sys_ch])
        self.assertIs(find_welcome_channel(g1), sys_ch)

        # Priority 2: prefer general/chat/bot and avoid rules/announce/info/log
        rules_ch = _mock_channel("rules", True, True)
        announce_ch = _mock_channel("announcements", True, True)
        bot_ch = _mock_channel("bot-commands", True, True)
        g2 = SimpleNamespace(me=me, system_channel=None, text_channels=[rules_ch, announce_ch, bot_ch])
        self.assertIs(find_welcome_channel(g2), bot_ch)

        # Fallback to neutral channel if no preferred keywords
        random_ch = _mock_channel("random", True, True)
        g3 = SimpleNamespace(me=me, system_channel=None, text_channels=[rules_ch, random_ch])
        self.assertIs(find_welcome_channel(g3), random_ch)

        # None if no writable channel exists
        locked_ch = _mock_channel("general", send=False, embed=True)
        no_embed_ch = _mock_channel("chat", send=True, embed=False)
        g4 = SimpleNamespace(me=me, system_channel=locked_ch, text_channels=[locked_ch, no_embed_ch])
        self.assertIsNone(find_welcome_channel(g4))

    def test_build_guild_join_embed(self):
        guild = SimpleNamespace(name="Server Uji")
        embed = build_guild_join_embed(guild)
        self.assertIn("Server Uji", embed.description)


if __name__ == "__main__":
    unittest.main()

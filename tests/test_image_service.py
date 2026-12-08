import unittest
from PIL import Image

from services.image_service import (
    _resolve_badge_icon_path,
    render_event_banner,
    render_profile_bento,
    render_rank_card,
    render_weekly_leaderboard,
    render_weekly_recap,
)


class TestImageService(unittest.IsolatedAsyncioTestCase):
    async def test_render_rank_card(self):
        buf = await render_rank_card(
            avatar_url=None,
            display_name="Jiromi Tester",
            username="jiromi_test",
            rank=1,
            level=12,
            current_xp=4500,
            next_xp=10000,
            ratio=0.45,
            chat_count=1234,
            voice_hours=15,
            voice_mins=42,
        )
        self.assertIsNotNone(buf)
        with Image.open(buf) as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.size, (900, 300))

    async def test_render_profile_bento(self):
        buf = await render_profile_bento(
            avatar_url=None,
            display_name="Jiromi Tester",
            title_text="Echo Bearer",
            days_joined=120,
            rank=3,
            total_members=50,
            level=10,
            current_xp=2000,
            next_xp=5000,
            ratio=0.4,
            voice_hours=20,
            voice_mins=15,
            chat_count=500,
            voice_buddies=[
                {"name": "Buddy One", "duration": "5j 10m"},
                {"name": "Buddy Two", "duration": "2j 30m"},
            ],
            badges=["badge_echo_mark", "badge_unbroken_seal", "badge_resonant_path"],
        )
        self.assertIsNotNone(buf)
        with Image.open(buf) as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.size, (900, 540))

    async def test_render_event_banners(self):
        for variant in ("welcome", "leave", "boost"):
            buf = await render_event_banner(
                variant=variant,
                avatar_url=None,
                display_name="New Member",
                member_count=128,
            )
            self.assertIsNotNone(buf)
            with Image.open(buf) as im:
                self.assertEqual(im.format, "PNG")
                self.assertEqual(im.size, (900, 350))

    async def test_render_weekly_leaderboard(self):
        entries = [
            {"name": f"User {i}", "voice_mins": 120 - i * 15, "chat_xp": 300 - i * 20, "xp": 1000 - i * 100}
            for i in range(1, 6)
        ]
        buf = await render_weekly_leaderboard(
            total_voice_mins=500,
            total_chat_xp=1200,
            global_rank=4,
            entries=entries,
        )
        self.assertIsNotNone(buf)
        with Image.open(buf) as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.size, (900, 640))

    async def test_render_weekly_recap(self):
        entries = [
            {"name": f"User {i}", "voice_mins": 120 - i * 15, "chat_xp": 0, "xp": 1000 - i * 100}
            for i in range(1, 6)
        ]
        buf = await render_weekly_recap(
            week_period="2026-W49",
            server_rank=2,
            total_active_servers=10,
            entries=entries,
        )
        self.assertIsNotNone(buf)
        with Image.open(buf) as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.size, (900, 640))

    def test_badge_icon_mapping(self):
        badge_ids = [
            "badge_echo_mark",
            "badge_sound_sigil",
            "badge_unbroken_seal",
            "badge_voice_order",
            "badge_resonant_path",
            "badge_quiet_anchor",
            "badge_steady_flame",
            "badge_common_path",
            "badge_still_here",
        ]
        for bid in badge_ids:
            path = _resolve_badge_icon_path(bid)
            self.assertTrue(path.endswith(f"{bid}.png"), f"Expected {bid}.png, got {path}")

    async def test_server_events_embed_attaches_dynamic_banner(self):
        from types import SimpleNamespace
        from cogs.server_events import ServerEvents

        cog = ServerEvents(bot=None, db=None)
        guild = SimpleNamespace(name="Test Server", member_count=42, premium_subscription_count=2)
        member = SimpleNamespace(
            mention="<@123>",
            display_name="Tester",
            name="tester",
            display_avatar=SimpleNamespace(url=""),
        )
        config = {
            "use_embed": 1,
            "message_text": "Halo {member}",
            "embed_title": "Selamat Datang",
            "embed_description": "Di {server}",
            "embed_color": 0x5865F2,
            "image_url": None,
        }
        content, embed, file_attachment = await cog._prepare_event_delivery(guild, member, "welcome", config)
        self.assertIsNotNone(embed)
        self.assertIsNotNone(file_attachment)
        self.assertEqual(embed.image.url, "attachment://welcome_banner.png")


if __name__ == "__main__":
    unittest.main()

import unittest
from PIL import Image

from services.image_service import (
    render_event_banner,
    render_profile_bento,
    render_rank_card,
    render_weekly_leaderboard,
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


if __name__ == "__main__":
    unittest.main()

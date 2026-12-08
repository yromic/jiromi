import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.weekly_stats import WeeklyStats


class TestWeeklyStatsLayout(unittest.IsolatedAsyncioTestCase):
    def _make_guild_and_rows(self, count: int):
        members = {}
        rows = []
        for idx in range(1, count + 1):
            uid = 1000 + idx
            name = "Feb" if idx == 6 else f"Member{idx}"
            mins = 176 if idx == 6 else (45 if idx == 7 else 30)
            xp = 1760 if idx == 6 else 300
            members[uid] = SimpleNamespace(display_name=name, display_avatar=SimpleNamespace(url=""))
            rows.append({
                "user_id": uid,
                "weekly_voice_mins": mins,
                "weekly_chat_xp": 0,
                "weekly_xp": xp,
            })
        guild = SimpleNamespace(id=999, get_member=lambda u: members.get(u))
        return guild, rows

    def test_format_voice_duration_and_runner_up_embed(self):
        self.assertEqual(WeeklyStats._format_voice_duration(176), "2j 56m")
        self.assertEqual(WeeklyStats._format_voice_duration(45), "45m")
        self.assertEqual(WeeklyStats._format_voice_duration(60), "1j 0m")

        guild5, rows5 = self._make_guild_and_rows(5)
        self.assertIsNone(WeeklyStats._build_runner_up_embed(guild5, rows5, "2026-W50"))

        guild7, rows7 = self._make_guild_and_rows(7)
        embed = WeeklyStats._build_runner_up_embed(guild7, rows7, "2026-W50")
        self.assertIsNotNone(embed)
        self.assertEqual(embed.title, "Peringkat #6–#10")
        self.assertIn("**#6** **Feb** — 2j 56m voice • 1,760 XP", embed.description)
        self.assertIn("**#7** **Member7** — 45m voice • 300 XP", embed.description)
        self.assertEqual(embed.footer.text, "Periode: 2026-W50")
        self.assertIsNone(embed.image.url)

    async def test_weekly_lb_and_preview_layout_order(self):
        for count in (5, 7):
            guild, rows = self._make_guild_and_rows(count)
            db = SimpleNamespace(
                get_current_week_key=lambda: "2026-W50",
                fetch_one=AsyncMock(return_value={"voice": 500, "chat": 100, "xp": 2000}),
                fetch_all=AsyncMock(return_value=rows),
                get_guild_weekly_rank=AsyncMock(return_value=(1, 10)),
            )
            bot = SimpleNamespace(logger=SimpleNamespace(info=lambda *a, **kw: None, error=lambda *a, **kw: None))
            cog = WeeklyStats(bot, db)
            cog.weekly_recap_loop.cancel()

            followup_send = AsyncMock()
            interaction = SimpleNamespace(
                guild=guild,
                guild_id=guild.id,
                response=SimpleNamespace(defer=AsyncMock()),
                followup=SimpleNamespace(send=followup_send),
            )

            with patch("cogs.weekly_stats.render_weekly_leaderboard", AsyncMock(return_value=io.BytesIO(b"pngdata"))):
                await cog.weekly_lb.callback(cog, interaction)

            kwargs = followup_send.call_args.kwargs
            self.assertIsNone(kwargs.get("content"))
            self.assertIsNotNone(kwargs.get("file"))
            if count <= 5:
                self.assertNotIn("embed", kwargs)
            else:
                self.assertIn("embed", kwargs)
                self.assertIn("**#6** **Feb** — 2j 56m voice • 1,760 XP", kwargs["embed"].description)

            followup_send.reset_mock()
            with patch("cogs.weekly_stats.render_weekly_recap", AsyncMock(return_value=io.BytesIO(b"pngdata"))):
                await cog.weekly_preview.callback(cog, interaction)

            p_kwargs = followup_send.call_args.kwargs
            self.assertIsNone(p_kwargs.get("content"))
            self.assertIsNotNone(p_kwargs.get("file"))
            self.assertTrue(p_kwargs.get("ephemeral"))
            if count <= 5:
                self.assertNotIn("embed", p_kwargs)
            else:
                self.assertIn("embed", p_kwargs)
                self.assertEqual(p_kwargs["embed"].footer.text, "Periode: 2026-W50")


if __name__ == "__main__":
    unittest.main()

import os
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.test_utils import AioHTTPTestCase

from services.dashboard_api import create_dashboard_app
from utils.db_handler import DatabaseHandler


class TestDashboardAPI(AioHTTPTestCase):
    async def get_application(self):
        fd, self.tmp_db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db = DatabaseHandler(db_path=self.tmp_db_path)
        await self.db.connect()

        gid = 123456789012345678
        week = self.db.get_current_week_key()
        await self.db.execute(
            "INSERT INTO users (user_id, guild_id, xp, level, total_voice_mins, total_chat_events) VALUES (?, ?, ?, ?, ?, ?)",
            (555001, gid, 5000, 7, 120, 40),
        )
        await self.db.execute(
            "INSERT INTO weekly_stats (guild_id, user_id, week_key, weekly_xp, weekly_voice_mins, weekly_chat_xp) VALUES (?, ?, ?, ?, ?, ?)",
            (gid, 555001, week, 700, 60, 100),
        )
        await self.db.execute(
            "INSERT INTO weekly_recap_deliveries (guild_id, week_key, status, claimed_at, posted_at, attempts, last_error) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (gid, "2026-W48", "posted", 1700000000.0, 1700000005.0, 1, None),
        )

        ch1 = SimpleNamespace(
            id=999001,
            name="general",
            category=SimpleNamespace(name="Text"),
            position=1,
            permissions_for=lambda _m: SimpleNamespace(send_messages=True),
            send=AsyncMock(),
        )
        ch2 = SimpleNamespace(
            id=999002,
            name="welcome",
            category=None,
            position=0,
            permissions_for=lambda _m: SimpleNamespace(send_messages=True),
            send=AsyncMock(),
        )
        role_everyone = SimpleNamespace(id=gid, name="@everyone", position=0, managed=False, color=SimpleNamespace(value=0), is_default=lambda: True)
        role_bot_top = SimpleNamespace(id=888000, name="Jiromi", position=5, managed=True, color=SimpleNamespace(value=0), is_default=lambda: False)
        role_low = SimpleNamespace(id=888001, name="Member", position=2, managed=False, color=SimpleNamespace(value=0x3498DB), is_default=lambda: False)
        role_high = SimpleNamespace(id=888002, name="Admin", position=8, managed=False, color=SimpleNamespace(value=0xE74C3C), is_default=lambda: False)
        bot_member = SimpleNamespace(id=111, display_name="Jiromi", name="Jiromi", display_avatar=SimpleNamespace(url=""), top_role=role_bot_top)
        guild = SimpleNamespace(
            id=gid,
            name="Jiromi Guild",
            icon=None,
            member_count=55,
            me=bot_member,
            text_channels=[ch1, ch2],
            roles=[role_everyone, role_bot_top, role_low, role_high],
            get_channel=lambda cid: ch1 if cid == 999001 else (ch2 if cid == 999002 else None),
            get_role=lambda rid: {888001: role_low, 888002: role_high, gid: role_everyone}.get(rid),
            get_member=lambda _uid: None,
        )

        ready = threading.Event()
        ready.set()
        server_events_cog = SimpleNamespace(
            _prepare_event_delivery=AsyncMock(return_value=("Halo!", None, None)),
        )
        admin_cog = SimpleNamespace(
            failed_roles_cache={"x": 1},
            reward_roles_cache={"y": 2},
        )
        bot = SimpleNamespace(
            user=bot_member,
            guilds=[guild],
            get_guild=lambda g: guild if g == guild.id else None,
            get_cog=lambda name: server_events_cog if name == "ServerEvents" else (admin_cog if name == "AdminConfig" else None),
            db=self.db,
            health_ready=ready,
        )
        self.admin_cog = admin_cog
        return create_dashboard_app(bot)

    async def tearDownAsync(self):
        await self.db.close()
        for suffix in ("", "-wal", "-shm"):
            p = f"{self.tmp_db_path}{suffix}"
            if os.path.exists(p):
                os.remove(p)
        await super().tearDownAsync()

    async def test_health_open_without_auth(self):
        resp = await self.client.get("/live")
        self.assertEqual(resp.status, 200)
        resp2 = await self.client.get("/health")
        self.assertEqual(resp2.status, 200)

    async def test_auth_503_when_secret_unset(self):
        old = os.environ.pop("DASHBOARD_API_SECRET", None)
        try:
            resp = await self.client.post("/api/guilds/mutual", json={"guild_ids": []})
            self.assertEqual(resp.status, 503)
        finally:
            if old is not None:
                os.environ["DASHBOARD_API_SECRET"] = old

    async def test_auth_401_missing_or_wrong_token(self):
        os.environ["DASHBOARD_API_SECRET"] = "test-secret-123"
        try:
            resp1 = await self.client.post("/api/guilds/mutual", json={"guild_ids": []})
            self.assertEqual(resp1.status, 401)

            resp2 = await self.client.post(
                "/api/guilds/mutual",
                json={"guild_ids": []},
                headers={"Authorization": "Bearer wrong"},
            )
            self.assertEqual(resp2.status, 401)
        finally:
            os.environ.pop("DASHBOARD_API_SECRET", None)

    async def test_all_five_endpoints_success_and_validation(self):
        os.environ["DASHBOARD_API_SECRET"] = "test-secret-123"
        headers = {"Authorization": "Bearer test-secret-123"}
        try:
            # 1. POST /api/guilds/mutual
            r1 = await self.client.post(
                "/api/guilds/mutual",
                json={"guild_ids": ["123456789012345678", "999"]},
                headers=headers,
            )
            self.assertEqual(r1.status, 200)
            d1 = await r1.json()
            self.assertEqual(len(d1["guilds"]), 1)
            self.assertEqual(d1["guilds"][0]["id"], "123456789012345678")

            # 2. GET /api/guilds/{id}/channels
            r2 = await self.client.get("/api/guilds/123456789012345678/channels", headers=headers)
            self.assertEqual(r2.status, 200)
            d2 = await r2.json()
            self.assertEqual([c["id"] for c in d2["channels"]], ["999002", "999001"])

            # 4. PUT /api/guilds/{id}/events/{event_type} - validation 400
            r4_bad = await self.client.put(
                "/api/guilds/123456789012345678/events/invalid_type",
                json={"enabled": True},
                headers=headers,
            )
            self.assertEqual(r4_bad.status, 400)

            r4_long = await self.client.put(
                "/api/guilds/123456789012345678/events/welcome",
                json={"message_text": "a" * 2001},
                headers=headers,
            )
            self.assertEqual(r4_long.status, 400)

            # 4b. PUT /api/guilds/{id}/events/welcome - 200 OK
            r4_ok = await self.client.put(
                "/api/guilds/123456789012345678/events/welcome",
                json={"enabled": True, "channel_id": "999002", "embed_color": "#5865F2"},
                headers=headers,
            )
            self.assertEqual(r4_ok.status, 200)

            # 5. PUT /api/guilds/{id}/weekly - 200 OK
            r5_ok = await self.client.put(
                "/api/guilds/123456789012345678/weekly",
                json={"enabled": True, "channel_id": "999001"},
                headers=headers,
            )
            self.assertEqual(r5_ok.status, 200)

            # 3. GET /api/guilds/{id}/config
            r3 = await self.client.get("/api/guilds/123456789012345678/config", headers=headers)
            self.assertEqual(r3.status, 200)
            d3 = await r3.json()
            self.assertEqual(d3["events"]["welcome"]["channel_id"], "999002")
            self.assertEqual(d3["weekly"]["channel_id"], "999001")
        finally:
            os.environ.pop("DASHBOARD_API_SECRET", None)

    async def test_phase2_endpoints(self):
        os.environ["DASHBOARD_API_SECRET"] = "test-secret-123"
        headers = {"Authorization": "Bearer test-secret-123"}
        try:
            # 1. GET /overview (real SQLite schema)
            r_ov = await self.client.get("/api/guilds/123456789012345678/overview", headers=headers)
            self.assertEqual(r_ov.status, 200)
            d_ov = await r_ov.json()
            self.assertEqual(d_ov["all_time"]["total_members"], 1)
            self.assertEqual(d_ov["all_time"]["total_xp"], 5000)
            self.assertEqual(d_ov["weekly"]["total_voice_mins"], 60)
            self.assertEqual(d_ov["last_recap"]["week_key"], "2026-W48")
            self.assertEqual(d_ov["last_recap"]["status"], "posted")

            # 2. GET /roles
            r_roles = await self.client.get("/api/guilds/123456789012345678/roles", headers=headers)
            self.assertEqual(r_roles.status, 200)
            d_roles = await r_roles.json()
            self.assertEqual(len(d_roles["roles"]), 2)
            self.assertFalse(d_roles["roles"][0]["manageable"])
            self.assertTrue(d_roles["roles"][1]["manageable"])

            # 3. GET /preview/banner/welcome
            r_ban = await self.client.get("/api/guilds/123456789012345678/preview/banner/welcome?name=Tester", headers=headers)
            self.assertEqual(r_ban.status, 200)
            self.assertEqual(r_ban.content_type, "image/png")
            raw_ban = await r_ban.read()
            self.assertTrue(raw_ban.startswith(b"\x89PNG\r\n\x1a\n"))

            # 4. GET /preview/weekly-recap
            r_rec = await self.client.get("/api/guilds/123456789012345678/preview/weekly-recap", headers=headers)
            self.assertEqual(r_rec.status, 200)
            self.assertEqual(r_rec.content_type, "image/png")
            raw_rec = await r_rec.read()
            self.assertTrue(raw_rec.startswith(b"\x89PNG\r\n\x1a\n"))

            # 5. POST /events/welcome/test -> 200 (after setting channel), then 429 on immediate retry
            await self.client.put(
                "/api/guilds/123456789012345678/events/welcome",
                json={"enabled": True, "channel_id": "999002"},
                headers=headers,
            )
            r_test1 = await self.client.post("/api/guilds/123456789012345678/events/welcome/test", json={}, headers=headers)
            self.assertEqual(r_test1.status, 200)
            r_test2 = await self.client.post("/api/guilds/123456789012345678/events/welcome/test", json={}, headers=headers)
            self.assertEqual(r_test2.status, 429)

            # 6. PUT /leveling -> updates real SQLite DB and clears caches
            r_lvl_put = await self.client.put(
                "/api/guilds/123456789012345678/leveling",
                json={
                    "config": {
                        "voice_xp_val": 15,
                        "chat_xp_val": 10,
                        "min_members_voice": 3,
                        "announce_channel_id": "999001",
                        "announcement_mode": "quiet",
                    },
                    "rewards": [{"level": 5, "role_id": "888001"}],
                    "filters": {"channel_allow": ["999001"], "role_exclude": ["888002"]},
                },
                headers=headers,
            )
            self.assertEqual(r_lvl_put.status, 200)
            d_put = await r_lvl_put.json()
            self.assertEqual(d_put["config"]["voice_xp_val"], 15)
            self.assertEqual(d_put["config"]["announce_channel_id"], "999001")
            self.assertEqual(d_put["rewards"], [{"level": 5, "role_id": "888001"}])
            self.assertEqual(d_put["filters"]["channel_allow"], ["999001"])
            self.assertEqual(d_put["filters"]["role_exclude"], ["888002"])
            self.assertEqual(len(self.admin_cog.failed_roles_cache), 0)
            self.assertEqual(len(self.admin_cog.reward_roles_cache), 0)

            # 7. GET /leveling -> reads back persisted rows from real SQLite DB
            r_lvl_get = await self.client.get("/api/guilds/123456789012345678/leveling", headers=headers)
            self.assertEqual(r_lvl_get.status, 200)
            d_lvl = await r_lvl_get.json()
            self.assertEqual(d_lvl["config"]["voice_xp_val"], 15)
            self.assertEqual(d_lvl["config"]["min_members_voice"], 3)
            self.assertEqual(d_lvl["config"]["announcement_mode"], "quiet")
            self.assertEqual(d_lvl["rewards"], [{"level": 5, "role_id": "888001"}])
            self.assertEqual(d_lvl["filters"]["role_exclude"], ["888002"])
        finally:
            os.environ.pop("DASHBOARD_API_SECRET", None)

import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.test_utils import AioHTTPTestCase

from services.dashboard_api import create_dashboard_app


class TestDashboardAPI(AioHTTPTestCase):
    async def get_application(self):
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
        role_everyone = SimpleNamespace(id=123456789012345678, name="@everyone", position=0, managed=False, color=SimpleNamespace(value=0), is_default=lambda: True)
        role_bot_top = SimpleNamespace(id=888000, name="Jiromi", position=5, managed=True, color=SimpleNamespace(value=0), is_default=lambda: False)
        role_low = SimpleNamespace(id=888001, name="Member", position=2, managed=False, color=SimpleNamespace(value=0x3498DB), is_default=lambda: False, __lt__=lambda self, other: self.position < other.position)
        role_high = SimpleNamespace(id=888002, name="Admin", position=8, managed=False, color=SimpleNamespace(value=0xE74C3C), is_default=lambda: False, __lt__=lambda self, other: self.position < other.position)
        bot_member = SimpleNamespace(id=111, display_name="Jiromi", name="Jiromi", display_avatar=SimpleNamespace(url=""), top_role=role_bot_top)
        guild = SimpleNamespace(
            id=123456789012345678,
            name="Jiromi Guild",
            icon=None,
            member_count=55,
            me=bot_member,
            text_channels=[ch1, ch2],
            roles=[role_everyone, role_bot_top, role_low, role_high],
            get_channel=lambda cid: ch1 if cid == 999001 else (ch2 if cid == 999002 else None),
            get_role=lambda rid: {888001: role_low, 888002: role_high, 123456789012345678: role_everyone}.get(rid),
            get_member=lambda _uid: None,
        )

        event_row = {
            "is_enabled": 1,
            "channel_id": 999002,
            "message_text": "Welcome {member}!",
            "use_embed": 1,
            "embed_title": "Hi",
            "embed_description": "Desc",
            "embed_color": 0x5865F2,
            "image_url": None,
        }
        weekly_row = {"is_enabled": 1, "recap_channel_id": 999001}

        db = SimpleNamespace(
            get_event_config=AsyncMock(return_value=event_row),
            update_event_config=AsyncMock(),
            get_weekly_config=AsyncMock(return_value=weekly_row),
            set_weekly_config=AsyncMock(),
            get_current_week_key=lambda: "2026-W49",
            get_guild_weekly_rank=AsyncMock(return_value=(1, 10)),
            get_guild_config=AsyncMock(return_value={
                "voice_xp_val": 10,
                "chat_xp_val": 5,
                "min_members_voice": 2,
                "announce_channel_id": 999001,
                "announcement_mode": "loud",
            }),
            get_filters=AsyncMock(return_value=[{"type": "role", "category": "allow", "target_id": 888001}]),
            add_reward=AsyncMock(),
            add_filter=AsyncMock(),
            execute=AsyncMock(),
            fetch_one=AsyncMock(return_value={
                "total_members": 10, "total_xp": 5000, "total_voice_mins": 120, "total_chat_events": 50,
                "voice": 60, "chat": 100, "xp": 700,
                "week_key": "2026-W48", "status": "posted", "error_text": None, "updated_at": "2026-12-01",
            }),
            fetch_all=AsyncMock(return_value=[]),
            _config_cache={1: "stale"},
            _filter_cache={1: "stale"},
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
            get_guild=lambda gid: guild if gid == guild.id else None,
            get_cog=lambda name: server_events_cog if name == "ServerEvents" else (admin_cog if name == "AdminConfig" else None),
            db=db,
            health_ready=ready,
        )
        self.mock_db = db
        self.admin_cog = admin_cog
        return create_dashboard_app(bot)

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

            # 3. GET /api/guilds/{id}/config
            r3 = await self.client.get("/api/guilds/123456789012345678/config", headers=headers)
            self.assertEqual(r3.status, 200)
            d3 = await r3.json()
            self.assertIn("welcome", d3["events"])
            self.assertEqual(d3["weekly"]["channel_id"], "999001")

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
            self.mock_db.update_event_config.assert_awaited()

            # 5. PUT /api/guilds/{id}/weekly - 200 OK
            r5_ok = await self.client.put(
                "/api/guilds/123456789012345678/weekly",
                json={"enabled": True, "channel_id": "999001"},
                headers=headers,
            )
            self.assertEqual(r5_ok.status, 200)
            self.mock_db.set_weekly_config.assert_awaited()
        finally:
            os.environ.pop("DASHBOARD_API_SECRET", None)

    async def test_phase2_endpoints(self):
        os.environ["DASHBOARD_API_SECRET"] = "test-secret-123"
        headers = {"Authorization": "Bearer test-secret-123"}
        try:
            # 1. GET /overview
            r_ov = await self.client.get("/api/guilds/123456789012345678/overview", headers=headers)
            self.assertEqual(r_ov.status, 200)
            d_ov = await r_ov.json()
            self.assertIn("all_time", d_ov)
            self.assertIn("weekly", d_ov)
            self.assertIn("last_recap", d_ov)

            # 2. GET /roles
            r_roles = await self.client.get("/api/guilds/123456789012345678/roles", headers=headers)
            self.assertEqual(r_roles.status, 200)
            d_roles = await r_roles.json()
            self.assertEqual(len(d_roles["roles"]), 2)
            self.assertFalse(d_roles["roles"][0]["manageable"])  # Admin pos 8 > bot pos 5
            self.assertTrue(d_roles["roles"][1]["manageable"])   # Member pos 2 < bot pos 5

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

            # 5. POST /events/welcome/test -> 200, then 429 on immediate retry
            r_test1 = await self.client.post("/api/guilds/123456789012345678/events/welcome/test", json={}, headers=headers)
            self.assertEqual(r_test1.status, 200)
            r_test2 = await self.client.post("/api/guilds/123456789012345678/events/welcome/test", json={}, headers=headers)
            self.assertEqual(r_test2.status, 429)

            # 6. GET /leveling
            r_lvl_get = await self.client.get("/api/guilds/123456789012345678/leveling", headers=headers)
            self.assertEqual(r_lvl_get.status, 200)
            d_lvl = await r_lvl_get.json()
            self.assertEqual(d_lvl["config"]["announce_channel_id"], "999001")
            self.assertEqual(d_lvl["filters"]["role_allow"], ["888001"])

            # 7. PUT /leveling -> updates DB and clears caches
            r_lvl_put = await self.client.put(
                "/api/guilds/123456789012345678/leveling",
                json={
                    "config": {"voice_xp_val": 15, "chat_xp_val": 10, "min_members_voice": 2, "announcement_mode": "quiet"},
                    "rewards": [{"level": 5, "role_id": "888001"}],
                    "filters": {"channel_allow": ["999001"], "role_exclude": ["888002"]},
                },
                headers=headers,
            )
            self.assertEqual(r_lvl_put.status, 200)
            self.assertEqual(len(self.mock_db._config_cache), 0)
            self.assertEqual(len(self.mock_db._filter_cache), 0)
            self.assertEqual(len(self.admin_cog.failed_roles_cache), 0)
            self.assertEqual(len(self.admin_cog.reward_roles_cache), 0)
        finally:
            os.environ.pop("DASHBOARD_API_SECRET", None)

import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.test_utils import AioHTTPTestCase

from services.dashboard_api import create_dashboard_app


class TestDashboardAPI(AioHTTPTestCase):
    async def get_application(self):
        ch1 = SimpleNamespace(id=999001, name="general", category=SimpleNamespace(name="Text"), position=1)
        ch2 = SimpleNamespace(id=999002, name="welcome", category=None, position=0)
        guild = SimpleNamespace(
            id=123456789012345678,
            name="Jiromi Guild",
            icon=None,
            member_count=55,
            text_channels=[ch1, ch2],
            get_channel=lambda cid: ch1 if cid == 999001 else (ch2 if cid == 999002 else None),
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
        )
        ready = threading.Event()
        ready.set()
        bot = SimpleNamespace(
            guilds=[guild],
            get_guild=lambda gid: guild if gid == guild.id else None,
            db=db,
            health_ready=ready,
        )
        self.mock_db = db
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

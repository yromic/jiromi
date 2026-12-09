import asyncio
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import AioHTTPTestCase

from main import PresenceBot, perform_graceful_shutdown
from services.dashboard_api import create_dashboard_app


class TestHealthLifecycle(AioHTTPTestCase):
    async def get_application(self):
        self.bot_closed = False
        self.bot = SimpleNamespace(
            user=SimpleNamespace(id=123456, name="Jiromi"),
            guilds=[],
            is_shutting_down=False,
            health_ready=threading.Event(),
            shutdown_complete=asyncio.Event(),
            health_server=SimpleNamespace(stop=AsyncMock()),
            logger=SimpleNamespace(
                info=MagicMock(),
                error=MagicMock(),
                audit=MagicMock(),
            ),
            change_presence=AsyncMock(),
            get_cog=MagicMock(return_value=None),
            close=AsyncMock(),
            is_closed=lambda: self.bot_closed,
        )
        return create_dashboard_app(self.bot)

    async def test_health_ready_disconnect_resumed_and_closed(self):
        # 1. Before on_ready -> 503
        r_init = await self.client.get("/health")
        self.assertEqual(r_init.status, 503)
        self.assertEqual(await r_init.text(), "starting\n")

        # 2. on_ready -> 200
        await PresenceBot.on_ready(self.bot)
        self.assertTrue(self.bot.health_ready.is_set())
        r_ready = await self.client.get("/health")
        self.assertEqual(r_ready.status, 200)
        self.assertEqual(await r_ready.text(), "ready\n")

        # 3. on_disconnect -> /health remains 200
        await PresenceBot.on_disconnect(self.bot)
        self.assertTrue(self.bot.health_ready.is_set())
        r_disc = await self.client.get("/health")
        self.assertEqual(r_disc.status, 200)

        # 4. on_resumed -> ensures health_ready is set and /health is 200
        self.bot.health_ready.clear()
        await PresenceBot.on_resumed(self.bot)
        self.assertTrue(self.bot.health_ready.is_set())
        r_res = await self.client.get("/health")
        self.assertEqual(r_res.status, 200)

        # 5. is_closed() == True -> 503 even if health_ready is set
        self.bot_closed = True
        r_closed = await self.client.get("/health")
        self.assertEqual(r_closed.status, 503)
        self.bot_closed = False

        # 6. on_resumed during shutdown does not re-set health_ready
        self.bot.health_ready.clear()
        self.bot.is_shutting_down = True
        await PresenceBot.on_resumed(self.bot)
        self.assertFalse(self.bot.health_ready.is_set())
        r_shut = await self.client.get("/health")
        self.assertEqual(r_shut.status, 503)

    async def test_perform_graceful_shutdown_clears_health_ready(self):
        await PresenceBot.on_ready(self.bot)
        self.assertEqual((await self.client.get("/health")).status, 200)

        with patch("main.close_db", AsyncMock()) as mock_close_db:
            await perform_graceful_shutdown(self.bot)

        mock_close_db.assert_awaited_once()
        self.bot.health_server.stop.assert_awaited_once()
        self.bot.close.assert_awaited_once()
        self.assertTrue(self.bot.is_shutting_down)
        self.assertFalse(self.bot.health_ready.is_set())
        self.assertTrue(self.bot.shutdown_complete.is_set())

        r_after = await self.client.get("/health")
        self.assertEqual(r_after.status, 503)
        self.assertEqual(await r_after.text(), "starting\n")


if __name__ == "__main__":
    unittest.main()

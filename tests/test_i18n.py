import json
import os
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import AioHTTPTestCase
from PIL import Image

from cogs.help import HelpSystem
from cogs.server_events import ServerEvents
from cogs.weekly_stats import WeeklyStats
from services.dashboard_api import create_dashboard_app
from services.image_service import (
    render_event_banner,
    render_profile_card,
    render_rank_card,
    render_weekly_leaderboard,
    render_weekly_recap,
)
from utils.dashboard_ui import DashboardLinkView, build_guild_join_embed
from utils.db_handler import DatabaseHandler
from utils.i18n import (
    SUPPORTED_LANGUAGES,
    detect_guild_language,
    format_duration,
    get_context_language,
    load_locales,
    t,
)


def _flatten_keys(tree, prefix=""):
    keys = set()
    for k, v in tree.items():
        full = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            keys.update(_flatten_keys(v, full))
        else:
            keys.add(full)
    return keys


class TestI18nCore(unittest.TestCase):
    def test_locale_files_key_parity_and_modules(self):
        locales_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locales")
        with open(os.path.join(locales_dir, "id.json"), "r", encoding="utf-8") as f:
            id_data = json.load(f)
        with open(os.path.join(locales_dir, "en.json"), "r", encoding="utf-8") as f:
            en_data = json.load(f)

        expected_modules = {
            "common", "dashboard", "language", "guild_join",
            "events", "leveling", "weekly", "profile", "help",
        }
        self.assertEqual(set(id_data.keys()), expected_modules)
        self.assertEqual(set(en_data.keys()), expected_modules)

        id_keys = _flatten_keys(id_data)
        en_keys = _flatten_keys(en_data)
        self.assertEqual(id_keys - en_keys, set(), f"Missing in en.json: {id_keys - en_keys}")
        self.assertEqual(en_keys - id_keys, set(), f"Missing in id.json: {en_keys - id_keys}")

    def test_t_lookup_and_fallbacks(self):
        load_locales()
        self.assertEqual(SUPPORTED_LANGUAGES, ("id", "en"))
        self.assertEqual(t("id", "dashboard.open_button"), "Buka Web Dashboard")
        self.assertEqual(t("en", "dashboard.open_button"), "Open Web Dashboard")
        self.assertEqual(t("id", "weekly.runner_up_title"), "Peringkat #6–#10")
        self.assertEqual(t("en", "weekly.runner_up_title"), "Rank #6–#10")

        # Unknown language falls back to 'en'
        self.assertEqual(t("fr", "dashboard.open_button"), "Open Web Dashboard")
        # Unknown key falls back to original key without raising KeyError
        self.assertEqual(t("id", "nonexistent.nested.key"), "nonexistent.nested.key")
        self.assertEqual(t("en", "another.missing.key", foo="bar"), "another.missing.key")

    def test_format_duration(self):
        self.assertEqual(format_duration(200, "id"), "3j 20m")
        self.assertEqual(format_duration(200, "en"), "3h 20m")
        self.assertEqual(format_duration(45, "id"), "45m")
        self.assertEqual(format_duration(45, "en"), "45m")
        self.assertEqual(format_duration(0, "en"), "0m")
        self.assertEqual(format_duration(-5, "id"), "0m")

    def test_detect_guild_language(self):
        self.assertEqual(detect_guild_language(SimpleNamespace(preferred_locale="id")), "id")
        self.assertEqual(detect_guild_language(SimpleNamespace(preferred_locale="id-ID")), "id")
        self.assertEqual(detect_guild_language(SimpleNamespace(preferred_locale="en-US")), "en")
        self.assertEqual(detect_guild_language(SimpleNamespace(preferred_locale="ja")), "en")
        self.assertEqual(detect_guild_language(SimpleNamespace()), "en")
        self.assertEqual(detect_guild_language(None), "en")


class TestI18nDatabaseAndHelpers(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fd, self.tmp_db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)

    async def asyncTearDown(self):
        for suffix in ("", "-wal", "-shm"):
            p = f"{self.tmp_db_path}{suffix}"
            if os.path.exists(p):
                os.remove(p)

    async def test_migration_adds_language_column_to_legacy_db(self):
        # Create legacy v10 schema without language column
        conn = sqlite3.connect(self.tmp_db_path)
        conn.execute("""
            CREATE TABLE guild_config (
                guild_id INTEGER PRIMARY KEY,
                announce_channel_id INTEGER,
                chat_xp_val INTEGER DEFAULT 5,
                voice_xp_val INTEGER DEFAULT 10,
                min_members_voice INTEGER DEFAULT 2,
                announcement_mode TEXT DEFAULT 'balanced'
            )
        """)
        conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value INTEGER)")
        conn.execute("INSERT INTO schema_meta (key, value) VALUES ('schema_version', 10)")
        conn.execute("INSERT INTO guild_config (guild_id) VALUES (111)")
        conn.commit()
        conn.close()

        db = DatabaseHandler(db_path=self.tmp_db_path)
        await db.connect()
        try:
            cols = await db.fetch_all("PRAGMA table_info(guild_config)")
            col_names = {c["name"] for c in cols}
            self.assertIn("language", col_names)
            self.assertEqual(await db.get_guild_language(111), "id")
        finally:
            await db.close()

    async def test_get_set_guild_language_and_cache(self):
        db = DatabaseHandler(db_path=self.tmp_db_path)
        await db.connect()
        try:
            gid = 987654321
            # Default is 'id' and caches result
            self.assertEqual(await db.get_guild_language(gid), "id")
            self.assertIn(gid, db._config_cache)

            # Invalid language raises ValueError
            with self.assertRaises(ValueError):
                await db.set_guild_language(gid, "jp")

            # Set to 'en', cache is refreshed immediately
            await db.set_guild_language(gid, "en")
            self.assertEqual(db._config_cache[gid]["data"]["language"], "en")

            # Verify reading from cache does not hit SQLite
            with patch.object(db, "fetch_one", AsyncMock(side_effect=AssertionError("Should use cache"))):
                self.assertEqual(await db.get_guild_language(gid), "en")

            # Context helper: DM falls back to 'en'
            self.assertEqual(await get_context_language(db, None), "en")
            self.assertEqual(await get_context_language(db, gid), "en")
        finally:
            await db.close()

    async def test_language_slash_command_and_components(self):
        db = DatabaseHandler(db_path=self.tmp_db_path)
        await db.connect()
        try:
            bot = SimpleNamespace(db=db, logger=None)
            cog = HelpSystem(bot, db)

            sent = {}

            async def send_msg(content=None, **kwargs):
                sent["content"] = content
                sent["kwargs"] = kwargs

            guild = SimpleNamespace(id=222333, name="IndoGuild", preferred_locale="en-US")
            interaction = SimpleNamespace(
                guild=guild,
                guild_id=guild.id,
                user=SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True, administrator=False)),
                response=SimpleNamespace(send_message=AsyncMock(side_effect=send_msg), is_done=lambda: False),
            )
            choice_en = SimpleNamespace(name="English", value="en")
            await cog.language_command.callback(cog, interaction, choice_en)
            self.assertEqual(await db.get_guild_language(guild.id), "en")
            self.assertIn("English", sent["content"])

            # Verify DashboardLinkView and build_guild_join_embed in 'en' and 'id'
            view_en = DashboardLinkView(guild.id, lang="en")
            view_id = DashboardLinkView(guild.id, lang="id")
            self.assertEqual(view_en.children[0].label, "Open Web Dashboard")
            self.assertEqual(view_id.children[0].label, "Buka Web Dashboard")
            embed_en = build_guild_join_embed(guild, lang="en")
            self.assertIn("Thanks for inviting Jiromi", embed_en.title)
            self.assertIn("AI Companion", embed_en.description)
            self.assertIn("reply to Jiromi", embed_en.description)

            embed_id = build_guild_join_embed(guild, lang="id")
            self.assertIn("AI Companion", embed_id.description)
            self.assertIn("reply", embed_id.description)

            help_main_id = cog._get_embed("main", lang="id")
            self.assertTrue(any("AI Companion" in f.name for f in help_main_id.fields))
            help_main_en = cog._get_embed("main", lang="en")
            self.assertTrue(any("AI Companion" in f.name for f in help_main_en.fields))
            help_ai_en = cog._get_embed("ai", lang="en")
            self.assertIn("AI Companion", help_ai_en.title)
            self.assertIn("@Jiromi", help_ai_en.description)

            # Verify WeeklyStats runner-up embed in 'en'
            guild_mock = SimpleNamespace(id=guild.id, get_member=lambda uid: SimpleNamespace(display_name=f"M{uid}"))
            rows = [
                {"user_id": i, "weekly_voice_mins": 125 if i == 6 else 30, "weekly_xp": 500}
                for i in range(1, 8)
            ]
            ru_en = WeeklyStats._build_runner_up_embed(guild_mock, rows, "2026-W50", lang="en")
            self.assertEqual(ru_en.title, "Rank #6–#10")
            self.assertIn("2h 5m voice", ru_en.description)
            self.assertEqual(ru_en.footer.text, "Period: 2026-W50")

            # Verify ServerEvents prioritizes custom message over default translation
            ev_cog = ServerEvents(bot=None, db=db)
            member = SimpleNamespace(mention="<@1>", name="Tester", display_avatar=SimpleNamespace(url=""))
            g_obj = SimpleNamespace(name="Srv", member_count=10, premium_subscription_count=1)
            default_cfg = {"message_text": None, "use_embed": 0, "embed_title": None, "embed_description": None, "embed_color": 0, "image_url": None}
            custom_cfg = {"message_text": "Custom halo {username}", "use_embed": 0, "embed_title": None, "embed_description": None, "embed_color": 0, "image_url": None}

            c_en, _ = ev_cog._build_event_payload("welcome", default_cfg, member, g_obj, lang="en")
            self.assertIn("Welcome <@1> to **Srv**!", c_en)
            c_custom, _ = ev_cog._build_event_payload("welcome", custom_cfg, member, g_obj, lang="en")
            self.assertEqual(c_custom, "Custom halo Tester")
        finally:
            await db.close()

    async def test_image_renders_support_lang_en_and_id(self):
        for lang in ("id", "en"):
            b1 = await render_rank_card(None, "User", "user", 1, 5, 100, 200, 0.5, 12, 3, 20, lang=lang)
            b2 = await render_profile_card(None, "User", "Citizen", 10, 1, 5, 5, 100, 200, 0.5, 3, 20, 12, [], [], lang=lang)
            b3 = await render_event_banner("welcome", None, "User", 50, lang=lang)
            b4 = await render_weekly_leaderboard(200, 500, 1, [{"name": "User", "voice_mins": 200, "chat_xp": 50, "xp": 500}], lang=lang)
            b5 = await render_weekly_recap("2026-W50", 1, 5, [{"name": "User", "voice_mins": 200, "chat_xp": 0, "xp": 500}], lang=lang)
            for buf in (b1, b2, b3, b4, b5):
                self.assertIsNotNone(buf)
                with Image.open(buf) as im:
                    self.assertEqual(im.format, "PNG")


class TestLanguageAPI(AioHTTPTestCase):
    async def get_application(self):
        fd, self.tmp_db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db = DatabaseHandler(db_path=self.tmp_db_path)
        await self.db.connect()

        gid = 123456789012345678
        bot_member = SimpleNamespace(id=111, display_name="Jiromi", name="Jiromi", display_avatar=SimpleNamespace(url=""))
        guild = SimpleNamespace(
            id=gid,
            name="Jiromi Guild",
            icon=None,
            member_count=10,
            me=bot_member,
            text_channels=[],
            roles=[],
            get_channel=lambda _cid: None,
            get_role=lambda _rid: None,
            get_member=lambda _uid: None,
        )
        ready = threading.Event()
        ready.set()
        bot = SimpleNamespace(
            user=bot_member,
            guilds=[guild],
            get_guild=lambda g: guild if g == gid else None,
            get_cog=lambda _name: None,
            db=self.db,
            health_ready=ready,
        )
        return create_dashboard_app(bot)

    async def tearDownAsync(self):
        await self.db.close()
        for suffix in ("", "-wal", "-shm"):
            p = f"{self.tmp_db_path}{suffix}"
            if os.path.exists(p):
                os.remove(p)
        await super().tearDownAsync()

    async def test_language_endpoints_and_config_field(self):
        os.environ["DASHBOARD_API_SECRET"] = "test-secret-xyz"
        headers = {"Authorization": "Bearer test-secret-xyz"}
        gid = "123456789012345678"
        try:
            # Unauthorized
            r_unauth = await self.client.get(f"/api/guilds/{gid}/language")
            self.assertEqual(r_unauth.status, 401)

            # GET default language
            r_get = await self.client.get(f"/api/guilds/{gid}/language", headers=headers)
            self.assertEqual(r_get.status, 200)
            self.assertEqual((await r_get.json())["language"], "id")

            # PUT invalid language -> 400
            r_bad = await self.client.put(
                f"/api/guilds/{gid}/language",
                json={"language": "fr"},
                headers=headers,
            )
            self.assertEqual(r_bad.status, 400)

            # PUT valid language 'en' -> 200 + updates cache
            r_put = await self.client.put(
                f"/api/guilds/{gid}/language",
                json={"language": "en"},
                headers=headers,
            )
            self.assertEqual(r_put.status, 200)
            self.assertEqual((await r_put.json())["language"], "en")
            self.assertEqual(self.db._config_cache[int(gid)]["data"]["language"], "en")

            # GET /config includes language
            r_cfg = await self.client.get(f"/api/guilds/{gid}/config", headers=headers)
            self.assertEqual(r_cfg.status, 200)
            self.assertEqual((await r_cfg.json())["language"], "en")
        finally:
            os.environ.pop("DASHBOARD_API_SECRET", None)


if __name__ == "__main__":
    unittest.main()

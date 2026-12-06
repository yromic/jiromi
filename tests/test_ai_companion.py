# tests/test_ai_companion.py
import asyncio
import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from dotenv import load_dotenv

load_dotenv()

from cogs.ai_companion import AICompanionCog
from services.ai_service import AIService
from utils.dynamic_reply import split_discord_message as split_for_discord

class TestAICompanion(unittest.TestCase):
    def test_split_for_discord_short(self):
        text = "Halo, selamat pagi!"
        chunks = split_for_discord(text, limit=500)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0], text)

    def test_split_for_discord_long_newlines(self):
        paragraph1 = "A" * 300
        paragraph2 = "B" * 300
        text = f"{paragraph1}\n{paragraph2}"
        chunks = split_for_discord(text, limit=500)
        self.assertEqual(len(chunks), 2)
        self.assertEqual(chunks[0], paragraph1)
        self.assertEqual(chunks[1], paragraph2)

    def test_split_for_discord_long_spaces(self):
        words = ["kata"] * 150  # 150 * 5 = 750 chars
        text = " ".join(words)
        chunks = split_for_discord(text, limit=500)
        self.assertTrue(len(chunks) >= 2)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 500)
            self.assertFalse(chunk.startswith(" "))
            self.assertFalse(chunk.endswith(" "))

    def test_split_for_discord_empty(self):
        chunks = split_for_discord("", limit=500)
        self.assertEqual(len(chunks), 0)

    def test_turn_merging_logic(self):
        # Test merging consecutive identical roles
        raw_turns = [
            {"role": "assistant", "text": "pesan lama bot"}, # should be popped if leading
            {"role": "user", "text": "user1: halo"},
            {"role": "user", "text": "user1: tes lagi"},
            {"role": "assistant", "text": "bot: halo juga"},
            {"role": "user", "text": "user2: kabar apa?"}
        ]
        merged = []
        for t in raw_turns:
            if merged and merged[-1]["role"] == t["role"]:
                merged[-1]["text"] += "\n" + t["text"]
            else:
                merged.append(t)

        while merged and merged[0]["role"] == "assistant":
            merged.pop(0)

        self.assertEqual(len(merged), 3)
        self.assertEqual(merged[0]["role"], "user")
        self.assertIn("halo\nuser1: tes lagi", merged[0]["text"])
        self.assertEqual(merged[1]["role"], "assistant")
        self.assertEqual(merged[2]["role"], "user")


class TestAIServiceAsync(unittest.IsolatedAsyncioTestCase):
    async def test_temperature_calibration(self):
        ai = AIService()
        self.assertAlmostEqual(ai.temperature, 0.6)
        await ai.close()

    async def test_fallback_chain_simulation(self):
        ai = AIService()

        # Mode ringan (use_reasoning=False): Tier 1 Groq-Primary gagal -> Tier 2 Google-Gemini berhasil
        ai.call_groq = AsyncMock(side_effect=RuntimeError("Groq 503 Service Unavailable"))
        ai.call_gemini_with_fallback = AsyncMock(return_value=("Balasan dari Gemini!", "STOP"))
        ai.call_openrouter = AsyncMock()

        result, finish_reason, provider = await ai.ask_with_fallback([], [], "system prompt", use_reasoning=False)
        self.assertEqual(result, "Balasan dari Gemini!")
        self.assertEqual(finish_reason, "STOP")
        self.assertEqual(provider, "Google-Gemini")
        ai.call_groq.assert_called_once()
        ai.call_gemini_with_fallback.assert_called_once()
        ai.call_openrouter.assert_not_called()

        await ai.close()

    async def test_circuit_breaker_on_429(self):
        ai = AIService()

        # Tier 1 (Groq-Primary) returns 429, fallback to Tier 2 (Google-Gemini)
        ai.call_groq = AsyncMock(side_effect=RuntimeError("Groq 429 Rate limit reached"))
        ai.call_gemini_with_fallback = AsyncMock(return_value=("Balasan dari Gemini!", "STOP"))

        # Panggilan pertama: Groq dipanggil lalu kena 429, lanjut ke Google-Gemini
        result, _, provider = await ai.ask_with_fallback([], [], "system prompt", use_reasoning=False)
        self.assertEqual(provider, "Google-Gemini")
        self.assertEqual(ai.call_groq.call_count, 1)

        # Panggilan kedua: Groq-Primary (model qwen) harus langsung di-skip oleh Circuit Breaker
        result2, _, provider2 = await ai.ask_with_fallback([], [], "system prompt", use_reasoning=False)
        self.assertEqual(provider2, "Google-Gemini")
        self.assertEqual(ai.call_groq.call_count, 1)

        await ai.close()

    async def test_circuit_breaker_per_model_gemini_503(self):
        ai = AIService()

        async def mock_call_gemini(contents, sys_inst, model=None, **kwargs):
            if model == ai.gemini_main:
                raise RuntimeError("Google (gemini-3.5-flash-lite) HTTP 503: UNAVAILABLE")
            return ("Balasan dari 3.1!", "STOP")

        ai.call_gemini = AsyncMock(side_effect=mock_call_gemini)

        # Panggilan 1: 3.5 kena 503 -> langsung fallback ke 3.1
        res1, _ = await ai.call_gemini_with_fallback([], "sys")
        self.assertEqual(res1, "Balasan dari 3.1!")
        self.assertEqual(ai.call_gemini.call_count, 2)

        # Panggilan 2: 3.5 di-skip circuit breaker, langsung tembak 3.1 tanpa membuang request ke 3.5
        res2, _ = await ai.call_gemini_with_fallback([], "sys")
        self.assertEqual(res2, "Balasan dari 3.1!")
        self.assertEqual(ai.call_gemini.call_count, 3)

        await ai.close()

    async def test_call_gemini_payload_excludes_google_search_tool(self):
        ai = AIService()
        ai.gemini_key = "dummy-key"

        captured_payload = {}

        class DummyResp:
            status = 200

            async def json(self):
                return {"candidates": [{"content": {"parts": [{"text": "Hasil reguler"}]}, "finishReason": "STOP"}]}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class DummySession:
            def post(self, url, headers=None, json=None, timeout=None):
                captured_payload.update(json or {})
                return DummyResp()

        ai.get_session = AsyncMock(return_value=DummySession())

        res, finish = await ai.call_gemini(
            [{"role": "user", "parts": [{"text": "halo bro"}]}],
            "sys",
            model="gemini-3.5-flash-lite",
            use_reasoning=False,
        )
        self.assertEqual(res, "Hasil reguler")
        self.assertEqual(finish, "STOP")
        self.assertNotIn("tools", captured_payload)
        self.assertEqual(captured_payload["generationConfig"]["thinkingConfig"], {"thinkingLevel": "low"})

        await ai.close()

    async def test_search_tavily_payload_and_prompt_injection(self):
        ai = AIService()
        captured_req = {}

        class DummyTavilyResp:
            status = 200

            async def json(self):
                return {
                    "answer": "Patch Valorant terbaru sudah rilis.",
                    "results": [
                        {"title": "Riot Patch", "content": "Detail perubahan agent dan map."},
                    ],
                }

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class DummySession:
            def post(self, url, headers=None, json=None, timeout=None):
                captured_req["url"] = url
                captured_req["headers"] = headers
                captured_req["json"] = json
                return DummyTavilyResp()

        ai.get_session = AsyncMock(return_value=DummySession())

        captured_llm_msgs = []

        async def mock_groq(messages, **kwargs):
            captured_llm_msgs.extend(messages)
            return ("Ini info patch barunya bro!", "stop")

        ai.call_groq = AsyncMock(side_effect=mock_groq)

        with patch.dict(os.environ, {"TAVILY_API_KEY": "tvly-test-key"}):
            orig_msgs = [{"role": "user", "content": "<@12345> update patch valorant terbaru hari ini?"}]
            res, _, provider = await ai.ask_with_fallback(orig_msgs, [], "sys", use_search=True)

        self.assertEqual(provider, "Groq-Primary")
        self.assertIn("Ini info patch barunya bro!", res)
        self.assertEqual(captured_req["url"], "https://api.tavily.com/search")
        self.assertEqual(captured_req["headers"]["Authorization"], "Bearer tvly-test-key")
        self.assertEqual(captured_req["json"]["search_depth"], "basic")
        self.assertEqual(captured_req["json"]["max_results"], 3)
        self.assertTrue(captured_req["json"]["include_answer"])
        self.assertNotIn("<@12345>", captured_req["json"]["query"])

        injected_text = captured_llm_msgs[-1]["content"]
        self.assertIn("[Hasil pencarian web terbaru:", injected_text)
        self.assertIn("Patch Valorant terbaru sudah rilis.", injected_text)
        self.assertIn("Riot Patch: Detail perubahan agent dan map.", injected_text)
        # Pastikan list asli tidak ikut termutasi
        self.assertNotIn("[Hasil pencarian web terbaru:", orig_msgs[0]["content"])

        await ai.close()

    async def test_search_tavily_missing_key_or_error_triggers_fallback_note(self):
        ai = AIService()
        captured_msgs = []

        async def mock_groq(messages, **kwargs):
            captured_msgs.extend(messages)
            return ("Maaf bro, pencarian lagi gangguan.", "stop")

        ai.call_groq = AsyncMock(side_effect=mock_groq)

        # 1. Semua tier search gagal -> fallback note muncul
        ai.search_tavily = AsyncMock(side_effect=RuntimeError("Tavily 429"))
        ai.search_exa = AsyncMock(side_effect=RuntimeError("Exa 503"))
        ai.search_duckduckgo = AsyncMock(side_effect=RuntimeError("DDG Timeout"))

        orig_msgs = [{"role": "user", "content": "berita terbaru hari ini?"}]
        res, _, provider = await ai.ask_with_fallback(orig_msgs, [], "sys", use_search=True)

        self.assertEqual(provider, "Groq-Primary")
        self.assertIn("Maaf bro", res)
        self.assertIn("Pencarian internet sedang gagal", captured_msgs[-1]["content"])
        self.assertNotIn("Pencarian internet sedang gagal", orig_msgs[0]["content"])
        self.assertIn("search:tavily", ai._circuit_breakers)
        self.assertIn("search:exa", ai._circuit_breakers)

        await ai.close()

    async def test_search_web_3tier_fallback_chain(self):
        ai = AIService()

        # Tavily gagal -> Exa berhasil
        ai.search_tavily = AsyncMock(side_effect=RuntimeError("Tavily 432 limit"))
        ai.search_exa = AsyncMock(return_value="- Exa Result: Info terbaru dari Exa")
        ai.search_duckduckgo = AsyncMock()

        res_exa = await ai.search_web("update terbaru hari ini")
        self.assertIn("Info terbaru dari Exa", res_exa)
        ai.search_duckduckgo.assert_not_called()

        # Exa juga gagal -> DuckDuckGo berhasil
        ai.search_exa = AsyncMock(side_effect=RuntimeError("Exa 503"))
        ai.search_duckduckgo = AsyncMock(return_value="- DDG Result: Info terbaru dari DuckDuckGo")

        res_ddg = await ai.search_web("update terbaru hari ini")
        self.assertIn("Info terbaru dari DuckDuckGo", res_ddg)

        await ai.close()

    async def test_image_safety_and_relevance_filters(self):
        # Safety / Anti-SSRF / Bad-pattern checks
        self.assertFalse(AIService._is_safe_image_url("http://example.com/pic.jpg"))
        self.assertFalse(AIService._is_safe_image_url("https://127.0.0.1/pic.png"))
        self.assertFalse(AIService._is_safe_image_url("https://169.254.169.254/latest/meta-data"))
        self.assertFalse(AIService._is_safe_image_url("https://example.com/vector.svg"))
        self.assertFalse(AIService._is_safe_image_url("https://example.com/site-logo.png"))
        self.assertFalse(AIService._is_safe_image_url("https://example.com/favicon.png"))
        self.assertTrue(AIService._is_safe_image_url("https://cdn.example.com/valorant-skin.jpg"))

        # Relevance filter (strict_relevance=True)
        candidates = [
            {"url": "https://example.com/unrelated-cat.jpg", "description": "Cute sleeping cat"},
            {"url": "https://example.com/rtx-5090-card.jpg", "description": "NVIDIA RTX 5090 Founders Edition GPU"},
        ]
        selected = AIService._select_image_candidates("berita rilis rtx 5090 terbaru", candidates, strict_relevance=True)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["url"], "https://example.com/rtx-5090-card.jpg")

        # Strict relevance rejects all when nothing matches
        unmatched = AIService._select_image_candidates(
            "berita rilis rtx 5090 terbaru",
            [{"url": "https://example.com/random.jpg", "description": "Random sunset photo"}],
            strict_relevance=True,
        )
        self.assertEqual(unmatched, [])

    async def test_tavily_include_images_and_fail_silent_head_check(self):
        ai = AIService()

        class DummyTavilyResp:
            status = 200

            async def json(self):
                return {
                    "answer": "RTX 5090 resmi rilis.",
                    "results": [{"title": "TechNews", "content": "RTX 5090 hadir dengan performa tinggi."}],
                    "images": [
                        {"url": "https://cdn.example.com/rtx-5090.jpg", "description": "Foto resmi RTX 5090"},
                    ],
                }

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class DummySession:
            def post(self, url, headers=None, json=None, timeout=None):
                return DummyTavilyResp()

        ai.get_session = AsyncMock(return_value=DummySession())

        with patch.dict(os.environ, {"TAVILY_API_KEY": "tvly-test"}):
            text_res, imgs = await ai.search_tavily("rilis rtx 5090 terbaru", include_images=True)

        self.assertIn("RTX 5090 resmi rilis.", text_res)
        self.assertEqual(len(imgs), 1)
        self.assertEqual(imgs[0]["url"], "https://cdn.example.com/rtx-5090.jpg")

        # Simulasi HEAD check gagal (403/timeout) -> bot harus tetap membalas teks tanpa error (fail-silent)
        # dan menerima catatan bahwa gambar tidak berhasil dilampirkan
        ai.validate_image_url = AsyncMock(return_value=None)
        captured_fail_msgs = []

        async def mock_groq_fail(messages, **kwargs):
            captured_fail_msgs.extend(messages)
            return ("RTX 5090 udah rilis bro!", "stop")

        ai.call_groq = AsyncMock(side_effect=mock_groq_fail)

        with patch.dict(os.environ, {"TAVILY_API_KEY": "tvly-test"}):
            reply, _, provider, img_meta = await ai.ask_with_fallback(
                [{"role": "user", "content": "berita rilis rtx 5090 terbaru"}],
                [],
                "sys",
                use_search=True,
                want_image=True,
                strict_image_relevance=True,
                return_media=True,
            )

        self.assertEqual(provider, "Groq-Primary")
        self.assertEqual(reply, "RTX 5090 udah rilis bro!")
        self.assertIsNone(img_meta)
        self.assertIn("Gambar tidak berhasil dilampirkan", captured_fail_msgs[-1]["content"])

        # Simulasi HEAD check berhasil + use_search=False & want_image=True -> LLM tahu gambar SUDAH DILAMPIRKAN
        ai.search_duckduckgo_images = AsyncMock(return_value=[{"url": "https://cdn.example.com/rtx-5090.jpg", "description": "RTX 5090"}])
        ai.validate_image_url = AsyncMock(return_value={"url": "https://cdn.example.com/rtx-5090.jpg", "domain": "cdn.example.com"})
        captured_ok_msgs = []

        async def mock_groq_ok(messages, **kwargs):
            captured_ok_msgs.extend(messages)
            return ("Nih tampilannya di bawah bro!", "stop")

        ai.call_groq = AsyncMock(side_effect=mock_groq_ok)

        reply2, _, _, img_meta2 = await ai.ask_with_fallback(
            [{"role": "user", "content": "tunjukin gambar rtx 5090 dong"}],
            [],
            "sys",
            use_search=False,
            want_image=True,
            strict_image_relevance=False,
            return_media=True,
        )
        self.assertEqual(reply2, "Nih tampilannya di bawah bro!")
        self.assertIsNotNone(img_meta2)
        self.assertIn("SUDAH DILAMPIRKAN", captured_ok_msgs[-1]["content"])
        self.assertIn("JANGAN mengarang detail visual spesifik", captured_ok_msgs[-1]["content"])

        await ai.close()

    async def test_disabled_tiers(self):
        ai = AIService()
        # Mode mendalam (use_reasoning=True): nonaktifkan Google-Gemini, harus lanjut ke Groq-Secondary
        with patch.object(AIService, "disabled_tiers", new_callable=unittest.mock.PropertyMock) as mock_dt:
            mock_dt.return_value = {"google-gemini"}
            ai.call_gemini_with_fallback = AsyncMock()
            ai.call_groq = AsyncMock(return_value=("Balasan Groq Secondary", "stop"))

            result, _, provider = await ai.ask_with_fallback([], [], "system prompt", use_reasoning=True)
            self.assertEqual(provider, "Groq-Secondary")
            ai.call_gemini_with_fallback.assert_not_called()

        await ai.close()

    async def test_all_providers_fail_simulation(self):
        ai = AIService()

        ai.call_groq = AsyncMock(side_effect=RuntimeError("Groq error"))
        ai.call_gemini = AsyncMock(side_effect=RuntimeError("Gemini error"))
        ai.call_gemini_with_fallback = AsyncMock(side_effect=RuntimeError("Gemini fallback error"))
        ai.call_cerebras = AsyncMock(side_effect=RuntimeError("Cerebras error"))
        ai.call_openrouter = AsyncMock(side_effect=RuntimeError("OpenRouter error"))

        with self.assertRaises(RuntimeError) as ctx:
            await ai.ask_with_fallback([], [], "system prompt")

        self.assertIn("Semua penyedia AI cadangan gagal", str(ctx.exception))
        await ai.close()

    async def test_live_groq_or_gemini_call(self):
        ai = AIService()
        openai_msgs = [
            {"role": "system", "content": "Kamu Jiromi, asisten ramah. Jawab singkat maksimal 1 kalimat."},
            {"role": "user", "content": "Sebutkan angka keberuntunganmu!"}
        ]
        gemini_contents = [
            {"role": "user", "parts": [{"text": "Sebutkan angka keberuntunganmu!"}]}
        ]

        result, finish_reason, provider = await ai.ask_with_fallback(openai_msgs, gemini_contents, "Kamu Jiromi, asisten ramah. Jawab singkat maksimal 1 kalimat.", max_tokens=120)
        print(f"\n[LIVE TEST SUCCESS] Provider: {provider} | Finish: {finish_reason} | AI Answer: {result}")
        self.assertTrue(len(result) > 0)
        await ai.close()

    async def test_build_turns_time_decay_and_recap_bypass(self):
        cog = AICompanionCog(MagicMock())
        cog.bot.user.id = 999999
        cog.context_max_age_minutes = 20

        now = datetime.now(timezone.utc)

        # Message 1 hour ago
        old_msg = MagicMock()
        old_msg.author.bot = False
        old_msg.author.id = 111
        old_msg.author.display_name = "UserA"
        old_msg.clean_content = "obrolan lama 1 jam lalu"
        old_msg.attachments = []
        old_msg.created_at = now - timedelta(minutes=60)

        # Current message: sapaan santai
        curr_msg = MagicMock()
        curr_msg.author.bot = False
        curr_msg.author.id = 222
        curr_msg.author.display_name = "UserB"
        curr_msg.clean_content = "hai jiromi"
        curr_msg.created_at = now
        curr_msg.reference = None

        async def mock_history(*args, **kwargs):
            yield old_msg

        curr_msg.channel.history = mock_history

        # 1. Normal sapaan: old message should be filtered out
        openai_msgs, _, _ = await cog.build_turns(curr_msg)
        contents = [m["content"] for m in openai_msgs]
        self.assertFalse(any("obrolan lama 1 jam lalu" in c for c in contents))

        # 2. Recap request: old message should be kept (bypass filter)
        curr_msg.clean_content = "rangkum obrolan tadi dong"
        openai_msgs_recap, _, _ = await cog.build_turns(curr_msg)
        contents_recap = [m["content"] for m in openai_msgs_recap]
        self.assertTrue(any("obrolan lama 1 jam lalu" in c for c in contents_recap))


if __name__ == "__main__":
    unittest.main()

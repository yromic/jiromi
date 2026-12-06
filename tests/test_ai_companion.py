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

    async def test_call_gemini_payload_includes_google_search_tool(self):
        ai = AIService()
        ai.gemini_key = "dummy-key"

        captured_payload = {}

        class DummyResp:
            status = 200

            async def json(self):
                return {"candidates": [{"content": {"parts": [{"text": "Hasil search"}]}, "finishReason": "STOP"}]}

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
            [{"role": "user", "parts": [{"text": "berita terbaru hari ini"}]}],
            "sys",
            model="gemini-3.5-flash-lite",
            use_reasoning=False,
            use_search=True,
        )
        self.assertEqual(res, "Hasil search")
        self.assertEqual(finish, "STOP")
        self.assertEqual(captured_payload.get("tools"), [{"google_search": {}}])
        self.assertEqual(captured_payload["generationConfig"]["thinkingConfig"], {"thinkingLevel": "low"})

        await ai.close()

    async def test_circuit_breaker_search_isolated_from_regular_gemini(self):
        ai = AIService()

        async def mock_call_gemini(contents, sys_inst, model=None, use_search=False, **kwargs):
            if use_search:
                raise RuntimeError(f"Google ({model}) HTTP 429: quota search habis")
            return (f"Reguler {model}", "STOP")

        ai.call_gemini = AsyncMock(side_effect=mock_call_gemini)

        # Mode Search gagal 429 untuk 3.5:search dan 3.1:search
        with self.assertRaises(RuntimeError):
            await ai.call_gemini_with_fallback([], "sys", use_search=True)

        self.assertIn(f"{ai.gemini_main}:search", ai._circuit_breakers)
        self.assertNotIn(ai.gemini_main, ai._circuit_breakers)

        # Mode Reguler (use_search=False) harus tetap bisa memanggil 3.5 tanpa ter-skip
        res, _ = await ai.call_gemini_with_fallback([], "sys", use_search=False)
        self.assertEqual(res, f"Reguler {ai.gemini_main}")

        await ai.close()

    async def test_search_graceful_fallback_adds_system_note_to_groq(self):
        ai = AIService()
        ai.call_gemini_with_fallback = AsyncMock(side_effect=RuntimeError("Search timeout"))
        captured_msgs = []

        async def mock_groq(messages, **kwargs):
            captured_msgs.extend(messages)
            return ("Maaf bro, pencarian lagi gangguan.", "stop")

        ai.call_groq = AsyncMock(side_effect=mock_groq)

        orig_msgs = [{"role": "user", "content": "berita terbaru hari ini?"}]
        res, _, provider = await ai.ask_with_fallback(orig_msgs, [], "sys", use_search=True)

        self.assertEqual(provider, "Groq-Primary")
        self.assertIn("Maaf bro", res)
        self.assertIn("Pencarian internet sedang gagal", captured_msgs[-1]["content"])
        # Pastikan list asli tidak ikut termutasi
        self.assertNotIn("Pencarian internet sedang gagal", orig_msgs[0]["content"])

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

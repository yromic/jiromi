# tests/test_dynamic_reply.py
import unittest
from utils.dynamic_reply import (
    classify_intent,
    finalize_reply,
    split_for_discord,
    split_discord_message,
    strip_thinking_tags,
    PROFILES,
    get_profile,
    append_length_hint,
    build_system_prompt,
    is_recap_request,
    is_game_code_or_ip,
)


class TestDynamicReply(unittest.TestCase):
    def test_classify_intent(self):
        cases = [
            ("p", "short"),
            ("<@123456> halo", "short"),
            ("wkwk mantap", "short"),
            ("jelasin dong tips main CS2 buat pemula", "long"),
            ("rangkum chat tadi", "long"),
            ("kenapa error ini muncul?", "long"),
            ("menurut lu mending PC atau console buat gaming?", "medium"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(classify_intent(text), expected)

    def test_profiles_are_ordered(self):
        self.assertLess(PROFILES["short"].max_tokens, PROFILES["medium"].max_tokens)
        self.assertLess(PROFILES["medium"].max_tokens, PROFILES["long"].max_tokens)

    def test_split_short_text_untouched(self):
        text = "a" * 1200
        self.assertEqual(split_for_discord(text), [text])

    def test_split_long_text_within_limit(self):
        text = "\n".join(f"baris ke-{i} " + "x" * 80 for i in range(40))  # ~3.6k
        chunks = split_for_discord(text)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(all(len(c) <= 1900 for c in chunks))
        joined = " ".join(chunks)
        self.assertIn("baris ke-0", joined)
        self.assertIn("baris ke-39", joined)

    def test_split_keeps_code_fence_balanced(self):
        code = "\n".join(f"print({i})" for i in range(400))
        text = "Ini contohnya:\n```python\n" + code + "\n```\nSelesai."
        chunks = split_for_discord(text)
        self.assertGreaterEqual(len(chunks), 2)
        for c in chunks:
            self.assertLessEqual(len(c), 1900)
            self.assertEqual(c.count("```") % 2, 0, "fence harus seimbang di tiap pesan")
        self.assertTrue(chunks[1].startswith("```python"))

    def test_split_giant_word(self):
        chunks = split_for_discord("x" * 5000)
        self.assertTrue(all(len(c) <= 1900 for c in chunks))
        self.assertEqual(sum(len(c) for c in chunks), 5000)

    def test_strip_thinking_tags(self):
        self.assertEqual(strip_thinking_tags("<think>internal</think>Halo bro!"), "Halo bro!")
        self.assertEqual(strip_thinking_tags("<THOUGHT>rahasia</thought>\nGas mabar"), "Gas mabar")
        self.assertEqual(strip_thinking_tags("Jawaban awal<think>terpotong di tengah"), "Jawaban awal")
        self.assertEqual(strip_thinking_tags("<think>hanya thinking"), "")

    def test_finalize_not_truncated_is_unchanged(self):
        self.assertEqual(finalize_reply("Halo bro", "stop"), "Halo bro")
        self.assertEqual(finalize_reply("<think>cek</think>Halo bro", "stop"), "Halo bro")
        self.assertEqual(finalize_reply("Info terbaru sudah rilis kemarin [1] [2, 3].", "stop"), "Info terbaru sudah rilis kemarin.")

    def test_finalize_converts_html_outside_code_blocks(self):
        raw = (
            "Ini cuma <i>gimmick</i> dan <b>penting</b> serta <u>garis</u>, <s>coret</s>!<br/>"
            "Baris baru: <em>miring</em>, <strong>tebal</strong>, <del>hapus</del>.<br >"
            "Inline `<i>tetap</i>` dan blok:\n```html\n<b>jangan diubah</b>\n<i>utuh</i>\n```"
        )
        out = finalize_reply(raw, "stop")
        self.assertIn("Ini cuma *gimmick* dan **penting** serta __garis__, ~~coret~~!\n", out)
        self.assertIn("Baris baru: *miring*, **tebal**, ~~hapus~~.\n", out)
        self.assertIn("`<i>tetap</i>`", out)
        self.assertIn("```html\n<b>jangan diubah</b>\n<i>utuh</i>\n```", out)

    def test_finalize_trims_to_last_sentence(self):
        text = "Kalimat pertama lengkap. Kalimat kedua juga lengkap. Kalimat ketiga yang terpot"
        out = finalize_reply(text, "length")
        self.assertTrue(out.endswith("lengkap."))
        self.assertNotIn("terpot", out)

    def test_finalize_closes_open_fence(self):
        out = finalize_reply("Contoh:\n```python\nprint('hi')", "MAX_TOKENS")
        self.assertEqual(out.count("```") % 2, 0)
        self.assertTrue(out.endswith("```"))

    def test_is_recap_request(self):
        self.assertTrue(is_recap_request("rangkum chat tadi dong"))
        self.assertTrue(is_recap_request("ringkas dong obrolan diatas"))
        self.assertTrue(is_recap_request("tadi bahas apa aja sih?"))
        self.assertTrue(is_recap_request("<@12345> summary obrolan kemarin"))
        self.assertFalse(is_recap_request("hai jiromi"))
        self.assertFalse(is_recap_request("kamu lagi ngapain?"))
        self.assertFalse(is_recap_request("p"))

    def test_is_game_code_or_ip(self):
        self.assertTrue(is_game_code_or_ip("OM6Q81"))
        self.assertTrue(is_game_code_or_ip("9GNQAR"))
        self.assertTrue(is_game_code_or_ip("103.42.116.34:25003"))
        self.assertTrue(is_game_code_or_ip("192.168.1.1"))
        self.assertFalse(is_game_code_or_ip("halo apa kabar"))
        self.assertFalse(is_game_code_or_ip("apakah steam family ada cooldown?"))
        self.assertFalse(is_game_code_or_ip(""))

    def test_classify_intent_debate_avoids_long(self):
        # Teks panjang (>40 kata) tapi bernada debat harus masuk 'medium', bukan 'long'
        debate_text = (
            "tapi gimana ceritanya gabisa akses library temen doang feel mabarnya jadi ilang? "
            "bukankah walau beda library tapi punya game yang sama dan gamenya itu bisa multiplayer "
            "mereka masih bisa tetap mabar ya? bukankah fitur family itu agar kita bisa mencoba game "
            "milik family kita?"
        )
        self.assertGreater(len(debate_text.split()), 40)
        self.assertEqual(classify_intent(debate_text), "medium")

    def test_append_length_hint_and_system_prompt(self):
        intent, profile = get_profile("p")
        self.assertEqual(intent, "short")
        hinted = append_length_hint("p", profile)
        self.assertIn("[Petunjuk panjang:", hinted)
        self.assertIn("JANGAN mengungkit atau merangkum", profile.hint)

        sys_prompt = build_system_prompt("Jiromi")
        self.assertIn("Kamu adalah Jiromi", sys_prompt)
        self.assertIn("SAPAAN & FOKUS", sys_prompt)
        self.assertIn("IDENTITAS", sys_prompt)
        self.assertIn("BATAS SOSIAL", sys_prompt)
        self.assertIn("TAHU DIRI & SPORTIF", sys_prompt)
        self.assertIn("PANJANG & DEBAT", sys_prompt)
        self.assertIn("KEAMANAN", sys_prompt)
        self.assertIn("GTA buatan Nintendo", sys_prompt)
        self.assertIn("Gue Jiromi, bot AI yang nongkrong di server ini", sys_prompt)


if __name__ == "__main__":
    unittest.main()

# cogs/ai_companion.py
import os
import re
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple, Any

import discord
from discord.ext import commands

from services.ai_service import AIService
from utils.i18n import get_context_language, t
from utils.dynamic_reply import (
    get_profile,
    build_system_prompt,
    append_length_hint,
    finalize_reply,
    split_discord_message,
    is_recap_request,
    is_game_code_or_ip,
)

MAX_HISTORY_CHARS = 4500
REASONING_KEYWORDS = (
    "jelaskan", "jelasin", "analisis", "analisa", "bedanya", "perbedaan",
    "kenapa", "mengapa", "step by step", "langkah", "kode", "code",
    "error", "bug", "debug", "bandingkan", "bandingin",
    "benar", "bener", "beneran", "fakta", "valid", "betul",
)
SEARCH_KEYWORDS = (
    "terbaru", "hari ini", "kemarin", "lusa", "rilis", "patch",
    "update", "berita", "viral", "jadwal", "skor", "harga sekarang",
    "cek google", "cari info", "sekarang",
)
EXPLICIT_IMAGE_KEYWORDS = (
    "gambar", "foto", "liatin", "tunjukin", "lihatin", "bentuknya",
    "tampilan", "wujud", "meme", "bukti", "screenshot", "ss",
)
AUTO_EVIDENCE_KEYWORDS = (
    "rilis", "berita", "viral", "terbaru", "patch", "update",
    "skor", "jadwal", "karakter", "agent", "hero", "hp", "gpu", "vga",
)

_ID_DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
_ID_MONTHS = (
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
)


class AICompanionCog(commands.Cog):
    """
    Cog AI Companion Discord untuk Jiromi:
    - Mendeteksi mention (@Jiromi) dan fitur Reply Discord
    - Mengumpulkan riwayat obrolan channel kronologis
    - Merapikan giliran percakapan (Strict Alternating Turns)
    - Dynamic Reply: Heuristik niat (short/medium/long), hard token budget,
      pemotong code-block aware, dan proteksi mention injection.
    - Menyediakan in-memory cooldown per-user dan per-channel
    - Mendukung toggle DYNAMIC_REPLY=1 untuk zero-redeploy rollback
    """

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.ai = AIService(logger=getattr(bot, "logger", None))

        self.dynamic_reply_enabled = os.getenv("DYNAMIC_REPLY", "1").strip().lower() in ("1", "true", "yes")
        self.max_chars = int(os.getenv("MAX_MESSAGE_CHARS", "1900"))
        self.history_len = int(os.getenv("HISTORY_MESSAGES", "20"))
        self.context_max_age_minutes = int(os.getenv("CONTEXT_MAX_AGE_MINUTES", "60"))
        self.user_cooldown = int(os.getenv("USER_COOLDOWN_SECONDS", "8"))
        self.channel_cooldown = int(os.getenv("CHANNEL_COOLDOWN_SECONDS", "3"))
        self.search_cooldown = int(os.getenv("SEARCH_COOLDOWN_SECONDS", "20"))
        self.image_cooldown = int(os.getenv("IMAGE_COOLDOWN_SECONDS", "30"))

        self.user_last_req: Dict[Tuple[int, int], float] = {}
        self.channel_last_req: Dict[int, float] = defaultdict(float)
        self.channel_last_search: Dict[int, float] = defaultdict(float)
        self.channel_last_image: Dict[int, float] = defaultdict(float)
        self._cleanup_counter = 0

    def cog_unload(self):
        """Memastikan sesi HTTP ditutup saat cog di-unload."""
        self.bot.loop.create_task(self.ai.close())

    def get_system_instructions(self) -> str:
        """Persona Jiromi: Ramah, santai, tongkrongan Discord Indonesia, cerdas & ringkas."""
        bot_name = self.bot.user.display_name if self.bot.user else "Jiromi"
        if self.dynamic_reply_enabled:
            return build_system_prompt(bot_name)

        return f"""
Kamu adalah {bot_name}, teman ngobrol AI di server Discord.
Nama kamu adalah '{bot_name}'. Jangan pernah bicara seolah dirimu orang ketiga (jangan sebut '{bot_name} lagi AFK').
Gaya bicara: Santai, natural tongkrongan Discord Indonesia, ceplas-ceplos, to-the-point, lu-gue, boleh pakai wkwk.
JANGAN KAKU! HINDARI pembuka klise seperti 'Halo [Nama]! 😎' atau format customer service. Langsung jawab intinya.
Paham istilah gamer & internet (CS, s1mple, mabar, ngaret, palo/Palworld, AFK, bot, dll.).
Jika ditanya konteks chat, rangkum langsung apa yang sedang dibicarakan.
Jawaban ringkas, padat, dan ramah.
""".strip()

    def check_cooldown(self, message: discord.Message, lang: str = "id") -> Optional[str]:
        """Memeriksa cooldown interaksi user dan channel."""
        now = datetime.now(timezone.utc).timestamp()
        guild_id = message.guild.id if message.guild else 0
        user_key = (guild_id, message.author.id)
        chan_key = message.channel.id

        u_rem = self.user_cooldown - (now - self.user_last_req.get(user_key, 0))
        c_rem = self.channel_cooldown - (now - self.channel_last_req[chan_key])

        if u_rem > 0:
            return t(lang, "common.ai_user_cooldown", seconds=f"{u_rem:.1f}")
        if c_rem > 0:
            return t(lang, "common.ai_channel_cooldown", seconds=f"{c_rem:.1f}")

        self.user_last_req[user_key] = now
        self.channel_last_req[chan_key] = now

        # Periodic cleanup agar memori dictionary tidak membesar selamanya
        self._cleanup_counter += 1
        if self._cleanup_counter >= 50:
            self._cleanup_counter = 0
            cutoff = now - max(self.user_cooldown, self.channel_cooldown) * 2
            self.user_last_req = {k: v for k, v in self.user_last_req.items() if v > cutoff}
            self.channel_last_req = defaultdict(float, {k: v for k, v in self.channel_last_req.items() if v > cutoff})

        return None

    async def build_turns(
        self,
        message: discord.Message,
        user_prompt: Optional[str] = None,
        system_instruction: Optional[str] = None
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]], str]:
        """
        Mengumpulkan riwayat obrolan channel, menandai media dan reply,
        lalu menormalkan menjadi Strict Alternating Turns untuk OpenAI & Gemini.
        """
        raw_turns = []
        bot_id = self.bot.user.id if self.bot.user else 0

        # 1. Deteksi apakah ini permintaan rangkuman untuk bypass filter umur pesan
        curr_prompt = user_prompt if user_prompt is not None else re.sub(rf"<@!?{bot_id}>", "", message.clean_content).strip()
        is_recap = is_recap_request(curr_prompt)
        max_age_seconds = self.context_max_age_minutes * 60
        now_ts = getattr(message, "created_at", None)

        fetch_limit = max(self.history_len, 25) if is_recap else self.history_len

        # 2. Ambil riwayat chat terbaru (newest-first dari Discord API),
        #    terapkan batas global MAX_HISTORY_CHARS lalu balik ke urutan kronologis
        try:
            history = [m async for m in message.channel.history(limit=fetch_limit, before=message)]
            total_history_chars = 0

            for item in history:
                # Jika bukan permintaan rekap, saring obrolan basi yang melebihi batas waktu
                if not is_recap and now_ts and getattr(item, "created_at", None):
                    age = (now_ts - item.created_at).total_seconds()
                    if age > max_age_seconds:
                        continue

                # Abaikan bot lain, tapi pertahankan bot sendiri sebagai 'assistant'
                if item.author.bot and item.author.id != bot_id:
                    continue

                content = item.clean_content.strip()
                if item.attachments:
                    labels = ", ".join(f"[Kirim Gambar/File: {a.filename}]" for a in item.attachments)
                    content = f"{content} {labels}".strip() if content else labels

                if not content:
                    continue

                if item.author.id == bot_id:
                    # Lewati pesan error atau cooldown lama milik bot
                    if (
                        content.startswith("Tunggu ")
                        or "Waduh, ada masalah" in content
                        or content.startswith("Please wait ")
                        or "This channel is on cooldown" in content
                        or "Sorry, I had trouble reaching the AI" in content
                    ):
                        continue
                    turn_entry = {"role": "assistant", "text": content[:800]}
                else:
                    c_clean = re.sub(rf"<@!?{bot_id}>", "", content).strip()
                    if not c_clean:
                        continue
                    turn_entry = {"role": "user", "text": f"{item.author.display_name}: {c_clean[:1000]}"}

                entry_len = len(turn_entry["text"])
                if total_history_chars + entry_len > MAX_HISTORY_CHARS:
                    break
                total_history_chars += entry_len
                raw_turns.append(turn_entry)

            raw_turns.reverse()
        except discord.Forbidden:
            pass  # Jika bot tidak memiliki izin Read Message History, lanjutkan tanpa riwayat

        # 3. Tangkap referensi reply pada pesan saat ini jika ada
        reply_prefix = ""
        if message.reference and message.reference.message_id:
            try:
                ref_msg = message.reference.resolved
                if not isinstance(ref_msg, discord.Message):
                    ref_msg = await message.channel.fetch_message(message.reference.message_id)
                if ref_msg:
                    sender = "Jiromi" if ref_msg.author.id == bot_id else ref_msg.author.display_name
                    reply_prefix = f"[Membalas pesan {sender}: \"{ref_msg.clean_content[:300]}\"]\n"
            except Exception:
                pass

        raw_turns.append({
            "role": "user",
            "text": f"{message.author.display_name}: {reply_prefix}{curr_prompt}"
        })

        # 3. Gabungkan giliran berturut-turut yang rolenya sama (Strict Alternating Turns)
        merged = []
        for t in raw_turns:
            if merged and merged[-1]["role"] == t["role"]:
                merged[-1]["text"] += "\n" + t["text"]
            else:
                merged.append(t)

        # Hapus pesan asisten yatim piatu di urutan teratas
        while merged and merged[0]["role"] == "assistant":
            merged.pop(0)

        # 4. Bangun format payload OpenAI dan Gemini
        sys_inst = system_instruction if system_instruction is not None else self.get_system_instructions()
        openai_msgs = [{"role": "system", "content": sys_inst}]
        gemini_contents = []

        for m in merged:
            openai_msgs.append({"role": m["role"], "content": m["text"]})
            g_role = "model" if m["role"] == "assistant" else "user"
            gemini_contents.append({
                "role": g_role,
                "parts": [{"text": m["text"]}]
            })

        return openai_msgs, gemini_contents, sys_inst

    @commands.Cog.listener("on_message")
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        bot_user = self.bot.user
        if not bot_user:
            return

        # 1. Deteksi Reply ke bot
        is_reply_to_bot = False
        replied_bot_msg_len = 0
        if message.reference and message.reference.message_id:
            ref = message.reference.resolved
            if isinstance(ref, discord.Message):
                is_reply_to_bot = (ref.author.id == bot_user.id)
                if is_reply_to_bot:
                    replied_bot_msg_len = len(ref.clean_content or "")
            else:
                try:
                    f_ref = await message.channel.fetch_message(message.reference.message_id)
                    is_reply_to_bot = (f_ref.author.id == bot_user.id)
                    if is_reply_to_bot:
                        replied_bot_msg_len = len(f_ref.clean_content or "")
                except Exception:
                    pass

        # 2. Deteksi Mention
        is_mentioned = (bot_user in message.mentions)

        # Abaikan pesan yang bukan mention maupun reply ke bot
        if not (is_mentioned or is_reply_to_bot):
            return

        # 3. Filter Mention Kosong & Filter Senyap Kode Game / IP Server
        lang = await get_context_language(getattr(self.bot, "db", None), message.guild.id if message.guild else None)
        prompt = re.sub(rf"<@!?{bot_user.id}>", "", message.content).strip()
        if not prompt and not is_reply_to_bot:
            await message.reply(t(lang, "common.ai_empty_mention"), mention_author=False)
            return

        # Abaikan secara senyap jika pesan hanya berupa kode kamar game (misal OM6Q81, 9GNQAR)
        # atau alamat IP game server (misal 103.42.116.34:25003)
        if is_game_code_or_ip(prompt):
            return

        # 4. Periksa Cooldown
        cooldown_msg = self.check_cooldown(message, lang=lang)
        if cooldown_msg:
            await message.reply(cooldown_msg, mention_author=False)
            return

        # 5. Eksekusi Jawaban AI
        async with message.channel.typing():
            try:
                bot_name = bot_user.display_name or "Jiromi"
                raw_text = (prompt or message.clean_content or "").lower()

                if self.dynamic_reply_enabled:
                    # Jalur Dynamic Reply
                    intent, profile = get_profile(prompt or message.clean_content)
                    is_analytical = any(k in raw_text for k in REASONING_KEYWORDS)
                    is_short_followup_on_long = (
                        is_reply_to_bot and replied_bot_msg_len >= 400 and len(raw_text.split()) <= 20
                    )
                    use_reasoning = (
                        intent == "long"
                        or is_recap_request(raw_text)
                        or is_analytical
                        or is_short_followup_on_long
                    )

                    # Deteksi kebutuhan Live Search + Cooldown per channel (anti-drain kuota)
                    word_count = len(raw_text.split())
                    explicit_image = (
                        word_count > 2
                        and any(re.search(rf"\b{re.escape(k)}\b", raw_text) for k in EXPLICIT_IMAGE_KEYWORDS)
                    )
                    use_search = (
                        word_count > 2
                        and (any(k in raw_text for k in SEARCH_KEYWORDS) or explicit_image)
                    )
                    if use_search:
                        now_ts = datetime.now(timezone.utc).timestamp()
                        if now_ts - self.channel_last_search[message.channel.id] < self.search_cooldown:
                            use_search = False
                        else:
                            self.channel_last_search[message.channel.id] = now_ts

                    # Deteksi Auto Visual Evidence (0-token image attachment)
                    auto_evidence = (
                        use_search
                        and any(re.search(rf"\b{re.escape(k)}\b", raw_text) for k in AUTO_EVIDENCE_KEYWORDS)
                    )
                    want_image = explicit_image or auto_evidence
                    if want_image and message.guild and message.guild.me:
                        perms = message.channel.permissions_for(message.guild.me)
                        if not perms.embed_links:
                            want_image = False
                    if want_image:
                        now_img_ts = datetime.now(timezone.utc).timestamp()
                        if now_img_ts - self.channel_last_image[message.channel.id] < self.image_cooldown:
                            want_image = False

                    effective_prompt = prompt
                    if use_search:
                        wib_now = datetime.now(timezone(timedelta(hours=7)))
                        wib_str = f"{_ID_DAYS[wib_now.weekday()]}, {wib_now.day} {_ID_MONTHS[wib_now.month]} {wib_now.year} WIB"
                        effective_prompt = f"{prompt}\n[Info waktu saat ini: {wib_str}]".strip()

                    prompt_with_hint = append_length_hint(effective_prompt, profile)
                    sys_inst = build_system_prompt(bot_name)

                    openai_msgs, gemini_contents, _ = await self.build_turns(
                        message,
                        user_prompt=prompt_with_hint,
                        system_instruction=sys_inst
                    )

                    answer, finish_reason, provider, image_meta = await self.ai.ask_with_fallback(
                        openai_msgs,
                        gemini_contents,
                        sys_inst,
                        max_tokens=profile.max_tokens,
                        use_reasoning=use_reasoning,
                        use_search=use_search,
                        want_image=want_image,
                        strict_image_relevance=not explicit_image,
                        return_media=True,
                    )

                    if image_meta:
                        self.channel_last_image[message.channel.id] = datetime.now(timezone.utc).timestamp()

                    final_answer = finalize_reply(answer, finish_reason)

                    logger = getattr(self.bot, "logger", None)
                    if logger:
                        logger.info(
                            "AI_DYNAMIC_REPLY",
                            f"intent={intent} reasoning={use_reasoning} search={use_search} image={bool(image_meta)} provider={provider} finish={finish_reason} chars={len(final_answer)}",
                            guild_id=message.guild.id if message.guild else None,
                            user_id=message.author.id
                        )

                    embed = None
                    if image_meta and image_meta.get("url"):
                        embed = discord.Embed(color=discord.Color.dark_embed())
                        embed.set_image(url=image_meta["url"])
                        if image_meta.get("domain"):
                            embed.set_footer(text=t(lang, "common.ai_source_footer", domain=image_meta['domain']))

                    chunks = split_discord_message(final_answer, limit=1900)
                    if chunks:
                        safe = discord.AllowedMentions.none()
                        if len(chunks) == 1:
                            await message.reply(chunks[0], embed=embed, allowed_mentions=safe, mention_author=False)
                        else:
                            await message.reply(chunks[0], allowed_mentions=safe, mention_author=False)
                            for part in chunks[1:-1]:
                                await message.channel.send(part, allowed_mentions=safe)
                            await message.channel.send(chunks[-1], embed=embed, allowed_mentions=safe)

                else:
                    # Jalur Legacy Fallback
                    sys_inst = self.get_system_instructions()
                    openai_msgs, gemini_contents, _ = await self.build_turns(
                        message,
                        user_prompt=prompt,
                        system_instruction=sys_inst
                    )
                    answer, finish_reason, _ = await self.ai.ask_with_fallback(
                        openai_msgs,
                        gemini_contents,
                        sys_inst,
                        max_tokens=700,
                        use_reasoning=False,
                    )
                    final_answer = finalize_reply(answer, finish_reason)
                    parts = split_discord_message(final_answer, limit=self.max_chars)
                    if parts:
                        safe = discord.AllowedMentions.none()
                        await message.reply(parts[0], allowed_mentions=safe, mention_author=False)
                        for p in parts[1:]:
                            await message.channel.send(p, allowed_mentions=safe)

            except Exception as e:
                logger = getattr(self.bot, "logger", None)
                if logger:
                    logger.error(
                        "AI_COMPANION_FAIL",
                        "Gagal memproses obrolan AI Companion",
                        error_obj=e,
                        guild_id=message.guild.id if message.guild else None,
                        user_id=message.author.id
                    )
                await message.reply(t(lang, "common.ai_error"), mention_author=False)


async def setup(bot: commands.Bot):
    await bot.add_cog(AICompanionCog(bot))

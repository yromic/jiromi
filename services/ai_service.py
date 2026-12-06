# services/ai_service.py
import asyncio
import ipaddress
import os
import re
import time
from urllib.parse import urlparse
import aiohttp
from typing import Any, Dict, List, Optional, Tuple, Union

from utils.dynamic_reply import strip_thinking_tags

_BAD_IMAGE_SUBSTRINGS = (
    "logo", "icon", "favicon", "avatar", "sprite", "placeholder",
    "default-", "blank", "pixel", "1x1", "ads", "badge", "emoji", "spinner",
)
_BAD_IMAGE_EXTS = (".svg", ".ico", ".avif", ".tiff", ".bmp")
_NSFW_WORDS = ("nsfw", "porn", "xxx", "hentai", "xvideos", "pornhub", "onlyfans")
_QUERY_STOPWORDS = {
    "yang", "apa", "dong", "bro", "terbaru", "hari", "ini", "kemarin", "lusa",
    "sekarang", "tolong", "coba", "kasih", "tau", "tahu", "gambar", "foto",
    "liatin", "tunjukin", "lihatin", "bentuknya", "tampilan", "wujud", "bukti",
    "cari", "info", "cek", "google", "tentang", "soal", "dari", "dan", "atau",
    "buat", "kayak", "gimana", "bagaimana", "meme", "screenshot",
}


class AIService:
    """
    Multi-Provider AI Service dengan Pipeline 3-Tier Dinamis (Selective Reasoning)
    dan Circuit Breaker per-model untuk 429/503/UNAVAILABLE:

    Mode Ringan (use_reasoning=False):
    1. Groq-Primary   (qwen/qwen3.8-27b | reasoning_effort: low, timeout 8s)
    2. Google-Gemini  (gemini-3.5-flash-lite -> 3.1-flash-lite | thinkingLevel: low, timeout 8s)
    3. OpenRouter     (google/gemma-4-31b-it:free | data_collection: deny, timeout 10s)

    Mode Mendalam (use_reasoning=True, timeout 18s):
    1. Google-Gemini  (gemini-3.5-flash-lite -> 3.1-flash-lite | thinkingLevel: medium, floor 2048)
    2. Groq-Secondary (openai/gpt-oss-120b | reasoning_effort: medium, floor 2048)
    3. OpenRouter     (google/gemma-4-31b-it:free | data_collection: deny)
    """

    def __init__(self, logger=None):
        self.logger = logger

        # API Keys (dengan penanganan variasi/typo variabel .env)
        self.groq_key = os.getenv("GROQ_API_KEY", "").strip()
        self.gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        self.cerebras_key = (os.getenv("CEREBRAS_API_KEY") or os.getenv("CELEBRAS_API_KEY") or "").strip()
        self.openrouter_key = (os.getenv("OPENROUTER_API_KEY") or os.getenv("OPEN_ROUTER_API_KEY") or "").strip()

        # Model Identifiers Resmi
        self.groq_model = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b").strip()
        self.groq_fallback_model = os.getenv("GROQ_FALLBACK_MODEL", "openai/gpt-oss-120b").strip()
        self.gemma_model = os.getenv("GEMMA_MODEL", "gemma-4-31b-it").strip()
        self.gemini_main = os.getenv("GEMINI_MAIN_MODEL", "gemini-3.5-flash-lite").strip()
        self.gemini_sub = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite").strip()
        self.cerebras_model = os.getenv("CEREBRAS_MODEL", "qwen-3.8-27b").strip()
        self.openrouter_model = os.getenv("OPENROUTER_MODEL", "google/gemma-4-31b-it:free").strip()

        # Parameter Sampling Kalibrasi Anti-Halusinasi
        try:
            self.temperature = float(os.getenv("AI_TEMPERATURE", "0.6"))
        except ValueError:
            self.temperature = 0.6

        # Fitur Circuit Breaker in-memory: {tier_name: cooldown_until_timestamp}
        self._circuit_breakers: Dict[str, float] = {}

        self._session: Optional[aiohttp.ClientSession] = None

    @property
    def disabled_tiers(self) -> set[str]:
        raw = os.getenv("DISABLED_TIERS", "").strip().lower()
        if not raw:
            return set()
        return {t.strip() for t in raw.split(",") if t.strip()}

    def _log_info(self, event_type: str, message: str, **kwargs):
        if self.logger:
            self.logger.info(event_type, message, **kwargs)
        else:
            print(f"[INFO] [{event_type}] {message}")

    def _log_error(self, event_type: str, message: str, error_obj: Optional[Exception] = None, **kwargs):
        if self.logger:
            self.logger.error(event_type, message, error_obj=error_obj, **kwargs)
        else:
            err = f" | {type(error_obj).__name__}: {error_obj}" if error_obj is not None else ""
            print(f"[ERROR] [{event_type}] {message}{err}")

    def _is_circuit_open(self, model_key: str) -> Optional[int]:
        """Mengembalikan sisa detik cooldown jika model sedang terkena Circuit Breaker."""
        cooldown_until = self._circuit_breakers.get(model_key, 0.0)
        rem = cooldown_until - time.time()
        if rem > 0:
            return max(1, int(rem))
        return None

    def _is_rate_or_unavailable(self, err: Exception) -> bool:
        err_upper = str(err).upper()
        return "429" in err_upper or "503" in err_upper or "UNAVAILABLE" in err_upper

    def _record_circuit_failure(self, label: str, model_key: str, err: Exception, fallback_event: str) -> None:
        if self._is_rate_or_unavailable(err):
            self._circuit_breakers[model_key] = time.time() + 60.0
            self._log_error(
                "AI_CIRCUIT_BREAKER",
                f"Model {model_key} ({label}) terkena 429/503! Cooldown 60 detik diaktifkan.",
                error_obj=err,
            )
        else:
            self._log_error(fallback_event, f"Model {model_key} ({label}) gagal merespons, mencoba cadangan berikutnya...", error_obj=err)

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=60)
            )
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    # --- PROVIDER 1: GROQ ---
    async def call_groq(
        self,
        messages: List[Dict[str, str]],
        model: Optional[str] = None,
        max_tokens: int = 400,
        use_reasoning: bool = False,
        timeout: int = 8,
    ) -> Tuple[str, str]:
        if not self.groq_key:
            raise ValueError("GROQ_API_KEY tidak dikonfigurasi.")

        target_model = model or self.groq_model
        session = await self.get_session()
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.groq_key}",
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot/1.0"
        }
        payload: Dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": self.temperature,
        }

        # Model reasoning butuh token floor dan reasoning_effort spesifik
        if "gpt-oss" in target_model.lower():
            payload["max_completion_tokens"] = max(max_tokens, 2048 if use_reasoning else 400)
            payload["reasoning_effort"] = "medium" if use_reasoning else "low"
        elif "qwen" in target_model.lower():
            payload["reasoning_effort"] = "medium" if use_reasoning else "low"
            if use_reasoning:
                payload["max_completion_tokens"] = max(max_tokens, 2048)
            else:
                payload["max_tokens"] = max_tokens
        else:
            payload["max_tokens"] = max_tokens

        async with session.post(url, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise RuntimeError(f"Groq ({target_model}) HTTP {resp.status}: {body[:200]}")
            data = await resp.json()
            msg = data["choices"][0].get("message", {})
            content = strip_thinking_tags(msg.get("content") or "")
            if not content:
                raise RuntimeError(f"Groq ({target_model}) mengembalikan konten kosong.")
            finish_reason = data["choices"][0].get("finish_reason", "stop")
            return content, finish_reason

    # --- PROVIDER 2: GOOGLE (GEMMA & GEMINI REST v1beta) ---
    async def call_gemini(
        self,
        contents: List[Dict[str, Any]],
        system_instruction: str,
        model: Optional[str] = None,
        max_tokens: int = 400,
        use_reasoning: bool = False,
        timeout: int = 8,
    ) -> Tuple[str, str]:
        if not self.gemini_key:
            raise ValueError("GEMINI_API_KEY tidak dikonfigurasi.")

        model_name = model or self.gemini_main
        session = await self.get_session()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={self.gemini_key}"
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot/1.0"
        }

        effective_max_tokens = max(max_tokens, 2048) if (use_reasoning and model_name.startswith("gemini-3")) else max_tokens
        gen_config: Dict[str, Any] = {
            "maxOutputTokens": effective_max_tokens,
            "temperature": self.temperature,
        }
        # Hanya kirim thinkingConfig untuk seri Gemini 3.x; Gemma tidak boleh menerima thinkingConfig
        if model_name.startswith("gemini-3"):
            gen_config["thinkingConfig"] = {"thinkingLevel": "medium" if use_reasoning else "low"}

        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_config
        }
        if system_instruction:
            payload["systemInstruction"] = {
                "parts": [{"text": system_instruction}]
            }

        async with session.post(url, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise RuntimeError(f"Google ({model_name}) HTTP {resp.status}: {body[:200]}")
            data = await resp.json()
            candidates = data.get("candidates", [])
            if not candidates:
                raise RuntimeError("Google AI mengembalikan kandidat jawaban kosong.")
            parts = candidates[0].get("content", {}).get("parts", [])
            if not parts:
                raise RuntimeError("Google AI mengembalikan konten kosong.")
            # Gabungkan hanya part non-thought agar internal reasoning tidak bocor
            text_parts = [p.get("text", "") for p in parts if not p.get("thought") and p.get("text")]
            content = strip_thinking_tags("\n".join(text_parts))
            if not content:
                raise RuntimeError("Google AI mengembalikan konten teks kosong.")
            finish_reason = candidates[0].get("finishReason", "STOP")
            return content, finish_reason

    async def call_gemini_with_fallback(
        self,
        contents: List[Dict[str, Any]],
        system_instruction: str,
        max_tokens: int = 400,
        use_reasoning: bool = False,
        timeout: int = 8,
    ) -> Tuple[str, str]:
        models = [self.gemini_main]
        if self.gemini_sub and self.gemini_sub != self.gemini_main:
            models.append(self.gemini_sub)

        last_error: Optional[Exception] = None
        for model_name in models:
            rem = self._is_circuit_open(model_name)
            if rem is not None:
                self._log_info("AI_SKIP", f"Model {model_name} sedang cooldown 429/503 ({rem} detik tersisa), melompati...")
                continue

            try:
                return await self.call_gemini(
                    contents,
                    system_instruction,
                    model=model_name,
                    max_tokens=max_tokens,
                    use_reasoning=use_reasoning,
                    timeout=timeout,
                )
            except Exception as e:
                last_error = e
                self._record_circuit_failure("Google-Gemini", model_name, e, "AI_GEMINI_FAIL")

        raise last_error or RuntimeError("Semua model Google-Gemini sedang cooldown 429/503.")

    # --- PROVIDER 3: CEREBRAS ---
    async def call_cerebras(self, messages: List[Dict[str, str]], max_tokens: int = 400) -> Tuple[str, str]:
        if not self.cerebras_key:
            raise ValueError("CEREBRAS_API_KEY tidak dikonfigurasi.")

        session = await self.get_session()
        url = "https://api.cerebras.ai/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.cerebras_key}",
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot/1.0"
        }
        payload = {
            "model": self.cerebras_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": self.temperature,
        }

        async with session.post(url, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=8)) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise RuntimeError(f"Cerebras HTTP {resp.status}: {body[:200]}")
            data = await resp.json()
            content = data["choices"][0]["message"]["content"].strip()
            finish_reason = data["choices"][0].get("finish_reason", "stop")
            return content, finish_reason

    # --- PROVIDER 4: OPENROUTER ---
    async def call_openrouter(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int = 400,
        timeout: int = 8,
    ) -> Tuple[str, str]:
        if not self.openrouter_key:
            raise ValueError("OPENROUTER_API_KEY tidak dikonfigurasi.")

        session = await self.get_session()
        url = "https://openrouter.ai/api/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.openrouter_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://discord.com",
            "X-Title": "Jiromi",
            "User-Agent": "DiscordBot/1.0"
        }
        payload = {
            "model": self.openrouter_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": self.temperature,
            "provider": {
                "data_collection": "deny"  # Proteksi Privasi
            }
        }

        async with session.post(url, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise RuntimeError(f"OpenRouter HTTP {resp.status}: {body[:200]}")
            data = await resp.json()
            choices = data.get("choices", [])
            if not choices:
                raise RuntimeError("OpenRouter mengembalikan choices kosong.")
            msg = choices[0].get("message", {})
            content = strip_thinking_tags(msg.get("content") or "")
            if not content:
                raise RuntimeError("OpenRouter mengembalikan konten kosong.")
            finish_reason = choices[0].get("finish_reason", "stop")
            return content, finish_reason

    # --- SEARCH: 3-TIER WEB SEARCH (TAVILY -> EXA -> DUCKDUCKGO) & VISUAL EVIDENCE ---
    @staticmethod
    def _is_safe_image_url(url: str) -> bool:
        """Validasi keamanan URL gambar: wajib HTTPS, anti-SSRF, anti-sampah & anti-NSFW."""
        if not url or len(url) > 1000:
            return False
        try:
            parsed = urlparse(url.strip())
        except Exception:
            return False
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            return False

        host = (parsed.hostname or "").lower()
        if not host or host == "localhost" or host.endswith((".local", ".internal")):
            return False

        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        except ValueError:
            pass

        lower_url = url.lower()
        path_lower = (parsed.path or "").lower()
        if any(ext in path_lower for ext in _BAD_IMAGE_EXTS):
            return False
        if any(bad in lower_url for bad in _BAD_IMAGE_SUBSTRINGS):
            return False
        if any(nsfw in lower_url for nsfw in _NSFW_WORDS):
            return False
        return True

    @staticmethod
    def _extract_keywords(query: str) -> set[str]:
        tokens = re.findall(r"[a-z0-9]+", (query or "").lower())
        return {t for t in tokens if len(t) >= 3 and t not in _QUERY_STOPWORDS}

    @classmethod
    def _select_image_candidates(
        cls,
        query: str,
        candidates: List[Dict[str, str]],
        strict_relevance: bool = True,
        text_domains: Optional[set[str]] = None,
    ) -> List[Dict[str, str]]:
        keywords = cls._extract_keywords(query)
        scored: List[Tuple[int, int, Dict[str, str]]] = []
        seen_urls: set[str] = set()

        for idx, cand in enumerate(candidates):
            url = (cand.get("url") or "").strip()
            if not url or url in seen_urls or not cls._is_safe_image_url(url):
                continue
            seen_urls.add(url)

            desc = (cand.get("description") or "").lower()
            if any(nsfw in desc for nsfw in _NSFW_WORDS):
                continue

            domain = (urlparse(url).hostname or "").lower()
            score = sum(1 for kw in keywords if kw in desc or kw in url.lower())
            if text_domains and domain in text_domains:
                score += 1

            if strict_relevance and keywords and score == 0:
                continue

            scored.append((score, -idx, {"url": url, "description": cand.get("description", ""), "domain": domain}))

        scored.sort(reverse=True)
        return [item[2] for item in scored[:3]]

    async def validate_image_url(self, url: str) -> Optional[Dict[str, str]]:
        """Lakukan HEAD request ringan untuk memastikan gambar hidup & bisa di-embed Discord."""
        if not self._is_safe_image_url(url):
            return None
        try:
            session = await self.get_session()
            async with session.head(
                url,
                allow_redirects=True,
                max_redirects=2,
                timeout=aiohttp.ClientTimeout(total=2.0),
                headers={"User-Agent": "DiscordBot/1.0"},
            ) as resp:
                final_url = str(resp.url)
                if resp.status != 200 or not self._is_safe_image_url(final_url):
                    return None
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if not ctype.startswith("image/") or "svg" in ctype:
                    return None
                cl_raw = resp.headers.get("Content-Length")
                if cl_raw and cl_raw.isdigit():
                    cl = int(cl_raw)
                    if cl < 5_000 or cl > 15_000_000:
                        return None
                domain = (urlparse(final_url).hostname or "").lower()
                return {"url": final_url, "domain": domain}
        except Exception:
            return None

    async def search_tavily(
        self,
        query: str,
        max_results: int = 3,
        include_images: bool = False,
    ) -> Union[Optional[str], Tuple[Optional[str], List[Dict[str, str]]]]:
        api_key = os.getenv("TAVILY_API_KEY", "").strip()
        if not api_key:
            self._log_info("AI_SEARCH_SKIP", "Tavily dilewati: TAVILY_API_KEY tidak ditemukan.")
            return (None, []) if include_images else None

        clean_query = re.sub(r"<@!?\d+>", "", query or "").strip()
        if not clean_query:
            return (None, []) if include_images else None

        session = await self.get_session()
        url = "https://api.tavily.com/search"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload: Dict[str, Any] = {
            "query": clean_query[:400],
            "search_depth": "basic",
            "max_results": max_results,
            "include_answer": True,
        }
        if include_images:
            payload["include_images"] = True
            payload["include_image_descriptions"] = True

        async with session.post(url, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=8)) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise RuntimeError(f"Tavily HTTP {resp.status}: {body[:200]}")
            data = await resp.json()

        lines: List[str] = []
        answer = (data.get("answer") or "").strip()
        if answer:
            lines.append(f"Ringkasan: {answer}")

        for item in (data.get("results") or [])[:max_results]:
            title = (item.get("title") or "Sumber").strip()
            snippet = (item.get("content") or "").strip().replace("\n", " ")[:250]
            if snippet:
                lines.append(f"- {title}: {snippet}")

        formatted = "\n".join(lines).strip()
        text_res = formatted[:1200] if formatted else None

        if not include_images:
            return text_res

        img_candidates: List[Dict[str, str]] = []
        for img in (data.get("images") or []):
            if isinstance(img, str):
                img_candidates.append({"url": img, "description": ""})
            elif isinstance(img, dict):
                img_candidates.append({
                    "url": img.get("url") or "",
                    "description": img.get("description") or "",
                })
        return text_res, img_candidates

    async def search_duckduckgo_images(self, query: str, max_results: int = 3) -> List[Dict[str, str]]:
        clean_query = re.sub(r"<@!?\d+>", "", query or "").strip()
        if not clean_query:
            return []
        try:
            from ddgs import DDGS

            def _run_ddg_images():
                return list(DDGS().images(clean_query[:400], max_results=max_results, safesearch="on"))

            results = await asyncio.wait_for(asyncio.to_thread(_run_ddg_images), timeout=6)
            candidates: List[Dict[str, str]] = []
            for item in (results or [])[:max_results]:
                img_url = (item.get("image") or "").strip()
                if img_url:
                    candidates.append({
                        "url": img_url,
                        "description": (item.get("title") or "").strip(),
                    })
            return candidates
        except Exception as e:
            self._log_error("AI_IMAGE_SEARCH_ERROR", "DuckDuckGo image search gagal", error_obj=e)
            return []

    async def search_exa(self, query: str, max_results: int = 3) -> Optional[str]:
        api_key = os.getenv("EXA_API_KEY", "").strip()
        if not api_key:
            self._log_info("AI_SEARCH_SKIP", "Exa dilewati: EXA_API_KEY tidak ditemukan.")
            return None

        clean_query = re.sub(r"<@!?\d+>", "", query or "").strip()
        if not clean_query:
            return None

        session = await self.get_session()
        url = "https://api.exa.ai/search"
        headers = {
            "x-api-key": api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "query": clean_query[:400],
            "numResults": max_results,
            "contents": {
                "text": {"maxCharacters": 300}
            },
        }

        async with session.post(url, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=8)) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise RuntimeError(f"Exa HTTP {resp.status}: {body[:200]}")
            data = await resp.json()

        lines: List[str] = []
        for item in (data.get("results") or [])[:max_results]:
            title = (item.get("title") or "Sumber").strip()
            text = (item.get("text") or "").strip().replace("\n", " ")[:250]
            if text:
                lines.append(f"- {title}: {text}")

        formatted = "\n".join(lines).strip()
        return formatted[:1200] if formatted else None

    async def search_duckduckgo(self, query: str, max_results: int = 3) -> Optional[str]:
        clean_query = re.sub(r"<@!?\d+>", "", query or "").strip()
        if not clean_query:
            return None

        from ddgs import DDGS

        def _run_ddg():
            return list(DDGS().text(clean_query[:400], max_results=max_results))

        results = await asyncio.wait_for(asyncio.to_thread(_run_ddg), timeout=8)
        lines: List[str] = []
        for item in (results or [])[:max_results]:
            title = (item.get("title") or "Sumber").strip()
            body = (item.get("body") or item.get("snippet") or "").strip().replace("\n", " ")[:250]
            if body:
                lines.append(f"- {title}: {body}")

        formatted = "\n".join(lines).strip()
        return formatted[:1200] if formatted else None

    async def search_web_with_media(
        self,
        query: str,
        want_image: bool = False,
        strict_relevance: bool = True,
    ) -> Tuple[Optional[str], Optional[Dict[str, str]]]:
        """Orkestrator 3-Tier Web Search + Auto Visual Evidence (0-token image selection)."""
        clean_query = re.sub(r"<@!?\d+>", "", query or "").strip()
        if not clean_query:
            return None, None

        text_result: Optional[str] = None
        raw_images: List[Dict[str, str]] = []

        async def _tavily_caller():
            if want_image:
                res = await self.search_tavily(clean_query, include_images=True)
                if isinstance(res, tuple):
                    return res
                return res, []
            res = await self.search_tavily(clean_query)
            return res, []

        search_tiers = [
            ("Tavily", "search:tavily", _tavily_caller),
            ("Exa", "search:exa", lambda: self.search_exa(clean_query)),
            ("DuckDuckGo", "search:duckduckgo", lambda: self.search_duckduckgo(clean_query)),
        ]

        for provider, cb_key, caller in search_tiers:
            rem = self._is_circuit_open(cb_key)
            if rem is not None:
                self._log_info("AI_SEARCH_SKIP", f"{provider} sedang cooldown 429/432/503 ({rem} detik tersisa), melompati...")
                continue

            try:
                self._log_info("AI_SEARCH_DISPATCH", f"Mencari via {provider}...")
                raw_out = await caller()
                if provider == "Tavily" and isinstance(raw_out, tuple):
                    res_text, imgs = raw_out
                    if imgs:
                        raw_images.extend(imgs)
                else:
                    res_text = raw_out

                if res_text and res_text.strip():
                    text_result = res_text.strip()[:1200]
                    self._log_info("AI_SEARCH_SUCCESS", f"provider={provider} chars={len(text_result)}")
                    break
            except Exception as e:
                err_upper = str(e).upper()
                if "429" in err_upper or "432" in err_upper or "503" in err_upper or "UNAVAILABLE" in err_upper:
                    self._circuit_breakers[cb_key] = time.time() + 60.0
                self._log_error("AI_SEARCH_ERROR", f"provider={provider}", error_obj=e)

        selected_image: Optional[Dict[str, str]] = None
        if want_image:
            if not raw_images:
                raw_images = await self.search_duckduckgo_images(clean_query)
            filtered = self._select_image_candidates(clean_query, raw_images, strict_relevance=strict_relevance)
            if filtered:
                checks = await asyncio.gather(*(self.validate_image_url(c["url"]) for c in filtered))
                for valid in checks:
                    if valid:
                        selected_image = valid
                        break

        return text_result, selected_image

    async def search_web(self, query: str) -> Optional[str]:
        """Orkestrator 3-Tier Web Search Fallback: Tavily -> Exa -> DuckDuckGo."""
        text_res, _ = await self.search_web_with_media(query, want_image=False)
        return text_res

    # --- ORKESTRATOR FALLBACK 3-TIER DINAMIS DENGAN TAVILY SEARCH ---
    @staticmethod
    def _extract_search_query(openai_messages: List[Dict[str, str]]) -> str:
        for msg in reversed(openai_messages):
            if msg.get("role") == "user":
                raw = msg.get("content", "")
                raw = re.sub(r"\[Info waktu saat ini:[^\]]+\]", "", raw)
                raw = re.sub(r"\[Petunjuk panjang:[^\]]+\]", "", raw)
                raw = re.sub(r"<@!?\d+>", "", raw)
                # Ambil baris terakhir yang bermakna agar prefix nama pengirim/reply tidak mengotori query
                lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
                candidate = lines[-1] if lines else raw.strip()
                if ": " in candidate and len(candidate.split(": ", 1)[0]) <= 32:
                    candidate = candidate.split(": ", 1)[1]
                return candidate.strip()
        return ""

    @staticmethod
    def _inject_search_context(
        openai_messages: List[Dict[str, str]],
        gemini_contents: List[Dict[str, Any]],
        context_note: str,
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]]]:
        o_msgs = [dict(m) for m in openai_messages]
        injected = False
        for msg in reversed(o_msgs):
            if msg.get("role") == "user":
                msg["content"] = f"{msg.get('content', '')}\n\n{context_note}".strip()
                injected = True
                break
        if not injected:
            o_msgs.append({"role": "user", "content": context_note})

        g_contents = [
            {"role": c.get("role", "user"), "parts": [dict(p) for p in c.get("parts", [])]}
            for c in gemini_contents
        ]
        g_injected = False
        for item in reversed(g_contents):
            if item.get("role") == "user" and item.get("parts"):
                item["parts"][-1]["text"] = f"{item['parts'][-1].get('text', '')}\n\n{context_note}".strip()
                g_injected = True
                break
        if not g_injected:
            g_contents.append({"role": "user", "parts": [{"text": context_note}]})

        return o_msgs, g_contents

    async def ask_with_fallback(
        self,
        openai_messages: List[Dict[str, str]],
        gemini_contents: List[Dict[str, Any]],
        system_instruction: str,
        max_tokens: int = 400,
        use_reasoning: bool = False,
        use_search: bool = False,
        want_image: bool = False,
        strict_image_relevance: bool = True,
        return_media: bool = False,
    ) -> Union[Tuple[str, str, str], Tuple[str, str, str, Optional[Dict[str, str]]]]:
        """
        Mengeksekusi pipeline 3-tier dinamis dengan opsional Tavily/Exa/DDG Web Search
        dan Auto Visual Evidence (0-token image selection).
        """
        eff_openai = openai_messages
        eff_gemini = gemini_contents
        image_meta: Optional[Dict[str, str]] = None

        if use_search or want_image:
            query = self._extract_search_query(openai_messages)
            notes: List[str] = []

            if use_search:
                search_res, image_meta = await self.search_web_with_media(
                    query,
                    want_image=want_image,
                    strict_relevance=strict_image_relevance,
                )
                if search_res:
                    notes.append(
                        f"[Hasil pencarian web terbaru:\n{search_res}\n"
                        "Gunakan informasi di atas untuk menjawab dengan gaya santai Jiromi, jangan copy-paste kaku.]"
                    )
                else:
                    notes.append(
                        "[Catatan sistem: Pencarian internet sedang gagal. Jangan mengarang info/berita terbaru; akui santai kalau tidak tahu.]"
                    )
            elif want_image:
                raw_imgs = await self.search_duckduckgo_images(query)
                filtered = self._select_image_candidates(query, raw_imgs, strict_relevance=strict_image_relevance)
                if filtered:
                    checks = await asyncio.gather(*(self.validate_image_url(c["url"]) for c in filtered))
                    for valid in checks:
                        if valid:
                            image_meta = valid
                            break

            if image_meta is not None:
                notes.append(
                    "[Catatan sistem: Sebuah gambar relevan SUDAH DILAMPIRKAN tepat di bawah jawabanmu. "
                    "JANGAN bilang kamu tidak bisa mengirim/menunjukkan gambar (langsung rujuk saja seperti 'nih tampilannya di bawah'). "
                    "Namun JANGAN mengarang detail visual spesifik dari piksel gambar tersebut; jelaskan informasinya berdasarkan fakta teks saja.]"
                )
            elif want_image:
                notes.append(
                    "[Catatan sistem: Gambar tidak berhasil dilampirkan. "
                    "Jawab lewat deskripsi teks saja dan jangan mengarang seolah ada gambar di bawah.]"
                )

            if notes:
                eff_openai, eff_gemini = self._inject_search_context(openai_messages, gemini_contents, "\n".join(notes))

        if use_reasoning:
            req_timeout = 18
            pipeline = [
                (
                    "Google-Gemini",
                    None,
                    lambda: self.call_gemini_with_fallback(
                        eff_gemini,
                        system_instruction,
                        max_tokens=max_tokens,
                        use_reasoning=True,
                        timeout=req_timeout,
                    ),
                ),
                (
                    "Groq-Secondary",
                    self.groq_fallback_model,
                    lambda: self.call_groq(
                        eff_openai,
                        model=self.groq_fallback_model,
                        max_tokens=max_tokens,
                        use_reasoning=True,
                        timeout=req_timeout,
                    ),
                ),
                (
                    "OpenRouter",
                    self.openrouter_model,
                    lambda: self.call_openrouter(
                        eff_openai,
                        max_tokens=max(max_tokens, 2048),
                        timeout=req_timeout,
                    ),
                ),
            ]
        else:
            pipeline = [
                (
                    "Groq-Primary",
                    self.groq_model,
                    lambda: self.call_groq(
                        eff_openai,
                        model=self.groq_model,
                        max_tokens=max_tokens,
                        use_reasoning=False,
                        timeout=8,
                    ),
                ),
                (
                    "Google-Gemini",
                    None,
                    lambda: self.call_gemini_with_fallback(
                        eff_gemini,
                        system_instruction,
                        max_tokens=max_tokens,
                        use_reasoning=False,
                        timeout=8,
                    ),
                ),
                (
                    "OpenRouter",
                    self.openrouter_model,
                    lambda: self.call_openrouter(
                        eff_openai,
                        max_tokens=max_tokens,
                        timeout=10,
                    ),
                ),
            ]

        last_error = None

        for name, model_key, caller in pipeline:
            # 1. Cek apakah tier dinonaktifkan secara manual lewat DISABLED_TIERS
            if name.lower() in self.disabled_tiers:
                self._log_info("AI_SKIP", f"Tier {name} dinonaktifkan via DISABLED_TIERS, melompati...")
                continue

            # 2. Cek apakah model sedang terkena Circuit Breaker (429/503/UNAVAILABLE)
            if model_key is not None:
                rem = self._is_circuit_open(model_key)
                if rem is not None:
                    self._log_info("AI_SKIP", f"Model {model_key} ({name}) sedang cooldown 429/503 ({rem} detik tersisa), melompati...")
                    continue

            # 3. Jalankan pemanggilan tier
            try:
                self._log_info("AI_DISPATCH", f"Menghubungi penyedia AI: {name}...")
                content, finish_reason = await caller()
                if not content or not content.strip():
                    raise RuntimeError("Penyedia mengembalikan teks kosong.")

                self._log_info("AI_SUCCESS", f"Berhasil dijawab oleh penyedia: {name} (finish: {finish_reason})")
                if return_media:
                    return content.strip(), finish_reason, name, image_meta
                return content.strip(), finish_reason, name

            except Exception as e:
                last_error = e
                if model_key is not None:
                    self._record_circuit_failure(name, model_key, e, "AI_FALLBACK")
                else:
                    self._log_error("AI_FALLBACK", f"Penyedia {name} gagal merespons, mencoba cadangan berikutnya...", error_obj=e)

        raise RuntimeError(f"Semua penyedia AI cadangan gagal merespons. Terakhir: {last_error}")

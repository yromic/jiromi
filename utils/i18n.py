"""Internationalization (i18n) helpers and locale loader for Jiromi."""

from __future__ import annotations

import json
import os
from typing import Any

SUPPORTED_LANGUAGES = ("id", "en")

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOCALES_DIR = os.path.join(_BASE_DIR, "locales")
_LOCALES: dict[str, dict[str, Any]] = {}


def _load_locale_file(lang: str) -> dict[str, Any]:
    path = os.path.join(_LOCALES_DIR, f"{lang}.json")
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, dict) else {}


def load_locales() -> dict[str, dict[str, Any]]:
    """Load all supported locale files into memory."""
    _LOCALES.clear()
    for lang in SUPPORTED_LANGUAGES:
        _LOCALES[lang] = _load_locale_file(lang)
    return _LOCALES


def _lookup(tree: dict[str, Any], key: str) -> Any:
    curr: Any = tree
    for part in key.split("."):
        if not isinstance(curr, dict) or part not in curr:
            return None
        curr = curr[part]
    return curr


def t(lang: str, key: str, **kwargs: Any) -> str:
    """Resolve a dot-notation translation key with safe fallback to 'en' then raw key."""
    if not _LOCALES:
        load_locales()

    normalized = lang if lang in SUPPORTED_LANGUAGES else "en"
    value = _lookup(_LOCALES.get(normalized, {}), key)
    if not isinstance(value, str) and normalized != "en":
        value = _lookup(_LOCALES.get("en", {}), key)
    if not isinstance(value, str):
        return key

    if kwargs:
        try:
            return value.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return value
    return value


def format_duration(minutes: int, lang: str = "id") -> str:
    """Format duration consistently ('3j 20m'/'45m' for 'id', '3h 20m'/'45m' for 'en')."""
    mins = max(0, int(minutes or 0))
    if mins >= 60:
        hours, rem = divmod(mins, 60)
        hour_unit = "j" if lang == "id" else "h"
        return f"{hours}{hour_unit} {rem}m"
    return f"{mins}m"


def detect_guild_language(guild: Any) -> str:
    """Detect initial bot language from a Discord guild's preferred_locale."""
    locale = str(getattr(guild, "preferred_locale", "") or "").lower()
    if locale.startswith("id"):
        return "id"
    return "en"


async def get_context_language(db: Any, guild_id: int | None) -> str:
    """Resolve effective language for a command/event context (DM falls back to 'en')."""
    if guild_id is None:
        return "en"
    if db is not None and hasattr(db, "get_guild_language"):
        lang = await db.get_guild_language(guild_id)
        if lang in SUPPORTED_LANGUAGES:
            return lang
    return "id"

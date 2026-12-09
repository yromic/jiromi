import asyncio
import io
import logging
import os
from functools import lru_cache

import aiohttp
from PIL import Image, ImageDraw, ImageFont

from utils.i18n import format_duration, t

logger = logging.getLogger("jiromi.image_service")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
TEMPLATES_DIR = os.path.join(ASSETS_DIR, "templates")
FONTS_DIR = os.path.join(ASSETS_DIR, "fonts")
ICONS_DIR = os.path.join(ASSETS_DIR, "icons")
BADGES_DIR = os.path.join(ICONS_DIR, "badges")

FONT_FILES = {
    "regular": "PlusJakartaSans-Regular.ttf",
    "medium": "PlusJakartaSans-Medium.ttf",
    "bold": "PlusJakartaSans-Bold.ttf",
}

BADGE_ICON_MAP = {
    "badge_echo_mark": "Icon_Badge_1_Voice.png",
    "badge_sound_sigil": "Icon_Badge_1_Voice.png",
    "badge_voice_order": "Icon_Badge_1_Voice.png",
    "badge_quiet_anchor": "Icon_Badge_1_Voice.png",
    "badge_resonant_path": "Icon_Badge_2_Chat.png",
    "badge_unbroken_seal": "Icon_Badge_3_Streak.png",
    "badge_steady_flame": "Icon_Badge_3_Streak.png",
    "badge_booster": "Icon_Badge_4_Booster.png",
    "badge_common_path": "Icon_Badge_5_Veteran.png",
    "badge_still_here": "Icon_Badge_5_Veteran.png",
}


@lru_cache(maxsize=32)
def get_font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    """Load and cache PlusJakartaSans font by weight and size."""
    filename = FONT_FILES.get(weight, FONT_FILES["regular"])
    path = os.path.join(FONTS_DIR, filename)
    return ImageFont.truetype(path, size)


def truncate_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> str:
    """Truncate text with '...' if its rendered width exceeds max_width."""
    if not text:
        return ""
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "..."
    if draw.textlength(ellipsis, font=font) > max_width:
        return ""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if draw.textlength(text[:mid] + ellipsis, font=font) <= max_width:
            low = mid
        else:
            high = mid - 1
    return text[:low] + ellipsis


def draw_rounded_progress(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    max_w: int,
    h: int,
    radius: int,
    ratio: float,
    fill: str,
) -> None:
    """Draw a rounded rectangle progress bar clamped to [0.0, 1.0]."""
    clamped = max(0.0, min(1.0, float(ratio)))
    fill_w = int(max_w * clamped)
    if fill_w <= 0:
        return
    if fill_w < radius * 2:
        fill_w = min(max_w, radius * 2)
    draw.rounded_rectangle([x, y, x + fill_w, y + h], radius=radius, fill=fill)


def _make_circular_avatar(raw_bytes: bytes | None, size: int) -> Image.Image:
    """Create an anti-aliased circular RGBA avatar, or a dark-gray fallback circle."""
    scale = 4
    hi_size = size * scale
    mask = Image.new("L", (hi_size, hi_size), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.ellipse((0, 0, hi_size - 1, hi_size - 1), fill=255)
    mask = mask.resize((size, size), Image.Resampling.LANCZOS)

    if raw_bytes:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as src:
                avatar = src.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
                out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
                out.paste(avatar, (0, 0), mask)
                return out
        except Exception:
            pass

    fallback = Image.new("RGBA", (size, size), (51, 65, 85, 255))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(fallback, (0, 0), mask)
    return out


async def fetch_avatar_bytes(url: str | None) -> bytes | None:
    """Fetch avatar image bytes via aiohttp with a 5-second timeout."""
    if not url:
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    return await resp.read()
    except Exception:
        return None
    return None


def _resolve_badge_icon_path(badge_id: str) -> str:
    """Resolve badge icon path, preferring official Discord badge PNGs in assets/icons/badges/."""
    specific_path = os.path.join(BADGES_DIR, f"{badge_id}.png")
    if os.path.exists(specific_path):
        return specific_path
    return os.path.join(ICONS_DIR, _resolve_badge_icon(badge_id))


def _resolve_badge_icon(badge_id: str) -> str:
    if badge_id in BADGE_ICON_MAP:
        return BADGE_ICON_MAP[badge_id]
    lower = badge_id.lower()
    if "voice" in lower or "echo" in lower or "sound" in lower or "anchor" in lower:
        return "Icon_Badge_1_Voice.png"
    if "chat" in lower or "resonant" in lower:
        return "Icon_Badge_2_Chat.png"
    if "streak" in lower or "flame" in lower or "unbroken" in lower:
        return "Icon_Badge_3_Streak.png"
    if "boost" in lower:
        return "Icon_Badge_4_Booster.png"
    return "Icon_Badge_5_Veteran.png"


def _render_rank_card_sync(
    avatar_bytes: bytes | None,
    display_name: str,
    username: str,
    rank: int,
    level: int,
    current_xp: int,
    next_xp: int,
    ratio: float,
    chat_count: int,
    voice_hours: int,
    voice_mins: int,
    lang: str = "id",
) -> io.BytesIO:
    template_path = os.path.join(TEMPLATES_DIR, "rank_card.png")
    with Image.open(template_path) as base:
        canvas = base.convert("RGBA")

    avatar = _make_circular_avatar(avatar_bytes, 180)
    canvas.paste(avatar, (40, 60), avatar)

    draw = ImageDraw.Draw(canvas)

    f_name = get_font("bold", 34)
    f_user = get_font("regular", 18)
    f_rank = get_font("bold", 28)
    f_xp = get_font("medium", 16)
    f_stat = get_font("medium", 16)

    draw.text((256, 48), truncate_text(draw, display_name, f_name, 380), font=f_name, fill="#FFFFFF")
    uname = username if username.startswith("@") else f"@{username}"
    draw.text((256, 94), truncate_text(draw, uname, f_user, 380), font=f_user, fill="#94A3B8")

    draw.text((672, 62), f"#{rank}", font=f_rank, fill="#FACC15")
    draw.text((772, 62), f"LVL {level}", font=f_rank, fill="#818CF8")

    draw_rounded_progress(draw, 256, 176, 600, 24, 12, ratio, "#818CF8")

    xp_text = f"{current_xp:,} / {next_xp:,} XP"
    xp_w = draw.textlength(xp_text, font=f_xp)
    draw.text((856 - xp_w, 146), xp_text, font=f_xp, fill="#CBD5E1")

    hour_unit = "j" if lang == "id" else "h"
    voice_dur = f"{voice_hours}{hour_unit} {voice_mins}m"
    chat_text = truncate_text(draw, t(lang, "profile.image.rank_chat", chat_count=chat_count), f_stat, 146)
    voice_text = truncate_text(draw, t(lang, "profile.image.rank_voice", duration=voice_dur), f_stat, 146)
    draw.text((304, 233), chat_text, font=f_stat, fill="#E2E8F0")
    draw.text((530, 233), voice_text, font=f_stat, fill="#E2E8F0")

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def render_rank_card(
    avatar_url: str | None,
    display_name: str,
    username: str,
    rank: int,
    level: int,
    current_xp: int,
    next_xp: int,
    ratio: float,
    chat_count: int,
    voice_hours: int,
    voice_mins: int,
    avatar_bytes: bytes | None = None,
    lang: str = "id",
) -> io.BytesIO | None:
    try:
        if avatar_bytes is None and avatar_url:
            avatar_bytes = await fetch_avatar_bytes(avatar_url)
        return await asyncio.to_thread(
            _render_rank_card_sync,
            avatar_bytes,
            display_name,
            username,
            rank,
            level,
            current_xp,
            next_xp,
            ratio,
            chat_count,
            voice_hours,
            voice_mins,
            lang,
        )
    except Exception as exc:
        logger.error("[IMAGE_ERROR] render_rank_card failed: %s", exc, exc_info=True)
        return None


def _render_profile_bento_sync(
    avatar_bytes: bytes | None,
    display_name: str,
    title_text: str,
    days_joined: int,
    rank: int,
    total_members: int,
    level: int,
    current_xp: int,
    next_xp: int,
    ratio: float,
    voice_hours: int,
    voice_mins: int,
    chat_count: int,
    voice_buddies: list[dict],
    badges: list[str],
    lang: str = "id",
) -> io.BytesIO:
    template_path = os.path.join(TEMPLATES_DIR, "profile_bento.png")
    with Image.open(template_path) as base:
        canvas = base.convert("RGBA")

    avatar = _make_circular_avatar(avatar_bytes, 164)
    canvas.paste(avatar, (42, 42), avatar)

    draw = ImageDraw.Draw(canvas)

    f_name = get_font("bold", 32)
    f_title = get_font("bold", 14)
    f_journey = get_font("regular", 14)
    f_rank = get_font("bold", 24)
    f_xp = get_font("medium", 14)
    f_stat = get_font("medium", 15)

    draw.text((244, 34), truncate_text(draw, display_name, f_name, 320), font=f_name, fill="#FFFFFF")
    draw.text((244, 80), truncate_text(draw, title_text, f_title, 120), font=f_title, fill="#60A5FA")
    draw.text(
        (244, 108),
        truncate_text(draw, t(lang, "profile.image.joined_days", days=days_joined), f_journey, 300),
        font=f_journey,
        fill="#94A3B8",
    )

    rank_str = f"#{rank} / {total_members}" if rank > 0 else f"- / {total_members}"
    draw.text((660, 54), rank_str, font=f_rank, fill="#FACC15")
    draw.text((780, 54), f"LVL {level}", font=f_rank, fill="#818CF8")

    draw_rounded_progress(draw, 244, 166, 616, 22, 11, ratio, "#6366F1")

    xp_text = f"{current_xp:,} / {next_xp:,} XP"
    xp_w = draw.textlength(xp_text, font=f_xp)
    draw.text((860 - xp_w, 142), xp_text, font=f_xp, fill="#CBD5E1")

    hour_unit = "j" if lang == "id" else "h"
    voice_dur = f"{voice_hours}{hour_unit} {voice_mins}m"
    draw.text(
        (260, 215),
        truncate_text(draw, t(lang, "profile.image.bento_voice", duration=voice_dur), f_stat, 266),
        font=f_stat,
        fill="#E2E8F0",
    )
    draw.text(
        (578, 215),
        truncate_text(draw, t(lang, "profile.image.bento_chat", chat_count=chat_count), f_stat, 266),
        font=f_stat,
        fill="#E2E8F0",
    )

    avatar_ys = [330, 384, 438]
    text_ys = [338, 392, 446]
    for idx, buddy in enumerate(voice_buddies[:3]):
        b_avatar = _make_circular_avatar(buddy.get("avatar_bytes"), 36)
        canvas.paste(b_avatar, (56, avatar_ys[idx]), b_avatar)

        b_name = truncate_text(draw, buddy.get("name", "Member"), f_stat, 210)
        draw.text((104, text_ys[idx]), b_name, font=f_stat, fill="#E2E8F0")

        dur_text = buddy.get("duration", "0m")
        dur_w = draw.textlength(dur_text, font=f_stat)
        draw.text((428 - dur_w, text_ys[idx]), dur_text, font=f_stat, fill="#94A3B8")

    badge_xs = [484, 560, 636, 712, 788]
    for idx, badge_id in enumerate(badges[:5]):
        icon_path = _resolve_badge_icon_path(badge_id)
        if os.path.exists(icon_path):
            with Image.open(icon_path) as ic:
                badge_img = ic.convert("RGBA").resize((48, 48), Image.Resampling.LANCZOS)
                canvas.paste(badge_img, (badge_xs[idx], 340), badge_img)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def render_profile_bento(
    avatar_url: str | None,
    display_name: str,
    title_text: str,
    days_joined: int,
    rank: int,
    total_members: int,
    level: int,
    current_xp: int,
    next_xp: int,
    ratio: float,
    voice_hours: int,
    voice_mins: int,
    chat_count: int,
    voice_buddies: list[dict],
    badges: list[str],
    avatar_bytes: bytes | None = None,
    lang: str = "id",
) -> io.BytesIO | None:
    try:
        if avatar_bytes is None and avatar_url:
            avatar_bytes = await fetch_avatar_bytes(avatar_url)

        resolved_buddies = []
        for buddy in voice_buddies[:3]:
            b_copy = dict(buddy)
            if b_copy.get("avatar_bytes") is None and b_copy.get("avatar_url"):
                b_copy["avatar_bytes"] = await fetch_avatar_bytes(b_copy.get("avatar_url"))
            resolved_buddies.append(b_copy)

        return await asyncio.to_thread(
            _render_profile_bento_sync,
            avatar_bytes,
            display_name,
            title_text,
            days_joined,
            rank,
            total_members,
            level,
            current_xp,
            next_xp,
            ratio,
            voice_hours,
            voice_mins,
            chat_count,
            resolved_buddies,
            badges,
            lang,
        )
    except Exception as exc:
        logger.error("[IMAGE_ERROR] render_profile_bento failed: %s", exc, exc_info=True)
        return None


render_profile_card = render_profile_bento


def _render_event_banner_sync(
    variant: str,
    avatar_bytes: bytes | None,
    display_name: str,
    member_count: int,
    lang: str = "id",
) -> io.BytesIO:
    template_map = {
        "welcome": "welcome_banner.png",
        "leave": "leaving_banner.png",
        "boost": "boost_banner.png",
    }
    template_file = template_map.get(variant, "welcome_banner.png")
    template_path = os.path.join(TEMPLATES_DIR, template_file)
    with Image.open(template_path) as base:
        canvas = base.convert("RGBA")

    avatar = _make_circular_avatar(avatar_bytes, 160)
    canvas.paste(avatar, (370, 30), avatar)

    draw = ImageDraw.Draw(canvas)
    f_name = get_font("bold", 34)
    f_sub = get_font("regular", 20)

    name_text = truncate_text(draw, display_name, f_name, 760)
    name_w = draw.textlength(name_text, font=f_name)
    draw.text((450 - name_w / 2, 242), name_text, font=f_name, fill="#FFFFFF")

    if variant == "leave":
        subtext = t(lang, "events.banner.leave", member_count=member_count)
    elif variant == "boost":
        subtext = t(lang, "events.banner.boost", member_count=member_count)
    else:
        subtext = t(lang, "events.banner.welcome", member_count=member_count)

    sub_text = truncate_text(draw, subtext, f_sub, 760)
    sub_w = draw.textlength(sub_text, font=f_sub)
    draw.text((450 - sub_w / 2, 294), sub_text, font=f_sub, fill="#CBD5E1")

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def render_event_banner(
    variant: str,
    avatar_url: str | None,
    display_name: str,
    member_count: int,
    avatar_bytes: bytes | None = None,
    lang: str = "id",
) -> io.BytesIO | None:
    try:
        if avatar_bytes is None and avatar_url:
            avatar_bytes = await fetch_avatar_bytes(avatar_url)
        return await asyncio.to_thread(
            _render_event_banner_sync,
            variant,
            avatar_bytes,
            display_name,
            member_count,
            lang,
        )
    except Exception as exc:
        logger.error("[IMAGE_ERROR] render_event_banner failed: %s", exc, exc_info=True)
        return None


def _draw_weekly_podium_and_rows(canvas: Image.Image, draw: ImageDraw.ImageDraw, entries: list[dict], lang: str = "id") -> None:
    """Shared helper to draw podium #1-#3 and rows #4-#5 for weekly leaderboard and recap."""
    f_p1_name = get_font("bold", 18)
    f_p23_name = get_font("bold", 16)
    f_p_stat = get_font("medium", 14)
    f_row_name = get_font("bold", 16)
    f_row_stat = get_font("regular", 13)
    f_row_xp = get_font("bold", 18)

    def _draw_podium(entry: dict, av_pos: tuple[int, int], av_size: int, cx: int, name_y: int, stat_y: int, name_font, max_w: int, medal_file: str, medal_pos: tuple[int, int]):
        av = _make_circular_avatar(entry.get("avatar_bytes"), av_size)
        canvas.paste(av, av_pos, av)
        nm = truncate_text(draw, entry.get("name", "Member"), name_font, max_w)
        nm_w = draw.textlength(nm, font=name_font)
        draw.text((cx - nm_w / 2, name_y), nm, font=name_font, fill="#FFFFFF")

        dur = format_duration(entry.get("voice_mins", 0), lang)
        st = truncate_text(draw, t(lang, "weekly.image.podium_stat", duration=dur, xp=entry.get("xp", 0)), f_p_stat, max_w)
        st_w = draw.textlength(st, font=f_p_stat)
        draw.text((cx - st_w / 2, stat_y), st, font=f_p_stat, fill="#CBD5E1")

        medal_path = os.path.join(ICONS_DIR, medal_file)
        if os.path.exists(medal_path):
            with Image.open(medal_path) as md:
                md_img = md.convert("RGBA")
                canvas.paste(md_img, medal_pos, md_img)

    if len(entries) >= 1:
        _draw_podium(entries[0], (402, 156), 96, 450, 266, 290, f_p1_name, 212, "Icon_Medal_1_Gold.png", (430, 348))
    if len(entries) >= 2:
        _draw_podium(entries[1], (171, 186), 78, 210, 278, 302, f_p23_name, 172, "Icon_Medal_2_Silver.png", (193, 348))
    if len(entries) >= 3:
        _draw_podium(entries[2], (651, 186), 78, 690, 278, 302, f_p23_name, 172, "Icon_Medal_3_Bronze.png", (673, 348))

    row_configs = [
        (459, 461, 487, 471),
        (545, 547, 573, 557),
    ]
    for idx, entry in enumerate(entries[3:5]):
        av_y, nm_y, st_y, xp_y = row_configs[idx]
        av = _make_circular_avatar(entry.get("avatar_bytes"), 48)
        canvas.paste(av, (104, av_y), av)

        nm = truncate_text(draw, entry.get("name", "Member"), f_row_name, 260)
        draw.text((170, nm_y), nm, font=f_row_name, fill="#FFFFFF")

        dur = format_duration(entry.get("voice_mins", 0), lang)
        st = t(lang, "weekly.image.row_stat", duration=dur, chat_xp=entry.get("chat_xp", 0))
        draw.text((170, st_y), st, font=f_row_stat, fill="#94A3B8")

        xp_str = f"{entry.get('xp', 0):,} XP"
        xp_w = draw.textlength(xp_str, font=f_row_xp)
        draw.text((844 - xp_w, xp_y), xp_str, font=f_row_xp, fill="#CBD5E1")


def _render_weekly_leaderboard_sync(
    total_voice_mins: int,
    total_chat_xp: int,
    global_rank: int,
    entries: list[dict],
    lang: str = "id",
) -> io.BytesIO:
    template_path = os.path.join(TEMPLATES_DIR, "weekly_leaderboard.png")
    with Image.open(template_path) as base:
        canvas = base.convert("RGBA")

    draw = ImageDraw.Draw(canvas)
    f_hdr = get_font("bold", 16)

    voice_dur = format_duration(total_voice_mins, lang)
    draw.text((50, 89), truncate_text(draw, t(lang, "weekly.image.voice_header", duration=voice_dur), f_hdr, 236), font=f_hdr, fill="#FFFFFF")
    draw.text((332, 89), truncate_text(draw, t(lang, "weekly.image.chat_header", chat_xp=total_chat_xp), f_hdr, 236), font=f_hdr, fill="#FFFFFF")
    rank_label = f"#{global_rank}" if global_rank > 0 else "-"
    draw.text((614, 89), truncate_text(draw, rank_label, f_hdr, 236), font=f_hdr, fill="#FFFFFF")

    _draw_weekly_podium_and_rows(canvas, draw, entries, lang=lang)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def render_weekly_leaderboard(
    total_voice_mins: int,
    total_chat_xp: int,
    global_rank: int,
    entries: list[dict],
    lang: str = "id",
) -> io.BytesIO | None:
    try:
        resolved = []
        for entry in entries[:5]:
            e_copy = dict(entry)
            if e_copy.get("avatar_bytes") is None and e_copy.get("avatar_url"):
                e_copy["avatar_bytes"] = await fetch_avatar_bytes(e_copy.get("avatar_url"))
            resolved.append(e_copy)

        return await asyncio.to_thread(
            _render_weekly_leaderboard_sync,
            total_voice_mins,
            total_chat_xp,
            global_rank,
            resolved,
            lang,
        )
    except Exception as exc:
        logger.error("[IMAGE_ERROR] render_weekly_leaderboard failed: %s", exc, exc_info=True)
        return None


def _render_weekly_recap_sync(
    week_period: str,
    server_rank: int,
    total_active_servers: int,
    entries: list[dict],
    lang: str = "id",
) -> io.BytesIO:
    template_path = os.path.join(TEMPLATES_DIR, "weekly_recap.png")
    with Image.open(template_path) as base:
        canvas = base.convert("RGBA")

    draw = ImageDraw.Draw(canvas)
    f_hdr = get_font("bold", 14)

    period_text = truncate_text(draw, str(week_period), f_hdr, 100)
    period_w = draw.textlength(period_text, font=f_hdr)
    draw.text((306 - period_w / 2, 32), period_text, font=f_hdr, fill="#FFFFFF")

    rank_str = f"#{server_rank}" if server_rank > 0 else "-"
    summary_raw = t(lang, "weekly.image.recap_summary", rank=rank_str, total=total_active_servers)
    summary_text = truncate_text(draw, summary_raw, f_hdr, 320)
    summary_w = draw.textlength(summary_text, font=f_hdr)
    draw.text((694 - summary_w / 2, 34), summary_text, font=f_hdr, fill="#F5D0FE")

    _draw_weekly_podium_and_rows(canvas, draw, entries, lang=lang)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def render_weekly_recap(
    week_period: str,
    server_rank: int,
    total_active_servers: int,
    entries: list[dict],
    lang: str = "id",
) -> io.BytesIO | None:
    try:
        resolved = []
        for entry in entries[:5]:
            e_copy = dict(entry)
            if e_copy.get("avatar_bytes") is None and e_copy.get("avatar_url"):
                e_copy["avatar_bytes"] = await fetch_avatar_bytes(e_copy.get("avatar_url"))
            resolved.append(e_copy)

        return await asyncio.to_thread(
            _render_weekly_recap_sync,
            week_period,
            server_rank,
            total_active_servers,
            resolved,
            lang,
        )
    except Exception as exc:
        logger.error("[IMAGE_ERROR] render_weekly_recap failed: %s", exc, exc_info=True)
        return None

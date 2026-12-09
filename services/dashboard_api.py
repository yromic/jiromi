"""Dashboard REST API and HTTP health-check server on port 8080."""

from __future__ import annotations

import hmac
import os
import re
import time
from typing import Any

import discord
from aiohttp import web

from services.image_service import render_event_banner, render_weekly_recap
from utils.i18n import SUPPORTED_LANGUAGES

EVENT_TYPES = ("welcome", "leave", "boost", "ban")
BANNER_EVENT_TYPES = ("welcome", "leave", "boost")
ANNOUNCEMENT_MODES = ("quiet", "balanced", "loud")
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
TEST_COOLDOWN_SECONDS = 10.0


@web.middleware
async def auth_middleware(request: web.Request, handler):
    """Enforce Bearer token auth on /api/ routes; leave health endpoints open."""
    if not request.path.startswith("/api/"):
        return await handler(request)

    secret = os.getenv("DASHBOARD_API_SECRET", "").strip()
    if not secret:
        return web.json_response(
            {"error": "Dashboard API secret not configured"},
            status=503,
        )

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return web.json_response({"error": "Unauthorized"}, status=401)

    token = auth_header[7:].strip()
    if not token or not hmac.compare_digest(token, secret):
        return web.json_response({"error": "Unauthorized"}, status=401)

    return await handler(request)


def _format_event_config(row: Any) -> dict[str, Any]:
    if not row:
        return {
            "enabled": False,
            "channel_id": None,
            "message_text": None,
            "use_embed": False,
            "embed_title": None,
            "embed_description": None,
            "embed_color": None,
            "image_url": None,
        }
    color_int = row["embed_color"] or 0
    return {
        "enabled": bool(row["is_enabled"]),
        "channel_id": str(row["channel_id"]) if row["channel_id"] else None,
        "message_text": row["message_text"],
        "use_embed": bool(row["use_embed"]),
        "embed_title": row["embed_title"],
        "embed_description": row["embed_description"],
        "embed_color": f"#{color_int:06X}" if color_int else None,
        "image_url": row["image_url"],
    }


def _format_weekly_config(row: Any) -> dict[str, Any]:
    if not row:
        return {"enabled": False, "channel_id": None}
    return {
        "enabled": bool(row["is_enabled"]),
        "channel_id": str(row["recap_channel_id"]) if row["recap_channel_id"] else None,
    }


def _parse_guild_id(raw_id: str) -> int | None:
    try:
        return int(raw_id)
    except (TypeError, ValueError):
        return None


def create_dashboard_app(bot: Any) -> web.Application:
    """Create the aiohttp Application with health routes and /api/ MVP endpoints."""
    app = web.Application(middlewares=[auth_middleware])
    app["bot"] = bot
    test_cooldowns: dict[int, float] = {}

    async def handle_root(_request: web.Request) -> web.Response:
        return web.Response(
            text=(
                "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
                "<title>Jiromi Status</title></head><body>"
                "<h1>Jiromi Discord Bot</h1><p>Online</p>"
                "</body></html>"
            ),
            content_type="text/html",
        )

    async def handle_live(_request: web.Request) -> web.Response:
        return web.Response(text="ok\n", content_type="text/plain")

    async def handle_health(request: web.Request) -> web.Response:
        b = request.app["bot"]
        ready = b.health_ready.is_set() if hasattr(b, "health_ready") else True
        closed = b.is_closed() if hasattr(b, "is_closed") else False
        healthy = bool(ready and not closed)
        status = 200 if healthy else 503
        body = "ready\n" if healthy else "starting\n"
        return web.Response(text=body, status=status, content_type="text/plain")

    async def post_mutual_guilds(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        guild_ids = payload.get("guild_ids")
        if not isinstance(guild_ids, list):
            return web.json_response({"error": "guild_ids must be a list"}, status=400)

        requested = {str(gid) for gid in guild_ids}
        mutual = []
        for g in request.app["bot"].guilds:
            if str(g.id) in requested:
                mutual.append({
                    "id": str(g.id),
                    "name": g.name,
                    "icon_url": g.icon.url if getattr(g, "icon", None) else None,
                    "member_count": g.member_count or 0,
                })
        return web.json_response({"guilds": mutual})

    async def get_guild_channels(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        guild = request.app["bot"].get_guild(gid)
        if guild is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        channels = []
        for ch in sorted(guild.text_channels, key=lambda c: c.position):
            channels.append({
                "id": str(ch.id),
                "name": ch.name,
                "category_name": ch.category.name if ch.category else None,
                "position": ch.position,
            })
        return web.json_response({"channels": channels})

    async def get_guild_config(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        b = request.app["bot"]
        if b.get_guild(gid) is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        events = {}
        for et in EVENT_TYPES:
            row = await b.db.get_event_config(gid, et)
            events[et] = _format_event_config(row)

        weekly_row = await b.db.get_weekly_config(gid)
        lang = await b.db.get_guild_language(gid) if hasattr(b.db, "get_guild_language") else "id"
        return web.json_response({
            "language": lang,
            "events": events,
            "weekly": _format_weekly_config(weekly_row),
        })

    async def get_guild_language(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        b = request.app["bot"]
        if b.get_guild(gid) is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        lang = await b.db.get_guild_language(gid)
        return web.json_response({"language": lang})

    async def put_guild_language(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        b = request.app["bot"]
        if b.get_guild(gid) is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "JSON body must be an object"}, status=400)

        language = payload.get("language")
        if not isinstance(language, str) or language not in SUPPORTED_LANGUAGES:
            return web.json_response({"error": "language must be 'id' or 'en'"}, status=400)

        await b.db.set_guild_language(gid, language)
        return web.json_response({"language": language})

    async def put_event_config(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        event_type = request.match_info["event_type"]
        if event_type not in EVENT_TYPES:
            return web.json_response({"error": "Invalid event_type"}, status=400)

        b = request.app["bot"]
        guild = b.get_guild(gid)
        if guild is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "JSON body must be an object"}, status=400)

        values: dict[str, Any] = {}

        if "channel_id" in payload:
            raw_cid = payload["channel_id"]
            if raw_cid is None or raw_cid == "":
                values["channel_id"] = None
            else:
                try:
                    cid = int(raw_cid)
                except (TypeError, ValueError):
                    return web.json_response({"error": "Invalid channel_id"}, status=400)
                if guild.get_channel(cid) is None:
                    return web.json_response({"error": "Channel not found in guild"}, status=400)
                values["channel_id"] = cid

        if "enabled" in payload:
            if not isinstance(payload["enabled"], bool):
                return web.json_response({"error": "enabled must be a boolean"}, status=400)
            values["is_enabled"] = int(payload["enabled"])

        if "use_embed" in payload:
            if not isinstance(payload["use_embed"], bool):
                return web.json_response({"error": "use_embed must be a boolean"}, status=400)
            values["use_embed"] = int(payload["use_embed"])

        for field, max_len in (
            ("message_text", 2000),
            ("embed_title", 256),
            ("embed_description", 4096),
        ):
            if field in payload:
                val = payload[field]
                if val is not None:
                    if not isinstance(val, str):
                        return web.json_response({"error": f"{field} must be a string"}, status=400)
                    if len(val) > max_len:
                        return web.json_response({"error": f"{field} exceeds {max_len} characters"}, status=400)
                values[field] = val

        if "embed_color" in payload:
            raw_color = payload["embed_color"]
            if raw_color is None or raw_color == "":
                values["embed_color"] = 0
            else:
                if not isinstance(raw_color, str) or not HEX_COLOR_RE.match(raw_color.strip()):
                    return web.json_response({"error": "embed_color must be #RRGGBB"}, status=400)
                values["embed_color"] = int(raw_color.strip()[1:], 16)

        if "image_url" in payload:
            raw_url = payload["image_url"]
            if raw_url is None or raw_url == "":
                values["image_url"] = None
            else:
                if not isinstance(raw_url, str) or len(raw_url) > 2000 or not raw_url.startswith(("http://", "https://")):
                    return web.json_response({"error": "image_url must be http/https URL <= 2000 chars"}, status=400)
                values["image_url"] = raw_url

        if values:
            await b.db.update_event_config(gid, event_type, values)

        updated = await b.db.get_event_config(gid, event_type)
        return web.json_response({"event": _format_event_config(updated)})

    async def put_weekly_config(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        b = request.app["bot"]
        guild = b.get_guild(gid)
        if guild is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "JSON body must be an object"}, status=400)

        recap_channel_id = None
        is_enabled = None

        if "channel_id" in payload:
            raw_cid = payload["channel_id"]
            if raw_cid is not None and raw_cid != "":
                try:
                    cid = int(raw_cid)
                except (TypeError, ValueError):
                    return web.json_response({"error": "Invalid channel_id"}, status=400)
                if guild.get_channel(cid) is None:
                    return web.json_response({"error": "Channel not found in guild"}, status=400)
                recap_channel_id = cid

        if "enabled" in payload:
            if not isinstance(payload["enabled"], bool):
                return web.json_response({"error": "enabled must be a boolean"}, status=400)
            is_enabled = int(payload["enabled"])

        await b.db.set_weekly_config(
            gid,
            recap_channel_id=recap_channel_id,
            is_enabled=is_enabled,
        )
        updated = await b.db.get_weekly_config(gid)
        return web.json_response({"weekly": _format_weekly_config(updated)})

    async def get_guild_overview(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        b = request.app["bot"]
        guild = b.get_guild(gid)
        if guild is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        all_time_row = await b.db.fetch_one(
            """SELECT COUNT(*) AS total_members, COALESCE(SUM(xp), 0) AS total_xp,
                      COALESCE(SUM(total_voice_mins), 0) AS total_voice_mins,
                      COALESCE(SUM(total_chat_events), 0) AS total_chat_events
               FROM users WHERE guild_id = ?""",
            (gid,),
        )
        week = b.db.get_current_week_key()
        weekly_totals = await b.db.fetch_one(
            """SELECT COALESCE(SUM(weekly_voice_mins), 0) AS voice,
                      COALESCE(SUM(weekly_chat_xp), 0) AS chat,
                      COALESCE(SUM(weekly_xp), 0) AS xp
               FROM weekly_stats WHERE guild_id = ? AND week_key = ?""",
            (gid, week),
        )
        top_rows = await b.db.fetch_all(
            """SELECT user_id, weekly_voice_mins, weekly_chat_xp, weekly_xp
               FROM weekly_stats WHERE guild_id = ? AND week_key = ?
               ORDER BY weekly_voice_mins DESC, weekly_xp DESC, user_id ASC LIMIT 5""",
            (gid, week),
        )
        global_rank, total_active = await b.db.get_guild_weekly_rank(gid, week)
        last_recap_row = await b.db.fetch_one(
            """SELECT week_key, status, last_error, posted_at, claimed_at
               FROM weekly_recap_deliveries WHERE guild_id = ?
               ORDER BY COALESCE(posted_at, claimed_at) DESC LIMIT 1""",
            (gid,),
        )

        top_members = []
        for r in top_rows or []:
            m = guild.get_member(r["user_id"])
            top_members.append({
                "user_id": str(r["user_id"]),
                "display_name": m.display_name if m else f"User-{r['user_id']}",
                "avatar_url": m.display_avatar.url if (m and getattr(m, "display_avatar", None)) else None,
                "weekly_voice_mins": r["weekly_voice_mins"],
                "weekly_chat_xp": r["weekly_chat_xp"],
                "weekly_xp": r["weekly_xp"],
            })

        last_recap = None
        if last_recap_row:
            last_recap = {
                "week_key": last_recap_row["week_key"],
                "status": last_recap_row["status"],
                "last_error": last_recap_row["last_error"],
                "posted_at": last_recap_row["posted_at"],
                "claimed_at": last_recap_row["claimed_at"],
            }

        return web.json_response({
            "all_time": {
                "total_members": all_time_row["total_members"] if all_time_row else 0,
                "total_xp": all_time_row["total_xp"] if all_time_row else 0,
                "total_voice_mins": all_time_row["total_voice_mins"] if all_time_row else 0,
                "total_chat_events": all_time_row["total_chat_events"] if all_time_row else 0,
            },
            "weekly": {
                "week_key": week,
                "total_voice_mins": weekly_totals["voice"] if weekly_totals else 0,
                "total_chat_xp": weekly_totals["chat"] if weekly_totals else 0,
                "total_xp": weekly_totals["xp"] if weekly_totals else 0,
                "global_rank": global_rank,
                "total_active_servers": total_active,
                "top_members": top_members,
            },
            "last_recap": last_recap,
        })

    async def get_guild_roles(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        guild = request.app["bot"].get_guild(gid)
        if guild is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        bot_top_role = guild.me.top_role if getattr(guild, "me", None) else None
        roles = []
        for role in sorted(guild.roles, key=lambda r: r.position, reverse=True):
            if getattr(role, "is_default", lambda: False)() or role.id == guild.id:
                continue
            if getattr(role, "managed", False):
                continue
            manageable = bool(bot_top_role is not None and role.position < bot_top_role.position)
            color_val = role.color.value if getattr(role, "color", None) else 0
            roles.append({
                "id": str(role.id),
                "name": role.name,
                "color": f"#{color_val:06X}",
                "position": role.position,
                "manageable": manageable,
            })
        return web.json_response({"roles": roles})

    async def get_preview_banner(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        event_type = request.match_info["event_type"]
        if event_type not in BANNER_EVENT_TYPES:
            return web.json_response({"error": "Invalid event_type for banner preview"}, status=400)

        b = request.app["bot"]
        guild = b.get_guild(gid)
        if guild is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        fallback_name = getattr(b.user, "display_name", None) or getattr(b.user, "name", None) or guild.name
        fallback_avatar = b.user.display_avatar.url if getattr(getattr(b, "user", None), "display_avatar", None) else None

        name = request.query.get("name") or fallback_name
        avatar = request.query.get("avatar") or fallback_avatar
        q_lang = request.query.get("lang")
        lang = q_lang if q_lang in SUPPORTED_LANGUAGES else (
            await b.db.get_guild_language(gid) if hasattr(b.db, "get_guild_language") else "id"
        )

        buf = await render_event_banner(
            variant=event_type,
            avatar_url=avatar,
            display_name=name,
            member_count=guild.member_count or 0,
            lang=lang,
        )
        if buf is None:
            return web.json_response({"error": "Failed to render banner preview"}, status=500)
        return web.Response(
            body=buf.getvalue(),
            content_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    async def get_preview_weekly_recap(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        b = request.app["bot"]
        guild = b.get_guild(gid)
        if guild is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        week = b.db.get_current_week_key()
        rows = await b.db.fetch_all(
            """SELECT user_id, weekly_voice_mins, weekly_xp FROM weekly_stats
               WHERE guild_id = ? AND week_key = ? ORDER BY weekly_voice_mins DESC LIMIT 5""",
            (gid, week),
        )
        rank, total = await b.db.get_guild_weekly_rank(gid, week)
        entries = []
        for row in rows or []:
            m = guild.get_member(row["user_id"])
            entries.append({
                "name": m.display_name if m else f"User-{row['user_id']}",
                "avatar_url": m.display_avatar.url if (m and getattr(m, "display_avatar", None)) else None,
                "voice_mins": row["weekly_voice_mins"],
                "chat_xp": 0,
                "xp": row["weekly_xp"],
            })

        q_lang = request.query.get("lang")
        lang = q_lang if q_lang in SUPPORTED_LANGUAGES else (
            await b.db.get_guild_language(gid) if hasattr(b.db, "get_guild_language") else "id"
        )

        buf = await render_weekly_recap(
            week_period=week,
            server_rank=rank,
            total_active_servers=total,
            entries=entries,
            lang=lang,
        )
        if buf is None:
            return web.json_response({"error": "Failed to render weekly recap preview"}, status=500)
        return web.Response(
            body=buf.getvalue(),
            content_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    async def post_test_event(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        event_type = request.match_info["event_type"]
        if event_type not in EVENT_TYPES:
            return web.json_response({"error": "Invalid event_type"}, status=400)

        b = request.app["bot"]
        guild = b.get_guild(gid)
        if guild is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        now = time.monotonic()
        last_sent = test_cooldowns.get(gid, 0.0)
        if now - last_sent < TEST_COOLDOWN_SECONDS:
            return web.json_response(
                {"error": "Tunggu beberapa detik sebelum mengirim tes lagi."},
                status=429,
            )

        body = {}
        if request.can_read_body:
            try:
                raw_text = await request.text()
                if raw_text.strip():
                    body = await request.json()
            except Exception:
                return web.json_response({"error": "Invalid JSON body"}, status=400)

        config = await b.db.get_event_config(gid, event_type)
        if not config or not config["channel_id"]:
            return web.json_response({"error": "Event channel is not configured"}, status=400)

        channel = guild.get_channel(config["channel_id"])
        if channel is None:
            return web.json_response({"error": "Configured channel not found in guild"}, status=400)

        perms = channel.permissions_for(guild.me)
        if not perms.send_messages:
            return web.json_response({"error": "Bot lacks send_messages permission in channel"}, status=400)

        member = None
        if isinstance(body, dict) and body.get("user_id"):
            try:
                member = guild.get_member(int(body["user_id"]))
            except (TypeError, ValueError):
                return web.json_response({"error": "Invalid user_id"}, status=400)
        if member is None:
            member = guild.me

        cog = b.get_cog("ServerEvents")
        if cog is None:
            return web.json_response({"error": "ServerEvents cog is not loaded"}, status=503)

        content, embed, file_attachment = await cog._prepare_event_delivery(guild, member, event_type, config)
        send_kwargs: dict[str, Any] = {"content": content or None}
        if embed is not None:
            send_kwargs["embed"] = embed
        if file_attachment is not None:
            send_kwargs["file"] = file_attachment

        await channel.send(**send_kwargs)
        test_cooldowns[gid] = now
        return web.json_response({"ok": True, "channel_name": channel.name})

    async def _build_leveling_response(b: Any, gid: int) -> dict[str, Any]:
        cfg = await b.db.get_guild_config(gid)
        reward_rows = await b.db.fetch_all(
            "SELECT level_required, role_id FROM rewards WHERE guild_id = ? ORDER BY level_required ASC",
            (gid,),
        )
        filter_rows = await b.db.get_filters(gid)

        filters = {
            "channel_allow": [],
            "channel_exclude": [],
            "role_allow": [],
            "role_exclude": [],
        }
        for f in filter_rows or []:
            key = f"{f['type']}_{f['category']}"
            if key in filters:
                filters[key].append(str(f["target_id"]))

        return {
            "config": {
                "voice_xp_val": cfg["voice_xp_val"] if cfg else 10,
                "chat_xp_val": cfg["chat_xp_val"] if cfg else 5,
                "min_members_voice": cfg["min_members_voice"] if cfg else 2,
                "announce_channel_id": str(cfg["announce_channel_id"]) if (cfg and cfg["announce_channel_id"]) else None,
                "announcement_mode": cfg["announcement_mode"] if cfg else "balanced",
            },
            "rewards": [{"level": r["level_required"], "role_id": str(r["role_id"])} for r in (reward_rows or [])],
            "filters": filters,
        }

    async def get_leveling(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        b = request.app["bot"]
        if b.get_guild(gid) is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        data = await _build_leveling_response(b, gid)
        return web.json_response(data)

    async def put_leveling(request: web.Request) -> web.Response:
        gid = _parse_guild_id(request.match_info["guild_id"])
        if gid is None:
            return web.json_response({"error": "Invalid guild_id"}, status=400)

        b = request.app["bot"]
        guild = b.get_guild(gid)
        if guild is None:
            return web.json_response({"error": "Guild not found"}, status=404)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "JSON body must be an object"}, status=400)

        if "config" in payload:
            cfg_in = payload["config"]
            if not isinstance(cfg_in, dict):
                return web.json_response({"error": "config must be an object"}, status=400)
            current_cfg = await b.db.get_guild_config(gid)
            voice_xp = cfg_in.get("voice_xp_val", current_cfg["voice_xp_val"] if current_cfg else 10)
            chat_xp = cfg_in.get("chat_xp_val", current_cfg["chat_xp_val"] if current_cfg else 5)
            min_voice = cfg_in.get("min_members_voice", current_cfg["min_members_voice"] if current_cfg else 2)
            mode = cfg_in.get("announcement_mode", current_cfg["announcement_mode"] if current_cfg else "balanced")

            if not isinstance(voice_xp, int) or voice_xp < 0 or voice_xp > 10000:
                return web.json_response({"error": "Invalid voice_xp_val"}, status=400)
            if not isinstance(chat_xp, int) or chat_xp < 0 or chat_xp > 10000:
                return web.json_response({"error": "Invalid chat_xp_val"}, status=400)
            if not isinstance(min_voice, int) or min_voice < 1 or min_voice > 99:
                return web.json_response({"error": "Invalid min_members_voice"}, status=400)
            if mode not in ANNOUNCEMENT_MODES:
                return web.json_response({"error": "Invalid announcement_mode"}, status=400)

            announce_cid = current_cfg["announce_channel_id"] if current_cfg else None
            if "announce_channel_id" in cfg_in:
                raw_ac = cfg_in["announce_channel_id"]
                if raw_ac is None or raw_ac == "":
                    announce_cid = None
                else:
                    try:
                        ac_int = int(raw_ac)
                    except (TypeError, ValueError):
                        return web.json_response({"error": "Invalid announce_channel_id"}, status=400)
                    if guild.get_channel(ac_int) is None:
                        return web.json_response({"error": "announce_channel_id not found in guild"}, status=400)
                    announce_cid = ac_int

            await b.db.execute("INSERT OR IGNORE INTO guild_config (guild_id) VALUES (?)", (gid,))
            await b.db.execute(
                """UPDATE guild_config
                   SET voice_xp_val = ?, chat_xp_val = ?, min_members_voice = ?,
                       announce_channel_id = ?, announcement_mode = ?
                   WHERE guild_id = ?""",
                (voice_xp, chat_xp, min_voice, announce_cid, mode, gid),
            )

        if "rewards" in payload:
            rewards_in = payload["rewards"]
            if not isinstance(rewards_in, list):
                return web.json_response({"error": "rewards must be a list"}, status=400)
            validated_rewards = []
            for item in rewards_in:
                if not isinstance(item, dict):
                    return web.json_response({"error": "Each reward must be an object"}, status=400)
                lvl = item.get("level")
                raw_rid = item.get("role_id")
                if not isinstance(lvl, int) or lvl < 1:
                    return web.json_response({"error": "Reward level must be >= 1"}, status=400)
                try:
                    rid = int(raw_rid)
                except (TypeError, ValueError):
                    return web.json_response({"error": "Invalid reward role_id"}, status=400)
                role_obj = guild.get_role(rid)
                if role_obj is None or rid == guild.id:
                    return web.json_response({"error": "Reward role not found or is @everyone"}, status=400)
                validated_rewards.append((lvl, rid))

            await b.db.execute("DELETE FROM rewards WHERE guild_id = ?", (gid,))
            for lvl, rid in validated_rewards:
                await b.db.add_reward(gid, lvl, rid)

        if "filters" in payload:
            filters_in = payload["filters"]
            if not isinstance(filters_in, dict):
                return web.json_response({"error": "filters must be an object"}, status=400)
            validated_filters = []
            for key, (f_type, category) in (
                ("channel_allow", ("channel", "allow")),
                ("channel_exclude", ("channel", "exclude")),
                ("role_allow", ("role", "allow")),
                ("role_exclude", ("role", "exclude")),
            ):
                ids = filters_in.get(key, [])
                if not isinstance(ids, list):
                    return web.json_response({"error": f"{key} must be a list"}, status=400)
                for raw_tid in ids:
                    try:
                        tid = int(raw_tid)
                    except (TypeError, ValueError):
                        return web.json_response({"error": f"Invalid ID in {key}"}, status=400)
                    if f_type == "channel" and guild.get_channel(tid) is None:
                        return web.json_response({"error": f"Channel {tid} not found in guild"}, status=400)
                    if f_type == "role" and (guild.get_role(tid) is None or tid == guild.id):
                        return web.json_response({"error": f"Role {tid} not found or is @everyone"}, status=400)
                    validated_filters.append((tid, f_type, category))

            await b.db.execute("DELETE FROM filters WHERE guild_id = ?", (gid,))
            for tid, f_type, category in validated_filters:
                await b.db.add_filter(gid, tid, f_type, category)

        # Auto-refresh caches (equivalent to /xp refresh_cache)
        if hasattr(b.db, "_config_cache"):
            b.db._config_cache.clear()
        if hasattr(b.db, "_filter_cache"):
            b.db._filter_cache.clear()
        admin_cog = b.get_cog("AdminConfig")
        if admin_cog is not None:
            if hasattr(admin_cog, "failed_roles_cache"):
                admin_cog.failed_roles_cache.clear()
            if hasattr(admin_cog, "reward_roles_cache"):
                admin_cog.reward_roles_cache.clear()

        data = await _build_leveling_response(b, gid)
        return web.json_response(data)

    app.router.add_get("/", handle_root)
    app.router.add_get("/live", handle_live)
    app.router.add_get("/health", handle_health)
    app.router.add_post("/api/guilds/mutual", post_mutual_guilds)
    app.router.add_get("/api/guilds/{guild_id}/channels", get_guild_channels)
    app.router.add_get("/api/guilds/{guild_id}/config", get_guild_config)
    app.router.add_get("/api/guilds/{guild_id}/language", get_guild_language)
    app.router.add_put("/api/guilds/{guild_id}/language", put_guild_language)
    app.router.add_put("/api/guilds/{guild_id}/events/{event_type}", put_event_config)
    app.router.add_put("/api/guilds/{guild_id}/weekly", put_weekly_config)
    app.router.add_get("/api/guilds/{guild_id}/overview", get_guild_overview)
    app.router.add_get("/api/guilds/{guild_id}/roles", get_guild_roles)
    app.router.add_get("/api/guilds/{guild_id}/preview/banner/{event_type}", get_preview_banner)
    app.router.add_get("/api/guilds/{guild_id}/preview/weekly-recap", get_preview_weekly_recap)
    app.router.add_post("/api/guilds/{guild_id}/events/{event_type}/test", post_test_event)
    app.router.add_get("/api/guilds/{guild_id}/leveling", get_leveling)
    app.router.add_put("/api/guilds/{guild_id}/leveling", put_leveling)
    return app


class DashboardHTTPServer:
    """Async aiohttp HTTP server for health checks and Dashboard REST API."""

    def __init__(self, bot: Any):
        self.bot = bot
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        port_raw = os.getenv("PORT")
        if not port_raw:
            return
        port = int(port_raw)
        app = create_dashboard_app(self.bot)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", port)
        await site.start()
        print(f"[HEALTH] HTTP server listening on 0.0.0.0:{port}")

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            print("[HEALTH] HTTP server stopped")

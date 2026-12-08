"""Dashboard REST API and HTTP health-check server on port 8080."""

from __future__ import annotations

import hmac
import os
import re
from typing import Any

import discord
from aiohttp import web

EVENT_TYPES = ("welcome", "leave", "boost", "ban")
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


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
        status = 200 if ready else 503
        body = "ready\n" if ready else "starting\n"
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
        return web.json_response({
            "events": events,
            "weekly": _format_weekly_config(weekly_row),
        })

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

    app.router.add_get("/", handle_root)
    app.router.add_get("/live", handle_live)
    app.router.add_get("/health", handle_health)
    app.router.add_post("/api/guilds/mutual", post_mutual_guilds)
    app.router.add_get("/api/guilds/{guild_id}/channels", get_guild_channels)
    app.router.add_get("/api/guilds/{guild_id}/config", get_guild_config)
    app.router.add_put("/api/guilds/{guild_id}/events/{event_type}", put_event_config)
    app.router.add_put("/api/guilds/{guild_id}/weekly", put_weekly_config)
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

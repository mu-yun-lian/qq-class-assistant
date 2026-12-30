"""本地 Web 面板：总览、事项详情、人工决策（去/不去）。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT / "templates" / "index.html"

MODE_LABELS = {"online": "线上", "offline": "线下", "hybrid": "线上+线下", "unknown": "待确认"}


def _serialize_item(service, item: dict, detail: bool = False) -> dict:
    now = datetime.now(service.tz)
    out = dict(item)
    out["kind_label"] = service_kind_label(item["kind"])
    out["mode_label"] = MODE_LABELS.get(item.get("mode") or "unknown", "待确认")
    out["deadline_display"] = None
    out["hours_left"] = None
    out["overdue"] = False
    if item.get("deadline"):
        try:
            dl = datetime.fromisoformat(item["deadline"])
            if dl.tzinfo is None:
                dl = dl.replace(tzinfo=service.tz)
            out["deadline_display"] = dl.strftime("%m月%d日 %H:%M")
            hours = (dl - now).total_seconds() / 3600.0
            out["hours_left"] = round(hours, 2)
            out["overdue"] = hours < 0
        except ValueError:
            out["deadline_display"] = str(item.get("deadline"))
    if detail or item.get("status") == "auto_planned":
        actions = service.store.actions_for_item(item["id"])
        out["actions"] = actions
        out["last_action"] = actions[0] if actions else None
    return out


def service_kind_label(kind: str) -> str:
    from .extract import KIND_LABELS

    return KIND_LABELS.get(kind, kind)


def create_app(service) -> web.Application:
    app = web.Application()
    app["service"] = service

    async def index(_request: web.Request) -> web.StreamResponse:
        if not INDEX_HTML.exists():
            return web.Response(text="dashboard template missing", status=500)
        return web.FileResponse(INDEX_HTML, headers={"Cache-Control": "no-store"})

    async def api_overview(_request: web.Request) -> web.Response:
        st = service.status()
        stats = service.store.stats()
        items = [_serialize_item(service, it) for it in service.store.list_items(limit=500)]
        notifications = service.store.list_notifications(limit=30)
        return web.json_response(
            {
                "server_time": datetime.now(service.tz).isoformat(timespec="seconds"),
                "status": st,
                "stats": stats,
                "items": items,
                "notifications": notifications,
            }
        )

    async def api_item(request: web.Request) -> web.Response:
        try:
            item_id = int(request.match_info["id"])
        except ValueError:
            return web.json_response({"error": "bad id"}, status=400)
        item = service.store.get_item(item_id)
        if not item:
            return web.json_response({"error": "not found"}, status=404)
        return web.json_response(_serialize_item(service, item, detail=True))

    async def api_decision(request: web.Request) -> web.Response:
        try:
            item_id = int(request.match_info["id"])
            body = await request.json()
            decision = str(body.get("decision") or "")
            item = service.decide(item_id, decision)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except Exception:
            return web.json_response({"error": "bad request"}, status=400)
        if not item:
            return web.json_response({"error": "not found"}, status=404)
        return web.json_response({"ok": True, "item": _serialize_item(service, item, detail=True)})

    async def api_notification_read(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if body.get("all"):
            for n in service.store.list_notifications(unread_only=True, limit=500):
                service.store.mark_notification_read(n["id"])
        else:
            try:
                nid = int(body.get("id"))
            except (TypeError, ValueError):
                return web.json_response({"error": "bad id"}, status=400)
            service.store.mark_notification_read(nid)
        return web.json_response({"ok": True})

    async def api_health(_request: web.Request) -> web.Response:
        st = service.status()
        return web.json_response({"ok": True, "qq_connected": st["connected"], "self_id": st["self_id"]})

    async def api_groups(_request: web.Request) -> web.Response:
        return web.json_response({"groups": service.store.list_groups()})

    app.router.add_get("/", index)
    app.router.add_get("/api/overview", api_overview)
    app.router.add_get("/api/health", api_health)
    app.router.add_get("/api/groups", api_groups)
    app.router.add_get("/api/items/{id}", api_item)
    app.router.add_post("/api/items/{id}/decision", api_decision)
    app.router.add_post("/api/notifications/read", api_notification_read)
    return app

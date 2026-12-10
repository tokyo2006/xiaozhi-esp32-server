"""提醒到期与确认接口（挂在 :8003）。"""

from __future__ import annotations

from aiohttp import web

from config.logger import setup_logging
from core.reminders.paths import store_for

TAG = __name__
logger = setup_logging()


def register_reminder_routes(app: web.Application, config: dict, store=None) -> None:
    reminder_store = store or store_for(config)

    async def due(request: web.Request):
        device_id = request.query.get("device_id", "").strip()
        if not device_id:
            return web.json_response({"error": "device_id required"}, status=400)
        client_id = request.query.get("client_id", "").strip()
        if client_id:
            # 板端上报 MQTT 标识，服务端才能主动推送；轮询本身仍是兜底。
            reminder_store.set_client_id(device_id, client_id)
        rows = reminder_store.due(device_id)
        return web.json_response(
            {
                "reminders": [
                    {"id": r["id"], "text": r["text"], "due_at": r["due_at"]}
                    for r in rows
                ]
            }
        )

    async def ack(request: web.Request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)
        reminder_id = str(body.get("id") or "")
        if not reminder_id:
            return web.json_response({"error": "id required"}, status=400)
        return web.json_response({"ok": reminder_store.ack(reminder_id)})

    app.add_routes(
        [
            web.get("/api/reminders/due", due),
            web.post("/api/reminders/ack", ack),
        ]
    )

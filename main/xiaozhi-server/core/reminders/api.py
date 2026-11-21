"""提醒到期与确认接口（挂在 :8003）。"""

from __future__ import annotations

import os

from aiohttp import web

from config.config_loader import get_project_dir
from config.logger import setup_logging
from core.reminders.store import ReminderStore

TAG = __name__
logger = setup_logging()


def _store(config: dict) -> ReminderStore:
    cfg = (config or {}).get("Memory", {})
    name = ((config or {}).get("selected_module") or {}).get("Memory")
    if not name or not isinstance(cfg.get(name), dict):
        name = next((k for k, v in cfg.items() if isinstance(v, dict)), None)
    path = (cfg.get(name) or {}).get("db_path") or "data/chat_memory.db"
    if not os.path.isabs(path):
        path = os.path.join(get_project_dir(), path)
    return ReminderStore(path)


def register_reminder_routes(app: web.Application, config: dict, store=None) -> None:
    reminder_store = store or _store(config)

    async def due(request: web.Request):
        device_id = request.query.get("device_id", "").strip()
        if not device_id:
            return web.json_response({"error": "device_id required"}, status=400)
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

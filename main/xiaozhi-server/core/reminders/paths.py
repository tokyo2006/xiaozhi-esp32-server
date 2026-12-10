"""Where the reminder database lives and how to open it."""

from __future__ import annotations

import os

from config.config_loader import get_project_dir
from core.reminders.store import ReminderStore

DEFAULT_DB = "data/chat_memory.db"


def db_path(config: dict) -> str:
    cfg = (config or {}).get("Memory", {})
    name = ((config or {}).get("selected_module") or {}).get("Memory")
    if not name or not isinstance(cfg.get(name), dict):
        name = next((k for k, v in cfg.items() if isinstance(v, dict)), None)
    path = (cfg.get(name) or {}).get("db_path") or DEFAULT_DB
    if not os.path.isabs(path):
        path = os.path.join(get_project_dir(), path)
    return path


def store_for(config: dict) -> ReminderStore:
    return ReminderStore(db_path(config))

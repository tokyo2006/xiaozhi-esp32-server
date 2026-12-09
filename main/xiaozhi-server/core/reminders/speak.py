"""把 `[reminder] <id> <text>` 解析成真正要说的那句话。"""

from __future__ import annotations

from config.logger import setup_logging
from core.reminders.paths import store_for

TAG = __name__
logger = setup_logging()


def spoken_line(config: dict, payload: str) -> str:
    """Prefer the line the LLM wrote; fall back to the stored text, then the payload."""
    payload = str(payload or "").strip()          # [reminder] 后面带前导空格
    rid, _, fallback = payload.partition(" ")
    rid, fallback = rid.strip(), fallback.strip()
    row = {}
    if rid:
        try:
            row = store_for(config).get(rid) or {}
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"读取提醒台词失败: {exc}")
            row = {}
    line = str(row.get("spoken_text") or "").strip()
    if line:
        return line
    return str(row.get("text") or fallback or "").strip()

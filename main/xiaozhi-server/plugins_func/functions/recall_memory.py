"""查询历史对话记忆。

自动注入覆盖"顺带想起来"的场景；本工具用于用户明确要回查旧事。
"""

import os
import time
from typing import TYPE_CHECKING

from config.config_loader import get_project_dir
from config.logger import setup_logging
from core.providers.memory.mem_rag_history.store import get_store
from plugins_func.register import register_function, ToolType, ActionResponse, Action

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__
logger = setup_logging()

DEFAULT_DB = "data/chat_memory.db"

RECALL_MEMORY_DESC = {
    "type": "function",
    "function": {
        "name": "recall_memory",
        "description": (
            "当用户问起过去聊过的事（上次/之前/以前/还记得吗/我们聊过什么），"
            "或需要回忆旧事时调用。"
            "query 传关键词（人名、主题、物品），不要传整句；"
            "days>0 表示只看最近 N 天，0 为不限。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "检索关键词，例如“豆豆”“苏州”“美式咖啡”",
                },
                "days": {
                    "type": "integer",
                    "description": "只看最近 N 天，0 表示不限",
                },
                "limit": {
                    "type": "integer",
                    "description": "最多返回几条，默认 8，上限 20",
                },
            },
            "required": ["query"],
        },
    },
}


def _db_path(conn) -> str:
    cfg = (getattr(conn, "config", None) or {}).get("Memory", {})
    name = ((getattr(conn, "config", None) or {}).get("selected_module") or {}).get(
        "Memory"
    )
    if not name or not isinstance(cfg.get(name), dict):
        name = next((k for k, v in cfg.items() if isinstance(v, dict)), None)
    path = (cfg.get(name) or {}).get("db_path") or DEFAULT_DB
    if not os.path.isabs(path):
        path = os.path.join(get_project_dir(), path)
    return path


@register_function("recall_memory", RECALL_MEMORY_DESC, ToolType.SYSTEM_CTL)
def recall_memory(conn: "ConnectionHandler", query: str = "", days: int = 0, limit: int = 8):
    limit = max(1, min(int(limit or 8), 20))
    days = max(0.0, float(days or 0))
    query = (query or "").strip()

    try:
        store = get_store(_db_path(conn))
        store.bind(getattr(conn, "device_id", None) or "", None, None)
        since = time.time() - days * 86400 if days > 0 else None
        if query:
            texts = store.search(
                query,
                top_k=limit,
                recent_fallback_days=min(7.0, days) if days > 0 else 7.0,
                since_ts=since,
            )
        elif days > 0:
            texts = store.recent(days, limit)
        else:
            texts = []
    except Exception as exc:
        logger.bind(tag=TAG).error(f"回忆历史失败: {exc}")
        texts = []

    if not texts:
        return ActionResponse(
            action=Action.REQLLM, result="没有找到相关历史记录。"
        )
    body = "\n".join(texts)[:300]
    return ActionResponse(
        action=Action.REQLLM,
        result="以下是历史对话片段，请用口语概括回答，不要逐字念：\n" + body,
    )

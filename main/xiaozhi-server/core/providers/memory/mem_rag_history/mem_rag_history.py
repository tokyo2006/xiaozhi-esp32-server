"""RAG 式历史记忆 provider。

每轮检索相关历史注入提示词，并把每轮问答归档到 SQLite。
"""

from __future__ import annotations

import os

from config.config_loader import get_project_dir
from config.logger import setup_logging

from ..base import MemoryProviderBase
from .store import get_store

TAG = __name__
logger = setup_logging()

_HEADER = "以下是过去对话里可能相关的片段（不是当前对话，可能已过时）："
_FOOTER = "仅供参考：不要主动复述，不要假装记得没提到的事。"
_GREETINGS = {"你好", "您好", "在吗", "在不在", "嗯", "哈喽", "hello", "hi"}
_TRIM_CHARS = "。！？!?~～,，、 \t\r\n"


def _clean_text(text) -> str:
    if not text:
        return ""
    text = str(text).strip()
    if not text:
        return ""
    if text.startswith("{") and text.endswith("}"):
        return ""
    return text[:500]


def _is_greeting(query: str) -> bool:
    return query.strip().strip(_TRIM_CHARS).lower() in _GREETINGS


class MemoryProvider(MemoryProviderBase):
    def __init__(self, config, summary_memory=None):
        super().__init__(config or {})
        cfg = config or {}
        db_path = cfg.get("db_path") or "data/chat_memory.db"
        if not os.path.isabs(db_path):
            db_path = os.path.join(get_project_dir(), db_path)
        self._store = get_store(db_path)
        self.top_k_turns = int(cfg.get("top_k_turns", 4))
        self.max_chars = int(cfg.get("max_chars", 700))
        self.half_life_days = float(cfg.get("half_life_days", 14))
        self.min_query_chars = int(cfg.get("min_query_chars", 2))
        self.include_session_summary = bool(cfg.get("include_session_summary", True))
        self.recent_fallback_days = float(cfg.get("recent_fallback_days", 7))
        self.min_token_overlap = int(cfg.get("min_token_overlap", 1))
        self._last_injection = None

    # ---------- 身份 ----------

    def bind_context(self, role_id, session_id=None, speaker_id=None):
        super().bind_context(role_id, session_id, speaker_id)
        self._store.bind(role_id, session_id, speaker_id)

    # ---------- 写入 ----------

    def record_turn(self, msgs, session_id=None, role_id=None, speaker_id=None):
        if not msgs:
            return None
        prev = (self._store.role_id, self._store.session_id, self._store.speaker_id)
        self._store.bind(role_id or self.role_id, session_id, speaker_id)
        try:
            assistant = None
            for msg in reversed(msgs):
                if getattr(msg, "is_temporary", False):
                    continue
                if getattr(msg, "role", None) == "assistant" and _clean_text(
                    getattr(msg, "content", None)
                ):
                    assistant = msg
                    break
            if assistant is None:
                return None

            user_text = ""
            for msg in reversed(msgs[: msgs.index(assistant)]):
                if getattr(msg, "is_temporary", False):
                    continue
                if getattr(msg, "role", None) == "user":
                    user_text = _clean_text(getattr(msg, "content", None))
                    if user_text:
                        break
            if not user_text:
                return None

            self._store.add_turn(
                turn_uid=getattr(assistant, "uniq_id", None),
                user_text=user_text,
                assistant_text=_clean_text(getattr(assistant, "content", None)),
                speaker_id=speaker_id,
            )
        finally:
            self._store.bind(*prev)

    # ---------- 查询 ----------

    async def query_memory(self, query: str) -> str:
        query = (query or "").strip()
        if len(query) < self.min_query_chars or _is_greeting(query):
            return ""

        try:
            hits = self._store.search(
                query,
                top_k=self.top_k_turns,
                half_life_days=self.half_life_days,
                min_overlap=self.min_token_overlap,
                recent_fallback_days=self.recent_fallback_days,
                include_sessions=self.include_session_summary,
            )
        except Exception as exc:
            logger.bind(tag=TAG).error(f"查询记忆失败: {exc}")
            return ""
        if not hits:
            return ""

        lines = []
        for text in hits:
            candidate = "\n".join(lines + [text])
            if len(_HEADER) + 1 + len(candidate) + 1 + len(_FOOTER) > self.max_chars:
                break
            lines.append(text)
        if not lines:
            return ""

        body = "\n".join([_HEADER] + lines + [_FOOTER])
        if body == self._last_injection:
            return ""
        self._last_injection = body
        return body

    async def save_memory(self, msgs, session_id=None):
        return None

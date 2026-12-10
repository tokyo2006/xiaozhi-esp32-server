"""RAG 式历史记忆 provider。

每轮检索相关历史注入提示词，并把每轮问答归档到 SQLite。
"""

from __future__ import annotations

import os
import time

from config.config_loader import get_project_dir
from config.logger import setup_logging

from ..base import MemoryProviderBase
from .store import get_store

TAG = __name__
logger = setup_logging()

_HEADER = "以下是过去对话里可能相关的片段（不是当前对话，可能已过时）："
_FOOTER = "仅供参考：不要主动复述，不要假装记得没提到的事。"
_GREETINGS = {
    "你好", "您好", "你好呀", "您好呀", "你好啊", "在吗", "在不在", "在么",
    "早上好", "晚上好", "中午好", "下午好", "早安", "晚安",
    "嗯", "嗯嗯", "哈喽", "hello", "hi", "谢谢", "谢谢你", "好的", "好",
    "收到", "知道了", "可以吗", "行", "ok", "okay",
}
_RECALL_WORDS = ("上次", "之前", "以前", "刚才", "刚刚", "聊过", "聊了", "说过", "记得", "历史", "回忆")
_TRIM_CHARS = "。！？!?~～,，、 \t\r\n"
_SUMMARY_PROMPT = (
    "请把下面这段对话压缩成 2~3 句中文备忘，供以后回忆使用。\n"
    "保留：人物、地点、事实、用户偏好、做出的约定、未完成的事项。\n"
    "不要评价，不要客套，不要编造。仅输出备忘正文。"
)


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


def _dialogue_text(msgs) -> str:
    lines = []
    for msg in msgs:
        if getattr(msg, "is_temporary", False):
            continue
        role = getattr(msg, "role", None)
        text = _clean_text(getattr(msg, "content", None))
        if not text or role not in ("user", "assistant"):
            continue
        lines.append(("用户: " if role == "user" else "小鸭: ") + text)
    return "\n".join(lines)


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
        self.summary_enabled = bool(cfg.get("summary_enabled", True))
        self.summary_min_turns = int(cfg.get("summary_min_turns", 4))
        self.summary_max_chars = int(cfg.get("summary_max_chars", 300))
        self.retention_days = float(cfg.get("retention_days", 0))
        self._last_injection = {}
        self._last_prune = 0.0

    # ---------- 身份 ----------

    def bind_context(self, role_id, session_id=None, speaker_id=None):
        # 只记录在本 provider 上；DB 调用一律显式传身份，避免共享实例串数据
        super().bind_context(role_id, session_id, speaker_id)

    # ---------- 写入 ----------

    def record_turn(self, msgs, session_id=None, role_id=None, speaker_id=None):
        if not msgs:
            return None
        role = role_id or self.role_id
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
                role_id=role,
                session_id=session_id,
            )
        except Exception as exc:
            logger.bind(tag=TAG).debug(f"归档本轮失败: {exc}")

    # ---------- 查询 ----------

    async def query_memory(self, query: str) -> str:
        query = (query or "").strip()
        if len(query) < self.min_query_chars or _is_greeting(query):
            return ""

        # 在任何阻塞/跨线程调用前捕获本轮身份
        role_id, session_id, speaker_id = (
            self.role_id,
            self.session_id,
            self.speaker_id,
        )
        want_recall = any(word in query for word in _RECALL_WORDS)
        fallback_days = self.recent_fallback_days
        if not want_recall and len(query) < 8:
            fallback_days = 0.0

        try:
            docs = self._store.search_docs(
                query,
                top_k=self.top_k_turns,
                half_life_days=self.half_life_days,
                min_overlap=self.min_token_overlap,
                recent_fallback_days=fallback_days,
                include_sessions=self.include_session_summary,
                role_id=role_id,
                session_id=session_id,
                speaker_id=speaker_id,
            )
        except Exception as exc:
            logger.bind(tag=TAG).error(f"查询记忆失败: {exc}")
            return ""
        if not docs:
            return ""

        # 最多保留 1 条会话备忘，其余名额给具体轮次
        summaries = [d for d in docs if d["kind"] == "session"][:1]
        turns = [d for d in docs if d["kind"] != "session"]
        chosen = sorted(turns + summaries, key=lambda d: d["score"], reverse=True)

        budget = self.max_chars - len(_HEADER) - len(_FOOTER) - 2
        lines = []
        for doc in chosen:
            text = doc["text"]
            if text in lines:
                continue
            candidate = "\n".join(lines + [text])
            if len(candidate) <= budget:
                lines.append(text)
            elif not lines and budget > 20:
                # 只有超长命中时截断，而不是整次注入空白
                lines.append(text[:budget])
                break
            # 装不下就跳过，继续试下一条
        if not lines:
            return ""

        body = "\n".join([_HEADER] + lines + [_FOOTER])
        key = self.role_id or ""
        if body == self._last_injection.get(key):
            return ""
        self._last_injection[key] = body
        return body

    async def save_memory(self, msgs, session_id=None):
        role_id = self.role_id
        if not msgs or not role_id:
            return None
        try:
            turn_count = self._archive(msgs, session_id, role_id)
        except Exception as exc:
            logger.bind(tag=TAG).error(f"归档会话失败: {exc}")
            return None

        self._maybe_prune()

        if (
            not self.summary_enabled
            or self.llm is None
            or turn_count < self.summary_min_turns
        ):
            return None

        transcript = _dialogue_text(msgs)
        if not transcript:
            return None
        summary = ""
        try:
            summary = self.llm.response_no_stream(
                _SUMMARY_PROMPT, transcript, max_tokens=300, temperature=0.3
            )
            summary = (summary or "").strip()[: self.summary_max_chars]
        except Exception as exc:
            logger.bind(tag=TAG).error(f"生成会话备忘失败: {exc}")
            return None
        if not summary:
            return None

        try:
            self._store.add_session_summary(
                session_id or role_id, summary, role_id=role_id
            )
        except Exception as exc:
            logger.bind(tag=TAG).error(f"写入会话备忘失败: {exc}")
        return summary

    def _maybe_prune(self):
        if self.retention_days <= 0:
            return
        now = time.monotonic()
        # 0 表示从未清理过：不能用 now - 0 < 3600 判断，否则刚启动的机器
        # （monotonic 还不到 1 小时）会一直跳过清理，CI 上就是这样挂的。
        if self._last_prune and now - self._last_prune < 3600:
            return
        self._last_prune = now
        self._store.prune(self.retention_days)

    def _archive(self, msgs, session_id, role_id) -> int:
        """把未入库的轮次补写进去，返回本次会话的有效轮次数。"""
        turns = 0
        last_user = ""
        try:
            for msg in msgs:
                if getattr(msg, "is_temporary", False):
                    continue
                role = getattr(msg, "role", None)
                text = _clean_text(getattr(msg, "content", None))
                if role == "user":
                    last_user = text
                elif role == "assistant" and text and last_user:
                    turns += 1
                    self._store.add_turn(
                        getattr(msg, "uniq_id", None),
                        last_user,
                        text,
                        role_id=role_id,
                        session_id=session_id,
                    )
                    last_user = ""
        except Exception as exc:
            logger.bind(tag=TAG).error(f"归档轮次失败: {exc}")
        return turns

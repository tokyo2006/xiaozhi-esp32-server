"""本地对话记忆存储：SQLite + FTS5（中文二字组）+ 时间衰减。"""

from __future__ import annotations

import math
import os
import sqlite3
import threading
import time

from config.logger import setup_logging

from .tokenize import fts_match, index_tokens, overlap_count, query_terms

TAG = __name__
logger = setup_logging()
_UNSET = object()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
  id INTEGER PRIMARY KEY,
  role_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  ref TEXT NOT NULL,
  session_id TEXT,
  ts REAL NOT NULL,
  speaker_id TEXT,
  text TEXT NOT NULL,
  bigrams TEXT NOT NULL,
  unigrams TEXT NOT NULL,
  UNIQUE(kind, ref)
);
CREATE INDEX IF NOT EXISTS idx_docs_role_ts ON docs(role_id, ts);
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
  bigrams, unigrams,
  content='docs', content_rowid='id', tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON docs BEGIN
  INSERT INTO docs_fts(rowid, bigrams, unigrams)
  VALUES (new.id, new.bigrams, new.unigrams);
END;
CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON docs BEGIN
  INSERT INTO docs_fts(docs_fts, rowid, bigrams, unigrams)
  VALUES ('delete', old.id, old.bigrams, old.unigrams);
END;
CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE ON docs BEGIN
  INSERT INTO docs_fts(docs_fts, rowid, bigrams, unigrams)
  VALUES ('delete', old.id, old.bigrams, old.unigrams);
  INSERT INTO docs_fts(rowid, bigrams, unigrams)
  VALUES (new.id, new.bigrams, new.unigrams);
END;
"""

_SELECT_CANDIDATES = """
SELECT d.id, d.kind, d.session_id, d.ts, d.speaker_id, d.text, d.bigrams,
       bm25(docs_fts, 1.0, 0.25) AS rank
FROM docs_fts
JOIN docs d ON d.id = docs_fts.rowid
WHERE docs_fts MATCH :match
  AND d.role_id = :role_id
  AND (:session IS NULL OR d.session_id IS NULL OR d.session_id != :session)
  AND (:include_sessions = 1 OR d.kind != 'session')
  AND (:since_ts IS NULL OR d.ts >= :since_ts)
ORDER BY rank
LIMIT :limit
"""

_SELECT_RECENT = """
SELECT d.id, d.kind, d.session_id, d.ts, d.speaker_id, d.text
FROM docs d
WHERE d.role_id = :role_id
  AND d.ts >= :since
  AND (:session IS NULL OR d.session_id IS NULL OR d.session_id != :session)
ORDER BY d.ts DESC
LIMIT :limit
"""


def _format_ts(ts: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(ts))


def _format_turn(user_text: str, assistant_text: str, ts: float) -> str:
    return f"[{_format_ts(ts)}] 用户: {user_text}\n             小鸭: {assistant_text}"


class MemoryStore:
    """所有方法内部吞异常：记忆不可用时对话必须继续。"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.role_id = None
        self.session_id = None
        self.speaker_id = None
        self._lock = threading.RLock()
        self._conn = None
        self.broken = False
        try:
            conn = sqlite3.connect(db_path, check_same_thread=False, timeout=3)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=3000")
            conn.executescript(_SCHEMA)
            conn.commit()
            self._conn = conn
        except Exception as exc:
            self.broken = True
            logger.bind(tag=TAG).error(f"记忆数据库不可用 {db_path}: {exc}")

    def bind(self, role_id: str, session_id: str | None, speaker_id: str | None = None):
        self.role_id = role_id
        self.session_id = session_id
        self.speaker_id = speaker_id

    # ---------- 写入 ----------

    def add_turn(
        self,
        turn_uid: str,
        user_text: str,
        assistant_text: str,
        speaker_id: str | None = None,
        ts: float | None = None,
        role_id: str | None = None,
        session_id=_UNSET,
    ) -> bool:
        role_id = role_id or self.role_id
        session_id = self.session_id if session_id is _UNSET else session_id
        if self._conn is None or not role_id or not turn_uid:
            return False
        ts = time.time() if ts is None else ts
        text = _format_turn(user_text or "", assistant_text or "", ts)
        bigrams, unigrams = index_tokens(f"{user_text} {assistant_text}")
        try:
            with self._lock:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO docs"
                    "(role_id, kind, ref, session_id, ts, speaker_id, text, bigrams, unigrams)"
                    " VALUES (?, 'turn', ?, ?, ?, ?, ?, ?, ?)",
                    (
                        role_id,
                        turn_uid,
                        session_id,
                        ts,
                        speaker_id,
                        text,
                        bigrams,
                        unigrams,
                    ),
                )
                self._conn.commit()
                return cur.rowcount > 0
        except Exception as exc:
            logger.bind(tag=TAG).error(f"写入记忆失败: {exc}")
            return False

    def add_session_summary(
        self,
        session_id: str,
        summary: str,
        ts: float | None = None,
        role_id: str | None = None,
    ) -> None:
        role_id = role_id or self.role_id
        if self._conn is None or not role_id or not summary:
            return
        ts = time.time() if ts is None else ts
        text = f"[{time.strftime('%m-%d', time.localtime(ts))} 备忘] {summary}"
        bigrams, unigrams = index_tokens(summary)
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT OR IGNORE INTO docs"
                    "(role_id, kind, ref, session_id, ts, speaker_id, text, bigrams, unigrams)"
                    " VALUES (?, 'session', ?, ?, ?, NULL, ?, ?, ?)",
                    (role_id, session_id, session_id, ts, text, bigrams, unigrams),
                )
                self._conn.commit()
        except Exception as exc:
            logger.bind(tag=TAG).error(f"写入会话备忘失败: {exc}")

    # ---------- 检索 ----------

    def search(self, *args, **kwargs) -> list[str]:
        return [doc["text"] for doc in self.search_docs(*args, **kwargs)]

    def search_docs(
        self,
        query: str,
        top_k: int = 4,
        half_life_days: float = 14,
        min_overlap: int = 1,
        recent_fallback_days: float = 7,
        include_sessions: bool = True,
        since_ts: float | None = None,
        role_id: str | None = None,
        session_id=_UNSET,
        speaker_id: str | None = None,
    ) -> list[str]:
        role_id = role_id or self.role_id
        session_id = self.session_id if session_id is _UNSET else session_id
        speaker_id = speaker_id or self.speaker_id
        if self._conn is None or not role_id:
            return []
        terms = query_terms(query)
        match = fts_match(terms)
        if not match:
            return []
        now = time.time()
        try:
            with self._lock:
                rows = self._conn.execute(
                    _SELECT_CANDIDATES,
                    {
                        "match": match,
                        "role_id": role_id,
                        "session": session_id,
                        "include_sessions": 1 if include_sessions else 0,
                        "since_ts": since_ts,
                        "limit": max(top_k * 3, 10),
                    },
                ).fetchall()
        except Exception as exc:
            logger.bind(tag=TAG).error(f"检索记忆失败: {exc}")
            return []

        required_overlap = 2 if len(terms) >= 6 else min_overlap
        scored = []
        for row in rows:
            if overlap_count(terms, row["bigrams"]) < required_overlap:
                continue
            age_days = max(0.0, (now - row["ts"]) / 86400.0)
            score = -float(row["rank"]) * (
                1.0 + 0.35 * math.exp(-age_days / max(half_life_days, 0.1))
            )
            if row["kind"] == "session":
                score *= 1.15
            if speaker_id and row["speaker_id"] == speaker_id:
                score *= 1.3
            scored.append((score, row["text"], row["kind"]))

        scored.sort(key=lambda item: item[0], reverse=True)
        results = [
            {"text": text, "kind": kind, "score": score}
            for score, text, kind in scored[:top_k]
        ]

        if len(results) < 2 and recent_fallback_days > 0:
            seen = {r["text"] for r in results}
            for text in self.recent(
                recent_fallback_days, 3, role_id=role_id, session_id=session_id
            ):
                if text not in seen:
                    results.append({"text": text, "kind": "turn", "score": 0.0})
                    seen.add(text)
        return results[:top_k]

    def recent(
        self, days: float, limit: int, role_id: str | None = None, session_id=_UNSET
    ) -> list[str]:
        role_id = role_id or self.role_id
        session_id = self.session_id if session_id is _UNSET else session_id
        if self._conn is None or not role_id:
            return []
        since = time.time() - max(days, 0) * 86400
        try:
            with self._lock:
                rows = self._conn.execute(
                    _SELECT_RECENT,
                    {
                        "role_id": role_id,
                        "since": since,
                        "session": session_id,
                        "limit": max(limit, 1),
                    },
                ).fetchall()
            return [row["text"] for row in rows]
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取最近记忆失败: {exc}")
            return []

    def prune(self, retention_days: float) -> int:
        if self._conn is None or retention_days <= 0:
            return 0
        cutoff = time.time() - retention_days * 86400
        try:
            with self._lock:
                cur = self._conn.execute("DELETE FROM docs WHERE ts < ?", (cutoff,))
                self._conn.commit()
                return cur.rowcount
        except Exception as exc:
            logger.bind(tag=TAG).error(f"清理记忆失败: {exc}")
            return 0

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None


_STORES: dict[str, MemoryStore] = {}
_STORES_LOCK = threading.Lock()


def get_store(db_path: str) -> MemoryStore:
    """按绝对路径缓存单例，避免每次连接重复开库。"""
    key = os.path.abspath(db_path)
    with _STORES_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = MemoryStore(key)
            _STORES[key] = store
        return store

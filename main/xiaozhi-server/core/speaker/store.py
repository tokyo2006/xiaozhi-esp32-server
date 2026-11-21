"""说话人档案与声纹样本存储（SQLite）。"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid

import numpy as np

from config.logger import setup_logging

TAG = __name__
logger = setup_logging()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS speakers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS speaker_samples (
  id INTEGER PRIMARY KEY,
  speaker_id TEXT NOT NULL REFERENCES speakers(id) ON DELETE CASCADE,
  embedding BLOB NOT NULL,
  source TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_samples_speaker ON speaker_samples(speaker_id);
CREATE TABLE IF NOT EXISTS pending_enrollments (
  token TEXT PRIMARY KEY,
  role_id TEXT NOT NULL,
  person_id TEXT NOT NULL,
  expires_at REAL NOT NULL
);
"""


def _normalize(vec) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm <= 0 or not np.isfinite(norm):
        return arr
    return arr / norm


class SpeakerStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = None
        try:
            conn = sqlite3.connect(db_path, check_same_thread=False, timeout=3)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=3000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(_SCHEMA)
            conn.commit()
            self._conn = conn
        except Exception as exc:
            logger.bind(tag=TAG).error(f"说话人数据库不可用 {db_path}: {exc}")

    # ---------- 人物 ----------

    def list_people(self) -> list[dict]:
        if self._conn is None:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    """
                    SELECT s.id, s.name, s.description, s.created_at, s.updated_at,
                           COUNT(p.id) AS samples
                    FROM speakers s
                    LEFT JOIN speaker_samples p ON p.speaker_id = s.id
                    GROUP BY s.id
                    ORDER BY s.updated_at DESC
                    """
                ).fetchall()
            return [dict(row) for row in rows]
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取人物列表失败: {exc}")
            return []

    def get_person(self, person_id: str) -> dict | None:
        if self._conn is None or not person_id:
            return None
        try:
            with self._lock:
                row = self._conn.execute(
                    """
                    SELECT s.id, s.name, s.description, s.created_at, s.updated_at,
                           COUNT(p.id) AS samples
                    FROM speakers s
                    LEFT JOIN speaker_samples p ON p.speaker_id = s.id
                    WHERE s.id = ?
                    GROUP BY s.id
                    """,
                    (person_id,),
                ).fetchone()
            return dict(row) if row else None
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取人物失败: {exc}")
            return None

    def upsert_person(
        self, name: str, description: str, person_id: str | None = None
    ) -> str:
        name = " ".join(str(name or "").split())[:40]
        description = " ".join(str(description or "").split())[:500]
        now = time.time()
        if self._conn is None or not name:
            return ""
        try:
            with self._lock:
                if person_id:
                    existing = self._conn.execute(
                        "SELECT id FROM speakers WHERE id = ?", (person_id,)
                    ).fetchone()
                    if existing:
                        self._conn.execute(
                            "UPDATE speakers SET name=?, description=?, updated_at=? WHERE id=?",
                            (name, description, now, person_id),
                        )
                        self._conn.commit()
                        return person_id
                new_id = person_id or uuid.uuid4().hex
                self._conn.execute(
                    "INSERT INTO speakers(id,name,description,created_at,updated_at)"
                    " VALUES (?,?,?,?,?)",
                    (new_id, name, description, now, now),
                )
                self._conn.commit()
                return new_id
        except Exception as exc:
            logger.bind(tag=TAG).error(f"保存人物失败: {exc}")
            return ""

    def delete_person(self, person_id: str) -> bool:
        if self._conn is None or not person_id:
            return False
        try:
            with self._lock:
                cur = self._conn.execute("DELETE FROM speakers WHERE id=?", (person_id,))
                self._conn.commit()
                return cur.rowcount > 0
        except Exception as exc:
            logger.bind(tag=TAG).error(f"删除人物失败: {exc}")
            return False

    # ---------- 样本 ----------

    def add_sample(self, person_id: str, embedding, source: str) -> bool:
        if self._conn is None or not person_id or embedding is None:
            return False
        vec = _normalize(embedding)
        if vec.size == 0:
            return False
        try:
            with self._lock:
                exists = self._conn.execute(
                    "SELECT 1 FROM speakers WHERE id=?", (person_id,)
                ).fetchone()
                if not exists:
                    return False
                self._conn.execute(
                    "INSERT INTO speaker_samples(speaker_id,embedding,source,created_at)"
                    " VALUES (?,?,?,?)",
                    (person_id, vec.astype(np.float32).tobytes(), source, time.time()),
                )
                self._conn.commit()
                return True
        except Exception as exc:
            logger.bind(tag=TAG).error(f"写入声纹样本失败: {exc}")
            return False

    def match(self, embedding, threshold: float) -> tuple[str | None, str | None, float]:
        """返回 (person_id, name, best_score)；低于阈值视为未命中。"""
        if self._conn is None or embedding is None:
            return (None, None, 0.0)
        query = _normalize(embedding)
        if query.size == 0:
            return (None, None, 0.0)
        try:
            with self._lock:
                rows = self._conn.execute(
                    """
                    SELECT s.id, s.name, p.embedding
                    FROM speaker_samples p JOIN speakers s ON s.id = p.speaker_id
                    """
                ).fetchall()
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取声纹样本失败: {exc}")
            return (None, None, 0.0)

        best_id = None
        best_name = None
        best_score = 0.0
        for row in rows:
            vec = np.frombuffer(row["embedding"], dtype=np.float32)
            if vec.size != query.size:
                continue
            score = float(np.dot(query, vec))
            if score > best_score:
                best_score = score
                best_id = row["id"]
                best_name = row["name"]
        if best_score < threshold:
            return (None, None, best_score)
        return (best_id, best_name, best_score)



    def best_similarity(self, person_id: str, embedding) -> float | None:
        """与某个人已有样本的最高余弦；没有样本返回 None。"""
        if self._conn is None or not person_id or embedding is None:
            return None
        query = _normalize(embedding)
        if query.size == 0:
            return None
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT embedding FROM speaker_samples WHERE speaker_id=?",
                    (person_id,),
                ).fetchall()
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取声纹样本失败: {exc}")
            return None
        best = None
        for row in rows:
            vec = np.frombuffer(row["embedding"], dtype=np.float32)
            if vec.size != query.size:
                continue
            score = float(np.dot(query, vec))
            best = score if best is None else max(best, score)
        return best

    def rank(self, embedding) -> list[dict]:
        """返回每个已登记人物的最高相似度，按分数降序。"""
        if self._conn is None or embedding is None:
            return []
        query = _normalize(embedding)
        if query.size == 0:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    """
                    SELECT s.id, s.name, p.embedding
                    FROM speaker_samples p JOIN speakers s ON s.id = p.speaker_id
                    """
                ).fetchall()
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取声纹样本失败: {exc}")
            return []
        best: dict[str, dict] = {}
        for row in rows:
            vec = np.frombuffer(row["embedding"], dtype=np.float32)
            if vec.size != query.size:
                continue
            score = float(np.dot(query, vec))
            entry = best.get(row["id"])
            if entry is None or score > entry["score"]:
                best[row["id"]] = {
                    "id": row["id"],
                    "name": row["name"],
                    "score": score,
                }
        return sorted(best.values(), key=lambda item: item["score"], reverse=True)

    # ---------- “用鸭子录音”待办 ----------

    def set_pending(self, role_id: str, person_id: str, ttl: float = 120) -> str:
        if self._conn is None or not role_id or not person_id:
            return ""
        token = uuid.uuid4().hex
        try:
            with self._lock:
                # 同一设备只保留最新一条：重复点击不能把下一句话录进上一个人
                self._conn.execute(
                    "DELETE FROM pending_enrollments WHERE role_id=? OR expires_at<?",
                    (role_id, time.time()),
                )
                self._conn.execute(
                    "INSERT INTO pending_enrollments(token,role_id,person_id,expires_at)"
                    " VALUES (?,?,?,?)",
                    (token, role_id, person_id, time.time() + ttl),
                )
                self._conn.commit()
            return token
        except Exception as exc:
            logger.bind(tag=TAG).error(f"创建录音任务失败: {exc}")
            return ""

    def get_pending(self, token: str) -> dict | None:
        if self._conn is None or not token:
            return None
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT token, role_id, person_id, expires_at"
                    " FROM pending_enrollments WHERE token=?",
                    (token,),
                ).fetchone()
                if row and row["expires_at"] < time.time():
                    self._conn.execute(
                        "DELETE FROM pending_enrollments WHERE token=?", (token,)
                    )
                    self._conn.commit()
                    row = None
            return dict(row) if row else None
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取录音任务失败: {exc}")
            return None

    def peek_pending_token(self, role_id: str) -> str | None:
        """返回该设备当前待录任务 token（不消费），用于回放归键。"""
        if self._conn is None or not role_id:
            return None
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT token FROM pending_enrollments"
                    " WHERE (role_id=? OR role_id='*') AND expires_at>=?"
                    " ORDER BY expires_at ASC LIMIT 1",
                    (role_id, time.time()),
                ).fetchone()
            return row["token"] if row else None
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取录音任务失败: {exc}")
            return None

    def cancel_pending(self, token: str) -> bool:
        if self._conn is None or not token:
            return False
        try:
            with self._lock:
                cur = self._conn.execute(
                    "DELETE FROM pending_enrollments WHERE token=?", (token,)
                )
                self._conn.commit()
                return cur.rowcount > 0
        except Exception as exc:
            logger.bind(tag=TAG).error(f"取消录音任务失败: {exc}")
            return False

    def consume_pending(self, role_id: str, embedding, source: str = "duck") -> str | None:
        if self._conn is None or not role_id or embedding is None:
            return None
        now = time.time()
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT token, person_id FROM pending_enrollments"
                    " WHERE (role_id=? OR role_id='*') AND expires_at>=?"
                    " ORDER BY expires_at ASC LIMIT 1",
                    (role_id, now),
                ).fetchone()
                if not row:
                    return None
                self._conn.execute(
                    "DELETE FROM pending_enrollments WHERE token=?", (row["token"],)
                )
                self._conn.commit()
            if self.add_sample(row["person_id"], embedding, source):
                return row["person_id"]
            return None
        except Exception as exc:
            logger.bind(tag=TAG).error(f"处理录音任务失败: {exc}")
            return None

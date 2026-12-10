"""提醒存储与周期规则。"""

from __future__ import annotations

import calendar
import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta

from config.logger import setup_logging

TAG = __name__
logger = setup_logging()

GRACE_SECONDS = 1800
POLL_SKIP_SECONDS = 120

_REPEATS = {"none", "daily", "weekdays", "weekly", "monthly", "yearly", "yearly_nth"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reminders (
  id TEXT PRIMARY KEY,
  device_id TEXT NOT NULL,
  text TEXT NOT NULL,
  due_at REAL NOT NULL,
  repeat TEXT NOT NULL DEFAULT 'none',
  repeat_days TEXT,
  repeat_day INTEGER,
  repeat_month INTEGER,
  repeat_nth INTEGER,
  repeat_weekday INTEGER,
  created_at REAL NOT NULL,
  delivered_at REAL,
  pushed_at REAL,
  spoken_text TEXT,
  cancelled INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(device_id, due_at);
CREATE TABLE IF NOT EXISTS device_push (
  device_id TEXT PRIMARY KEY,
  client_id TEXT NOT NULL,
  updated_at REAL NOT NULL
);
"""

# Columns added after the first release; older databases need ALTER TABLE.
_ADDED_COLUMNS = (("pushed_at", "REAL"), ("spoken_text", "TEXT"))


def _cls_last_day(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def _nth_weekday(year: int, month: int, nth: int, weekday: int) -> datetime | None:
    """weekday: 1=周一 … 7=周日。"""
    py_weekday = (weekday - 1) % 7
    days = [
        week[py_weekday]
        for week in calendar.monthcalendar(year, month)
        if week[py_weekday] != 0
    ]
    if nth < 1 or nth > len(days):
        return None
    return datetime(year, month, days[nth - 1])


def next_due(reminder: dict, after_ts: float) -> float | None:
    repeat = reminder.get("repeat") or "none"
    if repeat == "none":
        return None
    after = datetime.fromtimestamp(after_ts)
    due = datetime.fromtimestamp(reminder["due_at"])
    hour, minute, second = due.hour, due.minute, due.second

    if repeat in ("daily", "weekdays", "weekly"):
        days = set()
        if repeat == "weekly":
            try:
                days = {int(d) for d in json.loads(reminder.get("repeat_days") or "[]")}
            except (TypeError, ValueError):
                days = set()
        cursor = datetime(after.year, after.month, after.day, hour, minute, second)
        if cursor <= after:
            cursor += timedelta(days=1)
        for _ in range(0, 400):
            if repeat == "daily":
                return cursor.timestamp()
            if repeat == "weekdays" and cursor.weekday() < 5:
                return cursor.timestamp()
            if repeat == "weekly" and (cursor.weekday() + 1) in days:
                return cursor.timestamp()
            cursor += timedelta(days=1)
        return None

    if repeat == "monthly":
        day = int(reminder.get("repeat_day") or due.day)
        year, month = after.year, after.month
        for _ in range(0, 60):
            candidate = datetime(
                year, month, min(day, _cls_last_day(year, month)), hour, minute, second
            )
            if candidate > after:
                return candidate.timestamp()
            month += 1
            if month > 12:
                month = 1
                year += 1
        return None

    if repeat == "yearly":
        month = int(reminder.get("repeat_month") or due.month)
        day = int(reminder.get("repeat_day") or due.day)
        year = after.year
        for _ in range(0, 10):
            candidate = datetime(
                year, month, min(day, _cls_last_day(year, month)), hour, minute, second
            )
            if candidate > after:
                return candidate.timestamp()
            year += 1
        return None

    if repeat == "yearly_nth":
        month = int(reminder.get("repeat_month") or due.month)
        nth = int(reminder.get("repeat_nth") or 1)
        weekday = int(reminder.get("repeat_weekday") or (due.weekday() + 1))
        year = after.year
        for _ in range(0, 10):
            candidate = _nth_weekday(year, month, nth, weekday)
            if candidate is not None:
                candidate = candidate.replace(hour=hour, minute=minute, second=second)
                if candidate > after:
                    return candidate.timestamp()
            year += 1
        return None

    return None


class ReminderStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = None
        try:
            conn = sqlite3.connect(db_path, check_same_thread=False, timeout=3)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=3000")
            conn.executescript(_SCHEMA)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(reminders)")}
            for name, decl in _ADDED_COLUMNS:
                if name not in columns:
                    conn.execute(f"ALTER TABLE reminders ADD COLUMN {name} {decl}")
            conn.commit()
            self._conn = conn
        except Exception as exc:
            logger.bind(tag=TAG).error(f"提醒数据库不可用 {db_path}: {exc}")

    def _validate(self, due_at, repeat, weekdays, day_of_month, month, nth, weekday):
        if repeat not in _REPEATS:
            return False
        if repeat == "weekly" and not weekdays:
            return False
        if repeat == "monthly" and not day_of_month:
            return False
        if repeat in ("yearly", "yearly_nth") and not month:
            return False
        if repeat == "yearly" and not day_of_month:
            return False
        if repeat == "yearly_nth" and not (nth and weekday):
            return False
        return due_at > time.time()

    def add(
        self,
        device_id: str,
        text: str,
        due_at: float,
        repeat: str = "none",
        weekdays=None,
        day_of_month=None,
        month=None,
        nth=None,
        weekday=None,
    ) -> str:
        text = " ".join(str(text or "").split())[:200]
        repeat = (repeat or "none").lower()
        if (
            self._conn is None
            or not device_id
            or not text
            or not self._validate(
                due_at, repeat, weekdays, day_of_month, month, nth, weekday
            )
        ):
            return ""
        rid = uuid.uuid4().hex
        device_id = str(device_id).lower()
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT INTO reminders(id,device_id,text,due_at,repeat,repeat_days,"
                    "repeat_day,repeat_month,repeat_nth,repeat_weekday,created_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        rid,
                        device_id,
                        text,
                        float(due_at),
                        repeat,
                        json.dumps(weekdays) if weekdays else None,
                        int(day_of_month) if day_of_month else None,
                        int(month) if month else None,
                        int(nth) if nth else None,
                        int(weekday) if weekday else None,
                        time.time(),
                    ),
                )
                self._conn.commit()
            return rid
        except Exception as exc:
            logger.bind(tag=TAG).error(f"写入提醒失败: {exc}")
            return ""

    def list_pending(self, device_id: str) -> list[dict]:
        if self._conn is None or not device_id:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT * FROM reminders WHERE lower(device_id)=lower(?) AND cancelled=0"
                    " AND delivered_at IS NULL ORDER BY due_at ASC",
                    (device_id,),
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取提醒失败: {exc}")
            return []

    def due(self, device_id: str, now: float | None = None) -> list[dict]:
        if self._conn is None or not device_id:
            return []
        now = time.time() if now is None else now
        rows = self.list_pending(device_id)
        out = []
        for row in rows:
            if row["due_at"] > now:
                continue
            pushed_at = row.get("pushed_at")
            if pushed_at and now - pushed_at < POLL_SKIP_SECONDS:
                # 已经推给设备了，等它的 ACK；两分钟内轮询不重复播。
                continue
            if now - row["due_at"] > GRACE_SECONDS:
                try:
                    with self._lock:
                        self._conn.execute(
                            "UPDATE reminders SET cancelled=1 WHERE id=?", (row["id"],)
                        )
                        self._conn.commit()
                except Exception:
                    pass
                continue
            out.append(row)
        return out

    def get(self, reminder_id: str) -> dict:
        if self._conn is None or not reminder_id:
            return {}
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT * FROM reminders WHERE id=?", (reminder_id,)
                ).fetchone()
            return dict(row) if row else {}
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取提醒失败: {exc}")
            return {}

    def needs_line(self, now: float | None = None, lead: float = 60.0) -> list[dict]:
        """Reminders due within `lead` seconds that still have no spoken line."""
        if self._conn is None:
            return []
        now = time.time() if now is None else now
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT * FROM reminders WHERE cancelled=0 AND delivered_at IS NULL"
                    " AND spoken_text IS NULL AND due_at>? AND due_at<=? ORDER BY due_at ASC",
                    (now, now + lead),
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取待生成提醒失败: {exc}")
            return []

    def set_spoken_text(self, reminder_id: str, text: str) -> bool:
        text = " ".join(str(text or "").split())[:200]
        if self._conn is None or not reminder_id or not text:
            return False
        try:
            with self._lock:
                cur = self._conn.execute(
                    "UPDATE reminders SET spoken_text=? WHERE id=?", (text, reminder_id)
                )
                self._conn.commit()
                return cur.rowcount > 0
        except Exception as exc:
            logger.bind(tag=TAG).error(f"写入提醒台词失败: {exc}")
            return False

    def due_all(self, now: float | None = None, retry_after: float = 120.0) -> list[dict]:
        """Due reminders across devices, skipping ones pushed recently."""
        if self._conn is None:
            return []
        now = time.time() if now is None else now
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT * FROM reminders WHERE cancelled=0 AND delivered_at IS NULL"
                    " AND due_at<=? ORDER BY due_at ASC",
                    (now,),
                ).fetchall()
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取到期提醒失败: {exc}")
            return []
        out = []
        for row in rows:
            item = dict(row)
            if now - item["due_at"] > GRACE_SECONDS:
                with self._lock:
                    self._conn.execute(
                        "UPDATE reminders SET cancelled=1 WHERE id=?", (item["id"],)
                    )
                    self._conn.commit()
                continue
            pushed_at = item.get("pushed_at")
            if pushed_at and now - pushed_at < retry_after:
                continue
            out.append(item)
        return out

    def mark_pushed(self, reminder_id: str, now: float | None = None) -> bool:
        if self._conn is None or not reminder_id:
            return False
        now = time.time() if now is None else now
        try:
            with self._lock:
                cur = self._conn.execute(
                    "UPDATE reminders SET pushed_at=? WHERE id=?", (now, reminder_id)
                )
                self._conn.commit()
                return cur.rowcount > 0
        except Exception as exc:
            logger.bind(tag=TAG).error(f"标记提醒推送失败: {exc}")
            return False

    def set_client_id(self, device_id: str, client_id: str) -> None:
        """Remember the MQTT client id the device reports, so pushes can reach it."""
        if self._conn is None or not device_id or not client_id:
            return
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT INTO device_push(device_id,client_id,updated_at) VALUES (?,?,?)"
                    " ON CONFLICT(device_id) DO UPDATE SET client_id=excluded.client_id,"
                    " updated_at=excluded.updated_at",
                    (str(device_id).lower(), str(client_id), time.time()),
                )
                self._conn.commit()
        except Exception as exc:
            logger.bind(tag=TAG).error(f"记录设备推送标识失败: {exc}")

    def client_id(self, device_id: str) -> str:
        if self._conn is None or not device_id:
            return ""
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT client_id FROM device_push WHERE device_id=?",
                    (str(device_id).lower(),),
                ).fetchone()
            return str(row["client_id"]) if row else ""
        except Exception as exc:
            logger.bind(tag=TAG).error(f"读取设备推送标识失败: {exc}")
            return ""

    def ack(self, reminder_id: str, now: float | None = None) -> bool:
        if self._conn is None or not reminder_id:
            return False
        now = time.time() if now is None else now
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT * FROM reminders WHERE id=?", (reminder_id,)
                ).fetchone()
                if not row:
                    return False
                item = dict(row)
                nxt = next_due(item, item["due_at"]) if item["repeat"] != "none" else None
                if nxt is None:
                    self._conn.execute(
                        "UPDATE reminders SET delivered_at=? WHERE id=?",
                        (now, reminder_id),
                    )
                else:
                    self._conn.execute(
                        "UPDATE reminders SET due_at=?, delivered_at=NULL, pushed_at=NULL,"
                        " spoken_text=NULL WHERE id=?",
                        (nxt, reminder_id),
                    )
                self._conn.commit()
            return True
        except Exception as exc:
            logger.bind(tag=TAG).error(f"确认提醒失败: {exc}")
            return False

    def cancel(self, reminder_id: str) -> bool:
        if self._conn is None or not reminder_id:
            return False
        try:
            with self._lock:
                cur = self._conn.execute(
                    "UPDATE reminders SET cancelled=1 WHERE id=? AND cancelled=0",
                    (reminder_id,),
                )
                self._conn.commit()
                return cur.rowcount > 0
        except Exception as exc:
            logger.bind(tag=TAG).error(f"取消提醒失败: {exc}")
            return False

    def cancel_by_text(self, device_id: str, keyword: str) -> int:
        if self._conn is None or not device_id or not keyword:
            return 0
        try:
            with self._lock:
                cur = self._conn.execute(
                    "UPDATE reminders SET cancelled=1 WHERE lower(device_id)=lower(?) AND cancelled=0"
                    " AND delivered_at IS NULL AND text LIKE ?",
                    (device_id, f"%{keyword}%"),
                )
                self._conn.commit()
                return cur.rowcount
        except Exception as exc:
            logger.bind(tag=TAG).error(f"按关键词取消提醒失败: {exc}")
            return 0

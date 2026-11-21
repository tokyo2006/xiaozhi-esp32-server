"""定时提醒工具：创建、查询、取消。"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from config.config_loader import get_project_dir
from config.logger import setup_logging
from core.reminders.store import ReminderStore
from plugins_func.register import register_function, ToolType, ActionResponse, Action

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__
logger = setup_logging()

DEFAULT_DB = "data/chat_memory.db"

SET_DESC = {
    "type": "function",
    "function": {
        "name": "set_reminder",
        "description": (
            "设置定时提醒（到点鸭子会主动开口）。"
            "when 必须换算成服务端本地时间（Asia/Shanghai）的 ISO 时间，例如 2026-11-21T18:30:00。"
            "repeat：none 一次性；daily 每天；weekdays 工作日；weekly 每周（配 weekdays，1=周一…7=周日）；"
            "monthly 每月（配 day_of_month）；yearly 每年（配 month + day_of_month）；"
            "yearly_nth 每年某月第 N 个星期 X（配 month + nth + weekday，weekday 1=周一…7=周日）。"
            "「每年 10 月第二周」没说星期几时按第二个周一处理，并在确认语里说明。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "提醒内容，一句话"},
                "when": {"type": "string", "description": "首次触发时间，ISO 8601"},
                "repeat": {
                    "type": "string",
                    "enum": [
                        "none",
                        "daily",
                        "weekdays",
                        "weekly",
                        "monthly",
                        "yearly",
                        "yearly_nth",
                    ],
                },
                "weekdays": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "weekly 用：1=周一…7=周日",
                },
                "day_of_month": {"type": "integer", "description": "monthly/yearly 用：1-31"},
                "month": {"type": "integer", "description": "yearly/yearly_nth 用：1-12"},
                "nth": {"type": "integer", "description": "yearly_nth 用：第几个，1-5"},
                "weekday": {"type": "integer", "description": "yearly_nth 用：1=周一…7=周日"},
            },
            "required": ["text", "when"],
        },
    },
}

LIST_DESC = {
    "type": "function",
    "function": {
        "name": "list_reminders",
        "description": "查询当前还没到点的提醒。用户问“我有哪些提醒/明天有什么安排”时调用。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}

CANCEL_DESC = {
    "type": "function",
    "function": {
        "name": "cancel_reminder",
        "description": "取消提醒。优先用关键词（提醒内容里的词）；知道 id 时也可传 id。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "提醒内容里的关键词"},
                "reminder_id": {"type": "string"},
            },
            "required": [],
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


def _store(conn) -> ReminderStore:
    return ReminderStore(_db_path(conn))


def _parse_when(value: str):
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone().replace(tzinfo=None)
        return parsed
    except ValueError:
        pass
    try:
        hour, minute = value.split(":")[:2]
        target = datetime.now().replace(
            hour=int(hour), minute=int(minute), second=0, microsecond=0
        )
        if target <= datetime.now():
            target += timedelta(days=1)
        return target
    except (ValueError, TypeError):
        return None


def _repeat_text(repeat, weekdays=None, day_of_month=None, month=None, nth=None, weekday=None):
    names = "一二三四五六日"
    if repeat == "daily":
        return "每天"
    if repeat == "weekdays":
        return "每个工作日"
    if repeat == "weekly" and weekdays:
        days = "、".join(f"周{names[int(d) - 1]}" for d in weekdays if 1 <= int(d) <= 7)
        return f"每{days}"
    if repeat == "monthly" and day_of_month:
        return f"每月 {day_of_month} 号"
    if repeat == "yearly" and month and day_of_month:
        return f"每年 {month} 月 {day_of_month} 日"
    if repeat == "yearly_nth" and month and nth and weekday:
        return f"每年 {month} 月第 {nth} 个周{names[int(weekday) - 1]}"
    return ""


@register_function("set_reminder", SET_DESC, ToolType.SYSTEM_CTL)
def set_reminder(
    conn: "ConnectionHandler",
    text: str,
    when: str,
    repeat: str = "none",
    weekdays=None,
    day_of_month=None,
    month=None,
    nth=None,
    weekday=None,
):
    when_dt = _parse_when(when)
    if when_dt is None:
        return ActionResponse(action=Action.RESPONSE, result="", response="我没听懂时间，再说一次？")
    if when_dt.timestamp() <= datetime.now().timestamp():
        return ActionResponse(
            action=Action.RESPONSE, result="", response="这个时间已经过去了，换个时间吧。"
        )
    rid = _store(conn).add(
        conn.device_id,
        text,
        when_dt.timestamp(),
        repeat=repeat,
        weekdays=weekdays,
        day_of_month=day_of_month,
        month=month,
        nth=nth,
        weekday=weekday,
    )
    if not rid:
        return ActionResponse(
            action=Action.RESPONSE, result="", response="这个提醒没设置成功，检查一下重复规则。"
        )
    clock = when_dt.strftime("%H:%M")
    repeat_text = _repeat_text(
        repeat, weekdays, day_of_month, month, nth, weekday
    )
    if repeat_text:
        reply = f"好，{repeat_text} {clock} 提醒你{text}。"
    else:
        day_text = (
            "今天"
            if when_dt.date() == datetime.now().date()
            else f"{when_dt.month} 月 {when_dt.day} 日"
        )
        reply = f"好，{day_text} {clock} 提醒你{text}。"
    return ActionResponse(action=Action.RESPONSE, result=rid, response=reply)


@register_function("list_reminders", LIST_DESC, ToolType.SYSTEM_CTL)
def list_reminders(conn: "ConnectionHandler"):
    rows = _store(conn).list_pending(conn.device_id)[:10]
    if not rows:
        return ActionResponse(action=Action.RESPONSE, result="", response="现在没有提醒。")
    lines = []
    for row in rows:
        ts = datetime.fromtimestamp(row["due_at"])
        lines.append(f"{ts.month} 月 {ts.day} 日 {ts.strftime('%H:%M')}：{row['text']}")
    return ActionResponse(
        action=Action.RESPONSE, result="\n".join(lines), response="你有这些提醒：" + "；".join(lines)
    )


@register_function("cancel_reminder", CANCEL_DESC, ToolType.SYSTEM_CTL)
def cancel_reminder(
    conn: "ConnectionHandler", keyword: str = "", reminder_id: str = ""
):
    store = _store(conn)
    if reminder_id:
        ok = store.cancel(reminder_id)
        count = 1 if ok else 0
    elif keyword:
        count = store.cancel_by_text(conn.device_id, keyword)
    else:
        return ActionResponse(action=Action.RESPONSE, result="", response="要取消哪个提醒？")
    if count == 0:
        return ActionResponse(action=Action.RESPONSE, result="", response="没有找到要取消的提醒。")
    return ActionResponse(
        action=Action.RESPONSE, result=str(count), response="好，已经取消了。"
    )

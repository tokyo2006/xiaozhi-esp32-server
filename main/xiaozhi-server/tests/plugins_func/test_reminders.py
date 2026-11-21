from datetime import datetime, timedelta

import plugins_func.functions.reminders as mod


class Conn:
    device_id = "dev1"
    config = {"Memory": {"mem_rag_history": {"db_path": "data/chat_memory.db"}}}


def test_set_and_list(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_store", lambda conn: mod.ReminderStore(str(tmp_path / "r.db")))
    when = (datetime.now() + timedelta(minutes=10)).isoformat()
    r = mod.set_reminder(Conn(), text="关火", when=when)
    assert "提醒" in r.response
    out = mod.list_reminders(Conn())
    assert "关火" in out.response


def test_set_rejects_past(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_store", lambda conn: mod.ReminderStore(str(tmp_path / "r.db")))
    r = mod.set_reminder(Conn(), text="关火", when="2020-01-01T00:00:00")
    assert "过去" in r.response


def test_cancel_by_keyword(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_store", lambda conn: mod.ReminderStore(str(tmp_path / "r.db")))
    when = (datetime.now() + timedelta(minutes=10)).isoformat()
    mod.set_reminder(Conn(), text="关火", when=when)
    out = mod.cancel_reminder(Conn(), keyword="关火")
    assert "取消" in out.response
    assert "没有" in mod.list_reminders(Conn()).response

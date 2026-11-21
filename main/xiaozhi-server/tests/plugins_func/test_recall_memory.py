import time

import plugins_func.functions.recall_memory as mod
from core.providers.memory.mem_rag_history.store import get_store


class _Conn:
    device_id = "dev1"

    def __init__(self, db):
        self.config = {"Memory": {"mem_rag_history": {"db_path": db}}}


def test_recall_returns_matching_history(tmp_path):
    db = str(tmp_path / "m.db")
    s = get_store(db)
    s.bind("dev1", "s1")
    s.add_turn("u1", "我家金毛叫豆豆", "记住了")
    out = mod.recall_memory(_Conn(db), query="豆豆")
    assert "豆豆" in out.response


def test_recall_empty_returns_friendly_message(tmp_path):
    db = str(tmp_path / "m.db")
    get_store(db)
    out = mod.recall_memory(_Conn(db), query="不存在的事情")
    assert "没有找到" in out.response


def test_recall_days_filter(tmp_path):
    db = str(tmp_path / "m.db")
    s = get_store(db)
    s.bind("dev1", "s1")
    s.add_turn("u1", "很久以前的事", "嗯", ts=time.time() - 30 * 86400)
    out = mod.recall_memory(_Conn(db), query="很久", days=7)
    assert "没有找到" in out.response

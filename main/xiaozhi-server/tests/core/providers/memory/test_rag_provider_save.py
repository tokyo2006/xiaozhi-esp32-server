import asyncio
import time

from core.utils.dialogue import Message
from core.providers.memory.mem_rag_history.mem_rag_history import MemoryProvider


def _msg(role, content):
    return Message(role=role, content=content)


class _FakeLLM:
    def __init__(self):
        self.prompts = []

    def response_no_stream(self, system, user, **kw):
        self.prompts.append((system, user))
        return "用户养了一只金毛叫豆豆，喜欢美式。"


def test_save_archives_turns_and_summarizes(tmp_path):
    p = MemoryProvider(
        {"db_path": str(tmp_path / "m.db"), "summary_min_turns": 2}, None
    )
    p.init_memory("dev1", _FakeLLM())
    msgs = [
        _msg("user", "我家金毛叫豆豆"),
        _msg("assistant", "记住了"),
        _msg("user", "它喜欢什么"),
        _msg("assistant", "喜欢你"),
    ]
    asyncio.run(p.save_memory(msgs, "sess-1"))
    p.bind_context("dev1", "sess-2")
    assert "豆豆" in asyncio.run(p.query_memory("金毛"))
    assert p.llm.prompts and "备忘" in p.llm.prompts[0][0]


def test_session_below_min_turns_skips_summary(tmp_path):
    llm = _FakeLLM()
    p = MemoryProvider(
        {"db_path": str(tmp_path / "m.db"), "summary_min_turns": 4}, None
    )
    p.init_memory("dev1", llm)
    asyncio.run(p.save_memory([_msg("user", "在吗"), _msg("assistant", "在")], "sess-1"))
    assert llm.prompts == []


def test_retention_prunes_old_turns(tmp_path):
    p = MemoryProvider(
        {"db_path": str(tmp_path / "m.db"), "retention_days": 1,
         "summary_min_turns": 99},
        None,
    )
    p.init_memory("dev1", None)
    p._store.bind("dev1", "s-old")
    p._store.add_turn("old-turn", "很久以前", "嗯", ts=time.time() - 10 * 86400)
    asyncio.run(
        p.save_memory([_msg("user", "新的一天"), _msg("assistant", "早")], "s-new")
    )
    rows = p._store._conn.execute(
        "SELECT COUNT(*) FROM docs WHERE ref='old-turn'"
    ).fetchone()[0]
    assert rows == 0


def test_llm_failure_does_not_raise(tmp_path):
    class _Bad:
        def response_no_stream(self, *a, **k):
            raise RuntimeError("boom")

    p = MemoryProvider(
        {"db_path": str(tmp_path / "m.db"), "summary_min_turns": 1}, None
    )
    p.init_memory("dev1", _Bad())
    asyncio.run(p.save_memory([_msg("user", "a"), _msg("assistant", "b")], "s1"))


def test_summary_keeps_captured_role_when_other_device_binds(tmp_path):
    """生成备忘期间另一个连接 bind 不能改变归属。"""
    p = MemoryProvider(
        {"db_path": str(tmp_path / "m.db"), "summary_min_turns": 1}, None
    )
    p.init_memory("devA", None)

    class _RebindingLLM:
        def response_no_stream(self, *a, **k):
            p._store.bind("devB", "sessB")  # 模拟另一个设备连接
            return "用户养了一只金毛叫豆豆"

    p.set_llm(_RebindingLLM())
    asyncio.run(
        p.save_memory([_msg("user", "豆豆是谁"), _msg("assistant", "是金毛")], "sessA")
    )
    rows = p._store._conn.execute(
        "SELECT role_id FROM docs WHERE kind='session'"
    ).fetchall()
    assert [r[0] for r in rows] == ["devA"]

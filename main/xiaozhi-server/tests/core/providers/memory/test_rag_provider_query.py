import asyncio

from core.utils.dialogue import Message
from core.providers.memory.mem_rag_history.mem_rag_history import MemoryProvider


def _msg(role, content):
    return Message(role=role, content=content)


def _p(tmp_path, **over):
    cfg = {"db_path": str(tmp_path / "m.db")}
    cfg.update(over)
    p = MemoryProvider(cfg, None)
    p.bind_context("dev1", "sess-new")
    return p


def test_greeting_returns_empty(tmp_path):
    p = _p(tmp_path)
    assert asyncio.run(p.query_memory("你好")) == ""


def test_empty_db_returns_empty(tmp_path):
    p = _p(tmp_path)
    assert asyncio.run(p.query_memory("我家金毛叫什么")) == ""


def test_hit_is_wrapped_and_capped(tmp_path):
    p = _p(tmp_path, max_chars=120)
    p.record_turn([_msg("user", "我家金毛叫豆豆"), _msg("assistant", "豆豆真可爱")], "s1", "dev1")
    out = asyncio.run(p.query_memory("豆豆叫什么"))
    assert out.startswith("以下是过去对话里可能相关的片段")
    assert "豆豆" in out
    assert len(out) <= 120


def test_duplicate_injection_is_skipped(tmp_path):
    p = _p(tmp_path)
    p.record_turn([_msg("user", "我家金毛叫豆豆"), _msg("assistant", "记住了")], "s1", "dev1")
    first = asyncio.run(p.query_memory("豆豆"))
    second = asyncio.run(p.query_memory("豆豆"))
    assert first != "" and second == ""


def test_acknowledgements_and_short_chat_do_not_inject(tmp_path):
    p = _p(tmp_path)
    p.record_turn([_msg("user", "我家金毛叫豆豆"), _msg("assistant", "记住了")], "s1", "dev1")
    for q in ("你好呀", "早上好", "谢谢", "好的", "嗯嗯", "收到", "知道了", "讲个故事"):
        assert asyncio.run(p.query_memory(q)) == ""

def test_recall_phrase_still_uses_recent_fallback(tmp_path):
    p = _p(tmp_path)
    p.record_turn([_msg("user", "我家金毛叫豆豆"), _msg("assistant", "记住了")], "s1", "dev1")
    assert asyncio.run(p.query_memory("上次聊了什么")) != ""


def test_oversized_first_hit_does_not_block_shorter_hits(tmp_path):
    p = _p(tmp_path, max_chars=220)
    long_text = "很长的备忘" * 80
    p._store.add_turn("long", "长记录", long_text, ts=__import__("time").time())
    p.record_turn([_msg("user", "我家金毛叫豆豆"), _msg("assistant", "记住了")], "s1", "dev1")
    out = asyncio.run(p.query_memory("豆豆"))
    assert out != ""
    assert "豆豆" in out


def test_only_oversized_hit_is_truncated(tmp_path):
    p = _p(tmp_path, max_chars=200)
    p._store.bind("dev1", "s-old")
    p._store.add_turn("long", "金毛豆豆", "很长的内容" * 100, ts=__import__("time").time())
    p.bind_context("dev1", "sess-new")
    out = asyncio.run(p.query_memory("金毛豆豆"))
    assert out != "" and len(out) <= 200


def test_dedupe_is_per_device(tmp_path):
    p = _p(tmp_path)
    p.record_turn([_msg("user", "我家金毛叫豆豆"), _msg("assistant", "记住了")], "s1", "dev1")
    p.record_turn([_msg("user", "我家金毛叫豆豆"), _msg("assistant", "记住了")], "s2", "dev2")
    first = asyncio.run(p.query_memory("豆豆"))
    p.bind_context("dev2", "sess-2")
    second = asyncio.run(p.query_memory("豆豆"))
    assert first != "" and second != ""


def test_at_most_one_session_summary(tmp_path):
    p = _p(tmp_path, top_k_turns=3)
    for i in range(4):
        p._store.add_session_summary(f"s{i}", f"豆豆的第{i}条备忘")
    p._store.bind("dev1", "s1")
    p._store.add_turn("u1", "豆豆今天洗澡", "好", ts=__import__("time").time())
    p.bind_context("dev1", "sess-next")
    out = asyncio.run(p.query_memory("豆豆"))
    assert out.count("备忘") <= 1

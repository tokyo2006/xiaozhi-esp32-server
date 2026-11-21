import time

from core.providers.memory.mem_rag_history.store import MemoryStore


def _store(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.bind("dev1", "sess-new")
    return s


def test_add_turn_is_idempotent(tmp_path):
    s = _store(tmp_path)
    assert s.add_turn("u1", "我喜欢喝美式", "记住了") is True
    assert s.add_turn("u1", "我喜欢喝美式", "记住了") is False


def test_search_hits_relevant_turn_after_session_switch(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "我家金毛叫豆豆", "豆豆真可爱")
    s.add_turn("u2", "今天天气不错", "适合出去玩")
    s.bind("dev1", "sess-next")
    hits = s.search("豆豆", top_k=2)
    assert any("豆豆" in h for h in hits)


def test_current_session_turns_are_excluded(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "我家金毛叫豆豆", "记住了")
    assert s.search("豆豆") == []
    s.bind("dev1", "sess-next")
    assert any("豆豆" in h for h in s.search("豆豆"))


def test_unbound_session_does_not_exclude(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.bind("dev1", None)
    s.add_turn("u1", "我家金毛叫豆豆", "记住了")
    assert any("豆豆" in h for h in s.search("豆豆"))


def test_role_isolation(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "我家金毛叫豆豆", "记住了")
    s.bind("dev2", "sess-x")
    assert s.search("豆豆") == []


def test_no_match_recent_fallback_returns_old_items(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "我家金毛叫豆豆", "记住了", ts=time.time() - 86400)
    s.bind("dev1", "sess-next")
    hits = s.search("上次聊了什么")
    assert any("豆豆" in h for h in hits)


def test_weak_match_is_dropped_when_fallback_disabled(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "今天天气不错", "适合出去玩")
    s.bind("dev1", "sess-next")
    assert s.search("我今天有点累", recent_fallback_days=0) == []


def test_session_summary_is_searchable(tmp_path):
    s = _store(tmp_path)
    s.add_session_summary("sess-old", "用户养了一只金毛叫豆豆")
    assert any("金毛" in h for h in s.search("豆豆"))


def test_prune_removes_expired(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "旧事", "好", ts=time.time() - 40 * 86400)
    assert s.prune(30) == 1


def test_same_speaker_history_is_boosted(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "豆豆今天洗澡了", "爸爸的回话", speaker_id="papa")
    s.add_turn("u2", "豆豆今天洗澡了", "妈妈的回话", speaker_id="mama")
    s.bind("dev1", "sess-next", speaker_id="mama")
    hits = s.search("豆豆")
    assert hits and "妈妈的回话" in hits[0]


def test_broken_db_degrades_to_empty(tmp_path):
    bad = tmp_path / "no_such_dir" / "x.db"
    s = MemoryStore(str(bad))
    assert s.search("豆豆") == []
    assert s.recent(7, 3) == []


def test_explicit_identity_beats_shared_bind(tmp_path):
    """共享 store 已被别的设备 bind 时，显式身份仍必须生效。"""
    s = _store(tmp_path)  # dev1/sess-new
    s.add_turn("u1", "我家金毛叫豆豆", "好")
    s.bind("dev2", "sess-x")  # 另一个连接刚覆盖了共享状态
    hits = s.search("豆豆", role_id="dev1", session_id="sess-next")
    assert hits and "豆豆" in hits[0]
    assert s.search("豆豆", role_id="dev2", session_id="sess-x") == []


def test_long_query_requires_two_overlaps(tmp_path):
    """查询含 >=6 个 bigram 时，只重合一个词不算命中。"""
    s = _store(tmp_path)
    s.add_turn("u1", "我喜欢美式咖啡", "好")
    s.bind("dev1", "sess-next")
    assert s.search("我们今天去苏州看金毛豆豆顺便喝美式", recent_fallback_days=0) == []

import numpy as np

from core.speaker.store import SpeakerStore


def _v(*xs):
    a = np.array(xs, dtype=np.float32)
    return a / np.linalg.norm(a)


def test_upsert_and_list(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "程序员，喜欢美式")
    rows = s.list_people()
    assert rows[0]["id"] == pid and rows[0]["samples"] == 0
    s.upsert_person("爸爸", "改过的描述", person_id=pid)
    assert s.get_person(pid)["description"] == "改过的描述"


def test_add_sample_and_match_max(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "")
    s.add_sample(pid, _v(1, 0, 0), "browser")
    s.add_sample(pid, _v(0.9, 0.1, 0), "duck")
    hit, name, score = s.match(_v(0.95, 0.05, 0), 0.6)
    assert hit == pid and name == "爸爸" and score > 0.99


def test_match_below_threshold_returns_none(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "")
    s.add_sample(pid, _v(1, 0, 0), "browser")
    hit, name, _ = s.match(_v(0, 1, 0), 0.6)
    assert hit is None and name is None


def test_match_on_empty_db(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    assert s.match(_v(1, 0, 0), 0.6) == (None, None, 0.0)


def test_two_similar_people_returns_one_best(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    a = s.upsert_person("爸爸", "")
    b = s.upsert_person("妈妈", "")
    s.add_sample(a, _v(1, 0, 0), "browser")
    s.add_sample(b, _v(0.98, 0.02, 0), "browser")
    hit, name, _ = s.match(_v(0.99, 0.01, 0), 0.5)
    assert hit == a and name == "爸爸"


def test_delete_cascades_samples(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "")
    s.add_sample(pid, _v(1, 0, 0), "browser")
    assert s.delete_person(pid) is True
    assert s.list_people() == []
    assert s.match(_v(1, 0, 0), 0.6)[0] is None


def test_pending_enrollment_consumed_once(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("妈妈", "")
    token = s.set_pending("dev1", pid, ttl=60)
    assert s.get_pending(token)["person_id"] == pid
    assert s.consume_pending("dev1", _v(1, 0, 0)) == pid
    assert s.consume_pending("dev1", _v(1, 0, 0)) is None
    assert s.get_person(pid)["samples"] == 1


def test_expired_pending_is_ignored(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("妈妈", "")
    s.set_pending("dev1", pid, ttl=-1)
    assert s.consume_pending("dev1", _v(1, 0, 0)) is None


def test_pending_wildcard_role_is_consumed_by_any_device(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "")
    s.set_pending("*", pid)
    assert s.consume_pending("dev-any", _v(1, 0, 0)) == pid


def test_rank_returns_per_person_best_scores(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    a = s.upsert_person("爸爸", "")
    b = s.upsert_person("妈妈", "")
    s.add_sample(a, _v(1, 0, 0), "browser")
    s.add_sample(b, _v(0.8, 0.6, 0), "browser")
    ranked = s.rank(_v(1, 0, 0))
    assert ranked[0]["id"] == a and ranked[0]["score"] > ranked[1]["score"]


def test_set_pending_replaces_previous_for_role(tmp_path):
    """同一设备只保留一条待录任务，避免重复点击把下一句话录进上一个人。"""
    s = SpeakerStore(str(tmp_path / "s.db"))
    a = s.upsert_person("爸爸", "")
    b = s.upsert_person("妈妈", "")
    s.set_pending("*", a)
    s.set_pending("*", b)
    assert s.consume_pending("dev1", _v(1, 0, 0)) == b
    assert s.consume_pending("dev1", _v(1, 0, 0)) is None


def test_expired_pending_is_not_returned(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("妈妈", "")
    token = s.set_pending("dev1", pid, ttl=-1)
    assert s.get_pending(token) is None


def test_best_similarity_against_person_samples(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "")
    assert s.best_similarity(pid, _v(1, 0, 0)) is None
    s.add_sample(pid, _v(1, 0, 0), "browser")
    assert s.best_similarity(pid, _v(0.9, 0.1, 0)) > 0.99
    assert s.best_similarity(pid, _v(0, 1, 0)) < 0.01


def test_peek_and_cancel_pending(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "")
    token = s.set_pending("dev1", pid)
    assert s.peek_pending_token("dev1") == token
    assert s.cancel_pending(token) is True
    assert s.peek_pending_token("dev1") is None

import time

from core.reminders.speak import spoken_line
from core.reminders.store import ReminderStore


def _config(tmp_path):
    return {
        "selected_module": {"Memory": "Memory_mem_rag_history"},
        "Memory": {"Memory_mem_rag_history": {"db_path": str(tmp_path / "r.db")}},
    }


def test_prefers_the_written_line(tmp_path):
    config = _config(tmp_path)
    store = ReminderStore(str(tmp_path / "r.db"))
    rid = store.add("dev", "喝水", time.time() + 60)
    store.set_spoken_text(rid, "早上好，该喝水啦")

    assert spoken_line(config, f"{rid} 喝水") == "早上好，该喝水啦"


def test_falls_back_to_the_reminder_text(tmp_path):
    config = _config(tmp_path)
    store = ReminderStore(str(tmp_path / "r.db"))
    rid = store.add("dev", "喝水", time.time() + 60)

    assert spoken_line(config, f"{rid} 喝水") == "喝水"


def test_falls_back_to_the_payload_for_an_unknown_id(tmp_path):
    config = _config(tmp_path)
    assert spoken_line(config, "missing-id 喝水") == "喝水"


def test_returns_empty_when_nothing_is_known(tmp_path):
    config = _config(tmp_path)
    store = ReminderStore(str(tmp_path / "r.db"))
    rid = store.add("dev", "喝水", time.time() + 60)
    assert spoken_line(config, f"{rid}") == "喝水"
    assert spoken_line(config, "missing-id") == ""

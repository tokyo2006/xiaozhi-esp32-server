import time

from core.providers.memory.mem_rag_history.store import MemoryStore


def _seed(db):
    s = MemoryStore(db)
    s.bind("dev1", "s1")
    s.add_turn("u1", "我家金毛叫豆豆", "记住了")
    s.add_session_summary("s1", "豆豆是金毛")
    return db


def test_cli_stats_list_search_clear(tmp_path, capsys, monkeypatch):
    import tools.memory_cli as cli

    db = _seed(str(tmp_path / "m.db"))
    monkeypatch.setattr("sys.argv", ["cli", "--db", db, "stats"])
    cli.main()
    out = capsys.readouterr().out
    assert "docs" in out and "2" in out

    monkeypatch.setattr("sys.argv", ["cli", "--db", db, "list", "--limit", "5"])
    cli.main()
    assert "豆豆" in capsys.readouterr().out

    monkeypatch.setattr("sys.argv", ["cli", "--db", db, "clear", "--yes"])
    cli.main()
    s = MemoryStore(db)
    s.bind("dev1", "s1")
    assert s.search("豆豆") == []

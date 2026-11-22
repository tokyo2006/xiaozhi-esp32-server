import core.utils.face_recognition as mod


class _Resp:
    def __init__(self, code, data):
        self.status_code = code
        self._data = data

    def json(self):
        return self._data


def test_returns_name(monkeypatch):
    monkeypatch.setattr(mod.httpx, "get", lambda *a, **k: _Resp(200, {"name": "爸爸"}))
    assert mod.identify_face("http://x")["name"] == "爸爸"


def test_fail_open_on_error(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(mod.httpx, "get", boom)
    assert mod.identify_face("http://x") is None
    assert mod.identify_face("") is None


def test_unknown_face(monkeypatch):
    monkeypatch.setattr(mod.httpx, "get", lambda *a, **k: _Resp(200, {"name": None}))
    assert mod.identify_face("http://x")["name"] is None

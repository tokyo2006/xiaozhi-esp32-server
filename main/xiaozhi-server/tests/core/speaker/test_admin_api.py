import io
import wave

import numpy as np
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

import core.speaker.admin_api as admin
from core.speaker.store import SpeakerStore


class _FakeEmbedder:
    available = True

    def embed_wav(self, wav):
        return np.array([1, 0, 0], dtype=np.float32)


class _MissingEmbedder:
    available = False

    def embed_wav(self, wav):
        return None


def _wav(seconds=2.0, amp=3000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes((int(amp).to_bytes(2, "little", signed=True)) * int(seconds * 16000))
    return buf.getvalue()


async def _client(tmp_path, token="", embedder=None, board_record=None):
    app = web.Application()
    admin.register_speaker_routes(
        app,
        {"db_path": str(tmp_path / "s.db"), "admin_token": token, "similarity_threshold": 0.6},
        store=SpeakerStore(str(tmp_path / "s.db")),
        embedder=embedder or _FakeEmbedder(),
        board_record=board_record,
    )
    return TestClient(TestServer(app))


async def test_create_list_delete(tmp_path):
    async with await _client(tmp_path) as c:
        r = await c.post("/speakers/api/people", json={"name": "爸爸", "description": "程序员"})
        pid = (await r.json())["id"]
        rows = await (await c.get("/speakers/api/list")).json()
        assert rows["people"][0]["name"] == "爸爸"
        assert rows["available"] is True
        assert (await c.delete(f"/speakers/api/people/{pid}")).status == 200


async def test_add_sample_and_identify(tmp_path):
    async with await _client(tmp_path) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "爸爸", "description": ""})).json()
        )["id"]
        form = FormData()
        form.add_field("file", _wav(), filename="a.wav", content_type="audio/wav")
        r = await c.post(f"/speakers/api/people/{pid}/samples", data=form)
        assert (await r.json())["samples"] == 1
        form = FormData()
        form.add_field("file", _wav(), filename="a.wav", content_type="audio/wav")
        scores = await (await c.post("/speakers/api/identify", data=form)).json()
        assert scores["best"]["name"] == "爸爸"


async def test_token_is_enforced(tmp_path):
    async with await _client(tmp_path, token="secret") as c:
        assert (await c.get("/speakers/api/list")).status == 401
        assert (await c.get("/speakers/api/list?token=secret")).status == 200


async def test_missing_model_returns_503_not_audio_error(tmp_path):
    async with await _client(tmp_path, embedder=_MissingEmbedder()) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "爸爸", "description": ""})).json()
        )["id"]
        form = FormData()
        form.add_field("file", _wav(), filename="a.wav", content_type="audio/wav")
        r = await c.post(f"/speakers/api/people/{pid}/samples", data=form)
        assert r.status == 503 and "模型" in (await r.json())["error"]
        form = FormData()
        form.add_field("file", _wav(), filename="a.wav", content_type="audio/wav")
        assert (await c.post("/speakers/api/identify", data=form)).status == 503


async def test_malformed_multipart_returns_400(tmp_path):
    async with await _client(tmp_path) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "爸爸", "description": ""})).json()
        )["id"]
        r = await c.post(
            f"/speakers/api/people/{pid}/samples",
            data=b"garbage",
            headers={"Content-Type": "multipart/form-data; boundary=x"},
        )
        assert r.status == 400
        form = FormData()
        form.add_field("file", "notafile")
        r = await c.post(f"/speakers/api/people/{pid}/samples", data=form)
        assert r.status == 400


async def test_sample_returns_consistency(tmp_path):
    async with await _client(tmp_path) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "爸爸", "description": ""})).json()
        )["id"]
        form = FormData()
        form.add_field("file", _wav(), filename="a.wav", content_type="audio/wav")
        first = await (await c.post(f"/speakers/api/people/{pid}/samples", data=form)).json()
        assert first["consistency"] is None and first["samples"] == 1
        form = FormData()
        form.add_field("file", _wav(), filename="a.wav", content_type="audio/wav")
        second = await (await c.post(f"/speakers/api/people/{pid}/samples", data=form)).json()
        assert second["consistency"] > 0.99


async def test_board_sample_records_via_board_mic(tmp_path):
    async def fake_board(seconds):
        return _wav()

    async with await _client(tmp_path, board_record=fake_board) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "爸爸", "description": ""})).json()
        )["id"]
        r = await c.post("/speakers/api/board-sample", json={"person_id": pid, "seconds": 3})
        body = await r.json()
        assert r.status == 200 and body["samples"] == 1
        assert body["consistency"] is None and body["audio"]


async def test_board_sample_rejects_silence(tmp_path):
    async def silent_board(seconds):
        return _wav(amp=0)

    async with await _client(tmp_path, board_record=silent_board) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "爸爸", "description": ""})).json()
        )["id"]
        r = await c.post("/speakers/api/board-sample", json={"person_id": pid})
        assert r.status == 400

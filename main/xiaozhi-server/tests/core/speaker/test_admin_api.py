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


def _wav(seconds=2.0, amp=3000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes((int(amp).to_bytes(2, "little", signed=True)) * int(seconds * 16000))
    return buf.getvalue()


async def _client(tmp_path, token=""):
    app = web.Application()
    admin.register_speaker_routes(
        app,
        {"db_path": str(tmp_path / "s.db"), "admin_token": token, "similarity_threshold": 0.6},
        store=SpeakerStore(str(tmp_path / "s.db")),
        embedder=_FakeEmbedder(),
    )
    return TestClient(TestServer(app))


async def test_create_list_delete(tmp_path):
    async with await _client(tmp_path) as c:
        r = await c.post("/speakers/api/people", json={"name": "爸爸", "description": "程序员"})
        pid = (await r.json())["id"]
        rows = await (await c.get("/speakers/api/list")).json()
        assert rows["people"][0]["name"] == "爸爸"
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


async def test_duck_enroll_flow(tmp_path):
    async with await _client(tmp_path) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "妈妈", "description": ""})).json()
        )["id"]
        token = (await (await c.post("/speakers/api/duck-enroll", json={"person_id": pid})).json())["token"]
        status = await (await c.get(f"/speakers/api/duck-enroll/{token}")).json()
        assert status["done"] is False


class _MissingEmbedder:
    available = False

    def embed_wav(self, wav):
        return None


async def _client_with(tmp_path, embedder):
    app = web.Application()
    admin.register_speaker_routes(
        app,
        {"db_path": str(tmp_path / "s.db")},
        store=SpeakerStore(str(tmp_path / "s.db")),
        embedder=embedder,
    )
    return TestClient(TestServer(app))


async def test_missing_model_returns_503_not_audio_error(tmp_path):
    async with await _client_with(tmp_path, _MissingEmbedder()) as c:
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


async def test_expired_duck_enroll_reports_done(tmp_path):
    async with await _client(tmp_path) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "妈妈", "description": ""})).json()
        )["id"]
        token = (
            await (await c.post("/speakers/api/duck-enroll", json={"person_id": pid, "ttl": -1})).json()
        )["token"]
        status = await (await c.get(f"/speakers/api/duck-enroll/{token}")).json()
        assert status["done"] is True


async def test_duck_audio_playback_and_cancel(tmp_path):
    from core.speaker import enroll_audio

    async with await _client(tmp_path) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "爸爸", "description": ""})).json()
        )["id"]
        token = (
            await (await c.post("/speakers/api/duck-enroll", json={"person_id": pid})).json()
        )["token"]
        enroll_audio.put(token, _wav())
        r = await c.get(f"/speakers/api/duck-enroll/{token}/audio")
        assert r.status == 200 and r.content_type == "audio/wav"
        assert (await c.delete(f"/speakers/api/duck-enroll/{token}")).status == 200
        status = await (await c.get(f"/speakers/api/duck-enroll/{token}")).json()
        assert status["done"] is True


async def test_duck_status_reports_person_after_consumption(tmp_path):
    from core.speaker import enroll_audio

    async with await _client(tmp_path) as c:
        pid = (
            await (await c.post("/speakers/api/people", json={"name": "爸爸", "description": ""})).json()
        )["id"]
        token = (
            await (await c.post("/speakers/api/duck-enroll", json={"person_id": pid})).json()
        )["token"]
        # 模拟 provider 消费任务：pending 删除，但结果缓存记住是谁
        await c.delete(f"/speakers/api/duck-enroll/{token}")
        enroll_audio.put(token, _wav(), pid)
        status = await (await c.get(f"/speakers/api/duck-enroll/{token}")).json()
        assert status["done"] is True and status["person_id"] == pid

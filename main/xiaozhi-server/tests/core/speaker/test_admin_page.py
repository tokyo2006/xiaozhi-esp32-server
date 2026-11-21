from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import core.speaker.admin_api as admin


async def test_page_renders(tmp_path):
    app = web.Application()
    admin.register_speaker_routes(app, {"db_path": str(tmp_path / "s.db")})
    async with TestClient(TestServer(app)) as c:
        r = await c.get("/speakers/")
        text = await r.text()
        assert r.status == 200 and "声纹管理" in text
        assert "duck-enroll" in text and "identify" in text


async def test_page_offers_playback_and_new_person(tmp_path):
    app = web.Application()
    admin.register_speaker_routes(app, {"db_path": str(tmp_path / "s.db")})
    async with TestClient(TestServer(app)) as c:
        text = await (await c.get("/speakers/")).text()
        assert "回放" in text or "audio" in text
        assert "新建成员" in text


async def test_page_shows_recording_sentence_prompt(tmp_path):
    app = web.Application()
    admin.register_speaker_routes(app, {"db_path": str(tmp_path / "s.db")})
    async with TestClient(TestServer(app)) as c:
        text = await (await c.get("/speakers/")).text()
        assert "请念" in text and "今天天气不错" in text

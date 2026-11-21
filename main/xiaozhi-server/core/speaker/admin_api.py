"""声纹管理页与接口（挂在现有 :8003 aiohttp 服务上）。"""

from __future__ import annotations

import os

from aiohttp import web

from config.config_loader import get_project_dir
from config.logger import setup_logging
from core.speaker.embedder import DEFAULT_MODEL, get_embedder, load_wav, resolve_model_path
from core.speaker.page import PAGE_HTML
from core.speaker.store import SpeakerStore

TAG = __name__
logger = setup_logging()


def _voiceprint_config(config: dict) -> dict:
    nested = (config or {}).get("voiceprint")
    if isinstance(nested, dict):
        return nested
    return config or {}


def _authorized(request: web.Request, vp: dict) -> bool:
    token = str(vp.get("admin_token") or "").strip()
    if not token:
        return True
    given = request.query.get("token") or request.headers.get("X-Admin-Token", "")
    return given == token


def register_speaker_routes(
    app: web.Application, config: dict, *, store=None, embedder=None
) -> None:
    vp = _voiceprint_config(config)
    db_path = vp.get("db_path") or "data/chat_memory.db"
    if not os.path.isabs(db_path):
        db_path = os.path.join(get_project_dir(), db_path)
    speaker_store = store or SpeakerStore(db_path)
    speaker_embedder = embedder or get_embedder(
        resolve_model_path(vp.get("model_path") or DEFAULT_MODEL)
    )
    threshold = float(vp.get("similarity_threshold", 0.6))
    min_audio_seconds = float(vp.get("min_audio_seconds", 1.2))

    def guard(handler):
        async def wrapper(request: web.Request):
            if not _authorized(request, vp):
                return web.json_response({"error": "unauthorized"}, status=401)
            return await handler(request)

        return wrapper

    @guard
    async def list_people(request: web.Request):
        return web.json_response(
            {
                "people": speaker_store.list_people(),
                "available": bool(getattr(speaker_embedder, "available", False)),
                "model": os.path.basename(str(vp.get("model_path") or "")),
                "threshold": threshold,
            }
        )

    @guard
    async def upsert_person(request: web.Request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)
        name = str(body.get("name") or "").strip()
        if not name:
            return web.json_response({"error": "name required"}, status=400)
        pid = speaker_store.upsert_person(
            name,
            str(body.get("description") or ""),
            person_id=body.get("id"),
        )
        if not pid:
            return web.json_response({"error": "保存失败"}, status=500)
        return web.json_response({"id": pid})

    @guard
    async def delete_person(request: web.Request):
        pid = request.match_info["person_id"]
        return web.json_response({"deleted": speaker_store.delete_person(pid)})

    async def _read_wav(request: web.Request) -> bytes:
        try:
            post = await request.post()
        except Exception:
            return b""
        field = post.get("file")
        if not isinstance(field, web.FileField):
            return b""
        try:
            return field.file.read()
        except Exception:
            return b""

    @guard
    async def add_sample(request: web.Request):
        pid = request.match_info["person_id"]
        if not getattr(speaker_embedder, "available", False):
            return web.json_response(
                {"error": "声纹模型未安装，请检查 voiceprint.model_path"}, status=503
            )
        if not speaker_store.get_person(pid):
            return web.json_response({"error": "人物不存在"}, status=404)
        data = await _read_wav(request)
        if load_wav(data, min_audio_seconds) is None:
            return web.json_response({"error": "音频过短或没有声音，请重录"}, status=400)
        vec = speaker_embedder.embed_wav(data)
        if vec is None:
            return web.json_response({"error": "音频无法识别，请重录"}, status=400)
        consistency = speaker_store.best_similarity(pid, vec)
        speaker_store.add_sample(pid, vec, "browser")
        person = speaker_store.get_person(pid) or {}
        return web.json_response(
            {"samples": person.get("samples", 0), "consistency": consistency}
        )

    @guard
    async def identify(request: web.Request):
        if not getattr(speaker_embedder, "available", False):
            return web.json_response(
                {"error": "声纹模型未安装，请检查 voiceprint.model_path"}, status=503
            )
        data = await _read_wav(request)
        if load_wav(data, min_audio_seconds) is None:
            return web.json_response({"error": "音频过短或没有声音，请重录"}, status=400)
        vec = speaker_embedder.embed_wav(data)
        if vec is None:
            return web.json_response({"error": "音频无法识别"}, status=400)
        ranked = speaker_store.rank(vec)
        best = ranked[0] if ranked and ranked[0]["score"] >= threshold else None
        return web.json_response(
            {"scores": ranked, "best": best, "threshold": threshold}
        )

    @guard
    async def page(request: web.Request):
        return web.Response(text=PAGE_HTML, content_type="text/html")

    app.add_routes(
        [
            web.get("/speakers/", page),
            web.get("/speakers/api/list", list_people),
            web.post("/speakers/api/people", upsert_person),
            web.delete("/speakers/api/people/{person_id}", delete_person),
            web.post("/speakers/api/people/{person_id}/samples", add_sample),
            web.post("/speakers/api/identify", identify),
        ]
    )

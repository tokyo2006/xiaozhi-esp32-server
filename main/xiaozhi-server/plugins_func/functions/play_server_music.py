"""从自建 Subsonic 兼容音乐服务器（道理鱼 / Navidrome / Airsonic 等）点播歌曲。

播放完全走本机 TTS 的音频文件管线：下载 → ffmpeg 解码 → opus 推给板子，
不产生任何语音合成费用（只有可选的「请欣赏《xxx》」开场白会走 TTS）。
"""

import difflib
import os
import random
import re
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from core.providers.tts.dto.dto import TTSMessageDTO, SentenceType, ContentType
from plugins_func.register import register_function, ToolType, ActionResponse, Action

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__

MAX_CANDIDATES = 12
MIN_SCORE = 0.34

play_server_music_function_desc = {
    "type": "function",
    "function": {
        "name": "play_server_music",
        "description": (
            "从家庭音乐服务器的曲库里搜索并播放歌曲。用户想听歌、放首歌、"
            "播放某首歌/某位歌手时使用本工具。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "song_name": {
                    "type": "string",
                    "description": (
                        "歌曲名或歌手名，可以只给关键词。用户没有指定具体歌曲时填 'random'。"
                    ),
                }
            },
            "required": ["song_name"],
        },
    },
}


def _config(conn) -> dict:
    cfg = (conn.config.get("plugins") or {}).get("play_server_music") or {}
    return {
        "base_url": str(cfg.get("base_url") or "").rstrip("/"),
        "username": str(cfg.get("username") or ""),
        "password": str(cfg.get("password") or ""),
        "cache_dir": str(cfg.get("cache_dir") or "./data/music_cache"),
        "cache_max_mb": int(cfg.get("cache_max_mb") or 400),
        "say_intro": bool(cfg.get("say_intro", True)),
        "timeout": float(cfg.get("timeout") or 60),
        # 统一转码成 mp3：一首无损 flac 有 50MB+，转 192k 后约 6MB，下载和解码都快
        "stream_format": str(cfg.get("stream_format") or "mp3"),
        "max_bit_rate": int(cfg.get("max_bit_rate") or 192),
    }


def _auth_params(cfg) -> dict:
    return {
        "u": cfg["username"],
        "p": cfg["password"],
        "v": "1.16.1",
        "c": "xiaozhi-duck",
        "f": "json",
    }


async def _api(cfg, client: httpx.AsyncClient, endpoint: str, **params):
    url = f"{cfg['base_url']}/rest/{endpoint}.view"
    query = {**_auth_params(cfg), **params}
    resp = await client.get(url, params=query, timeout=cfg["timeout"])
    resp.raise_for_status()
    data = resp.json().get("subsonic-response") or {}
    status = (data.get("_attributes") or {}).get("status")
    if status != "ok":
        err = (data.get("error") or {}).get("_attributes") or {}
        raise RuntimeError(err.get("message") or f"音乐服务器返回 {status}")
    return data


def _norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", (text or "").lower())


def _score(query: str, candidate: str) -> float:
    q, c = _norm(query), _norm(candidate)
    if not q or not c:
        return 0.0
    if q in c or c in q:
        return 1.0
    return difflib.SequenceMatcher(None, q, c).ratio()


def _display_name(song: dict) -> str:
    """音乐服务器的标签经常把歌名拆坏（如 artist='…杨宗纬《越过山丘》【Hi'、title='res】'），
    优先从 artist+title 里取书名号中的内容，其次退回拼接后的截断文本。"""
    combined = f"{song.get('artist') or ''} {song.get('title') or ''}".strip()
    matches = re.findall(r"《([^》]{1,30})》", combined)
    if matches:
        return max(matches, key=len).strip()
    return re.sub(r"[\s_]+", " ", combined)[:24] or "未知歌曲"


def _clean_title(title: str) -> str:
    """文件名常带 xx《歌名》百万豪装录音棚… 这类噪声，取书名号里的部分。"""
    m = re.search(r"《([^》]{1,30})》", title or "")
    if m:
        return m.group(1).strip()
    return re.sub(r"[\s_]+", " ", (title or "").strip())[:24] or "未知歌曲"


def _is_random(song_name: str) -> bool:
    return _norm(song_name) in {"", "random", "随便", "随机", "随便放", "任意", "randomplay"}


def _best_match(query: str, songs: list):
    best, best_score = None, 0.0
    for song in songs:
        title = song.get("title") or ""
        artist = song.get("artist") or ""
        clean = _clean_title(title)
        score = max(
            _score(query, title),
            _score(query, clean),
            _score(query, f"{artist}{clean}"),
        )
        if score > best_score:
            best, best_score = song, score
    if best_score < MIN_SCORE:
        return None
    return best


async def _search(cfg, client, query: str) -> list:
    data = await _api(
        cfg,
        client,
        "search3",
        query=query,
        songCount=MAX_CANDIDATES,
        artistCount=0,
        albumCount=0,
    )
    result = data.get("searchResult3") or {}
    return [s.get("_attributes", {}) for s in (result.get("song") or [])]


async def _random_pool(cfg, client) -> list:
    data = await _api(cfg, client, "getStarred2")
    songs = [s.get("_attributes", {}) for s in ((data.get("starred2") or {}).get("song") or [])]
    if songs:
        return songs

    data = await _api(cfg, client, "getPlaylists")
    playlists = [
        p.get("_attributes", {})
        for p in ((data.get("playlists") or {}).get("playlist") or [])
    ]
    for playlist in playlists:
        try:
            detail = await _api(cfg, client, "getPlaylist", id=playlist["id"])
        except Exception:
            continue
        entries = [
            e.get("_attributes", {})
            for e in ((detail.get("playlist") or {}).get("entry") or [])
        ]
        if entries:
            return entries
    return []


async def _download(cfg, client, song: dict) -> Path:
    stream_format = cfg.get("stream_format") or ""
    suffix = stream_format or (song.get("suffix") or "mp3").lstrip(".")
    cache_dir = Path(cfg["cache_dir"])
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f"{song.get('id', 'unknown')}.{suffix}"
    if target.exists() and target.stat().st_size > 4096:
        return target

    url = f"{cfg['base_url']}/rest/stream.view"
    params = {**_auth_params(cfg), "id": song.get("id")}
    if stream_format:
        params["format"] = stream_format
    if cfg.get("max_bit_rate"):
        params["maxBitRate"] = cfg["max_bit_rate"]
    tmp = target.with_name(target.name + ".part")
    async with client.stream("GET", url, params=params, timeout=cfg["timeout"]) as resp:
        resp.raise_for_status()
        with open(tmp, "wb") as fh:
            async for chunk in resp.aiter_bytes(65536):
                fh.write(chunk)
    tmp.replace(target)
    return target


def _evict(cache_dir: Path, max_mb: int) -> None:
    if max_mb <= 0 or not cache_dir.exists():
        return
    files = [p for p in cache_dir.glob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files) / 1048576
    for path in sorted(files, key=lambda p: p.stat().st_mtime):
        if total <= max_mb:
            break
        try:
            size = path.stat().st_size / 1048576
            path.unlink()
            total -= size
        except OSError:
            continue


def _enqueue(conn, path: Path, intro: str) -> None:
    sentence_id = conn.sentence_id
    if intro:
        conn.tts.store_tts_text(sentence_id, intro)
    if conn.intent_type == "intent_llm":
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.FIRST,
                content_type=ContentType.ACTION,
            )
        )
    if intro:
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.MIDDLE,
                content_type=ContentType.TEXT,
                content_detail=intro,
            )
        )
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=sentence_id,
            sentence_type=SentenceType.MIDDLE,
            content_type=ContentType.FILE,
            content_file=str(path),
        )
    )
    if conn.intent_type == "intent_llm":
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.LAST,
                content_type=ContentType.ACTION,
            )
        )


@register_function("play_server_music", play_server_music_function_desc, ToolType.SYSTEM_CTL)
async def play_server_music(conn: "ConnectionHandler", song_name: str = "random"):
    cfg = _config(conn)
    if not cfg["base_url"] or not cfg["username"]:
        return ActionResponse(
            action=Action.RESPONSE,
            result="music server not configured",
            response="音乐服务器还没配置好，去配置里补一下地址和账号",
        )

    try:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            if _is_random(song_name):
                pool = await _random_pool(cfg, client)
                if not pool:
                    return ActionResponse(
                        action=Action.RESPONSE,
                        result="empty library",
                        response="音乐服务器的曲库还是空的，先加几首歌吧",
                    )
                song = random.choice(pool)
            else:
                candidates = await _search(cfg, client, song_name)
                song = _best_match(song_name, candidates)
                if song is None:
                    return ActionResponse(
                        action=Action.RESPONSE,
                        result="not found",
                        response=f"曲库里没找到《{song_name}》",
                    )
            path = await _download(cfg, client, song)
    except httpx.TimeoutException:
        conn.logger.bind(tag=TAG).error("音乐服务器请求超时")
        return ActionResponse(
            action=Action.RESPONSE,
            result="timeout",
            response="音乐服务器响应太慢，稍后再试",
        )
    except httpx.HTTPError as exc:
        conn.logger.bind(tag=TAG).error(f"音乐服务器连接失败: {exc}")
        return ActionResponse(
            action=Action.RESPONSE,
            result="http error",
            response="连不上音乐服务器，检查一下它是不是没开",
        )
    except Exception as exc:
        conn.logger.bind(tag=TAG).error(f"点播失败: {exc}")
        return ActionResponse(
            action=Action.RESPONSE,
            result=str(exc),
            response="点歌的时候出错了，换个说法再试一次",
        )

    title = _display_name(song)
    conn.logger.bind(tag=TAG).info(
        f"点播: {title} | {song.get('artist')} | {song.get('id')} | {path} "
        f"({path.stat().st_size // 1024}KB)"
    )
    intro = f"请欣赏《{title}》" if cfg["say_intro"] else None
    _enqueue(conn, path, intro)

    # 告诉板端进入"音乐模式"：只有这种长音频播放时才允许因疑似唤醒而压低音量，
    # 普通的 TTS 回复不能被自己念的内容触发闪避（实测会把自己说小声）。
    try:
        import json
        await conn.websocket.send(json.dumps({
            "type": "music", "state": "start", "session_id": conn.session_id,
        }))
    except Exception:
        pass

    try:
        _evict(Path(cfg["cache_dir"]), cfg["cache_max_mb"])
    except Exception:
        pass

    return ActionResponse(
        action=Action.RECORD,
        result=f"正在播放《{title}》",
        response=f"正在播放《{title}》",
    )

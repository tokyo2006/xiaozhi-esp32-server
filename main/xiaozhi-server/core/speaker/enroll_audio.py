"""鸭子录入的原声只放内存，供录完立即回放；5 分钟或进程重启即消失。"""

from __future__ import annotations

import threading
import time

TTL_SECONDS = 300
MAX_ITEMS = 8

_lock = threading.Lock()
_items: dict[str, tuple[float, bytes, str | None]] = {}


def put(token: str, wav_bytes: bytes, person_id: str | None = None) -> None:
    if not token or not wav_bytes:
        return
    now = time.time()
    with _lock:
        _items[token] = (now, bytes(wav_bytes), person_id)
        expired = [k for k, (ts, _, _) in _items.items() if now - ts > TTL_SECONDS]
        for key in expired:
            _items.pop(key, None)
        while len(_items) > MAX_ITEMS:
            oldest = min(_items, key=lambda k: _items[k][0])
            _items.pop(oldest, None)


def get(token: str) -> bytes | None:
    if not token:
        return None
    now = time.time()
    with _lock:
        item = _items.get(token)
        if item is None:
            return None
        ts, data, _ = item
        if now - ts > TTL_SECONDS:
            _items.pop(token, None)
            return None
        return data


def get_person(token: str) -> str | None:
    if not token:
        return None
    now = time.time()
    with _lock:
        item = _items.get(token)
        if item is None:
            return None
        ts, _, person_id = item
        if now - ts > TTL_SECONDS:
            _items.pop(token, None)
            return None
        return person_id


def clear(token: str) -> None:
    with _lock:
        _items.pop(token, None)

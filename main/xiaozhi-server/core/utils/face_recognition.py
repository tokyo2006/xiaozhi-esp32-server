"""Client for the duck-vision face recognition service."""

import httpx

from config.logger import setup_logging

TAG = __name__
logger = setup_logging()


def identify_face(base_url: str, timeout: float = 3.0) -> dict | None:
    """Ask the tracker to capture one frame and identify the person(s).

    Returns {"name": str|None, "ambiguous": list[str], "score": float} or None
    on any failure (fail-open).
    """
    if not base_url:
        return None
    try:
        response = httpx.get(
            base_url.rstrip("/") + "/faces/identify?capture=1", timeout=timeout
        )
        if response.status_code != 200:
            logger.bind(tag=TAG).debug(f"人脸识别返回 {response.status_code}")
            return None
        data = response.json() or {}
        return {
            "name": str(data["name"]) if data.get("name") else None,
            "ambiguous": list(data.get("ambiguous") or []),
            "score": float(data.get("score") or 0.0),
        }
    except Exception as exc:
        logger.bind(tag=TAG).debug(f"人脸识别失败: {exc}")
        return None

"""Client for the duck-vision face recognition service."""

import httpx

from config.logger import setup_logging

TAG = __name__
logger = setup_logging()


def identify_face(base_url: str, timeout: float = 3.0) -> str | None:
    """Ask the tracker to capture one frame and identify the person.

    Returns the registered name, or None on any failure (fail-open).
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
        name = (response.json() or {}).get("name")
        return str(name) if name else None
    except Exception as exc:
        logger.bind(tag=TAG).debug(f"人脸识别失败: {exc}")
        return None

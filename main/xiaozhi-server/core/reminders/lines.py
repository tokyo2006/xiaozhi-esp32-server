"""到点台词生成：在提醒到期前由 LLM 写好，到期时只读不改。"""

from __future__ import annotations

from datetime import datetime

import httpx

from config.logger import setup_logging

TAG = __name__
logger = setup_logging()

MAX_LINE_CHARS = 120
REQUEST_TIMEOUT = 8.0

_WEEKDAYS = "一二三四五六日"

SYSTEM_PROMPT = (
    "你是 XGO-Duck（小鸭），一只基于 Arduino UNO Q 的双足机器鸭。"
    "你会在提醒到点时亲口对主人说一句话。"
    "要求：只用一句中文口语，20 到 40 个字；可以带一点时间感（早上/中午/下午/晚上）；"
    "语气活泼、直接，偶尔可以嘎一声；不要 emoji、不要 markdown、不要引号、不要括号说明；"
    "不要把自己称作助手或 AI。"
    "只输出这一句提醒本身：不要问候、不要解释、不要分点、不要加任何前后缀；"
    "句子里必须包含提醒的内容，让主人一听就知道该做什么。"
)


def _llm_settings(config: dict) -> dict | None:
    llm = (config or {}).get("LLM") or {}
    name = ((config or {}).get("selected_module") or {}).get("LLM")
    settings = llm.get(name) if name else None
    if not isinstance(settings, dict):
        settings = next((v for v in llm.values() if isinstance(v, dict)), None)
    if not isinstance(settings, dict):
        return None
    if not settings.get("base_url") or not settings.get("api_key"):
        return None
    return settings


def _user_prompt(text: str, due_at: float, now: float | None) -> str:
    when = datetime.fromtimestamp(due_at)
    del now  # 预留：将来要按“现在”和“到点”的差距调整语气
    return (
        f"提醒内容：{text}\n"
        f"到点时间：{when:%Y-%m-%d %H:%M}（周{_WEEKDAYS[when.weekday()]}）\n"
        "请写出你到点要对主人说的那一句话。"
    )


def _clean(content: str) -> str:
    line = " ".join(str(content or "").split())
    for mark in ('"', "'", "“", "”", "‘", "’", "`"):
        line = line.strip(mark)
    line = line.replace("**", "").replace("##", "")
    return line[:MAX_LINE_CHARS].strip()


async def write_line(config: dict, text: str, due_at: float, *, now: float | None = None,
                     client: httpx.AsyncClient | None = None) -> str:
    """Return one spoken line for this reminder, or "" when it cannot be written."""
    settings = _llm_settings(config)
    if settings is None or not text:
        return ""
    payload = {
        "model": settings.get("model_name") or "deepseek-chat",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _user_prompt(text, due_at, now)},
        ],
        "temperature": 0.8,
        "max_tokens": 200,
        "stream": False,
        # deepseek-flash 默认会把 token 花在 reasoning_content 上，content 可能为空；
        # 服务端自己的 LLM 调用也这么关（见 core/providers/llm/openai）。
        "thinking": {"type": "disabled"},
    }
    url = str(settings["base_url"]).rstrip("/") + "/chat/completions"
    headers = {"Authorization": "Bearer " + str(settings["api_key"])}
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=httpx.Timeout(REQUEST_TIMEOUT)) as own:
                response = await own.post(url, headers=headers, json=payload)
        else:
            response = await client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"生成提醒台词失败: {exc}")
        return ""
    return _clean(content)

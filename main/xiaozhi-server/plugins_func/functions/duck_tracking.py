"""Voice control for the duck-vision tracker.

The tracker is a separate real-time process (see vision-tracker/); this plugin
only forwards start/stop to it. Tracking never runs inside the LLM loop.
"""
import httpx
from config.logger import setup_logging
from plugins_func.register import register_function, ToolType, ActionResponse, Action
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__
logger = setup_logging()

DEFAULT_URL = "http://192.168.50.189:8099/control"

START_TRACKING_DESC = {
    "type": "function",
    "function": {
        "name": "start_tracking",
        "description": (
            "开始视觉跟随：机器人用摄像头持续追踪目标并自动转向/靠近。"
            "用户说“跟着我/追我/跟紧我/跟我走/跟人走/看着我走/别走丢了/追着那个人”用 person；"
            "说“追球/跟着球/追那个球”用 ball。"
            "开始后可以正常说话；用户说“别跟了/停下/停止跟随/不用跟了”时调用 stop_tracking。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["person", "ball"],
                    "description": "跟随目标：person=人，ball=球，默认 person",
                }
            },
            "required": [],
        },
    },
}

STOP_TRACKING_DESC = {
    "type": "function",
    "function": {
        "name": "stop_tracking",
        "description": "停止视觉跟随，机器人立即停下。用户说“别跟了/停下/停止跟随”时调用。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}


def _control_url(conn) -> str:
    return (
        conn.config.get("plugins", {})
        .get("duck_tracking", {})
        .get("url", DEFAULT_URL)
    )


def _post(url: str, payload: dict) -> dict:
    with httpx.Client(timeout=httpx.Timeout(3.0, connect=2.0)) as client:
        resp = client.post(url, json=payload)
        resp.raise_for_status()
        return resp.json()


@register_function("start_tracking", START_TRACKING_DESC, ToolType.SYSTEM_CTL)
async def start_tracking(conn: "ConnectionHandler", target: str = "person"):
    target = (target or "person").strip().lower()
    if target not in ("person", "ball"):
        target = "person"
    url = _control_url(conn)
    try:
        state = _post(url, {"action": "start", "target": target})
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"启动跟踪失败: {exc}")
        return ActionResponse(action=Action.REQLLM,
                              result="跟随服务没有响应，请确认 duck-vision 容器在运行。")
    name = "球" if target == "ball" else "你"
    logger.bind(tag=TAG).info(f"跟踪已启动: {state}")
    return ActionResponse(action=Action.REQLLM, result=f"已经开始跟着{name}了。")


@register_function("stop_tracking", STOP_TRACKING_DESC, ToolType.SYSTEM_CTL)
async def stop_tracking(conn: "ConnectionHandler"):
    url = _control_url(conn)
    try:
        _post(url, {"action": "stop"})
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"停止跟踪失败: {exc}")
        return ActionResponse(action=Action.REQLLM, result="跟随服务没有响应，已经尽力停下了。")
    return ActionResponse(action=Action.REQLLM, result="好，已经不跟了。")

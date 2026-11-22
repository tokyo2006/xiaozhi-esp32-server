"""Let the assistant persist a user preference into data/persona.md.

The only writable surface is a short plain-text bullet appended to that file;
the LLM cannot change configuration, code, services or other files.
"""
from pathlib import Path

from config.logger import setup_logging
from plugins_func.register import register_function, ToolType, ActionResponse, Action
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__
logger = setup_logging()

PERSONA_FILE = Path("data/persona.md")

UPDATE_PERSONA_DESC = {
    "type": "function",
    "function": {
        "name": "update_persona",
        "description": (
            "当用户明确要求你记住一个长期偏好、称呼、语气或习惯时调用。"
            "只记录用户偏好，不记录代码、密钥、系统配置或一次性指令。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "要长期记住的偏好，一句话，不超过 120 个汉字",
                }
            },
            "required": ["text"],
        },
    },
}


@register_function("update_persona", UPDATE_PERSONA_DESC, ToolType.CHANGE_SYS_PROMPT)
def update_persona(conn: "ConnectionHandler", text: str):
    text = " ".join(str(text).split())[:300]
    if not text:
        return ActionResponse(action=Action.RESPONSE, result="空内容", response="我没听清要记住什么。")
    PERSONA_FILE.parent.mkdir(parents=True, exist_ok=True)
    with PERSONA_FILE.open("a", encoding="utf-8") as fh:
        fh.write("- " + text + "\n")
    if conn.prompt:
        conn.change_system_prompt(conn.prompt + "\n- " + text)
    logger.bind(tag=TAG).info(f"persona updated: {text}")
    return ActionResponse(action=Action.RESPONSE, result="已记录", response="好，我记住了。")

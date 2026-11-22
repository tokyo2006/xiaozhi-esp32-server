import uuid
import re
from typing import List, Dict
from datetime import datetime

from core.utils.voiceprint_provider import UNKNOWN_SPEAKER_NAME


class Message:
    def __init__(
            self,
            role: str,
            content: str = None,
            uniq_id: str = None,
            tool_calls=None,
            tool_call_id=None,
            is_temporary=False,
    ):
        self.uniq_id = uniq_id if uniq_id is not None else str(uuid.uuid4())
        self.role = role
        self.content = content
        self.tool_calls = tool_calls
        self.tool_call_id = tool_call_id
        self.is_temporary = is_temporary  # 标记临时消息（如工具调用提醒）


class Dialogue:
    def __init__(self):
        self.dialogue: List[Message] = []
        # 获取当前时间
        self.current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def put(self, message: Message):
        self.dialogue.append(message)

    def getMessages(self, m, dialogue):
        if m.tool_calls is not None:
            dialogue.append({"role": m.role, "tool_calls": m.tool_calls})
        elif m.role == "tool":
            dialogue.append(
                {
                    "role": m.role,
                    "tool_call_id": (
                        str(uuid.uuid4()) if m.tool_call_id is None else m.tool_call_id
                    ),
                    "content": m.content,
                }
            )
        else:
            dialogue.append({"role": m.role, "content": m.content})

    def get_llm_dialogue(self) -> List[Dict[str, str]]:
        # 直接调用get_llm_dialogue_with_memory，传入None作为memory_str
        # 这样确保说话人功能在所有调用路径下都生效
        return self.get_llm_dialogue_with_memory(None, None)

    def update_system_message(self, new_content: str):
        """更新或添加系统消息"""
        # 查找第一个系统消息
        system_msg = next((msg for msg in self.dialogue if msg.role == "system"), None)
        if system_msg:
            system_msg.content = new_content
        else:
            self.put(Message(role="system", content=new_content))

    def _ensure_tool_calls_complete(self, messages: List[Message]) -> List[Message]:
        """把工具结果重排成 API 合法的序列。

        严格的服务端（DeepSeek 等）要求：assistant 的 tool_calls 之后必须
        紧跟每个 id 对应的 tool 消息，中间不能夹 user/assistant 消息。
        这里按 id 索引 tool 结果，逐个贴回所属的 assistant 消息后面；
        缺失的补占位、孤儿丢弃。
        """
        def tc_id(tc):
            return tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)

        tool_by_id = {}
        for msg in messages:
            if msg.role == "tool" and msg.tool_call_id:
                tool_by_id.setdefault(msg.tool_call_id, msg)

        out = []
        emitted = set()
        for msg in messages:
            if msg.role == "tool":
                # 工具结果统一在 assistant 之后被贴回；这里全部跳过
                continue
            out.append(msg)
            if msg.role == "assistant" and msg.tool_calls:
                for tc in msg.tool_calls:
                    tid = tc_id(tc)
                    if not tid or tid in emitted:
                        continue
                    result = tool_by_id.get(tid)
                    if result is None:
                        result = Message(
                            role="tool",
                            content='{"status": "interrupted", "message": "动作已取消/被打断"}',
                            tool_call_id=tid,
                        )
                    out.append(result)
                    emitted.add(tid)
        return out

    def get_llm_dialogue_with_memory(
            self, memory_str: str = None, voiceprint_config: dict = None,
            current_speaker: str = None,
    ) -> List[Dict[str, str]]:
        # 构建对话
        dialogue = []

        # 添加系统提示和记忆
        system_message = next(
            (msg for msg in self.dialogue if msg.role == "system"), None
        )

        if system_message:
            full_prompt = system_message.content

            # 替换时间占位符
            full_prompt = full_prompt.replace(
                "{{current_time}}", datetime.now().strftime("%H:%M")
            )

            # 填充记忆：模板有 <memory> 标签就替换，没有就追加
            if memory_str:
                if "<memory>" in full_prompt:
                    # 用函数替换：记忆内容里的 \1 / \g<0> 不能被当成替换模板
                    full_prompt = re.sub(
                        r"<memory>.*?</memory>",
                        lambda _m: f"<memory>\n{memory_str}\n</memory>",
                        full_prompt,
                        flags=re.DOTALL,
                    )
                else:
                    full_prompt += f"\n\n<memory>\n{memory_str}\n</memory>"

            # 追加说话人信息
            try:
                current_speaker_name = (current_speaker or "").strip()
                # 仅在本轮注入了有效身份时才输出 speakers_info，避免列表里的名字每轮
                # 重复出现诱导模型反复称呼；后续轮不再注入身份，靠对话历史首轮保留
                if current_speaker_name and current_speaker_name != UNKNOWN_SPEAKER_NAME:
                    speakers = voiceprint_config.get("speakers", [])
                    speakers_info = "\n<speakers_info>"
                    speakers_info += f"\n当前说话人：{current_speaker_name}"
                    for speaker_str in speakers:
                        try:
                            parts = speaker_str.split(",", 2)
                            if len(parts) >= 2:
                                name = parts[1].strip()
                                description = (
                                    parts[2].strip() if len(parts) >= 3 else ""
                                )
                                speakers_info += f"\n- {name}：{description}"
                        except:
                            pass
                    speakers_info += (
                        "\n同一轮里不要反复叫名字；称呼用一次就够。"
                        "\n用户问“我是谁/你知道我是谁吗”时，必须以「当前说话人」为准，"
                        "不要根据历史对话或记忆猜测身份。"
                        "\n</speakers_info>"
                    )
                    full_prompt += speakers_info
                elif (voiceprint_config.get("enabled")
                      or voiceprint_config.get("model_path")
                      or voiceprint_config.get("url")):
                    # 已启用识人但这轮没认出来：禁止猜名字
                    full_prompt += (
                        "\n<speakers_info>\n当前未识别说话人（可能画面里有多个人，"
                        "或没有正脸）。不要猜测或称呼具体名字，也不要根据历史对话推断；"
                        "用户问“我是谁”时就说没认出来，请他告诉我称呼。\n</speakers_info>"
                    )
            except:
                pass

            dialogue.append({"role": "system", "content": full_prompt})

        # 第二段：few-shot 示例（会话内不变）
        non_system_messages = [m for m in self.dialogue if m.role != "system"]
        fewshot_messages = [m for m in non_system_messages if m.is_temporary]
        complete_fewshot = self._ensure_tool_calls_complete(fewshot_messages)
        for m in complete_fewshot:
            self.getMessages(m, dialogue)

        # 第三段：实际对话历史（不含 few-shot）
        actual_messages = [m for m in non_system_messages if not m.is_temporary]
        complete_actual = self._ensure_tool_calls_complete(actual_messages)
        for m in complete_actual:
            self.getMessages(m, dialogue)

        return dialogue

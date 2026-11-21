import openai
import json
from config.logger import setup_logging
from core.utils.util import check_model_key
from core.providers.vllm.base import VLLMProviderBase

TAG = __name__
logger = setup_logging()


class VLLMProvider(VLLMProviderBase):
    def __init__(self, config):
        self.model_name = config.get("model_name")
        self.api_key = config.get("api_key")
        if "base_url" in config:
            self.base_url = config.get("base_url")
        else:
            self.base_url = config.get("url")

        param_defaults = {
            "max_tokens": (500, int),
            "temperature": (0.7, lambda x: round(float(x), 1)),
            "top_p": (1.0, lambda x: round(float(x), 1)),
        }

        for param, (default, converter) in param_defaults.items():
            value = config.get(param)
            try:
                setattr(
                    self,
                    param,
                    converter(value) if value not in (None, "") else default,
                )
            except (ValueError, TypeError):
                setattr(self, param, default)

        model_key_msg = check_model_key("VLLM", self.api_key)
        if model_key_msg:
            logger.bind(tag=TAG).error(model_key_msg)
        self.client = openai.OpenAI(api_key=self.api_key, base_url=self.base_url)

    def _key_usable(self) -> bool:
        """真实 key 必须是可放进 HTTP header 的 ASCII 字符串。"""
        key = (self.api_key or "").strip()
        if not key or not key.isascii():
            return False
        return not any(marker in key for marker in ("你的", "your_", "YOUR_", "<", "xxx"))

    def response(self, question, base64_image):
        question = question + "(请使用中文回复)"
        # 占位符/空/非 ASCII 的 key 会在 HTTP header 编码阶段抛出
        # UnicodeEncodeError（'ascii' codec ... position 7-8），对用户毫无意义。
        # 这里提前给出可操作的错误，避免把编码异常透传到设备端。
        if not self._key_usable():
            raise ValueError(
                "视觉分析模型未配置：请在服务端 VLLM 配置里填写有效的 api_key"
            )
        try:
            messages = [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{base64_image}"
                            },
                        },
                    ],
                }
            ]

            response = self.client.chat.completions.create(
                model=self.model_name, messages=messages, stream=False
            )

            return response.choices[0].message.content

        except Exception as e:
            logger.bind(tag=TAG).error(f"Error in response generation: {e}")
            raise

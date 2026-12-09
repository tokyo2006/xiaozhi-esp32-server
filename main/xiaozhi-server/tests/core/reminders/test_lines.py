import asyncio
import time

from core.reminders.lines import MAX_LINE_CHARS, write_line

CONFIG = {
    "selected_module": {"LLM": "LLM_DeepSeekLLM"},
    "LLM": {
        "LLM_DeepSeekLLM": {
            "type": "openai",
            "base_url": "https://api.deepseek.com",
            "api_key": "test-key",
            "model_name": "deepseek-flash",
        }
    },
}


class FakeResponse:
    def __init__(self, status, data):
        self.status_code = status
        self._data = data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._data


class FakeClient:
    """Duck-typed httpx client; the suite blocks real httpx sends."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def post(self, url, headers=None, json=None):
        self.calls.append((url, headers, json))
        return self.handler(url, headers, json)


def test_write_line_returns_a_clean_sentence():
    client = FakeClient(lambda url, headers, body: FakeResponse(200, {
        "choices": [{"message": {"content": '"**早上好，七点啦，该喝水了。**"'}}]}))

    line = asyncio.run(write_line(CONFIG, "喝水", time.time() + 60, client=client))

    assert line == "早上好，七点啦，该喝水了。"
    url, headers, body = client.calls[0]
    assert url == "https://api.deepseek.com/chat/completions"
    assert headers["Authorization"] == "Bearer test-key"
    assert body["model"] == "deepseek-flash"
    assert "喝水" in body["messages"][1]["content"]


def test_write_line_returns_empty_when_the_request_fails():
    client = FakeClient(lambda url, headers, body: FakeResponse(500, {}))
    assert asyncio.run(write_line(CONFIG, "喝水", time.time() + 60,
                                  client=client)) == ""


def test_write_line_returns_empty_without_llm_settings():
    assert asyncio.run(write_line({}, "喝水", time.time() + 60)) == ""


def test_write_line_truncates_long_output():
    client = FakeClient(lambda url, headers, body: FakeResponse(200, {
        "choices": [{"message": {"content": "嘎" * 500}}]}))
    line = asyncio.run(write_line(CONFIG, "喝水", time.time() + 60, client=client))
    assert len(line) == MAX_LINE_CHARS

import asyncio
import hashlib
import time
from datetime import datetime, timedelta

from core.reminders.dispatcher import ReminderDispatcher, auth_token
from core.reminders.store import ReminderStore

CONFIG = {"server": {"mqtt_gateway_api": "http://gw.local:8007",
                     "mqtt_signature_key": "s3cret"}}


class FakeResponse:
    def __init__(self, status):
        self.status_code = status


class FakeClient:
    def __init__(self, status=200):
        self.status = status
        self.calls = []

    async def post(self, url, headers=None, json=None):
        self.calls.append((url, headers, json))
        return FakeResponse(self.status)


def _store(tmp_path):
    return ReminderStore(str(tmp_path / "r.db"))


async def _no_line(*_args, **_kwargs):
    return ""


def test_token_is_daily_and_keyed():
    now = datetime(2026, 12, 9, 20, 0, 0).timestamp()
    expected = hashlib.sha256(b"2026-12-09" + b"s3cret").hexdigest()
    assert auth_token(now, "s3cret") == expected
    tomorrow = now + 24 * 3600
    assert auth_token(tomorrow, "s3cret") != expected


def test_tick_pushes_due_reminder_with_id_and_text(tmp_path):
    store = _store(tmp_path)
    now = time.time()
    rid = store.add("dev", "喝水", now + 1)
    store.set_client_id("dev", "GID_X@@@14_b5@@@14_b5")
    client = FakeClient(200)
    dispatcher = ReminderDispatcher(CONFIG, store, writer=_no_line, client=client)

    asyncio.run(dispatcher.tick(now=now + 2))

    url, headers, body = client.calls[0]
    assert url == "http://gw.local:8007/api/commands/GID_X@@@14_b5@@@14_b5"
    assert headers["Authorization"].startswith("Bearer ")
    assert body["payload"]["params"]["name"] == "self.remote_wakeup"
    assert body["payload"]["params"]["arguments"]["reason"] == f"[reminder] {rid} 喝水"
    assert store.due_all(now=now + 2) == []


def test_gateway_error_keeps_the_reminder_pending_for_a_later_retry(tmp_path):
    store = _store(tmp_path)
    now = time.time()
    store.add("dev", "喝水", now + 1)
    store.set_client_id("dev", "cid")
    dispatcher = ReminderDispatcher(CONFIG, store, writer=_no_line,
                                    client=FakeClient(500))

    asyncio.run(dispatcher.tick(now=now + 2))

    # 推送先占坑，短时间内不再重复投递；窗口过后仍未送达则重试。
    assert store.due_all(now=now + 2) == []
    assert [r["text"] for r in store.due_all(now=now + 130)] == ["喝水"]


def test_push_is_skipped_until_the_device_reports_a_client_id(tmp_path):
    store = _store(tmp_path)
    now = time.time()
    store.add("dev", "喝水", now + 1)
    client = FakeClient(200)
    dispatcher = ReminderDispatcher(CONFIG, store, writer=_no_line, client=client)

    asyncio.run(dispatcher.tick(now=now + 2))

    assert client.calls == []
    assert [r["text"] for r in store.due_all(now=now + 2)] == ["喝水"]


def test_tick_writes_the_line_before_the_reminder_is_due(tmp_path):
    store = _store(tmp_path)
    now = time.time()
    rid = store.add("dev", "喝水", now + 30)
    seen = {}

    async def writer(config, text, due_at, **_kwargs):
        seen["text"] = text
        return "早上好，七点啦，该喝水了"

    dispatcher = ReminderDispatcher(CONFIG, store, writer=writer, client=FakeClient(200))
    asyncio.run(dispatcher.tick(now=now + 1))

    assert seen["text"] == "喝水"
    assert store.get(rid)["spoken_text"] == "早上好，七点啦，该喝水了"


def test_failed_writing_falls_back_to_the_reminder_text(tmp_path):
    store = _store(tmp_path)
    now = time.time()
    rid = store.add("dev", "喝水", now + 30)
    dispatcher = ReminderDispatcher(CONFIG, store, writer=_no_line, client=FakeClient(200))
    dispatcher._attempts[rid] = (2, now - 60)

    asyncio.run(dispatcher.tick(now=now + 1))

    assert store.get(rid)["spoken_text"] == "喝水"


def test_gateway_address_is_derived_from_the_existing_mqtt_config():
    from core.reminders.dispatcher import _gateway
    url, key = _gateway({"server": {"mqtt_gateway": "192.168.50.189:1883",
                                    "mqtt_signature_key": "abc"}})
    assert url == "http://192.168.50.189:8007"
    assert key == "abc"


def test_explicit_gateway_api_wins_over_the_derived_address():
    from core.reminders.dispatcher import _gateway
    url, _ = _gateway({"server": {"mqtt_gateway": "10.0.0.2:1883",
                                  "mqtt_gateway_api": "http://10.0.0.9:9007/"}})
    assert url == "http://10.0.0.9:9007"


def test_gateway_falls_back_to_the_local_server_section():
    from core.reminders.dispatcher import _gateway
    url, key = _gateway({}, local={"mqtt_gateway": "10.0.0.2:1883",
                                   "mqtt_signature_key": "from-file"})
    assert url == "http://10.0.0.2:8007"
    assert key == "from-file"


def test_in_memory_config_wins_over_the_local_file():
    from core.reminders.dispatcher import _gateway
    url, key = _gateway({"server": {"mqtt_gateway": "10.0.0.3:1883",
                                    "mqtt_signature_key": "memory"}},
                        local={"mqtt_gateway": "10.0.0.2:1883",
                               "mqtt_signature_key": "from-file"})
    assert url == "http://10.0.0.3:8007"
    assert key == "memory"


class AuthRetryClient:
    def __init__(self):
        self.tokens = []
        self.statuses = [401, 200]

    async def post(self, url, headers=None, json=None):
        self.tokens.append(headers["Authorization"])
        return FakeResponse(self.statuses[len(self.tokens) - 1])


def test_a_401_from_a_timezone_skew_retries_with_the_utc_date(tmp_path):
    import os
    import time as _time
    # 固定本地时区：CI 跑在 UTC，不固定的话「本地日期」与「UTC 日期」相同，
    # 两个 token 会一样，这条测试在本地过、在 CI 挂。
    original_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Shanghai"
    _time.tzset()
    try:
        store = _store(tmp_path)
        now = (datetime.now() + timedelta(days=1)).replace(
            hour=0, minute=30, second=0, microsecond=0).timestamp()
        store.add("dev", "喝水", now + 1)
        store.set_client_id("dev", "cid")
        client = AuthRetryClient()
        dispatcher = ReminderDispatcher(CONFIG, store, writer=_no_line, client=client)

        asyncio.run(dispatcher.tick(now=now + 2))

        assert len(client.tokens) == 2
        assert client.tokens[0] != client.tokens[1]
        assert store.due_all(now=now + 2) == []
    finally:
        if original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original_tz
        _time.tzset()


def test_utc_and_local_tokens_differ_only_across_the_date_boundary():
    from core.reminders.dispatcher import auth_token
    same_day = datetime(2026, 12, 9, 12, 0).timestamp()
    assert auth_token(same_day, "k") == auth_token(same_day, "k", utc=True)


async def _private_config(_device, _client):
    return {"selected_module": {"LLM": "L"},
            "LLM": {"L": {"base_url": "https://api.deepseek.com", "api_key": "k",
                          "model_name": "deepseek-flash"}}}


def test_lines_use_the_device_llm_config(tmp_path):
    store = _store(tmp_path)
    now = time.time()
    rid = store.add("dev", "喝水", now + 30)
    seen = {}

    async def writer(config, text, due_at, **_kwargs):
        seen["config"] = config
        return "早上好，该喝水了"

    dispatcher = ReminderDispatcher(CONFIG, store, writer=writer,
                                    client=FakeClient(200), private_config=_private_config)
    asyncio.run(dispatcher.tick(now=now + 1))

    assert seen["config"]["LLM"]["L"]["model_name"] == "deepseek-flash"
    assert store.get(rid)["spoken_text"] == "早上好，该喝水了"


class CountingClient:
    def __init__(self):
        self.calls = 0

    async def post(self, url, headers=None, json=None):
        self.calls += 1
        return FakeResponse(500)


def test_a_failed_push_is_not_retried_on_every_tick(tmp_path):
    store = _store(tmp_path)
    now = time.time()
    store.add("dev", "喝水", now + 1)
    store.set_client_id("dev", "cid")
    client = CountingClient()
    dispatcher = ReminderDispatcher(CONFIG, store, writer=_no_line, client=client,
                                    private_config=_private_config)

    asyncio.run(dispatcher.tick(now=now + 2))
    asyncio.run(dispatcher.tick(now=now + 6))
    assert client.calls == 1

    asyncio.run(dispatcher.tick(now=now + 130))
    assert client.calls == 2

"""get_weather 的所在地解析、未来天气与接口回退测试。

全部离线：HTTP 层用假的 AsyncClient，工具链路用 monkeypatch 替换。
"""
from datetime import datetime, timedelta

import httpx
import pytest

from core.utils.cache.manager import CacheType, cache_manager
from plugins_func.functions import get_weather as weather_module


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text="", json_error=None):
        self.status_code = status_code
        self.payload = payload
        self.text = text
        self.json_error = json_error

    def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload


class FakeAsyncClient:
    """替身 httpx.AsyncClient，记录被请求的 URL。"""

    requests = []
    responder = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def get(self, url, params=None, headers=None):
        FakeAsyncClient.requests.append({"url": url, "params": params})
        return FakeAsyncClient.responder(url, params)


class FakeConn:
    def __init__(self, plugins=None, client_ip="192.168.50.20"):
        self.config = {"plugins": plugins or {}}
        self.client_ip = client_ip


@pytest.fixture(autouse=True)
def clear_weather_cache():
    """每个用例都从空缓存开始，避免天气缓存串场。"""
    cache_manager.clear(CacheType.WEATHER)
    yield
    cache_manager.clear(CacheType.WEATHER)


@pytest.fixture
def fake_http(monkeypatch):
    FakeAsyncClient.requests = []
    FakeAsyncClient.responder = lambda url, params: FakeResponse(payload={"code": "200"})
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    return FakeAsyncClient


def _daily_forecast(count=7, start=None):
    """按真实日期生成 count 天预报，标签才能和“明天/后天”对上。"""
    start = start or datetime.now()
    weathers = ["多云", "小雨", "晴", "阴", "阵雨", "晴", "多云"]
    return {
        "daily": [
            {
                "fxDate": (start + timedelta(days=index)).strftime("%Y-%m-%d"),
                "textDay": weathers[index % len(weathers)],
                "tempMin": str(10 + index),
                "tempMax": str(20 + index),
            }
            for index in range(count)
        ]
    }


def _config(default_location="杭州", provider="qweather", api_key="k"):
    return {
        "get_weather": {
            "provider": provider,
            "api_key": api_key,
            "api_host": "h",
            "default_location": default_location,
        }
    }


def _install_weather(monkeypatch, daily=None, now=None, city="杭州"):
    """替换城市查询和天气查询，记录调用参数。"""
    calls = {"city": [], "weather": []}

    async def fake_city_info(location, api_key, api_host):
        calls["city"].append(location)
        return {"id": "101", "name": city, "adm2": city}

    async def fake_weather(city_info, api_key, api_host, days=7, include_now=True):
        calls["weather"].append({"days": days, "include_now": include_now})
        payload = now if now is not None else {"now": {"text": "多云", "temp": "21"}}
        return payload, daily if daily is not None else _daily_forecast()

    monkeypatch.setattr(weather_module, "fetch_city_info", fake_city_info)
    monkeypatch.setattr(weather_module, "fetch_weather_data", fake_weather)
    return calls


# ---------------------------------------------------------------------------
# 所在地解析
# ---------------------------------------------------------------------------


async def test_no_location_uses_configured_default_location(monkeypatch):
    calls = _install_weather(monkeypatch)

    response = await weather_module.get_weather(
        FakeConn(_config("杭州")), lang="zh_CN"
    )

    assert calls["city"] == ["杭州"]
    assert "杭州" in response.result


async def test_location_argument_still_goes_through_city_lookup(monkeypatch):
    calls = _install_weather(monkeypatch, city="上海")

    await weather_module.get_weather(
        FakeConn(_config("杭州")), location="上海", lang="zh_CN"
    )

    assert calls["city"] == ["上海"]


async def test_empty_default_location_falls_back_to_server_ip(monkeypatch):
    calls = _install_weather(monkeypatch, city="成都")
    monkeypatch.setattr(
        weather_module, "get_ip_info", lambda ip_addr, logger: {"city": "成都"}
    )

    await weather_module.get_weather(FakeConn(_config("")), lang="zh_CN")

    # 局域网 IP 不该拿去定位，必须传空 IP 让服务端用出口 IP
    assert calls["city"] == ["成都"]


async def test_ip_geolocation_failure_asks_user(monkeypatch):
    calls = _install_weather(monkeypatch)
    monkeypatch.setattr(weather_module, "get_ip_info", lambda ip_addr, logger: {})

    response = await weather_module.get_weather(FakeConn(_config("")), lang="zh_CN")

    assert calls["city"] == []
    assert "询问用户" in response.result


# ---------------------------------------------------------------------------
# 单天 / 范围查询
# ---------------------------------------------------------------------------


async def test_tomorrow_returns_only_one_day(monkeypatch):
    calls = _install_weather(monkeypatch)

    response = await weather_module.get_weather(
        FakeConn(_config("杭州")), date="明天", lang="zh_CN"
    )

    report = response.result
    assert "明天" in report
    assert "今天" not in report
    assert "后天" not in report
    assert "未来" not in report
    # 只要明天，一天就够；不需要实时天气
    assert calls["weather"] == [{"days": 2, "include_now": False}]


async def test_today_single_day_includes_current_conditions(monkeypatch):
    _install_weather(monkeypatch)

    response = await weather_module.get_weather(
        FakeConn(_config("杭州")), date="今天", lang="zh_CN"
    )

    assert "当前多云 21℃" in response.result
    assert "未来" not in response.result


async def test_day_after_tomorrow_is_picked_out(monkeypatch):
    _install_weather(monkeypatch)

    response = await weather_module.get_weather(
        FakeConn(_config("杭州")), date="后天", lang="zh_CN"
    )

    assert "后天" in response.result
    # 后天那天下的是“晴”（_daily_forecast 的第 3 天）
    assert "晴" in response.result


async def test_default_range_lists_three_days(monkeypatch):
    _install_weather(monkeypatch)

    response = await weather_module.get_weather(FakeConn(_config("杭州")), lang="zh_CN")

    report = response.result
    assert "未来3天预报" in report
    assert "今天" in report and "明天" in report and "后天" in report
    assert "阴" not in report  # 第 4 天才阴，不应出现在 3 天概览里


async def test_days_parameter_is_clamped(monkeypatch):
    calls = _install_weather(monkeypatch)

    await weather_module.get_weather(
        FakeConn(_config("杭州")), days=99, lang="zh_CN"
    )

    assert calls["weather"][0]["days"] == 7


async def test_natural_language_range_uses_requested_days(monkeypatch):
    _install_weather(monkeypatch)

    response = await weather_module.get_weather(
        FakeConn(_config("杭州")), date="未来三天", lang="zh_CN"
    )

    assert "未来3天预报" in response.result


async def test_invalid_date_returns_hint_instead_of_calling_api(monkeypatch):
    calls = _install_weather(monkeypatch)

    response = await weather_module.get_weather(
        FakeConn(_config("杭州")), date="下个月", lang="zh_CN"
    )

    assert calls["city"] == []
    assert "未来6天" in response.result


async def test_cache_is_split_between_today_and_tomorrow(monkeypatch):
    calls = _install_weather(monkeypatch)
    conn = FakeConn(_config("杭州"))

    tomorrow = await weather_module.get_weather(conn, date="明天", lang="zh_CN")
    today = await weather_module.get_weather(conn, date="今天", lang="zh_CN")

    assert len(calls["city"]) == 2
    assert "明天" in tomorrow.result and "今天" not in tomorrow.result
    assert "今天" in today.result


async def test_same_day_query_hits_cache(monkeypatch):
    calls = _install_weather(monkeypatch)
    conn = FakeConn(_config("杭州"))

    first = await weather_module.get_weather(conn, date="明天", lang="zh_CN")
    second = await weather_module.get_weather(conn, date="明天", lang="zh_CN")

    assert len(calls["city"]) == 1
    assert first.result == second.result


# ---------------------------------------------------------------------------
# 7d -> 3d 回退
# ---------------------------------------------------------------------------


async def test_seven_day_failure_falls_back_to_three_day(fake_http):
    def responder(url, params):
        if url.endswith("/now"):
            return FakeResponse(payload={"code": "200", "now": {"text": "晴"}})
        if url.endswith("/7d"):
            return FakeResponse(status_code=403, payload={"code": "403"})
        if url.endswith("/3d"):
            return FakeResponse(
                payload={"code": "200", "daily": [{"fxDate": "2026-11-20"}]}
            )
        return FakeResponse(status_code=404, payload={"code": "404"})

    fake_http.responder = responder

    now, daily = await weather_module.fetch_weather_data(
        {"id": "1"}, "key", "host", days=5
    )

    endpoints = [item["url"].rsplit("/", 1)[-1] for item in fake_http.requests]
    assert endpoints == ["now", "7d", "3d"]
    assert daily["daily"][0]["fxDate"] == "2026-11-20"


async def test_short_range_does_not_touch_seven_day_endpoint(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        payload={"code": "200", "now": {}, "daily": []}
    )

    await weather_module.fetch_weather_data({"id": "1"}, "key", "host", days=3)

    endpoints = [item["url"].rsplit("/", 1)[-1] for item in fake_http.requests]
    assert "7d" not in endpoints
    assert endpoints.count("3d") == 1


async def test_non_json_weather_response_does_not_raise(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        text="<html>", json_error=ValueError("not json")
    )

    assert await weather_module.fetch_weather_data({"id": "1"}, "key", "host") is None


# ---------------------------------------------------------------------------
# 日期解析
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("今天", 0),
        ("明天", 1),
        ("后天", 2),
        ("3天后", 3),
        ("三天后", 3),
        ("周六", 1),
        ("星期日", 2),
        ("saturday", 1),
        ("2026-11-22", 2),
        ("11月22日", 2),
    ],
)
def test_resolve_day_offset(text, expected):
    today = datetime(2026, 11, 20)  # 周五

    assert weather_module.resolve_day_offset(text, today) == (expected, None)


@pytest.mark.parametrize("text", ["", None])
def test_empty_date_means_range_mode(text):
    assert weather_module.resolve_day_offset(text) == (None, None)


@pytest.mark.parametrize("text", ["10天后", "2026-12-01"])
def test_out_of_range_date_is_rejected(text):
    offset, error = weather_module.resolve_day_offset(text, datetime(2026, 11, 20))

    assert offset is None
    assert error


def test_day_label_uses_weekday_for_far_days():
    assert weather_module.day_label(0) == "今天"
    assert weather_module.day_label(1) == "明天"
    assert weather_module.day_label(2) == "后天"
    assert weather_module.day_label(4, "2026-11-24") == "周二"


def test_resolve_weekend_to_saturday_and_sunday():
    result = weather_module.resolve_date_query("周末", today=datetime(2026, 11, 20))

    assert result == {"kind": "range", "start": 1, "count": 2, "error": None}


def test_resolve_weekend_when_today_is_sunday():
    result = weather_module.resolve_date_query("周末", today=datetime(2026, 11, 22))

    assert (result["kind"], result["start"], result["count"]) == ("range", 0, 1)


def test_single_day_report_is_short():
    report = weather_module.build_single_day_report(
        "杭州",
        {
            "offset": 1,
            "date": (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d"),
            "label": "明天",
            "weather": "小雨",
            "low": "10",
            "high": "18",
            "raw": {},
        },
    )

    assert "杭州明天" in report
    assert "气温 10~18℃" in report
    assert "带伞" in report
    assert report.count("。") <= 2


# ---------------------------------------------------------------------------
# Open-Meteo（默认 provider）
# ---------------------------------------------------------------------------


def _open_meteo_daily(count=7):
    start = datetime.now()
    weathers = ["多云", "小雨", "晴", "阴", "阵雨", "晴", "多云"]
    return {
        "daily": [
            {
                "fxDate": (start + timedelta(days=index)).strftime("%Y-%m-%d"),
                "textDay": weathers[index % len(weathers)],
                "tempMin": str(10 + index),
                "tempMax": str(20 + index),
            }
            for index in range(count)
        ]
    }


def _open_meteo_config(default_location="苏州"):
    return {
        "get_weather": {
            "provider": "open_meteo",
            "default_location": default_location,
        }
    }


def _auto_config(default_location="苏州"):
    return {"get_weather": {"default_location": default_location}}


def _install_open_meteo(monkeypatch, daily=None, now=None, place="default"):
    calls = {"geo": [], "forecast": []}

    async def fake_geocode(name, lang="zh_CN"):
        calls["geo"].append((name, lang))
        if place == "default":
            return {"name": "苏州", "latitude": 31.3, "longitude": 120.6}
        return place

    async def fake_forecast(geo, days=7, include_now=True, lang="zh_CN"):
        calls["forecast"].append(
            {"days": days, "include_now": include_now, "lat": geo.get("latitude")}
        )
        current = now if now is not None else {"text": "多云", "temp": "21"}
        return current, (daily if daily is not None else _open_meteo_daily())

    monkeypatch.setattr(weather_module, "geocode_open_meteo", fake_geocode)
    monkeypatch.setattr(weather_module, "fetch_open_meteo_forecast", fake_forecast)
    return calls


async def test_no_provider_configured_uses_auto_chain(monkeypatch):
    calls = _install_open_meteo(monkeypatch)
    monkeypatch.setattr(
        weather_module,
        "fetch_city_info",
        _async_value_raises("qweather 不该被调用"),
    )

    response = await weather_module.get_weather(
        FakeConn(_auto_config()), lang="zh_CN"
    )

    # auto 先走 Open-Meteo，成功就不该再请求 wttr
    assert calls["geo"] == [("苏州", "zh_CN")]
    assert "苏州" in response.result


async def test_qweather_without_api_key_falls_back_to_open_meteo(monkeypatch):
    calls = _install_open_meteo(monkeypatch)
    qweather_calls = []

    async def fake_city_info(*args, **kwargs):
        qweather_calls.append(args)
        return {"id": "1", "name": "杭州"}

    monkeypatch.setattr(weather_module, "fetch_city_info", fake_city_info)

    response = await weather_module.get_weather(
        FakeConn(_config(provider="qweather", api_key="")), lang="zh_CN"
    )

    assert qweather_calls == []
    assert calls["geo"] == [("杭州", "zh_CN")]
    assert "苏州" in response.result


async def test_open_meteo_geocodes_and_forecasts(monkeypatch):
    calls = _install_open_meteo(monkeypatch)

    await weather_module.get_weather(
        FakeConn(_open_meteo_config("苏州")), location="苏州", lang="zh_CN"
    )

    assert calls["geo"] == [("苏州", "zh_CN")]
    assert calls["forecast"][0]["lat"] == 31.3


async def test_open_meteo_geocode_miss_returns_friendly_message(monkeypatch):
    calls = _install_open_meteo(monkeypatch, place=None)

    response = await weather_module.get_weather(
        FakeConn(_open_meteo_config("不存在的地名")),
        location="不存在的地名",
        lang="zh_CN",
    )

    assert calls["forecast"] == []
    assert "没找到" in response.result


async def test_open_meteo_single_day_picks_tomorrow(monkeypatch):
    calls = _install_open_meteo(monkeypatch)

    response = await weather_module.get_weather(
        FakeConn(_open_meteo_config("苏州")), date="明天", lang="zh_CN"
    )

    assert "明天" in response.result
    assert "今天" not in response.result
    assert calls["forecast"] == [{"days": 2, "include_now": False, "lat": 31.3}]


async def test_open_meteo_today_includes_current(monkeypatch):
    _install_open_meteo(monkeypatch)

    response = await weather_module.get_weather(
        FakeConn(_open_meteo_config("苏州")), date="今天", lang="zh_CN"
    )

    assert "当前多云 21℃" in response.result


async def test_open_meteo_default_range_is_three_days(monkeypatch):
    _install_open_meteo(monkeypatch)

    response = await weather_module.get_weather(
        FakeConn(_open_meteo_config("苏州")), lang="zh_CN"
    )

    assert "未来3天预报" in response.result


async def test_open_meteo_cache_not_shared_between_days(monkeypatch):
    calls = _install_open_meteo(monkeypatch)
    conn = FakeConn(_open_meteo_config("苏州"))

    tomorrow = await weather_module.get_weather(conn, date="明天", lang="zh_CN")
    today = await weather_module.get_weather(conn, date="今天", lang="zh_CN")

    assert len(calls["geo"]) == 2
    assert "明天" in tomorrow.result and "今天" not in tomorrow.result
    assert "今天" in today.result


async def test_open_meteo_geocoding_hit(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        payload={
            "results": [
                {
                    "name": "苏州",
                    "latitude": 31.30408,
                    "longitude": 120.59538,
                    "admin1": "江苏",
                }
            ]
        }
    )

    place = await weather_module.geocode_open_meteo("苏州", "zh_CN")

    assert place["name"] == "苏州"
    sent = fake_http.requests[0]
    assert sent["url"] == weather_module.OPEN_METEO_GEOCODE_URL
    assert sent["params"] == {
        "name": "苏州",
        "count": 1,
        "language": "zh",
        "format": "json",
    }


async def test_open_meteo_geocoding_miss(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        payload={"generationtime_ms": 0.1}
    )

    assert await weather_module.geocode_open_meteo("不存在的地名", "zh_CN") is None


async def test_open_meteo_geocoding_strips_city_suffix(fake_http):
    """实测“苏州市”查不到、“苏州”能查到，所以要能自动去掉“市”。"""

    def responder(url, params):
        if params["name"] == "苏州市":
            return FakeResponse(payload={"generationtime_ms": 0.1})
        return FakeResponse(
            payload={"results": [{"name": "苏州", "latitude": 31.3, "longitude": 120.6}]}
        )

    fake_http.responder = responder

    place = await weather_module.geocode_open_meteo("苏州市", "zh_CN")

    assert place["name"] == "苏州"
    assert [item["params"]["name"] for item in fake_http.requests] == ["苏州市", "苏州"]


async def test_open_meteo_english_language_uses_en_geocoding(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        payload={"results": [{"name": "Suzhou", "latitude": 31.3, "longitude": 120.6}]}
    )

    await weather_module.geocode_open_meteo("苏州", "en_US")

    assert fake_http.requests[0]["params"]["language"] == "en"


@pytest.mark.parametrize(
    "code, expected",
    [
        (0, "晴"),
        (1, "晴间多云"),
        (2, "多云"),
        (3, "阴"),
        (45, "雾"),
        (48, "雾"),
        (51, "毛毛雨"),
        (55, "浓毛毛雨"),
        (56, "冻毛毛雨"),
        (61, "小雨"),
        (63, "中雨"),
        (65, "大雨"),
        (66, "冻雨"),
        (71, "小雪"),
        (73, "中雪"),
        (75, "大雪"),
        (77, "米雪"),
        (80, "小阵雨"),
        (81, "阵雨"),
        (82, "强阵雨"),
        (85, "小阵雪"),
        (86, "大阵雪"),
        (95, "雷阵雨"),
        (96, "雷阵雨伴冰雹"),
        (99, "强雷阵雨伴冰雹"),
    ],
)
def test_wmo_code_mapping_zh(code, expected):
    assert weather_module.wmo_weather_text(code, "zh_CN") == expected


@pytest.mark.parametrize(
    "code, expected",
    [(0, "Clear sky"), (2, "Partly cloudy"), (95, "Thunderstorm")],
)
def test_wmo_code_mapping_en(code, expected):
    assert weather_module.wmo_weather_text(code, "en_US") == expected


def test_wmo_unknown_code():
    assert weather_module.wmo_weather_text(1234, "zh_CN") == "未知"
    assert weather_module.wmo_weather_text(1234, "en_US") == "Unknown"


def _open_meteo_payload():
    return {
        "current": {
            "temperature_2m": 21.6,
            "relative_humidity_2m": 60,
            "apparent_temperature": 20.2,
            "weather_code": 2,
            "wind_speed_10m": 8.1,
            "wind_direction_10m": 287,
            "pressure_msl": 1027.5,
            "precipitation": 0.0,
        },
        "daily": {
            "time": ["2026-11-20", "2026-11-21"],
            "weather_code": [2, 61],
            "temperature_2m_max": [24.4, 19.6],
            "temperature_2m_min": [15.2, 14.4],
        },
    }


async def test_open_meteo_forecast_maps_fields(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        payload=_open_meteo_payload()
    )

    now, daily = await weather_module.fetch_open_meteo_forecast(
        {"latitude": 31.3, "longitude": 120.6}, days=2, include_now=True, lang="zh_CN"
    )

    assert now["text"] == "多云"
    assert now["temp"] == "22"
    assert now["feelsLike"] == "20"
    assert now["humidity"] == "60"
    assert now["windDir"] == "西风"
    assert now["windSpeed"] == "8公里/小时"
    assert now["windScale"] == "2级"
    assert now["pressure"] == "1028"
    assert now["precip"] == "0.0"
    assert daily["daily"][0] == {
        "fxDate": "2026-11-20",
        "textDay": "多云",
        "tempMax": "24",
        "tempMin": "15",
    }
    assert daily["daily"][1]["textDay"] == "小雨"

    sent = fake_http.requests[0]
    assert sent["url"] == weather_module.OPEN_METEO_FORECAST_URL
    assert sent["params"]["forecast_days"] == 2
    assert sent["params"]["timezone"] == "auto"
    assert sent["params"]["wind_speed_unit"] == "kmh"
    assert "wind_direction_10m" in sent["params"]["current"]


async def test_open_meteo_forecast_caps_at_seven_days(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        payload=_open_meteo_payload()
    )

    await weather_module.fetch_open_meteo_forecast(
        {"latitude": 31.3, "longitude": 120.6}, days=99
    )

    assert fake_http.requests[0]["params"]["forecast_days"] == 7


async def test_open_meteo_forecast_without_daily_returns_none(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        payload={"current": _open_meteo_payload()["current"]}
    )

    assert (
        await weather_module.fetch_open_meteo_forecast(
            {"latitude": 31.3, "longitude": 120.6}
        )
        is None
    )


async def test_open_meteo_http_error_returns_none(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        status_code=400, payload={"error": True, "reason": "bad request"}
    )

    assert (
        await weather_module.fetch_open_meteo_forecast(
            {"latitude": 31.3, "longitude": 120.6}
        )
        is None
    )


def _async_value_raises(message):
    async def _inner(*args, **kwargs):
        raise AssertionError(message)

    return _inner


# ---------------------------------------------------------------------------
# wttr.in 与 auto 降级链
# ---------------------------------------------------------------------------


def _wttr_payload(with_lang_zh=True):
    def node(zh, en):
        item = {"weatherDesc": [{"value": en}]}
        if with_lang_zh:
            item["lang_zh"] = [{"value": zh}]
        return item

    hourly = [node("多云", "Partly cloudy") for _ in range(8)]
    return {
        "current_condition": [
            {
                "temp_C": "7",
                "FeelsLikeC": "4",
                "humidity": "64",
                "windspeedKmph": "8",
                "winddir16Point": "W",
                "pressure": "1028",
                "precipMM": "0.0",
                **node("晴", "Sunny"),
            }
        ],
        "weather": [
            {
                "date": "2026-11-21",
                "maxtempC": "14",
                "mintempC": "5",
                "hourly": hourly,
            },
            {
                "date": "2026-11-22",
                "maxtempC": "16",
                "mintempC": "6",
                "hourly": hourly,
            },
        ],
    }


async def test_wttr_maps_fields(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(payload=_wttr_payload())

    now, daily = await weather_module.fetch_wttr_weather(
        "苏州", days=2, include_now=True, lang="zh_CN"
    )

    assert now["text"] == "晴"
    assert now["temp"] == "7"
    assert now["feelsLike"] == "4"
    assert now["humidity"] == "64"
    assert now["windDir"] == "西风"
    assert now["windSpeed"] == "8公里/小时"
    assert now["windScale"] == "2级"
    assert now["pressure"] == "1028"
    assert now["precip"] == "0.0"
    assert daily["daily"][0] == {
        "fxDate": "2026-11-21",
        "textDay": "多云",
        "tempMax": "14",
        "tempMin": "5",
    }
    sent = fake_http.requests[0]
    assert sent["url"] == "https://wttr.in/%E8%8B%8F%E5%B7%9E"
    assert sent["params"] == {"format": "j1", "lang": "zh"}


async def test_wttr_prefers_lang_zh(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(payload=_wttr_payload(True))

    now, daily = await weather_module.fetch_wttr_weather("苏州", lang="zh_CN")

    assert now["text"] == "晴"
    assert daily["daily"][0]["textDay"] == "多云"


async def test_wttr_falls_back_to_weather_desc(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(
        payload=_wttr_payload(False)
    )

    now, daily = await weather_module.fetch_wttr_weather("苏州", lang="zh_CN")

    assert now["text"] == "Sunny"
    assert daily["daily"][0]["textDay"] == "Partly cloudy"


async def test_wttr_english_lang_prefers_weather_desc(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(payload=_wttr_payload(True))

    now, _ = await weather_module.fetch_wttr_weather("Suzhou", lang="en_US")

    assert now["text"] == "Sunny"
    assert now["windDir"] == "W"
    assert now["windSpeed"] == "8 km/h"


@pytest.mark.parametrize(
    "abbr, expected",
    [
        ("N", "北风"),
        ("E", "东风"),
        ("SSE", "东南偏南风"),
        ("SW", "西南风"),
        ("WNW", "西北偏西风"),
        ("NNW", "西北偏北风"),
    ],
)
def test_wttr_wind_abbr_mapping(abbr, expected):
    assert weather_module._wind_direction_from_abbr(abbr, "zh_CN") == expected


def test_wttr_wind_abbr_english_passthrough():
    assert weather_module._wind_direction_from_abbr("sse", "en_US") == "SSE"


async def test_auto_falls_back_to_wttr_on_open_meteo_timeout(fake_http):
    geocode_attempts = []

    def responder(url, params):
        if "geocoding-api" in url:
            geocode_attempts.append(url)
            raise httpx.ReadTimeout("timed out")
        if "wttr.in" in url:
            return FakeResponse(payload=_wttr_payload())
        return FakeResponse(status_code=404, payload={})

    fake_http.responder = responder

    response = await weather_module.get_weather(
        FakeConn(_auto_config("苏州")), lang="zh_CN"
    )

    assert "苏州" in response.result
    assert "当前天气: 晴" in response.result
    # 连接失败重试一次，共 2 次
    assert len(geocode_attempts) == 2


async def test_auto_open_meteo_transport_failure_retries_once(fake_http):
    attempts = []

    def responder(url, params):
        attempts.append(url)
        raise httpx.ConnectError("refused")

    fake_http.responder = responder

    result = await weather_module.geocode_open_meteo("苏州", "zh_CN")

    assert result is weather_module.GEOCODE_UNAVAILABLE
    assert len(attempts) == 2


async def test_auto_both_sources_fail_returns_friendly_message(fake_http):
    def responder(url, params):
        if "geocoding-api" in url:
            raise httpx.ConnectError("refused")
        return FakeResponse(status_code=500, text="Unknown location")

    fake_http.responder = responder

    response = await weather_module.get_weather(
        FakeConn(_auto_config("苏州")), lang="zh_CN"
    )

    assert response.result is None
    assert response.response == "天气服务暂时不可用，请稍后再试"


async def test_forced_wttr_does_not_call_open_meteo(monkeypatch):
    monkeypatch.setattr(
        weather_module,
        "geocode_open_meteo",
        _async_value_raises("强制 wttr 时不该走 Open-Meteo"),
    )

    async def fake_wttr(location, days=7, include_now=True, lang="zh_CN"):
        return {"text": "晴", "temp": "7"}, _open_meteo_daily()

    monkeypatch.setattr(weather_module, "fetch_wttr_weather", fake_wttr)

    response = await weather_module.get_weather(
        FakeConn({"get_weather": {"provider": "wttr", "default_location": "苏州"}}),
        lang="zh_CN",
    )

    assert "苏州" in response.result
    assert "晴" in response.result


async def test_wttr_forecast_respects_requested_days(fake_http):
    fake_http.responder = lambda url, params: FakeResponse(payload=_wttr_payload())

    await weather_module.fetch_wttr_weather("苏州", days=1)

    assert fake_http.requests[0]["params"]["format"] == "j1"


async def test_geocode_transport_failure_skips_suffix_variant(fake_http):
    """网络失败时换“去市”写法重试没意义，只应重试同一个请求一次。"""
    attempts = []

    def responder(url, params):
        attempts.append(params["name"])
        raise httpx.ReadTimeout("timed out")

    fake_http.responder = responder

    result = await weather_module.geocode_open_meteo("苏州市", "zh_CN")

    assert result is weather_module.GEOCODE_UNAVAILABLE
    assert attempts == ["苏州市", "苏州市"]

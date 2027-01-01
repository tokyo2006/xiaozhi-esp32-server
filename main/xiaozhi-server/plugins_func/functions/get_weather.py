import asyncio
import datetime
import re
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup
from config.logger import setup_logging
from plugins_func.register import register_function, ToolType, ActionResponse, Action
from core.utils.util import get_ip_info
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__
logger = setup_logging()

GET_WEATHER_FUNCTION_DESC = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": (
            "查询天气。用户没有给出地点（例如只说“今天天气怎么样”）时不要传 location，"
            "工具会自动查询用户所在地（配置的默认城市，否则按服务器出口 IP 定位）的天气。"
            "用户提到其他城市时，把城市名传给 location。"
            "支持未来天气：问“明天/后天/N天后/周六/周末/某月某日”时把时间词传给 date，"
            "工具会自己挑出对应日期；问“未来几天”时用 days 指定天数（1-7，默认 3）。"
            "问具体某一天时只回一天，适合语音播报；不要在问具体某一天时同时传 days。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "location": {
                    "type": "string",
                    "description": (
                        "地点名，例如杭州、上海。可选参数：不提供表示查询用户所在地；"
                        "省份默认用省会城市，非城市地名默认用该地所在省份的省会城市。"
                    ),
                },
                "lang": {
                    "type": "string",
                    "description": "返回用户使用的语言code，例如zh_CN/zh_HK/en_US/ja_JP等，默认zh_CN",
                },
                "date": {
                    "type": "string",
                    "description": (
                        "要查询的某一天或某个范围，可选。可填 今天/明天/后天/N天后/周六/"
                        "星期六/周末/未来三天/2026-11-22/11月22日 等。"
                        "传具体某一天时只返回那一天；传“周末/未来三天”这类就按范围返回。"
                        "不传则返回当天实况加未来几天概览。"
                    ),
                },
                "days": {
                    "type": "integer",
                    "description": (
                        "未来几天概览的天数，1-7，默认3。只有用户问“未来三天/一周/周末天气”"
                        "这类范围问题时才设置；问具体某一天请用 date，不要传 days。"
                    ),
                },
            },
            "required": ["lang"],
        },
    },
}

# 仓库里不再预置和风天气的凭据，自己部署的人得自己去申请一个
WEATHER_CREDENTIAL_HINT = (
    "尚未配置和风天气 api_key，请参考 docs/weather-integration.md 申请后填入"
)
WEATHER_HOST_HINT = (
    "尚未配置和风天气 api_host，请参考 docs/weather-integration.md 申请后填入"
)

# 上游挂着的时候每次提问都要把整条链路重走一遍，用户要等二十几秒。
# 失败结果短时间内不会变，先记下来直接回
WEATHER_FAILURE_TTL = 300

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/92.0.4515.107 Safari/537.36"
    )
}

# 天气代码 https://dev.qweather.com/docs/resource/icons/#weather-icons
WEATHER_CODE_MAP = {
    "100": "晴",
    "101": "多云",
    "102": "少云",
    "103": "晴间多云",
    "104": "阴",
    "150": "晴",
    "151": "多云",
    "152": "少云",
    "153": "晴间多云",
    "300": "阵雨",
    "301": "强阵雨",
    "302": "雷阵雨",
    "303": "强雷阵雨",
    "304": "雷阵雨伴有冰雹",
    "305": "小雨",
    "306": "中雨",
    "307": "大雨",
    "308": "极端降雨",
    "309": "毛毛雨/细雨",
    "310": "暴雨",
    "311": "大暴雨",
    "312": "特大暴雨",
    "313": "冻雨",
    "314": "小到中雨",
    "315": "中到大雨",
    "316": "大到暴雨",
    "317": "暴雨到大暴雨",
    "318": "大暴雨到特大暴雨",
    "350": "阵雨",
    "351": "强阵雨",
    "399": "雨",
    "400": "小雪",
    "401": "中雪",
    "402": "大雪",
    "403": "暴雪",
    "404": "雨夹雪",
    "405": "雨雪天气",
    "406": "阵雨夹雪",
    "407": "阵雪",
    "408": "小到中雪",
    "409": "中到大雪",
    "410": "大到暴雪",
    "456": "阵雨夹雪",
    "457": "阵雪",
    "499": "雪",
    "500": "薄雾",
    "501": "雾",
    "502": "霾",
    "503": "扬沙",
    "504": "浮尘",
    "507": "沙尘暴",
    "508": "强沙尘暴",
    "509": "浓雾",
    "510": "强浓雾",
    "511": "中度霾",
    "512": "重度霾",
    "513": "严重霾",
    "514": "大雾",
    "515": "特强浓雾",
    "900": "热",
    "901": "冷",
    "999": "未知",
}

WEEKDAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

OPEN_METEO_GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
WTTR_URL = "https://wttr.in/{city}"

# 地理编码请求全部失败（网络/超时）时返回的哨兵，区别于“查无此地”
GEOCODE_UNAVAILABLE = object()

# 每个数据源：连接 5s、读 8s；传输失败重试 1 次（共 2 次）
SOURCE_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
SOURCE_MAX_ATTEMPTS = 2

# WMO weather code 中文/英文映射（Open-Meteo 文档 4677 表）
WMO_CODE_MAP_ZH = {
    0: "晴",
    1: "晴间多云",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾",
    51: "毛毛雨",
    53: "毛毛雨",
    55: "浓毛毛雨",
    56: "冻毛毛雨",
    57: "冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "小阵雨",
    81: "阵雨",
    82: "强阵雨",
    85: "小阵雪",
    86: "大阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷阵雨伴冰雹",
}

WMO_CODE_MAP_EN = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}

# 8 方位，索引 = round(角度 / 45) % 8
_WIND_DIRECTIONS_ZH = ("北风", "东北风", "东风", "东南风", "南风", "西南风", "西风", "西北风")
_WIND_DIRECTIONS_EN = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")

# wttr.in 的 winddir16Point 是 16 方位缩写，映射成中文
_WIND_ABBR_ZH = {
    "N": "北风",
    "NNE": "北偏东风",
    "NE": "东北风",
    "ENE": "东北偏东风",
    "E": "东风",
    "ESE": "东南偏东风",
    "SE": "东南风",
    "SSE": "东南偏南风",
    "S": "南风",
    "SSW": "西南偏南风",
    "SW": "西南风",
    "WSW": "西南偏西风",
    "W": "西风",
    "WNW": "西北偏西风",
    "NW": "西北风",
    "NNW": "西北偏北风",
}


_CN_NUMBERS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

_EN_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

_ISO_DATE_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_MONTH_DAY_CN_RE = re.compile(r"^(\d{1,2})月(\d{1,2})[日号]?$")
_MONTH_DAY_SLASH_RE = re.compile(r"^(\d{1,2})[-/](\d{1,2})$")
_WEEKDAY_CN_RE = re.compile(r"^(?:周|週|星期|礼拜|禮拜)([一二三四五六日天1-7])$")
_DAYS_LATER_CN_RE = re.compile(r"^([0-9]+|[一二两三四五六七八九十]+)天(?:以?[后後])$")
_DAYS_LATER_EN_RE = re.compile(r"^(?:in)?([0-9]+)days?(?:later|fromnow)$")


WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# 报告里的「今天」按北京时间算。默认部署的服务器时区是 UTC，国内用户北京时间
# 凌晨到早上八点这段时间服务器还在昨天，「今天」会说错一整天。
# 时区自己造，不依赖 zoneinfo：容器和 Windows 上不一定有 tzdata
BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8))

# 网页上写的是符号单位，报告里统一用中文，两条路径读出来的东西才对得上
UNIT_NAMES = {
    "km/h": "公里/小时",
    "km": "公里",
    "mm": "毫米",
    "hpa": "百帕",
    "°": "℃",
    "°c": "℃",
}

# 网页上的参数名和接口返回的不一样，报告里用接口那套
ITEM_NAMES = {
    "大气压": "气压",
    "相对湿度": "湿度",
}

# 天气代码 https://dev.qweather.com/docs/resource/icons/#weather-icons
WEATHER_CODE_MAP = {
    "100": "晴",
    "101": "多云",
    "102": "少云",
    "103": "晴间多云",
    "104": "阴",
    "150": "晴",
    "151": "多云",
    "152": "少云",
    "153": "晴间多云",
    "300": "阵雨",
    "301": "强阵雨",
    "302": "雷阵雨",
    "303": "强雷阵雨",
    "304": "雷阵雨伴有冰雹",
    "305": "小雨",
    "306": "中雨",
    "307": "大雨",
    "308": "极端降雨",
    "309": "毛毛雨/细雨",
    "310": "暴雨",
    "311": "大暴雨",
    "312": "特大暴雨",
    "313": "冻雨",
    "314": "小到中雨",
    "315": "中到大雨",
    "316": "大到暴雨",
    "317": "暴雨到大暴雨",
    "318": "大暴雨到特大暴雨",
    "350": "阵雨",
    "351": "强阵雨",
    "399": "雨",
    "400": "小雪",
    "401": "中雪",
    "402": "大雪",
    "403": "暴雪",
    "404": "雨夹雪",
    "405": "雨雪天气",
    "406": "阵雨夹雪",
    "407": "阵雪",
    "408": "小到中雪",
    "409": "中到大雪",
    "410": "大到暴雪",
    "456": "阵雨夹雪",
    "457": "阵雪",
    "499": "雪",
    "500": "薄雾",
    "501": "雾",
    "502": "霾",
    "503": "扬沙",
    "504": "浮尘",
    "507": "沙尘暴",
    "508": "强沙尘暴",
    "509": "浓雾",
    "510": "强浓雾",
    "511": "中度霾",
    "512": "重度霾",
    "513": "严重霾",
    "514": "大雾",
    "515": "特强浓雾",
    "900": "热",
    "901": "冷",
    "999": "未知",
}


def format_observation_time(raw_time):
    """接口的观测时间带 T，报告里换成空格分隔"""
    if not raw_time:
        return None
    return str(raw_time).replace("T", " ", 1)


def beijing_today(now=None):
    """
    北京时间今天是哪天

    服务器本地时区不能拿来当准：默认部署写的是 UTC，国内用户北京时间凌晨到
    早上八点这段时间，服务器还在昨天，「今天」会说错一整天。
    """
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    return now.astimezone(BEIJING_TZ).date()


def format_forecast_date(raw_date, today=None):
    """
    预报日期统一成 今天/明天/后天 或者 星期加月日

    接口给的是 2026-10-24 这种写法，网页上写的是 今天10月24日，
    两条路径各写各的，用户听不出来是同一份数据。统一成一种写法。
    """
    if not raw_date:
        return raw_date
    text = str(raw_date).strip()
    today = today or beijing_today()

    iso = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if iso:
        year = int(iso.group(1))
        month = int(iso.group(2))
        day = int(iso.group(3))
    else:
        found = re.search(r"(\d{1,2})月(\d{1,2})日", text)
        if not found:
            return text
        year = today.year
        month = int(found.group(1))
        day = int(found.group(2))

    try:
        date_value = datetime.date(year, month, day)
    except ValueError:
        return text

    # 网页日期不带年份，跨年时按今年拼会比今天早，早了就归到明年
    if not iso and date_value < today:
        try:
            date_value = datetime.date(year + 1, month, day)
        except ValueError:
            return text

    delta = (date_value - today).days
    if delta == 0:
        prefix = "今天"
    elif delta == 1:
        prefix = "明天"
    elif delta == 2:
        prefix = "后天"
    else:
        prefix = WEEKDAY_NAMES[date_value.weekday()]
    return f"{prefix}{month}月{day}日"


def normalize_unit(value):
    """单位符号转中文写法，无法识别的原样返回"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return text
    matched = re.fullmatch(r"(.+?)([a-zA-Z°℃/]+)", text)
    if not matched:
        return text
    unit = matched.group(2).lower()
    if unit not in UNIT_NAMES:
        return text
    return f"{matched.group(1)}{UNIT_NAMES[unit]}"


def normalize_temperature(value):
    """温度只留数值，单位在报告里统一写一次"""
    if value is None:
        return None
    matched = re.match(r"-?\d+(?:\.\d+)?", str(value).strip())
    return matched.group(0) if matched else None


def normalize_wind_scale(value):
    """风力统一成 3级 这种带单位的写法"""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.endswith("级"):
        return text
    return f"{text}级"


async def fetch_city_info(location, api_key, api_host):
    url = f"https://{api_host}/geo/v2/city/lookup"
    response = None
    for attempt in range(1, SOURCE_MAX_ATTEMPTS + 1):
        try:
            async with httpx.AsyncClient(timeout=SOURCE_TIMEOUT) as client:
                response = await client.get(
                    url,
                    params={
                        "key": api_key,
                        "location": location,
                        "lang": "zh",
                        "number": 1,
                    },
                    headers=HEADERS,
                )
            break
        except Exception as e:
            logger.bind(tag=TAG).warning(
                f"获取天气城市请求失败（第 {attempt}/{SOURCE_MAX_ATTEMPTS} 次）："
                f"{location} {e}"
            )
            response = None
    if response is None:
        return None
    try:
        data = response.json()
    except ValueError:
        logger.bind(tag=TAG).error(
            f"获取天气城市失败：HTTP {response.status_code} 返回了非 JSON 内容"
        )
        return None
    if not isinstance(data, dict):
        logger.bind(tag=TAG).error("获取天气城市失败：响应不是 JSON 对象")
        return None
    if response.status_code != 200 or data.get("code") != "200":
        logger.bind(tag=TAG).error(
            f"获取天气城市失败：HTTP {response.status_code}，代码 {data.get('code')}"
        )
        return None
    return data.get("location", [])[0] if data.get("location") else None


async def _request_weather_json(client, url, params):
    """请求和风天气 JSON 接口，传输失败重试 1 次，任何异常只记日志。"""
    for attempt in range(1, SOURCE_MAX_ATTEMPTS + 1):
        try:
            response = await client.get(url, params=params, headers=HEADERS)
        except Exception as e:
            logger.bind(tag=TAG).warning(
                f"请求天气接口异常（第 {attempt}/{SOURCE_MAX_ATTEMPTS} 次）："
                f"{url} {e}"
            )
            continue
        break
    else:
        return None

    try:
        data = response.json()
    except ValueError:
        logger.bind(tag=TAG).error(
            f"天气接口返回非 JSON：{url} HTTP {response.status_code}"
        )
        return None
    if not isinstance(data, dict):
        logger.bind(tag=TAG).error(f"天气接口返回非 JSON 对象：{url}")
        return None
    if response.status_code != 200 or str(data.get("code")) != "200":
        logger.bind(tag=TAG).warning(
            f"天气接口返回错误：{url} HTTP {response.status_code}，"
            f"代码 {data.get('code')}"
        )
        return None
    return data


async def _request_daily_forecast(client, base_url, params, days):
    """取未来预报。7d 端点免费套餐未必可用，失败后退到 3d。"""
    endpoints = ["7d", "3d"] if days > 3 else ["3d"]
    for endpoint in endpoints:
        data = await _request_weather_json(
            client, f"{base_url}/{endpoint}", params
        )
        if data is not None:
            if endpoint == "3d" and days > 3:
                logger.bind(tag=TAG).warning(
                    f"7d 接口不可用，{days} 天预报只能退到 3d"
                )
            return data
    return None


async def fetch_weather_data(
    city_info, api_key, api_host, days=7, include_now=True
):
    """获取实时天气与未来预报。

    返回 ``(now, daily)``；失败返回 None。``include_now=False`` 时 now 为 None，
    且实时天气失败不再影响预报结果（查未来某天时不需要实况）。
    """
    location_id = city_info.get("id")
    if not location_id:
        return None

    base_url = f"https://{api_host}/v7/weather"
    params = {"key": api_key, "location": location_id, "lang": "zh"}

    try:
        async with httpx.AsyncClient(timeout=SOURCE_TIMEOUT) as client:
            daily_task = _request_daily_forecast(client, base_url, params, days)
            if include_now:
                now, daily = await asyncio.gather(
                    _request_weather_json(client, f"{base_url}/now", params),
                    daily_task,
                )
            else:
                now, daily = None, await daily_task
    except Exception as e:
        logger.bind(tag=TAG).warning(f"获取天气 JSON 接口失败，将尝试网页接口: {e}")
        return None
    if daily is None:
        return None
    if include_now and now is None:
        return None
    return now, daily


def _format_temp(low, high):
    has_low = low not in (None, "")
    has_high = high not in (None, "")
    if has_low and has_high:
        return f"气温 {low}~{high}℃"
    if has_high:
        return f"最高 {high}℃"
    if has_low:
        return f"最低 {low}℃"
    return "气温未知"


# ---------------------------------------------------------------------------
# Open-Meteo（默认数据源，免密钥）
# ---------------------------------------------------------------------------


def _is_chinese(lang):
    return str(lang or "").lower().startswith("zh")


def wmo_weather_text(code, lang="zh_CN"):
    """WMO weather code -> 中文/英文描述。"""
    mapping = WMO_CODE_MAP_ZH if _is_chinese(lang) else WMO_CODE_MAP_EN
    default = "未知" if _is_chinese(lang) else "Unknown"
    try:
        return mapping.get(int(code), default)
    except (TypeError, ValueError):
        return default


def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _round_temp(value):
    number = _as_float(value)
    return str(int(round(number))) if number is not None else None


def _wind_direction_text(degrees, lang="zh_CN"):
    number = _as_float(degrees)
    if number is None:
        return None
    index = int((number % 360) / 45.0 + 0.5) % 8
    table = _WIND_DIRECTIONS_ZH if _is_chinese(lang) else _WIND_DIRECTIONS_EN
    return table[index]


def _beaufort_from_kmh(speed):
    """km/h -> 蒲福风级（0-12）。"""
    thresholds = (1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118)
    for level, limit in enumerate(thresholds):
        if speed < limit:
            return level
    return 12


async def _get_json(url, params, headers=None, source=""):
    """GET JSON：连接 5s / 读 8s，传输失败重试 1 次，失败只记日志。"""
    source = source or url
    for attempt in range(1, SOURCE_MAX_ATTEMPTS + 1):
        try:
            async with httpx.AsyncClient(timeout=SOURCE_TIMEOUT) as client:
                response = await client.get(url, params=params, headers=headers)
        except Exception as e:
            logger.bind(tag=TAG).warning(
                f"{source} 请求失败（第 {attempt}/{SOURCE_MAX_ATTEMPTS} 次）：{e}"
            )
            continue
        if response.status_code != 200:
            logger.bind(tag=TAG).warning(
                f"{source} 返回 HTTP {response.status_code}：{url}"
            )
            return None
        try:
            data = response.json()
        except ValueError:
            logger.bind(tag=TAG).error(f"{source} 返回非 JSON：{url}")
            return None
        if not isinstance(data, dict):
            logger.bind(tag=TAG).error(f"{source} 返回非 JSON 对象：{url}")
            return None
        return data
    return None


async def _get_open_meteo_json(url, params):
    """Open-Meteo 没有业务 code，只有 HTTP 状态和 error/reason 字段。"""
    data = await _get_json(url, params, source="Open-Meteo")
    if not data:
        return None
    if data.get("error"):
        logger.bind(tag=TAG).warning(
            f"Open-Meteo 返回错误：{url} {data.get('reason')}"
        )
        return None
    return data


async def geocode_open_meteo(location, lang="zh_CN"):
    """地点名 -> Open-Meteo 地理编码结果（含 latitude/longitude）。

    实测“苏州”能命中、“苏州市”不命中，所以带“市”先原样查，失败再去掉后缀。
    """
    name = (location or "").strip()
    if not name:
        return None

    candidates = [name]
    stripped = name.rstrip("市")
    if stripped and stripped != name:
        candidates.append(stripped)

    params_base = {
        "count": 1,
        "language": "zh" if _is_chinese(lang) else "en",
        "format": "json",
    }
    for candidate in candidates:
        data = await _get_open_meteo_json(
            OPEN_METEO_GEOCODE_URL, {**params_base, "name": candidate}
        )
        if data is None:
            # 请求层面就失败了，网络问题换写法也没用，直接标记数据源不可用
            return GEOCODE_UNAVAILABLE
        results = data.get("results")
        if not isinstance(results, list) or not results:
            continue
        top = results[0]
        if not isinstance(top, dict):
            continue
        if top.get("latitude") is None or top.get("longitude") is None:
            continue
        return top

    # 接口正常返回但查无此地
    return None


def _open_meteo_current_to_now(current, lang="zh_CN"):
    """Open-Meteo current -> 报告层使用的实况结构。"""
    if not isinstance(current, dict) or not current:
        return None

    now = {"text": wmo_weather_text(current.get("weather_code"), lang)}
    temp = _round_temp(current.get("temperature_2m"))
    if temp is not None:
        now["temp"] = temp
    feels_like = _round_temp(current.get("apparent_temperature"))
    if feels_like is not None:
        now["feelsLike"] = feels_like
    humidity = _as_float(current.get("relative_humidity_2m"))
    if humidity is not None:
        now["humidity"] = str(int(round(humidity)))

    wind_dir = _wind_direction_text(current.get("wind_direction_10m"), lang)
    if wind_dir:
        now["windDir"] = wind_dir
    wind_speed = _as_float(current.get("wind_speed_10m"))
    if wind_speed is not None:
        level = _beaufort_from_kmh(wind_speed)
        if _is_chinese(lang):
            now["windSpeed"] = f"{wind_speed:.0f}公里/小时"
            now["windScale"] = f"{level}级"
        else:
            now["windSpeed"] = f"{wind_speed:.0f} km/h"
            now["windScale"] = f"force {level}"

    pressure = _as_float(current.get("pressure_msl"))
    if pressure is not None:
        now["pressure"] = str(int(round(pressure)))
    precip = current.get("precipitation")
    if precip is not None:
        now["precip"] = str(precip)
    return now


async def fetch_open_meteo_forecast(
    place, days=7, include_now=True, lang="zh_CN"
):
    """Open-Meteo 预报 -> ``(now, {"daily": [...]})``，字段形状与和风一致。"""
    if not isinstance(place, dict):
        return None
    latitude = place.get("latitude")
    longitude = place.get("longitude")
    if latitude is None or longitude is None:
        return None

    try:
        forecast_days = max(1, min(7, int(days)))
    except (TypeError, ValueError):
        forecast_days = 3

    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,"
            "weather_code,wind_speed_10m,wind_direction_10m,"
            "pressure_msl,precipitation"
        ),
        "daily": "weather_code,temperature_2m_max,temperature_2m_min",
        "timezone": "auto",
        "forecast_days": forecast_days,
        "wind_speed_unit": "kmh",
    }
    data = await _get_open_meteo_json(OPEN_METEO_FORECAST_URL, params)
    if not data:
        return None

    daily = data.get("daily") or {}
    dates = daily.get("time")
    if not isinstance(dates, list) or not dates:
        logger.bind(tag=TAG).error("Open-Meteo 预报缺少 daily.time")
        return None

    codes = daily.get("weather_code") or []
    highs = daily.get("temperature_2m_max") or []
    lows = daily.get("temperature_2m_min") or []

    def pick(values, index):
        return values[index] if index < len(values) else None

    daily_items = []
    for index, date in enumerate(dates[:forecast_days]):
        daily_items.append(
            {
                "fxDate": date,
                "textDay": wmo_weather_text(pick(codes, index), lang),
                "tempMax": _round_temp(pick(highs, index)),
                "tempMin": _round_temp(pick(lows, index)),
            }
        )

    now = None
    if include_now:
        now = _open_meteo_current_to_now(data.get("current"), lang)
        if now is None:
            logger.bind(tag=TAG).warning("Open-Meteo 预报缺少 current 数据")
            return None

    return now, {"daily": daily_items}


# ---------------------------------------------------------------------------
# wttr.in（auto 链路的第二级，国内可达）
# ---------------------------------------------------------------------------


def _wttr_text(node, lang="zh_CN"):
    """优先 lang_zh[0].value，其次 weatherDesc[0].value（英文 lang 反过来）。"""
    if not isinstance(node, dict):
        return None

    def first_value(key):
        values = node.get(key)
        if isinstance(values, list) and values and isinstance(values[0], dict):
            return values[0].get("value")
        return None

    candidates = (
        [first_value("lang_zh"), first_value("weatherDesc")]
        if _is_chinese(lang)
        else [first_value("weatherDesc"), first_value("lang_zh")]
    )
    for candidate in candidates:
        if candidate:
            return str(candidate).strip()
    return None


def _wind_direction_from_abbr(abbr, lang="zh_CN"):
    """wttr 的 16 方位缩写 -> 中文方位（英文 lang 原样返回）。"""
    text = str(abbr or "").strip().upper()
    if not text:
        return None
    if not _is_chinese(lang):
        return text
    return _WIND_ABBR_ZH.get(text, text)


def _wttr_current_to_now(current, lang="zh_CN"):
    """wttr current_condition[0] -> 报告层使用的实况结构（只用摄氏度）。"""
    if not isinstance(current, dict) or not current:
        return None

    now = {"text": _wttr_text(current, lang) or "未知"}
    temp = _round_temp(current.get("temp_C"))
    if temp is not None:
        now["temp"] = temp
    feels_like = _round_temp(current.get("FeelsLikeC"))
    if feels_like is not None:
        now["feelsLike"] = feels_like
    humidity = _as_float(current.get("humidity"))
    if humidity is not None:
        now["humidity"] = str(int(round(humidity)))

    wind_dir = _wind_direction_from_abbr(current.get("winddir16Point"), lang)
    if wind_dir:
        now["windDir"] = wind_dir
    wind_speed = _as_float(current.get("windspeedKmph"))
    if wind_speed is not None:
        level = _beaufort_from_kmh(wind_speed)
        if _is_chinese(lang):
            now["windSpeed"] = f"{wind_speed:.0f}公里/小时"
            now["windScale"] = f"{level}级"
        else:
            now["windSpeed"] = f"{wind_speed:.0f} km/h"
            now["windScale"] = f"force {level}"

    pressure = _as_float(current.get("pressure"))
    if pressure is not None:
        now["pressure"] = str(int(round(pressure)))
    precip = current.get("precipMM")
    if precip is not None:
        now["precip"] = str(precip)
    return now


async def fetch_wttr_weather(location, days=7, include_now=True, lang="zh_CN"):
    """wttr.in j1 -> ``(now, {"daily": [...]})``，字段形状与其它数据源一致。"""
    city = (location or "").strip()
    if not city:
        return None

    try:
        forecast_days = max(1, min(7, int(days)))
    except (TypeError, ValueError):
        forecast_days = 3

    params = {"format": "j1"}
    if _is_chinese(lang):
        params["lang"] = "zh"

    data = await _get_json(
        WTTR_URL.format(city=quote(city)), params, source="wttr.in"
    )
    if not data:
        return None

    weather_days = data.get("weather")
    if not isinstance(weather_days, list) or not weather_days:
        logger.bind(tag=TAG).error("wttr.in 返回缺少 weather 数组")
        return None

    daily_items = []
    for raw in weather_days[:forecast_days]:
        if not isinstance(raw, dict):
            continue
        hourly = raw.get("hourly")
        # hourly[4] 是中午 12:00，代表白天天气
        if isinstance(hourly, list) and len(hourly) > 4:
            midday = hourly[4]
        elif isinstance(hourly, list) and hourly:
            midday = hourly[-1]
        else:
            midday = None
        daily_items.append(
            {
                "fxDate": raw.get("date"),
                "textDay": _wttr_text(midday, lang) or "未知",
                "tempMax": _round_temp(raw.get("maxtempC")),
                "tempMin": _round_temp(raw.get("mintempC")),
            }
        )
    if not daily_items:
        return None

    now = None
    if include_now:
        conditions = data.get("current_condition")
        current = conditions[0] if isinstance(conditions, list) and conditions else None
        now = _wttr_current_to_now(current, lang)
        if now is None:
            logger.bind(tag=TAG).warning("wttr.in 返回缺少 current_condition 数据")
            return None

    return now, {"daily": daily_items}


def format_weather_report(
    city_name,
    current_text,
    current_basic,
    temps_list,
    observed_at=None,
    data_updated_at=None,
):
    """两条路径的报告走同一个模板，日期和单位的写法才对得上"""
    weather_report = f"您查询的位置是：{city_name}\n\n当前天气: {current_text}\n"
    if observed_at:
        weather_report += f"观测时间：{observed_at}\n"
    elif data_updated_at:
        # 顶层那个是接口的数据更新时间，不是观测时间，标签得说清楚
        weather_report += f"数据更新时间：{data_updated_at}\n"

    if current_basic:
        weather_report += "详细参数：\n"
        weather_report += "".join(
            f"  · {key}: {value}\n" for key, value in current_basic.items()
        )

    weather_report += "\n未来7天预报：\n"
    weather_report += "".join(
        f"{date}: {weather}，气温 {low}~{high}℃\n"
        for date, weather, high, low in temps_list
    )
    weather_report += "\n（如需某一天的具体天气，请告诉我日期）"
    return weather_report


def _now_detail_lines(now):
    if not now:
        return []
    current_basic = {
        "温度": f"{now['temp']}℃" if now.get("temp") is not None else None,
        "体感温度": (
            f"{now['feelsLike']}℃" if now.get("feelsLike") is not None else None
        ),
        "湿度": f"{now['humidity']}%" if now.get("humidity") is not None else None,
        "风向": now.get("windDir"),
        "风力": normalize_wind_scale(now.get("windScale")),
        "风速": now.get("windSpeed"),
        "能见度": f"{now['vis']}公里" if now.get("vis") is not None else None,
        "气压": f"{now['pressure']}百帕" if now.get("pressure") is not None else None,
        "降水量": f"{now['precip']}毫米" if now.get("precip") is not None else None,
    }
    return [f"  · {key}: {value}" for key, value in current_basic.items() if value]


def build_weather_report(city_info, now_data, daily_data):
    """和风 JSON 接口路径的报告，与网页路径共用同一套日期/单位写法。"""
    city_name = city_info.get("name") or city_info.get("adm2") or "未知位置"
    now = now_data.get("now", {})

    current_basic = {
        "温度": f"{now['temp']}℃" if now.get("temp") is not None else None,
        "体感温度": f"{now['feelsLike']}℃" if now.get("feelsLike") is not None else None,
        "湿度": f"{now['humidity']}%" if now.get("humidity") is not None else None,
        "风向": now.get("windDir"),
        "风力": normalize_wind_scale(now.get("windScale")),
        "能见度": f"{now['vis']}公里" if now.get("vis") is not None else None,
        "气压": f"{now['pressure']}百帕" if now.get("pressure") is not None else None,
        "降水量": f"{now['precip']}毫米" if now.get("precip") is not None else None,
    }
    current_basic = {key: value for key, value in current_basic.items() if value}

    temps_list = []
    for item in daily_data.get("daily", [])[:7]:
        date = format_forecast_date(item.get("fxDate") or "未知日期")
        weather = item.get("textDay") or WEATHER_CODE_MAP.get(str(item.get("iconDay")), "未知")
        high = normalize_temperature(item.get("tempMax")) or "未知"
        low = normalize_temperature(item.get("tempMin")) or "未知"
        temps_list.append((date, weather, high, low))

    observed_at = format_observation_time(now.get("obsTime"))
    data_updated_at = format_observation_time(now_data.get("updateTime"))
    return format_weather_report(
        city_name,
        now.get("text", "未知"),
        current_basic,
        temps_list,
        observed_at,
        data_updated_at,
    )


def _parse_iso_date(text):
    if not text:
        return None
    match = _ISO_DATE_RE.match(str(text).strip())
    if not match:
        return None
    try:
        return datetime.datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _parse_number(text):
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if "十" in text:
        tens, _, ones = text.partition("十")
        tens_value = _CN_NUMBERS.get(tens, 0) if tens else 1
        ones_value = _CN_NUMBERS.get(ones, 0) if ones else 0
        return tens_value * 10 + ones_value
    return _CN_NUMBERS.get(text)


def resolve_day_offset(when, today=None):
    """把“明天/后天/3天后/周六/11月22日”解析成相对今天的天数偏移。

    返回 ``(offset, error)``：
    - ``(None, None)``：没给日期，走范围/默认查询
    - ``(offset, None)``：解析成功，0 表示今天
    - ``(None, message)``：无法解析或超出可查询范围
    """
    if today is None:
        today = datetime.datetime.now()
    text = str(when or "").strip().lower()
    if not text:
        return None, None
    text = text.replace(" ", "")

    if text in ("今天", "今日", "today", "now", "当前"):
        return 0, None
    if text in ("明天", "明日", "tomorrow"):
        return 1, None
    if text in ("后天", "後天", "dayaftertomorrow"):
        return 2, None
    if text in ("大后天", "大後天"):
        return 3, None

    match = _DAYS_LATER_CN_RE.match(text) or _DAYS_LATER_EN_RE.match(text)
    if match:
        offset = _parse_number(match.group(1))
        if offset is not None:
            return _check_range(offset)

    match = _WEEKDAY_CN_RE.match(text)
    if match:
        token = match.group(1)
        if token in ("日", "天", "7"):
            target = 6
        elif token.isdigit():
            target = int(token) - 1
        else:
            target = "一二三四五六".index(token)
        return (target - today.weekday()) % 7, None

    if text in _EN_WEEKDAYS:
        return (_EN_WEEKDAYS[text] - today.weekday()) % 7, None

    match = _ISO_DATE_RE.match(text)
    if match:
        target = _parse_iso_date(text)
        if target is None:
            return None, "日期格式看起来不对，请确认后再试"
        return _check_range((target.date() - today.date()).days)

    year = today.year
    match = _MONTH_DAY_CN_RE.match(text) or _MONTH_DAY_SLASH_RE.match(text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        try:
            target = datetime.datetime(year, month, day)
        except ValueError:
            return None, "日期格式看起来不对，请确认后再试"
        if target.date() < today.date():
            try:
                target = datetime.datetime(year + 1, month, day)
            except ValueError:
                return None, "日期格式看起来不对，请确认后再试"
        return _check_range((target.date() - today.date()).days)

    return None, "暂时只能查询今天和未来6天的天气，请告诉我具体是哪一天"


def _check_range(offset):
    if offset < 0:
        return None, "只能查询今天及未来几天的天气，过去的日期查不到"
    if offset > 6:
        # 和风 7d 接口是今天 + 未来 6 天
        return None, "目前只能查到今天和未来6天，再远的日期暂时查不到"
    return offset, None


_WEEKEND_WORDS = ("周末", "这周末", "本周末", "这个周末", "weekend", "thisweekend")
_RANGE_CN_RE = re.compile(
    r"^(?:未来|接下来|最近|今后)?([0-9]+|[一二两三四五六七八九十]+)天(?:内|的天气)?$"
)


def _weekend_range(today):
    """周末是周六+周日；已经在周末就从今天算起。"""
    weekday = today.weekday()
    if weekday == 5:
        return 0, 2
    if weekday == 6:
        return 0, 1
    return 5 - weekday, 2


def resolve_date_query(date, days=3, today=None):
    """解析 date/days 参数，返回 ``{"kind", "start", "count", "error"}``。

    - ``kind="day"``：单天查询，``start`` 是距今天数
    - ``kind="range"``：范围查询，从 ``start`` 起连续 ``count`` 天
    """
    today = today or datetime.datetime.now()
    text = str(date or "").strip().lower().replace(" ", "")

    try:
        days = max(1, min(7, int(days)))
    except (TypeError, ValueError):
        days = 3

    if not text:
        return {"kind": "range", "start": 0, "count": days, "error": None}

    if text in _WEEKEND_WORDS:
        start, count = _weekend_range(today)
        return {"kind": "range", "start": start, "count": count, "error": None}

    match = _RANGE_CN_RE.match(text)
    if match:
        count = _parse_number(match.group(1))
        if count:
            return {
                "kind": "range",
                "start": 0,
                "count": max(1, min(7, count)),
                "error": None,
            }

    offset, error = resolve_day_offset(date, today)
    if error:
        return {"kind": None, "start": None, "count": 0, "error": error}
    return {"kind": "day", "start": offset, "count": 1, "error": None}


def day_label(offset, date_str=None):
    """给人看的日期标签：今天/明天/后天/周X。"""
    if offset == 0:
        return "今天"
    if offset == 1:
        return "明天"
    if offset == 2:
        return "后天"
    target = _parse_iso_date(date_str)
    if target:
        return WEEKDAY_LABELS[target.weekday()]
    return f"{offset}天后"


def _date_suffix(date_str):
    target = _parse_iso_date(date_str)
    return f"（{target.month}月{target.day}日）" if target else ""


def normalize_daily(daily_data, start_offset=0):
    """把和风 daily 结构规整成报告构造函数用的列表。"""
    items = []
    for index, raw in enumerate((daily_data or {}).get("daily") or []):
        if not isinstance(raw, dict):
            continue
        offset = start_offset + index
        fx_date = raw.get("fxDate")
        items.append(
            {
                "offset": offset,
                "date": fx_date,
                "label": day_label(offset, fx_date),
                "weather": (
                    raw.get("textDay")
                    or WEATHER_CODE_MAP.get(str(raw.get("iconDay")), "未知")
                ),
                "low": raw.get("tempMin"),
                "high": raw.get("tempMax"),
                "raw": raw,
            }
        )
    return items


def _weather_hint(item):
    """给单天播报配一句生活提示。"""
    raw = item.get("raw") or {}
    text = f"{item.get('weather') or ''}{raw.get('textNight') or ''}"
    hints = []
    if "雨" in text:
        hints.append("记得带伞")
    elif "雪" in text:
        hints.append("注意路面湿滑")
    if "雾" in text or "霾" in text:
        hints.append("出行注意能见度")

    try:
        high = int(float(item.get("high")))
        low = int(float(item.get("low")))
        if high >= 33:
            hints.append("注意防暑")
        elif low <= 3:
            hints.append("注意保暖")
        elif high - low >= 10:
            hints.append("早晚温差大，注意添衣")
    except (TypeError, ValueError):
        pass

    wind = str(raw.get("windScaleDay") or "")
    if wind and wind.isdigit() and int(wind) >= 5:
        hints.append("风有点大")

    # 去重并最多保留两条，避免语音播报过长
    unique_hints = list(dict.fromkeys(hints))
    return "，".join(unique_hints[:2])


def build_single_day_report(city_name, item, now=None):
    """单天播报：1-2 句话，适合 TTS。"""
    label = item.get("label") or day_label(item.get("offset"))
    suffix = _date_suffix(item.get("date"))
    weather = item.get("weather") or "未知天气"
    sentence = (
        f"{city_name}{label}{suffix}{weather}，"
        f"{_format_temp(item.get('low'), item.get('high'))}"
    )

    if now:
        now_text = now.get("text")
        now_temp = now.get("temp")
        if now_text and now_temp not in (None, ""):
            sentence += f"，当前{now_text} {now_temp}℃"
        elif now_text:
            sentence += f"，当前{now_text}"

    parts = [f"{sentence}。"]
    hint = _weather_hint(item)
    if hint:
        parts.append(f"{hint}。")
    return "".join(parts)


def build_range_report(city_name, items, now=None):
    """多天概览：仍然给出当天实况摘要，再列未来几天。"""
    lines = [f"您查询的位置是：{city_name}"]
    if now:
        lines.append(f"当前天气: {now.get('text', '未知')}")
        detail_lines = _now_detail_lines(now)
        if detail_lines:
            lines.append("详细参数：")
            lines.extend(detail_lines)

    if items:
        lines.append(f"未来{len(items)}天预报：")
        for item in items:
            label = item.get("label") or day_label(item.get("offset"))
            suffix = _date_suffix(item.get("date"))
            lines.append(
                f"{label}{suffix}：{item.get('weather') or '未知'}，"
                f"{_format_temp(item.get('low'), item.get('high'))}"
            )
    return "\n".join(lines)


def _build_report_from_items(city_name, items, now, single_day, start, count):
    if single_day:
        target = next((item for item in items if item["offset"] == start), None)
        if target is None:
            return None
        return build_single_day_report(
            city_name, target, now if start == 0 else None
        )
    selected = [
        item for item in items if start <= item["offset"] < start + count
    ]
    if not selected and not now:
        return None
    return build_range_report(city_name, selected, now)


async def resolve_location(location, default_location):
    """决定查哪里：显式地点 > 配置默认城市 > 服务器出口 IP 定位。"""
    explicit = (location or "").strip()
    if explicit:
        return explicit

    configured = (default_location or "").strip()
    if configured:
        return configured

    # conn.client_ip 是局域网地址，定位不到城市；传空 IP 让服务端用自己的出口 IP
    try:
        ip_info = await asyncio.to_thread(get_ip_info, "", logger)
    except Exception as e:
        logger.bind(tag=TAG).warning(f"通过出口 IP 定位失败: {e}")
        return None
    city = ((ip_info or {}).get("city") or "").strip()
    if city:
        return city
    return None


async def fetch_weather_page(url):
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(5.0, connect=3.0), follow_redirects=True
        ) as client:
            response = await client.get(url, headers=HEADERS)
    except Exception as e:
        logger.bind(tag=TAG).warning(f"获取天气网页失败：{e}")
        return None
    return BeautifulSoup(response.text, "html.parser") if response.status_code == 200 else None


def parse_weather_info(soup):
    """
    解析和风天气网页上的天气

    页面的结构一变，取不到元素就返回 None。抛异常的话 Python 的原文
    会被当成回复内容念给用户，听着像系统在报错。
    """
    if soup is None:
        return None

    city_element = soup.select_one("h1.c-submenu__location")
    if city_element is None:
        logger.bind(tag=TAG).warning("网页天气解析失败：取不到城市名")
        return None
    city_name = city_element.get_text(strip=True)

    current_abstract = soup.select_one(".c-city-weather-current .current-abstract")
    current_abstract = (
        current_abstract.get_text(strip=True) if current_abstract else "未知"
    )

    current_basic = {}
    for item in soup.select(
        ".c-city-weather-current .current-basic .current-basic___item"
    ):
        parts = item.get_text(strip=True, separator=" ").split(" ")
        if len(parts) == 2:
            key, value = parts[1], parts[0]
            # 风向和风力挤在一项里，拆成两项跟接口那套对上
            if key.endswith("风") and value.endswith("级"):
                current_basic["风向"] = key
                current_basic["风力"] = value
                continue
            key = ITEM_NAMES.get(key, key)
            value = normalize_unit(value)
            if not value or value == "0":
                continue
            current_basic[key] = value

    # 网页上标的当前时间，取不到就当作没有。页面结构变了不该抛异常
    observed_at = None
    time_element = soup.select_one(".current-weather__bg .current-time")
    if time_element is not None:
        observed_at = time_element.get_text(strip=True) or None

    temps_list = []
    for row in soup.select(".city-forecast-tabs__row")[:7]:  # 取前7天的数据
        date_element = row.select_one(".date-bg .date")
        icon_element = row.select_one(".date-bg .icon")
        if date_element is None or icon_element is None:
            logger.bind(tag=TAG).warning("网页天气解析失败：预报行缺日期或图标")
            return None
        icon_src = icon_element.get("src")
        if not icon_src:
            logger.bind(tag=TAG).warning("网页天气解析失败：预报行图标没有地址")
            return None
        weather_code = icon_src.split("/")[-1].split(".")[0]
        weather = WEATHER_CODE_MAP.get(weather_code, "未知")
        temps = [span.get_text(strip=True) for span in row.select(".tmp-cont .temp")]
        high_temp, low_temp = (temps[0], temps[-1]) if len(temps) >= 2 else (None, None)
        temps_list.append(
            (
                format_forecast_date(date_element.get_text(strip=True)),
                weather,
                normalize_temperature(high_temp) or "未知",
                normalize_temperature(low_temp) or "未知",
            )
        )

    if not temps_list:
        logger.bind(tag=TAG).warning("网页天气解析失败：取不到预报行")
        return None

    return city_name, current_abstract, current_basic, temps_list, observed_at


def _items_from_page(temps_list):
    return [
        {
            "offset": index,
            "date": None,
            "label": day_label(index),
            "weather": weather,
            "low": low,
            "high": high,
            "raw": {},
        }
        for index, (_, weather, high, low) in enumerate(temps_list)
    ]


async def _qweather_report(
    location, api_key, api_host, single_day, start, count, span_days, include_now
):
    """和风天气链路（含网页兜底），返回 (report, failure_response, kind)。"""
    city_info = await fetch_city_info(location, api_key, api_host)
    if not city_info:
        return (
            None,
            ActionResponse(
                Action.REQLLM,
                f"暂时查不到 {location} 的天气（城市未找到或天气服务不可用），请稍后再试",
                None,
            ),
            "not_found",
        )
    city_name = city_info.get("name") or city_info.get("adm2") or location

    report = None
    weather_data = await fetch_weather_data(
        city_info, api_key, api_host, days=span_days, include_now=include_now
    )
    if weather_data:
        now_data, daily_data = weather_data
        report = _build_report_from_items(
            city_name,
            normalize_daily(daily_data),
            (now_data or {}).get("now") or {},
            single_day,
            start,
            count,
        )

    if report is None:
        fx_link = city_info.get("fxLink")
        soup = None
        if fx_link:
            try:
                soup = await fetch_weather_page(fx_link)
            except Exception as e:
                logger.bind(tag=TAG).warning(f"抓取天气网页失败: {e}")
                soup = None
        if not soup:
            return (
                None,
                ActionResponse(Action.REQLLM, "暂时查不到天气数据，请稍后再试", None),
                "unavailable",
            )
        try:
            parsed_page = parse_weather_info(soup)
        except Exception as e:
            logger.bind(tag=TAG).error(f"解析天气网页失败: {e}")
            parsed_page = None
        if not parsed_page:
            return (
                None,
                ActionResponse(Action.REQLLM, "暂时查不到天气数据，请稍后再试", None),
                "unavailable",
            )
        page_city, current_abstract, _, temps_list, _observed = parsed_page
        report = _build_report_from_items(
            page_city or city_name,
            _items_from_page(temps_list),
            {"text": current_abstract},
            single_day,
            start,
            count,
        )
        if report is None:
            return (
                None,
                ActionResponse(Action.REQLLM, "暂时查不到天气数据，请稍后再试", None),
                "unavailable",
            )

    return report, None, None


async def _open_meteo_report(
    location, lang, single_day, start, count, span_days, include_now
):
    """Open-Meteo 链路（免密钥），返回 (report, failure_response, kind)。"""
    place = await geocode_open_meteo(location, lang)
    if place is GEOCODE_UNAVAILABLE:
        return (
            None,
            ActionResponse(Action.REQLLM, None, "天气服务暂时不可用，请稍后再试"),
            "unavailable",
        )
    if not place:
        return (
            None,
            ActionResponse(
                Action.REQLLM,
                f"没找到 {location} 这个地点，请确认地名后再试",
                None,
            ),
            "not_found",
        )

    weather_data = await fetch_open_meteo_forecast(
        place, days=span_days, include_now=include_now, lang=lang
    )
    if not weather_data:
        return (
            None,
            ActionResponse(Action.REQLLM, None, "请求天气数据失败"),
            "unavailable",
        )

    now_data, daily_data = weather_data
    report = _build_report_from_items(
        place.get("name") or location,
        normalize_daily(daily_data),
        now_data or {},
        single_day,
        start,
        count,
    )
    if report is None:
        return (
            None,
            ActionResponse(Action.REQLLM, None, "请求天气数据失败"),
            "unavailable",
        )
    return report, None, None


async def _wttr_report(
    location, lang, single_day, start, count, span_days, include_now
):
    """wttr.in 链路，返回 (report, failure_response, kind)。"""
    weather_data = await fetch_wttr_weather(
        location, days=span_days, include_now=include_now, lang=lang
    )
    if not weather_data:
        return (
            None,
            ActionResponse(Action.REQLLM, None, "天气服务暂时不可用，请稍后再试"),
            "unavailable",
        )

    now_data, daily_data = weather_data
    report = _build_report_from_items(
        (location or "").strip(),
        normalize_daily(daily_data),
        now_data or {},
        single_day,
        start,
        count,
    )
    if report is None:
        return (
            None,
            ActionResponse(Action.REQLLM, None, "天气服务暂时不可用，请稍后再试"),
            "unavailable",
        )
    return report, None, None


@register_function("get_weather", GET_WEATHER_FUNCTION_DESC, ToolType.SYSTEM_CTL)
async def get_weather(
    conn: "ConnectionHandler",
    location: str = None,
    lang: str = "zh_CN",
    date: str = None,
    days: int = 3,
):
    from core.utils.cache.manager import cache_manager, CacheType

    weather_config = conn.config.get("plugins", {}).get("get_weather", {})
    raw_provider = weather_config.get("provider")
    provider = str(raw_provider or "").strip().lower()
    api_key = str(weather_config.get("api_key") or "").strip()
    raw_host = str(weather_config.get("api_host") or "").strip()
    default_location = weather_config.get("default_location", "")

    # 兼容旧配置（没有 provider 字段，只填和风凭据或留空）。
    # 显式 provider=auto 走免费降级链；缺一半和风凭据时直接提示去申请。
    if not provider:
        if api_key and raw_host:
            provider = "qweather"
        elif api_key or raw_host:
            if not api_key:
                logger.bind(tag=TAG).warning(
                    "未配置和风天气 api_key，天气插件没法取数据。"
                    "申请和填写步骤见 docs/weather-integration.md 的「API Key 申请指南」"
                )
                return ActionResponse(Action.RESPONSE, None, WEATHER_CREDENTIAL_HINT)
            logger.bind(tag=TAG).warning(
                "未配置和风天气 api_host，天气插件没法取数据。"
                "申请和填写步骤见 docs/weather-integration.md 的「API Key 申请指南」"
            )
            return ActionResponse(Action.RESPONSE, None, WEATHER_HOST_HINT)
        else:
            provider = "auto"
    api_host = raw_host or "mj7p3y7naa.re.qweatherapi.com"

    if provider not in ("auto", "open_meteo", "wttr", "qweather"):
        logger.bind(tag=TAG).warning(
            f"未知的天气 provider：{provider}，改用 auto 降级链"
        )
        provider = "auto"
    if provider == "qweather" and not api_key:
        logger.bind(tag=TAG).warning(
            "provider=qweather 但 api_key 为空，改用 auto 降级链"
        )
        provider = "auto"

    query = resolve_date_query(date, days)
    if query["error"]:
        return ActionResponse(Action.REQLLM, query["error"], None)
    single_day = query["kind"] == "day"
    start = query["start"]
    count = query["count"]

    location = (location or "").strip()
    if not location:
        location = await resolve_location(location, default_location)
        if not location:
            return ActionResponse(
                Action.REQLLM,
                "暂时无法确定用户所在地，请询问用户想查询哪个城市的天气",
                None,
            )

    # 缓存键带上数据源、真实日期与范围，避免换 provider 或跨天复用旧结果
    today = datetime.datetime.now()
    today_key = today.strftime("%Y%m%d")
    if single_day:
        cache_key = (
            f"full_weather_{provider}_{location}_{lang}_{today_key}_d{start}"
        )
    else:
        cache_key = (
            f"full_weather_{provider}_{location}_{lang}_{today_key}"
            f"_r{start}-{count}"
        )

    cached_weather_report = cache_manager.get(CacheType.WEATHER, cache_key)
    if cached_weather_report:
        return ActionResponse(Action.REQLLM, cached_weather_report, None)

    failure_cache_key = f"failed_weather_{location}_{lang}"
    cached_failure = cache_manager.get(CacheType.WEATHER, failure_cache_key)
    if cached_failure:
        return ActionResponse(Action.REQLLM, cached_failure, None)

    include_now = start == 0
    span_days = min(7, start + count)

    if provider == "open_meteo":
        report, failure, _ = await _open_meteo_report(
            location, lang, single_day, start, count, span_days, include_now
        )
    elif provider == "wttr":
        report, failure, _ = await _wttr_report(
            location, lang, single_day, start, count, span_days, include_now
        )
    elif provider == "qweather":
        report, failure, _ = await _qweather_report(
            location,
            api_key,
            api_host,
            single_day,
            start,
            count,
            span_days,
            include_now,
        )
    else:
        # auto：Open-Meteo → wttr.in，任一成功即返回
        report, failure, kind = await _open_meteo_report(
            location, lang, single_day, start, count, span_days, include_now
        )
        if report is None:
            logger.bind(tag=TAG).warning(
                f"Open-Meteo 查询失败（{kind}），降级到 wttr.in：{location}"
            )
            report, wttr_failure, _ = await _wttr_report(
                location, lang, single_day, start, count, span_days, include_now
            )
            if report is None:
                # 地点确实找不到时优先回“没找到”，否则回服务不可用
                if kind == "not_found":
                    return failure
                return wttr_failure or failure
            failure = None

    if failure is not None:
        message = failure.result if isinstance(failure.result, str) else failure.response
        if isinstance(message, str) and message:
            cache_manager.set(
                CacheType.WEATHER, failure_cache_key, message, ttl=WEATHER_FAILURE_TTL
            )
        return failure

    # 含当天的报告 30 分钟后过期，纯未来日期可以放久一点
    ttl = 1800 if include_now else 28800
    cache_manager.set(CacheType.WEATHER, cache_key, report, ttl=ttl)

    return ActionResponse(Action.REQLLM, report, None)

"""主动推送：到点前写台词，到点通过 MQTT 网关叫醒设备。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from datetime import datetime

import httpx

from config.logger import setup_logging
from core.reminders.lines import write_line
from core.reminders.paths import store_for

TAG = __name__
logger = setup_logging()

DEFAULT_GATEWAY = "http://192.168.50.189:8007"
DEFAULT_API_PORT = 8007
LINE_ATTEMPTS = 3
LINE_RETRY_SECONDS = 30.0
PUSH_TIMEOUT = 5.0
PUSH_RETRY_SECONDS = 60.0


def auth_token(now: float, key: str, *, utc: bool = False) -> str:
    """The gateway's daily token: sha256(date + signature key).

    网关镜像没有 tzdata，容器内日期按 UTC 走；服务端按本地时间。跨零点前后
    两边日历日不同，所以调用方要两个都试。
    """
    stamp = datetime.utcfromtimestamp(now) if utc else datetime.fromtimestamp(now)
    day = stamp.strftime("%Y-%m-%d")
    return hashlib.sha256((day + str(key or "")).encode()).hexdigest()


def _gateway(config: dict, local: dict | None = None) -> tuple[str, str]:
    """管理 API 地址与签名密钥。

    设备的 MQTT 配置里已经有 `server.mqtt_gateway`（host:1883）和
    `server.mqtt_signature_key`（签发设备密码用），管理 API 只是同一台
    机器的另一个端口，所以默认从它们推导；`server.mqtt_gateway_api`
    用来覆盖非默认端口。

    控制台模式（read_config_from_api）会把 `server` 段裁到 5 个键，网关
    相关只剩本地 `data/.config.yaml`，因此这里允许传入 local 覆盖，并在
    缺省时直接读该文件。
    """
    server = dict((config or {}).get("server") or {})
    if local is None:
        local = _local_server_config()
    endpoint = str(server.get("mqtt_gateway") or local.get("mqtt_gateway") or "")
    key = str(server.get("mqtt_signature_key") or local.get("mqtt_signature_key") or "")
    url = str(server.get("mqtt_gateway_api") or "").rstrip("/")
    if not url:
        host = endpoint.rsplit(":", 1)[0] if ":" in endpoint else endpoint
        if host:
            url = f"http://{host}:{DEFAULT_API_PORT}"
    return (url or DEFAULT_GATEWAY), key


def _local_server_config(path: str | None = None) -> dict:
    """本地 `data/.config.yaml` 的 server 段；控制台模式下的网关配置只在这里。"""
    try:
        import yaml

        from config.config_loader import get_project_dir

        target = path or os.path.join(get_project_dir(), "data/.config.yaml")
        with open(target, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
        return data.get("server") or {}
    except Exception:
        return {}


class ReminderDispatcher:
    def __init__(self, config: dict, store=None, *, interval: float = 5.0,
                 lead: float = 60.0, now=time.time, writer=None, client=None,
                 private_config=None):
        self.config = config
        self.store = store or store_for(config)
        self.interval = interval
        self.lead = lead
        self.now = now
        self.writer = writer or write_line
        self.client = client
        self.private_config = private_config or self._fetch_private_config
        self._attempts: dict[str, tuple[int, float]] = {}
        self._push_attempts: dict[str, float] = {}
        self._llm_cache: dict[str, tuple[float, dict]] = {}

    async def _fetch_private_config(self, device_id: str, client_id: str) -> dict:
        """控制台模式下 LLM 配置是按设备下发的，全局配置里没有。"""
        try:
            from config.config_loader import get_private_config_from_api

            return await get_private_config_from_api(self.config, device_id, client_id) or {}
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"读取设备 LLM 配置失败: {exc}")
            return {}

    async def _llm_config(self, device_id: str, client_id: str) -> dict:
        key = device_id.lower()
        cached = self._llm_cache.get(key)
        if cached and time.monotonic() - cached[0] < 300:
            return cached[1]
        cfg = await self.private_config(device_id, client_id)
        self._llm_cache[key] = (time.monotonic(), cfg)
        return cfg

    async def tick(self, now: float | None = None) -> None:
        now = self.now() if now is None else now
        await self._write_lines(now)
        await self._push_due(now)

    async def _write_lines(self, now: float) -> None:
        for row in self.store.needs_line(now, lead=self.lead):
            rid = row["id"]
            attempts, last = self._attempts.get(rid, (0, 0.0))
            if attempts and now - last < LINE_RETRY_SECONDS:
                continue
            device_id = row["device_id"]
            config = await self._llm_config(device_id, self.store.client_id(device_id))
            line = await self.writer(config or self.config, row["text"], row["due_at"], now=now)
            if line:
                self.store.set_spoken_text(rid, line)
                self._attempts.pop(rid, None)
                continue
            attempts += 1
            self._attempts[rid] = (attempts, now)
            # 没机会再试了（快到期）或已经试够次数：退回原文，保证到点有话说。
            if attempts >= LINE_ATTEMPTS or row["due_at"] - now <= LINE_RETRY_SECONDS:
                self.store.set_spoken_text(rid, row["text"])
                self._attempts.pop(rid, None)

    async def _push_due(self, now: float) -> None:
        url, key = _gateway(self.config)
        for row in self.store.due_all(now):
            client_id = self.store.client_id(row["device_id"])
            if not client_id:
                # 设备没上报过 MQTT 标识，交给板端轮询兜底。
                continue
            last_try = self._push_attempts.get(row["id"])
            if last_try and now - last_try < PUSH_RETRY_SECONDS:
                continue
            self._push_attempts[row["id"]] = now
            # 先占坑：轮询每 20 秒来一次，若等到 POST 返回才写 pushed_at，
            # 同一秒到达的 /due 会拿到同一条，板端两条投递互相拆台。
            self.store.mark_pushed(row["id"], now)
            await self._push(url, key, client_id, row, now)

    async def _push(self, url: str, key: str, client_id: str, row: dict,
                    now: float) -> bool:
        reason = f"[reminder] {row['id']} {row['text']}"
        body = {
            "type": "mcp",
            "payload": {
                "jsonrpc": "2.0",
                "id": int(now) % 100000,
                "method": "tools/call",
                "params": {"name": "self.remote_wakeup",
                           "arguments": {"reason": reason, "action": "listen"}},
            },
        }
        target = f"{url}/api/commands/{client_id}"
        for attempt in (0, 1):
            headers = {"Authorization": "Bearer " + auth_token(now, key, utc=attempt == 1)}
            try:
                if self.client is None:
                    async with httpx.AsyncClient(timeout=httpx.Timeout(PUSH_TIMEOUT)) as own:
                        response = await own.post(target, headers=headers, json=body)
                else:
                    response = await self.client.post(target, headers=headers, json=body)
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"推送提醒失败: {exc}")
                return False
            if response.status_code != 401 or attempt:
                break
            logger.bind(tag=TAG).info("网关拒绝了本地日期 token，改用 UTC 日期重试")
        ok = 200 <= int(response.status_code) < 300
        if not ok:
            logger.bind(tag=TAG).info(f"网关拒绝推送 {row['id']}: HTTP {response.status_code}")
        return ok

    async def run(self) -> None:
        url, key = _gateway(self.config)
        logger.bind(tag=TAG).info(
            f"提醒推送已启动: {url}（签名密钥{'已配置' if key else '缺失，推送会 401'}）")
        while True:
            try:
                await self.tick()
            except Exception as exc:  # 单次失败不能让推送停摆
                logger.bind(tag=TAG).error(f"提醒推送循环异常: {exc}")
            await asyncio.sleep(self.interval)

# 提醒主动推送 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 到点由服务端主动推送，让鸭子用 LLM 提前写好的台词开口，失败时回退到板端轮询。

**Architecture:** 服务端 `ReminderDispatcher` 每 5 秒跑一次：先给 60 秒内到期的提醒生成 `spoken_text`，再把已到期的通过 MQTT 网关的 `/api/commands/{clientId}` 推 `self.remote_wakeup`。板端收到后打断当前会话、发出 `[reminder] <id> <text>`，服务端按 id 取台词走现有流式 TTS。

**Tech Stack:** Python 3.11、aiohttp、httpx、sqlite3、pytest；板端为现有 Luwu runtime（asyncio + MQTT/UDP）。

**Spec:** `docs/superpowers/specs/2026-12-09-reminder-push-design.md`

## Global Constraints

- 不修改 MQTT 网关镜像。
- 到期路径不调用 LLM。
- `[reminder]` 消息格式：`[reminder] <id> <text>`（text 可为空）。
- 网关鉴权：`sha256(本地日期 YYYY-MM-DD + server.mqtt_signature_key)`，每次调用现算；
- 网关地址默认由 `server.mqtt_gateway`（host:1883）推导为 `http://host:8007`，不新增配置项。
- 重复提醒 ACK 后必须清空 `spoken_text` 与 `pushed_at`。
- 板端 vendor 补丁要能在上游同步后辨认（注释里标注来源）。

## Review Focus

- 网关返回非 2xx 时不能把提醒标成已推送。
- 设备从未上报 `client_id` 时不能推送，也不能丢提醒。
- 同一提醒在 2 分钟内被推送与轮询同时命中时不能播两次。
- 到期前生成失败时到点仍要出声（回退原文）。
- 板端在播放中收到推送必须真的停下来再播新内容。

---

### Task 1: 提醒库新增台词与推送字段

**Files:**
- Modify: `main/xiaozhi-server/core/reminders/store.py`
- Test: `main/xiaozhi-server/tests/core/reminders/test_store.py`

**Interfaces:**
- Produces: `ReminderStore.needs_line(now=None, lead=60.0) -> list[dict]`、`set_spoken_text(rid, text) -> bool`、`due_all(now=None, retry_after=120.0) -> list[dict]`、`mark_pushed(rid, now=None) -> bool`、`set_client_id(device_id, client_id) -> None`、`client_id(device_id) -> str`

- [ ] 写失败测试：`needs_line` 只返回 60 秒内、未推送、无台词的记录；`due_all` 跳过 2 分钟内已推送的；`ack` 后 `spoken_text`/`pushed_at` 清空
- [ ] 跑测试确认失败
- [ ] 加两列（含 `ALTER TABLE` 迁移）与上述方法
- [ ] 跑测试确认通过并提交

### Task 2: 台词生成

**Files:**
- Create: `main/xiaozhi-server/core/reminders/lines.py`
- Test: `main/xiaozhi-server/tests/core/reminders/test_lines.py`

**Interfaces:**
- Produces: `async write_line(config, text, due_at, *, now=None, client=None) -> str`

- [ ] 写失败测试：命中 LLM 配置时返回清洗后的句子；HTTP 失败/空内容返回 `""`；超过 120 字截断
- [ ] 跑测试确认失败
- [ ] 实现（httpx POST `<base_url>/chat/completions`，8 秒超时，`temperature` 0.8）
- [ ] 跑测试确认通过并提交

### Task 3: 推送器

**Files:**
- Create: `main/xiaozhi-server/core/reminders/dispatcher.py`
- Test: `main/xiaozhi-server/tests/core/reminders/test_dispatcher.py`

**Interfaces:**
- Consumes: Task 1 的 store 方法、Task 2 的 `write_line`
- Produces: `class ReminderDispatcher(config, store=None, interval=5.0, lead=60.0, now=time.time)`，`async tick(now=None)`、`async run()`、`token(now) -> str`

- [ ] 写失败测试：到期记录被 POST 到 `/api/commands/<clientId>` 且 `reason` 为 `[reminder] <id> <text>`；网关 4xx/5xx 不标记推送；无 clientId 时跳过推送；60 秒内的记录会生成台词
- [ ] 跑测试确认失败
- [ ] 实现，HTTP 用注入的 client（便于测试）
- [ ] 跑测试确认通过并提交

### Task 4: `[reminder]` 分支说话

**Files:**
- Modify: `main/xiaozhi-server/core/handle/textHandler/listenMessageHandler.py`
- Modify: `main/xiaozhi-server/core/reminders/api.py`（抽出 `store_for(config)`）
- Test: `main/xiaozhi-server/tests/core/reminders/test_reminder_speak.py`

**Interfaces:**
- Consumes: `store_for(config)`

- [ ] 写失败测试：`[reminder] <id> <text>` 优先说 `spoken_text`；查不到 id 时说 text；两者都没有时不说
- [ ] 跑测试确认失败
- [ ] 实现（复用 `[device_call]` 的 TTS 流程）
- [ ] 跑测试确认通过并提交

### Task 5: 接口与启动接线

**Files:**
- Modify: `main/xiaozhi-server/core/reminders/api.py`（`/due` 接收 `client_id`）
- Modify: `main/xiaozhi-server/core/http_server.py`（启动 dispatcher）
- Test: `main/xiaozhi-server/tests/core/reminders/test_api.py`

- [ ] 写失败测试：`/due?client_id=x` 后 `store.client_id(device)` 为 x
- [ ] 实现并跑测试
- [ ] 在 `SimpleHttpServer.start()` 里 `asyncio.create_task(ReminderDispatcher(self.config).run())`
- [ ] 提交

### Task 6: 板端恢复 notify 并支持打断

**Files:**
- Modify: `python/vendor/luwu_os/apps/voice_chat/application.py`
- Test: `tests/test_reminder_notify.py`

**Interfaces:**
- Produces: `Application.notify_reminder(self, text: str) -> bool`

- [ ] 写失败测试：IDLE 时直接开会话；播放中先停播再开会话（用假 audio 断言 stop 被调用）
- [ ] 实现（重新引入 `9de9356` 的 `prepare_for_notify`/`_speaking_guard`，改成打断语义）
- [ ] 跑测试确认通过并提交

### Task 7: 板端 `self.remote_wakeup`

**Files:**
- Modify: `python/vendor/luwu_os/apps/voice_chat/mcp_server.py`
- Modify: `python/vendor/luwu_os/apps/voice_chat/application.py`
- Test: `tests/test_remote_wakeup.py`

- [ ] 写失败测试：`tools/call` 名 `self.remote_wakeup` 触发 `notify_reminder`，且 `tools/list` 里不出现它
- [ ] 实现并跑测试
- [ ] 提交

### Task 8: 轮询改为兜底并上报 clientId

**Files:**
- Modify: `python/voice_process.py`
- Test: `tests/test_reminder_poll.py`

- [ ] 写失败测试：轮询请求带 `client_id`；到期项发 `[reminder] <id> <text>`；播报结束才 ACK
- [ ] 实现并跑测试
- [ ] 提交

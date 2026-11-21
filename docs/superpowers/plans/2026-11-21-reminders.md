# 定时提醒 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让用户用一句话设置一次性/周期提醒，到点由鸭子主动开口播报。

**Architecture:** 服务端 SQLite 存提醒 + 三个工具 + 两个 HTTP 接口；板端后台线程轮询到期项，通过现有 `[device_call]` 通知通道让服务端 TTS 直接播报。

**Tech Stack:** Python 3.10、SQLite、aiohttp、pytest；板端 Python（voice_process）。

**Spec:** `docs/superpowers/specs/2026-11-21-reminders-design.md`

## Global Constraints

- 时区统一用服务端本地时间（NAS Asia/Shanghai）；板端只做轮询与播报。
- 提醒按 `device_id` 隔离。
- 周期规则只实现表中七种，不引入 cron 表达式。
- 播报失败/网络失败不得影响语音对话。
- 板端实现要保持 `voice_process` 单进程模型，不新增容器。

## Review Focus

- 过去时间必须拒绝，不能立刻触发。
- 每月 31 号在 2 月不能崩，要顺延到当月最后一天。
- 「每年 10 月第二个周二」必须落在正确的日期。
- 设备离线超过 30 分钟不能补播凌晨的提醒。
- 正在对话时到点不能插嘴，要等回待机。

---

### Task 1: ReminderStore 与周期计算

**Files:**
- Create: `core/reminders/store.py`
- Test: `tests/core/reminders/test_store.py`

**Interfaces:**
- `ReminderStore(db_path)`
- `add(device_id, text, due_at, repeat='none', weekdays=None, day_of_month=None, month=None, nth=None, weekday=None) -> str`
- `list_pending(device_id) -> list[dict]`
- `due(device_id, now=None) -> list[dict]`（超过 30 分钟的标记 cancelled）
- `ack(reminder_id, now=None) -> bool`（周期项滚动到下一次）
- `cancel(reminder_id) -> bool`、`cancel_by_text(device_id, keyword) -> int`
- `next_due(reminder, after_ts) -> float | None`

- [ ] **Step 1: 失败测试**

```python
import time
from datetime import datetime
from core.reminders.store import ReminderStore, next_due

def test_add_rejects_past(tmp_path):
    s = ReminderStore(str(tmp_path/"r.db"))
    assert s.add("dev", "关火", time.time()-60) == ""

def test_once_due_and_ack(tmp_path):
    s = ReminderStore(str(tmp_path/"r.db"))
    rid = s.add("dev", "关火", time.time()+1)
    assert [r["id"] for r in s.due("dev", now=time.time()+2)] == [rid]
    assert s.ack(rid, now=time.time()+2)
    assert s.due("dev", now=time.time()+3) == []

def test_daily_rolls_to_next_day(tmp_path):
    base = datetime(2026,11,21,8,0).timestamp()
    rid = s.add("dev","起床", base, repeat="daily")
    assert s.ack(rid, now=base+5)
    r = s.list_pending("dev")[0]
    assert datetime.fromtimestamp(r["due_at"]).day == 22

def test_monthly_31_falls_back_to_month_end(tmp_path):
    base = datetime(2027,1,31,9,0).timestamp()
    rid = s.add("dev","交租", base, repeat="monthly", day_of_month=31)
    s.ack(rid, now=base+5)
    r = s.list_pending("dev")[0]
    assert datetime.fromtimestamp(r["due_at"]).strftime("%m-%d") == "02-28"

def test_yearly_nth_weekday(tmp_path):
    base = datetime(2026,10,13,9,0).timestamp()  # 2026-10 第二个周二
    assert datetime.fromtimestamp(base).strftime("%A") == "Tuesday"
    rid = s.add("dev","纪念日", base, repeat="yearly_nth", month=10, nth=2, weekday=2)
    s.ack(rid, now=base+5)
    r = s.list_pending("dev")[0]
    assert datetime.fromtimestamp(r["due_at"]).strftime("%Y-%m-%d") == "2027-10-12"

def test_stale_due_is_dropped(tmp_path):
    s = ReminderStore(str(tmp_path/"r.db"))
    rid = s.add("dev","关火", time.time()-60*40)
    assert s.due("dev") == []
    assert s.list_pending("dev") == []
```

- [ ] **Step 2: 跑测试确认失败**

Run: `pytest tests/core/reminders/test_store.py -q`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现**

- 建表（spec §存储），`PRAGMA foreign_keys=ON`、WAL、`RLock`
- `add`：`due_at <= now` 返回 `""`；周期规则缺失参数时返回 `""`
- `next_due`：一次性返回 None；daily +86400；weekdays 找到下一个周一至周五；weekly 找下一个指定周几；monthly 顺延到当月最后一天；yearly 固定月日；yearly_nth 用 `calendar.monthcalendar` 找第 N 个星期 X
- `due`：`due_at <= now`；`now - due_at > 1800` 的标 cancelled 不返回
- `ack`：写 `delivered_at`；周期项算下一次并把 `delivered_at` 清空
- 所有异常记日志，返回空值

- [ ] **Step 4: 通过**

Run: `pytest tests/core/reminders/test_store.py -q` → PASS

- [ ] **Step 5: 提交**

```bash
git add core/reminders/store.py tests/core/reminders/test_store.py
git commit -m "feat(reminders): add reminder store and recurrence rules"
```

---

### Task 2: 三个语音工具

**Files:**
- Create: `plugins_func/functions/reminders.py`
- Test: `tests/plugins_func/test_reminders.py`

**Interfaces:**
- `set_reminder(conn, text, when, repeat="none", weekdays=None, day_of_month=None, month=None, nth=None, weekday=None)`
- `list_reminders(conn)`
- `cancel_reminder(conn, reminder_id=None, keyword=None)`
- 全部 `ToolType.SYSTEM_CTL`（需要 conn）

- [ ] **Step 1: 失败测试**

```python
from datetime import datetime, timedelta
import plugins_func.functions.reminders as mod

class Conn:
    device_id = "dev1"
    config = {"Memory": {"mem_rag_history": {"db_path": "data/chat_memory.db"}}}

def test_set_and_list(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_store", lambda conn: mod.ReminderStore(str(tmp_path/"r.db")))
    when = (datetime.now()+timedelta(minutes=10)).isoformat()
    r = mod.set_reminder(Conn(), text="关火", when=when)
    assert "记下" in r.response
    out = mod.list_reminders(Conn())
    assert "关火" in out.response

def test_set_rejects_past(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_store", lambda conn: mod.ReminderStore(str(tmp_path/"r.db")))
    r = mod.set_reminder(Conn(), text="关火", when="2020-01-01T00:00:00")
    assert r.action.name == "ERROR" or "过去" in (r.response or "")
```

- [ ] **Step 2: FAIL** → Run `pytest tests/plugins_func/test_reminders.py -q`

- [ ] **Step 3: 实现**

- 描述里写清重复参数与「每周几=1..7」
- 返回口语化确认，例如「好，十点提醒你关火」
- `list_reminders` 按时间排序，最多 10 条
- `cancel_reminder` 支持 id 或关键词，取消 0 条时明确说没找到

- [ ] **Step 4: PASS** → `pytest tests/plugins_func/test_reminders.py -q`

- [ ] **Step 5: 提交**

```bash
git add plugins_func/functions/reminders.py tests/plugins_func/test_reminders.py
git commit -m "feat(reminders): add reminder tools"
```

---

### Task 3: 到期与确认接口

**Files:**
- Create: `core/reminders/api.py`
- Modify: `core/http_server.py`
- Test: `tests/core/reminders/test_api.py`

- [ ] **Step 1: 失败测试**：`GET /api/reminders/due?device_id=dev1` 返回到期项；`POST /api/reminders/ack {id}` 后不再返回。

- [ ] **Step 2: FAIL**

- [ ] **Step 3: 实现**

- `register_reminder_routes(app, config)`，挂在现有 :8003
- `due` 的 `device_id` 为空返回 400
- 无鉴权（局域网），但只读/仅确认，不提供创建接口

- [ ] **Step 4: PASS** → `pytest tests/core/reminders -q`

- [ ] **Step 5: 提交**

```bash
git add core/reminders/api.py core/http_server.py tests/core/reminders/
git commit -m "feat(reminders): expose due and ack endpoints"
```

---

### Task 4: 板端轮询与主动播报

**Files:**
- Modify: `python/voice_process.py`
- Modify: `python/vendor/luwu_os/apps/voice_chat/application.py`
- Modify: `python/voice_config.py`（新增 `reminder_url`，默认 `http://192.168.50.189:8003`）

- [ ] **Step 1: 实现 `app.notify(text)`**

```python
async def notify(self, text):
    if self.state != DeviceState.IDLE:
        return False
    await self.start_chat(wake_word=f"[device_call] {text}")
    return True
```

`_connect_chat` 里：`wake_word.startswith("[device_call]")` 时**无论如何**发送 detect：

```python
if wake_word and (self.config.get("send_wake_word_data", False) or wake_word.startswith("[device_call]")):
    await protocol.send_wake_word_detected(wake_word)
```

- [ ] **Step 2: 轮询线程**

- `voice_process.run()` 里起 daemon 线程，每 20s：
  - `state == idle` 才请求 `GET {reminder_url}/api/reminders/due?device_id={device_id}`
  - 逐条 `loop.call_soon_threadsafe(app.notify, text)`，成功后 `POST /api/reminders/ack`
- 断网/服务端 500 静默重试

- [ ] **Step 3: 板端重启验证**

- `docker restart` 后状态 idle，日志出现 `[reminder] polling`
- 服务端插入一条 1 分钟后提醒 → 到点鸭子主动播报

---

### Task 5: 部署与真机验证

- [ ] 构建服务端镜像 `xiaozhi-server-persona:1.7.0`，NAS 重建
- [ ] 板端文件 scp + 重启
- [ ] 真机说「一分钟后提醒我喝水」→ 到点主动播报
- [ ] 「每天八点叫我起床」→ 检查次日/改系统时间验证
- [ ] `git add` 配置与文档提交

## 完成标准

- 一次性、每天、工作日、每周几、每月几号、每年、每年第 N 个星期 X 都能正确滚动
- 到点无需唤醒即可播报；对话中不插嘴
- 离线超过 30 分钟不补播

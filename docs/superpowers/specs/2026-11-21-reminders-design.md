# 定时提醒 / 日程 设计

日期：2026-11-21
状态：待批准
范围：服务端（工具 + 存储 + 到期接口）+ 板端（轮询 + 主动播报）

## 目标

- 「十分钟后提醒我关火」「每天八点叫我起床」「明天下午三点开会」
- 到点由鸭子**主动开口**，不需要用户先唤醒
- 支持一次性、每天、工作日三种重复
- 可查询、可取消

## 为什么不做服务端推送

板端空闲时会断开音频会话，服务端无法直接说话。两条路：

- **A. 板端轮询（选）**：板子每 20 秒问一次服务端"有到期的吗"，有就主动建会话播报。改动小，复用现有 `[device_call]` 通道，断线也能补
- B. 服务端通过 MQTT 网关推送：延迟更低，但要改网关和服务端的会话模型，风险大

## 存储（服务端，与记忆同库 `data/chat_memory.db`）

```sql
CREATE TABLE reminders (
  id TEXT PRIMARY KEY,
  device_id TEXT NOT NULL,
  text TEXT NOT NULL,
  due_at REAL NOT NULL,          -- unix 秒
  repeat TEXT NOT NULL DEFAULT 'none',  -- none | daily | weekdays | weekly
                                        -- | monthly | yearly | yearly_nth
  repeat_days TEXT,              -- weekly: JSON 数组 [1..7]，1=周一
  repeat_day INTEGER,            -- monthly: 1..31（没有该日的月份跳过）
  repeat_month INTEGER,          -- yearly / yearly_nth: 1..12
  repeat_nth INTEGER,            -- yearly_nth: 1..5（第几个星期几）
  repeat_weekday INTEGER,        -- yearly_nth: 1..7
  created_at REAL NOT NULL,
  delivered_at REAL,             -- 已播报时间，null 表示未播
  cancelled INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_reminders_due ON reminders(device_id, due_at);
```

## 工具（服务端插件）

| 工具 | 参数 | 行为 |
|---|---|---|
| `set_reminder` | `when`(ISO), `text`, `repeat`, `weekdays`, `day_of_month`, `month`, `nth`, `weekday` | 校验并写入；返回"好，我记下了" |
| `list_reminders` | 无 | 列出未到期的提醒（时间 + 内容） |
| `cancel_reminder` | `id` 或 `text` 关键词 | 取消匹配的提醒 |

模型负责把「十分钟后/每天八点」换算成 ISO 时间（服务端时区 Asia/Shanghai）。
工具描述里写清楚规则，并要求"到点提醒时不要重复询问"。

## 到期接口（服务端 :8003）

- `GET /api/reminders/due?device_id=...`
  - 返回 `due_at <= now`、未播报、未取消的提醒
  - 超过 **30 分钟** 未播的标为跳过（不再补，避免半夜突然说早上的事）
- `POST /api/reminders/ack` `{id}`
  - 标记已播；`repeat` 非 none 时自动计算下一次 `due_at`，`delivered_at` 清零

## 板端

- `voice_process` 起一个后台线程，每 20 秒轮询一次（仅 IDLE 时）
- 有到期项 → `loop.call_soon_threadsafe` 调 `app.notify(text)`：
  - 打开音频通道 → 发 `{"type":"listen","state":"detect","text":"[device_call] ..."}` → 服务端直接 TTS 播报 → 关闭
  - 播完 POST ack
- 若正在对话（非 IDLE），先不取，等回待机再取（下一轮轮询自然补上）
- 网络失败静默重试，不打断语音

## 重复规则

| repeat | 含义 | 附加参数 | 例子 |
|---|---|---|---|
| `none` | 一次性 | — | 十分钟后关火 |
| `daily` | 每天 | — | 每天八点起床 |
| `weekdays` | 周一~周五 | — | 工作日吃药 |
| `weekly` | 每周某几天 | `weekdays: [1,3,5]` | 每周一三五 |
| `monthly` | 每月某号 | `day_of_month: 15` | 每月 15 号交房租（没有 31 号的月份顺延到当月最后一天） |
| `yearly` | 每年某月某日 | `month: 10, day_of_month: 1` | 每年 10 月 1 日 |
| `yearly_nth` | 每年某月第 N 个星期 X | `month: 10, nth: 2, weekday: 2` | 每年 10 月第二个星期二 |

- `weekdays` 用 1=周一 … 7=周日
- 「第二周」没说星期几时，默认第二个周一，并在确认语里说明
- 一次性提醒的 `when` 由模型换算成 ISO；周期提醒的 `when` 表示第一次触发时间，之后按规则滚动

## 时间与错过策略

- 全部用服务端时间（NAS 已设 Asia/Shanghai）
- 到点时设备离线：保留 30 分钟，恢复后补播；超过 30 分钟标记跳过
- 多条同时到期：按时间顺序播，每条之间留 1 秒

## 测试

- 单元：时间校验（过去时间拒绝）、daily/weekdays 下一次计算、到期筛选、ack 后重复项滚动、30 分钟跳过
- 板端：用 1 分钟后提醒实测播报，确认不需要唤醒
- 失败：服务端不可达时板端不崩溃、下轮继续

## 非目标

- 不做日历同步（Google/苹果日历）
- 不做闹钟铃声/贪睡
- 不做多设备分发（按 device_id 隔离）

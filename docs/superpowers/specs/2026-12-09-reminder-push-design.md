# 提醒主动推送（服务端定时 + LLM 播报）设计

日期：2026-12-09
状态：待评审

## 背景

提醒目前是这样工作的：

1. 用户在对话里说「提醒我 8 点喝水」，LLM 调用 `set_reminder`，写进服务端 SQLite（`reminders` 表）。
2. 板子每 20 秒轮询 `/api/reminders/due`。
3. 到点后板子发起会话，发 `{"type":"listen","state":"detect","text":"[device_call] 喝水"}`。
4. 服务端 `listenMessageHandler` 看到 `[device_call]` 前缀，**跳过 LLM**，把这段文本直接交给 TTS。

由此有两个问题：

- **台词单调**：念的就是存下来的那句话，没有语气、没有 LLM、没有动作配合。
- **已经播不出来**：板端 `notify()`（`9de9356` 加的）在 2026-12-08 同步上游 0.3.10（`61e3216`）时被整段覆盖，`application.py` 里已经没有 `notify` / `prepare_for_notify` / `_speaking_guard`；到点只会打印 `[reminder] poll error: AttributeError`。

## 目标

- 到点由**服务端主动推送**叫醒鸭子，延迟从最多 20 秒降到 1 秒级。
- 台词由 **LLM 用鸭子口吻生成**，不再念原文。
- 设备离线或推送失败时仍能**补发**（沿用 30 分钟宽限）。
- 推送到达时**直接打断**当前对话或播放（用户决定）。

## 非目标

- 不做板端本地排程（板子不存提醒）。
- 不改 MQTT 网关（用它的现成 HTTP API）。
- 不做提醒的专用音效库、表情绑定（后续单独评估）。

## 组件

```mermaid
flowchart LR
    U[用户] -->|语音| D[鸭子 板端]
    D <-->|MQTT 1883 信令| G[MQTT 网关]
    D <-->|UDP 8884 音频| G
    G <-->|内部桥接| S[服务端 8003]
    S <--> DB[(SQLite 提醒表)]
    S -->|HTTP 8007 下发指令| G
    S <--> L[LLM / TTS]
```

语音的归属（决定了台词只能放在服务端）：

| 环节 | 在哪 | 说明 |
| --- | --- | --- |
| 麦克风采集、Opus 编码 | 板端 | PipeWire + USB 麦克风 |
| 唤醒词 | 板端 | 本地 ONNX |
| ASR | 服务端 | `ASR_XunfeiStream`（讯飞 spark_asr_v2） |
| LLM | 服务端 | `LLM_DeepSeekLLM`（deepseek-flash） |
| TTS | 服务端 | `TTS_HSDSTTS_V2`（火山双向流，`zh_female_yingtaowanzi_uranus_bigtts`） |
| 播放、口型、本地音效 | 板端 | 唤醒音、情绪 wav 在板子上 |

## 时序

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant D as 鸭子 板端
    participant S as 服务端
    participant DB as SQLite
    participant G as MQTT 网关
    participant L as LLM/TTS

    rect rgb(245,245,245)
    Note over U,L: 一、设定提醒（沿用现状）
    U->>D: 8 点提醒我喝水
    D->>S: 上行音频
    S->>L: 意图识别
    L-->>S: 调用 set_reminder
    S->>DB: INSERT due_at=20:00
    S-->>D: TTS 确认
    end

    rect rgb(250,250,235)
    Note over S,L: 二、到期前 60 秒生成台词（新增）
    S->>DB: 查 due_at 在 60 秒内 且无台词
    S->>L: 写一句到点要说的提醒
    L-->>S: 台词 7 点啦 该喝水了
    S->>DB: UPDATE spoken_text
    end

    rect rgb(235,245,255)
    Note over S,DB: 三、到点推送（新增）
    loop 每 5 秒
        S->>DB: 查 due_at 已到 且未推送
        DB-->>S: 到期提醒
    end
    S->>S: token=sha256(日期+网关签名密钥)
    S->>G: POST /api/commands/{clientId}
    G->>D: MQTT tools/call self.remote_wakeup
    D->>D: 打断当前对话或播放
    D->>S: listen/detect text=[reminder] 3f2a9c81
    S->>S: 按 id 取 spoken_text 缺失则念原文
    S-->>D: TTS 音频 UDP
    D->>D: 播报 加头颈动作
    D->>S: POST /api/reminders/ack
    S->>DB: delivered_at=now
    end
```

## 第 4 步的线上消息

设备在音频通道打开后，通过 MQTT 发一条 `listen/detect`：

```json
{"session_id": "…", "type": "listen", "state": "detect", "text": "[reminder] 3f2a9c81"}
```

- 服务端只按 `state=detect` + `text` 前缀分流：`[device_call]` 念原文，`[reminder]` 按 id 查 `spoken_text`。
- 这条消息是"设备已就绪"的信号；没有它，服务端不会向空闲设备推音频。

## 到期处理流程

```mermaid
flowchart TD
    A[后台定时器 每 5 秒] --> B{60 秒内有到期且无台词}
    B -- 是 --> C[LLM 写一句到点要说的话]
    C --> D[写入 spoken_text]
    B -- 否 --> E{已到期且未推送}
    D --> E
    E -- 否 --> A
    E -- 是 --> F[标记 pushed_at]
    F --> G[POST 网关 8007 下发 self.remote_wakeup]
    G --> H{网关返回}
    H -- 设备未连接 --> I[保持 pending]
    H -- 已下发 --> J[鸭子收到 remote_wakeup]
    J --> K[打断当前对话或播放]
    K --> L[开会话 发 reminder 文本]
    L --> M[服务端取 spoken_text 走现有流式 TTS]
    M --> N[板端播放 加头颈动作]
    N --> O[板端 ACK]
    O --> P[delivered_at 落库]
    I --> Q[板端 20 秒轮询 due 接口]
    Q --> R{在 30 分钟宽限内}
    R -- 是 --> J
    R -- 否 --> S[标记过期 不播]
```

## 关键决定

1. **主路径是推送，轮询只做兜底**。鸭子离线、网关拒绝、推送丢失时，轮询仍能补发；超过 30 分钟宽限视为过期。
2. **直接打断**（用户决定）。提醒到达时不等当前对话/播放结束，立即中止并播报。代价：会掐断用户正在说的话，该轮语音被丢弃。
3. **去重**（我的判断）：推送时写 `pushed_at`；板端播完再 ACK 写 `delivered_at`。同一条记录在 `pushed_at` 后 2 分钟内不再推送，避免推送与轮询双播。
4. **台词提前生成，到期路径不调 LLM**（用户决定）：到期前 60 秒由 LLM 写好并存入 `spoken_text`；到点只把它交给现有流式 TTS（`tts_one_sentence`），不发起 LLM 请求，因此没有 LLM 延迟，也不需要 LLM 超时兜底。没生成出来就念原文。
5. **`self.remote_wakeup` 不暴露给 LLM**：它只用于网关下发，不加入 `tools/list`，否则模型可能自己唤醒自己，形成递归。
6. **网关鉴权**：token = `sha256(本地日期 + MQTT_SIGNATURE_KEY)`，每次调用现算（跨零点会变）。密钥放服务端配置，`clientId` 从设备绑定信息取。
7. **`[reminder]` 带的是提醒 id，不是文字**（我的判断）：设备把网关下发的 `reason` 原样带回，服务端按 id 查 `spoken_text`；这样重复推送幂等，也不会因文本转义对不上。查不到 id 时才回退念提醒原文。

## 改动点

服务端（`xiaozhi-esp32-server`）：

- `core/reminders/store.py`：新增 `pushed_at`、`spoken_text` 两列与迁移；`claim_due(now)` 只领取未推送且未过期的记录；`needs_line(now)` 找出 60 秒内到期且还没台词的记录。
- `core/reminders/dispatcher.py`（新）：每 5 秒扫描；先给 60 秒内到期的提醒生成台词（LLM），再把已到期的推给网关；失败保持 pending。
- `core/http_server.py`：启动/停止该后台任务。
- `core/handle/textHandler/listenMessageHandler.py`：新增 `[reminder]` 分支，取该提醒的 `spoken_text`（没有就回退原文），走现有 `tts_one_sentence`，**不调 LLM**，也不写入用户对话历史。
- 配置：不用新增。复用已有的 `server.mqtt_gateway`（`host:1883`）推导出管理 API `http://host:8007`，密钥用现有的 `server.mqtt_signature_key`（签发设备 MQTT 密码用的同一个）；只有网关管理 API 不在 8007 时才需要 `server.mqtt_gateway_api` 覆盖。

板端（`xgoduck_runtime_arduino`）：

- `python/voice_process.py`：恢复被同步覆盖的 `notify()`，轮询改为兜底，前缀改 `[reminder]`。
- `python/vendor/.../application.py`：恢复 `prepare_for_notify` / `_speaking_guard`，按"直接打断"语义实现（先停播放、发 abort，再开会话）。
- `python/vendor/.../mcp_server.py`：处理 `self.remote_wakeup`，不加入 `tools/list`。
- ACK 时机：播报结束后再 `POST /api/reminders/ack`。

## 测试

- 服务端单测：`claim_due` 的领取/去重/宽限；`needs_line` 的 60 秒窗口；dispatcher 的网关失败回退（mock HTTP）；`[reminder]` 分支优先用 `spoken_text`、缺失时回退原文且不调 LLM。
- 板端单测：`remote_wakeup` 触发会话；打断语义（播放中 → 停止后播报）；`notify` 失败不 ACK。
- 端到端：设 1 分钟后提醒，观察 1 秒内播报；断网 2 分钟后重新上线，验证补发；正在对话时到点，验证打断。

## 风险

- **打断会掐断用户的话**，这是选定的行为，但需要能一键关掉（建议配置项 `reminder_interrupt`，默认 true）。
- **板端 vendor 补丁会再次被上游同步覆盖**：需要在同步清单里登记这两个文件的方法。
- **网关 token 依赖服务器日期与时区**，服务端与网关时区不一致会导致 401。
- **推送是 fire-and-forget**：网关不返回设备是否真的播了，只能靠 ACK 判断；ACK 丢失会导致 2 分钟后重复播报一次。

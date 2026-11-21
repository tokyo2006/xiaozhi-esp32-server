# 小鸭说话人识别与声纹管理页设计

日期：2026-11-21
状态：待批准
影响范围：服务端为主（xiaozhi-server + :8003 管理页），板端零改动
关联文档：`2026-11-21-conversation-memory-design.md`

## 1. 意图与为什么

用户希望小鸭能认出是谁在叫它，并按这个人的称呼、爱好、个人信息回应；同时要一个
服务端网页，能录音登记声纹、填写人物定义，类似旧小智的智控台。

需要两个能力：

1. **声纹登记**：网页录音 + 填称呼/描述，可多段录音，可测试识别
2. **在线识人**：每句话识别说话人，把名字和描述注入提示词，回答里带上称呼；
   记忆检索优先当前说话人的历史

## 2. 参考上游实现（已核对源码）

`78/xiaozhi-esp32` 固件 + `xinnan-tech/xiaozhi-esp32-server` 服务端 + 独立的
`voiceprint-api` 服务，三者分工如下：

| 环节 | 上游做法 | 源码位置 |
|---|---|---|
| 唤醒 | 唤醒后发 `{"type":"listen","state":"detect","text":"小鸭小鸭"}`；`CONFIG_SEND_WAKE_WORD_DATA` 默认开，唤醒音频也发给服务端 | `main/application.cc` `ContinueWakeWordInvoke` |
| 唤醒回应 | 服务端把 `detect` 当成一轮对话，走 LLM+TTS，所以喊完立刻有回应 | `core/handle/textHandler/listenMessageHandler.py` |
| 识人时机 | **不是**在唤醒音频上，而是在每句话 ASR 时并行做声纹识别 | `core/providers/asr/base.py` |
| 身份注入 | 命中的名字写进 system prompt 的 `<speakers_info>`，模型据此称呼 | `core/utils/dialogue.py` |
| 声纹服务 | 独立 FastAPI + MySQL，模型 `iic/speech_campplus_sv_zh-cn_3dspeaker_16k`（CAM++） | `xinnan-tech/voiceprint-api` |
| 登记入口 | 智控台智能体卡片的「声纹识别」弹窗：新增 → 录音 → 填描述（职业/性格/爱好） | 智控台 web |

结论：

- 上游的"喊完立刻有回应"来自**服务端开场问候**，但那个问候**不带名字**；名字出现
  在被识别人说完第一句话之后的回答里。用户记忆里的"XXX 你好呀"更可能是账号昵称，
  不是声纹
- 上游声纹模型就是 CAM++，和 sherpa-onnx 自带的
  `3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx` 是同一个模型
- 上游为了跑这个模型引入了 torch + modelscope + MySQL；我们不需要

## 3. 目标 / 非目标 / 反目标

### 目标

- 网页可完成：新增人物、录多段声纹、编辑称呼/描述、删除、测试识别（显示分数）
- 每句话识别说话人，延迟 <30ms（CPU，单线程）
- 识别命中后，回答带称呼；`<speakers_info>` 已有注入链路直接复用
- 声纹数据本地存储，只存特征向量，不存原始录音
- 模型缺失/损坏时明确降级为"未启用声纹"，不影响对话
- 记忆系统按 `speaker_id` 打标并优先当前说话人的历史

### 非目标

- 不做唤醒瞬间叫名字（见 §7）
- 不做声纹反欺骗（录音回放攻击）—— 家庭场景不要求
- 不替换 `persona.md`；全局人设仍走 `update_persona`
- 不引入 torch / modelscope / MySQL / 新容器

### 反目标

- 认错人还把称呼叫出来（宁可不认，也不能乱认）
- 网页或接口把声纹数据暴露到公网
- 声纹服务挂掉导致 ASR 或对话变慢、报错

## 4. 方案对比（已选 A）

### A. 服务端内置 sherpa-onnx + CAM++（选中）

- 已验证容器内 `sherpa_onnx 1.13.8` 带 `SpeakerEmbeddingExtractor` /
  `SpeakerEmbeddingManager`，模型 28MB，单句 10~20ms
- 与上游同款 CAM++ 模型，精度同一水平
- 零新容器、零新数据库、完全离线

### B. 直接部署上游 `voiceprint-api`

- 优点：与官方行为一致，注册/识别接口现成
- 缺点：torch + modelscope 镜像 2GB+，还要 MySQL；NAS 无外网要靠本地转镜像；
  CPU/内存与 FunASR 直接竞争。为一个 28MB 的模型付这个代价不值得

### C. 云端声纹 API

- 精度最好，但要钱、要外网，违背"免费优先"

## 5. 设计

### 5.1 组件

```
core/speaker/
├── embedder.py     # sherpa-onnx 封装：wav -> 192 维向量；模型/管理器进程级单例
├── store.py        # SQLite：speakers / speaker_samples；增删改查、阈值匹配
└── admin_api.py    # aiohttp 路由：页面 + REST，挂到现有 :8003
```

- `core/utils/voiceprint_provider.py` 增加本地实现
  `LocalVoiceprintProvider`，实现与现有一致的
  `identify_speaker_detail(audio_data, session_id) -> SpeakerIdentification`
- `connection.py` 里 `VoiceprintProvider(...)` 的构造改成一个工厂：
  `build_voiceprint_provider(config)`，有 `model_path` 走本地，否则走原 HTTP 逻辑
- 每连接构造 provider 时，`embedder` 与已登记向量从进程级缓存取，不重复加载模型

### 5.2 数据模型（与记忆系统同库 `data/chat_memory.db`）

```sql
CREATE TABLE IF NOT EXISTS speakers (
  id          TEXT PRIMARY KEY,        -- uuid
  name        TEXT NOT NULL,           -- 称呼：爸爸 / 妈妈 / 小明
  description TEXT NOT NULL DEFAULT '',-- 职业、性格、爱好、个人信息
  created_at  REAL NOT NULL,
  updated_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS speaker_samples (
  id         INTEGER PRIMARY KEY,
  speaker_id TEXT NOT NULL REFERENCES speakers(id) ON DELETE CASCADE,
  embedding  BLOB NOT NULL,            -- float32[192]，768 字节
  source     TEXT NOT NULL,            -- 'browser' | 'duck'
  created_at REAL NOT NULL
);
CREATE INDEX idx_samples_speaker ON speaker_samples(speaker_id);
```

- 不存原始音频；删除人物即级联删样本
- 识别时对该人的所有样本取最大余弦相似度；≥ 阈值才算命中
- 阈值默认 `0.60`，可在网页「测试识别」里看实际分数后调

### 5.3 识别链路

复用现有 ASR 并行路径（`core/providers/asr/base.py` 已经在 ASR 同时调
`identify_speaker_detail`）：

1. `handle_voice_stop` 把本句 PCM 转 16k WAV（已有 `_pcm_to_wav`）
2. 本地 provider 解码 WAV → float32 → `SpeakerEmbeddingExtractor` 取向量
3. 与所有已登记样本比对，最高分 ≥ 阈值 → `SpeakerIdentification(id, name)`
4. 现有链路自动完成：`raw_text["speaker"] = name` → `startToChat(..., speaker=...)`
   → `dialogue.py` 生成 `<speakers_info>`（当前说话人 + 全部人物描述）
5. 新增：把 `(speaker_id, name, embedding, wav)` 暂存在 `conn` 上，供"用鸭子录音"
   登记使用（仅当有待登记任务时才保留 WAV，避免常驻内存）

`<speakers_info>` 里补一句行为约束（代码生成，不改用户 prompt）：

```
首次回应时用「当前说话人」的称呼打个招呼；同一轮里不要反复叫名字。
可以结合描述（职业/爱好）自然地回应，但不要逐条复述。
```

### 5.4 管理页

地址：`http://<服务器>:8003/speakers/`（局域网；可选访问口令）

页面结构：

```
┌ 小鸭 · 声纹管理 ──────────────────────────────┐
│ 已登记 2 人                                    │
│ 爸爸    程序员，喜欢美式     3 段  [测试识别]  │
│         [追加声纹] [编辑] [删除]               │
│ 妈妈    设计师，喜欢红茶     2 段  [测试识别]  │
│ ┌ 新增成员 ─────────────────────────────────┐ │
│ │ 称呼      [爸爸                    ]      │ │
│ │ 个人信息  [程序员，喜欢美式，怕辣    ]      │ │
│ │ 录入方式  (•) 电脑/手机麦克风              │ │
│ │           ( ) 用鸭子的麦克风               │ │
│ │ [● 按住说话]  已录 2/3 段                  │ │
│ │                          [保存]            │ │
│ └────────────────────────────────────────────┘ │
└────────────────────────────────────────────────┘
```

接口（全部 JSON，音频用 multipart WAV）：

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/speakers/` | 页面（内嵌 HTML/JS，无构建步骤） |
| GET | `/speakers/api/list` | 人物列表（含样本数与更新时间） |
| POST | `/speakers/api/people` | 新建/更新称呼与描述 |
| DELETE | `/speakers/api/people/{id}` | 删除人物及其样本 |
| POST | `/speakers/api/people/{id}/samples` | 上传一段 WAV，算向量入库 |
| POST | `/speakers/api/identify` | 上传 WAV，返回每个人的最高分（调阈值用） |
| POST | `/speakers/api/duck-enroll` | 标记"接下来一句话用鸭子录入"（TTL 120s） |
| GET | `/speakers/api/duck-enroll/{token}` | 轮询录入状态与结果 |

浏览器录音：

- `getUserMedia` + `AudioContext` 采集，前端降采样到 16k 单声道、编码 16-bit WAV
- 录音时长 2~6 秒，低于 1.2 秒提示重录；建议 3 段
- 上传后立即返回相似度自查（与该人已有样本的一致性），太低提示重录

"用鸭子录"（推荐，麦克风通道与识别时一致）：

1. 页面建任务，返回 `token`，数据库/内存记 `pending(speaker_id, token, expires)`
2. 用户喊「小鸭小鸭」，随意说一句 2 秒以上的话
3. ASR 路径算完向量后，若有 pending 任务且未过期 → 存为该人的样本，任务完成
4. 页面轮询显示"已从鸭子录入 1 段"

### 5.5 配置

```yaml
voiceprint:
  # 留空 url 时走本地模型；两套二选一
  url: ""
  speakers: []                 # 本地模式下不再需要，人物在网页里管理
  similarity_threshold: 0.60
  # 本地声纹
  model_path: models/speaker/campplus_zh_cn_16k.onnx
  db_path: data/chat_memory.db
  min_audio_seconds: 1.2
  admin_token: ""              # 非空时页面/接口需 ?token= 或 X-Admin-Token
```

- 兼容：`url` 非空且 `model_path` 为空 → 保持现有 HTTP 声纹行为
- `initialize_voiceprint` 的启用条件改为"有 url 或有 model_path"
- 模型缺失 → 记一条明确错误，网页显示"模型未安装"，对话照常

### 5.6 模型供给与部署

- 模型：`3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`（28MB），
  与上游 `iic/speech_campplus_sv_zh-cn_3dspeaker_16k` 同源
- 本地下载 → scp 到 NAS `models/speaker/` → compose 增加只读挂载
  `./models/speaker:/opt/xiaozhi-esp32-server/models/speaker:ro`
- 首次加载做一次 1 秒静音的预热推理，避免第一句话多 200ms
- 服务端改动仍走现有流程：本地改 → tar → scp → NAS `docker build` → 重建容器

### 5.7 关于"唤醒瞬间叫名字"

上游固件默认把唤醒音频也发给服务端（`CONFIG_SEND_WAKE_WORD_DATA=y`），但上游
服务端并没有用它做声纹；唤醒问候是固定的/账号昵称，不是声纹结果。

我们不做的原因：

- 板端当前会主动丢弃唤醒前音频（避免"小鸭小鸭"被 ASR 当第一句话）
- 唤醒词只有约 1 秒，CAM++ 在这个长度上精度明显下降，容易认错人
- 要改板端音频发送时序 + 服务端 detect 分支，风险和收益不成比例

因此：唤醒音仍是本地「你好，我在」，名字出现在第一句回答开头。与上游行为一致。

### 5.8 失败与隐私

- 所有识别/存储失败只降级为"未识别"，不抛到对话链路
- 网页只监听局域网；`admin_token` 非空时强制校验；不提供公网代理
- 只存向量，不存音频；删除人物立即级联清除
- 日志不打印向量内容，只打印命中 id、分数、耗时

## 6. 测试计划

单元：

- `embedder`：WAV 解析、重采样边界、空/超短音频返回 None
- `store`：增删改查、级联删除、多样本取最高分、阈值边界
- provider：命中/未命中/无人登记/模型缺失 → 分别返回正确结果与日志
- 管理接口：鉴权、非法 WAV、超长音频、删除不存在的人
- 注入：`<speakers_info>` 只在首次出现时注入；名字不重复刷屏

集成（NAS）：

1. 网页录 3 段 → 列表显示 → 测试识别分数 ≥ 阈值
2. 对鸭子说「你知道我是谁吗」→ 回答带称呼
3. 第二个人登记 → 两人交替说话 → 各自被正确识别
4. 陌生人说话 → 不叫错名字（显示未知）
5. 拔掉模型文件重启 → 网页提示未安装，对话正常

## 7. 已定的取舍

- 声纹在每句话识别，不在唤醒音频上（与上游一致）
- 网页同时支持浏览器录音和"用鸭子录"，后者为推荐方式
- 只存特征向量，不存原始音频
- 管理页挂在现有 :8003，不新增端口/容器
- 记忆检索按说话人加权，但不隔离（家庭共享历史，优先本人）

## 8. 留给实现者的决定

- 网页的具体样式与录音交互细节
- "用鸭子录" pending 状态放内存还是 SQLite（建议 SQLite，重启不丢）
- 相似度阈值默认值在实机校准后微调
- 是否为"编辑描述"提供语音入口（P2，可选）

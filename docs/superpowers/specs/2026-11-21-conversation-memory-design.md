# 小鸭对话记忆系统（RAG 式历史回忆）设计

日期：2026-11-21
状态：待批准
影响范围：仅服务端（xiaozhi-server），板端不改

## 1. 意图与为什么

小鸭现在每轮对话都是"失忆"的：连接断开后，对话内容只剩日志，用户无法问
"我们上次聊了什么""我上次说我喜欢什么"。现有 `Memory` 模块只能做到两件事：

- `mem_local_short`：用 LLM 把用户信息压缩成一段摘要，注入提示词（会丢细节、
  答不了"上周三聊了什么"）
- `mem0ai` / `powermem`：依赖外部记忆服务（要额外部署、要网、要钱）

用户要的是**能回查历史对话本身**，并且两种用法都要：

1. **自动注入**：每轮对话前自动找出相关历史片段，放进提示词，小鸭"自然记得"
2. **可查询工具**：模型有 `recall_memory` 工具，用户明确问起过去时主动检索

约束：本地优先、免费、不加明显延迟、不跨设备串数据、失败时绝不能影响正常对话。

## 2. 目标 / 非目标 / 反目标

### 目标

- 每个会话的每一轮问答落盘，服务重启后仍在
- 每轮对话自动检索 ≤700 字的相关历史，注入 system prompt 的 `<memory>` 区
- 提供 `recall_memory(query, days, limit)` 工具，可查更久、更多的历史
- 每次会话结束生成 2~3 句"会话备忘"，让"我们上次聊了什么"能一句话答上来
- 检索延迟 p95 < 20ms（不含网络），不改变 TTS/ASR 链路
- 单设备数据隔离（按 `device_id`），全部存本地 SQLite

### 非目标

- v1 不做向量语义检索（预留接口，见 §4 方案 B）
- 不做记忆的语音编辑/删除（v1 只读；运维可用 CLI 清理）
- 不做跨设备共享、不做云端同步
- 不替代 `persona.md`（长期偏好仍走 `update_persona`）

### 反目标（即使"技术上能跑"也算失败）

- 每轮多花 >100ms 或明显增加首字延迟
- 把不相关的旧事硬塞进提示词，导致小鸭答非所问
- 数据库异常时让对话报错或断连
- A 设备的对话出现在 B 设备的回答里

## 3. 现状与改动点

| 位置 | 现状 | 本次改动 |
|---|---|---|
| `core/providers/memory/` | 5 个 provider，`nomem` 在用 | 新增 `mem_rag_history/` |
| `core/providers/memory/base.py` | 抽象 `save_memory` / `query_memory` | 增加可选 `bind_context` / `record_turn`（默认 no-op） |
| `core/connection.py` | 每轮 `query_memory(query)`；断连时 `save_memory(dialogue, session_id)` | 查询/归档前绑定当前 `device_id`+`session_id`；助手回复完成后调用 `record_turn`（try/except，可选） |
| `core/utils/dialogue.py` | 只有 system 里存在 `<memory>` 标签时才替换 | 没有标签时**追加** `<memory>` 块 |
| `config.yaml` / NAS `.config.yaml` | `selected_module.Memory: nomem` | 改为 `mem_rag_history` + 参数段 |
| `plugins_func/functions/` | 自动导入并注册工具 | 新增 `recall_memory.py` |

NAS 上 `data/` 已挂载持久化（`persona.md` 就在里面），数据库放 `data/chat_memory.db`。

## 4. 方案对比（已选 A）

### 方案 A：全文归档 + 中文 n-gram BM25 + 时间衰减 + 会话备忘（选中）

SQLite 单文件：`docs` 表存每轮问答与会话备忘，`docs_fts`（FTS5）存**预分词**的
中文 bigram/unigram 与英文单词，用 BM25 排序，再叠加时间衰减和新会话摘要。

- 优点：零新增重型依赖（sqlite3 自带 FTS5，已确认容器内可用）；查询 <5ms；
  人名、地名、物品名等"原词"命中极准；数据完全本地；实现量小、可测
- 缺点：不会做同义改写（"我家狗"搜不到"金毛"）；靠会话备忘弥补语义召回
- 成本：一次会话一次摘要调用（DeepSeek flash，几百 token），异步不影响交互

### 方案 B：本地向量检索（embedding + sqlite-vec）

用 bge-small / EmbeddingGemma 之类本地 ONNX 模型做句向量，余弦检索。

- 优点：语义召回好，改写/同义词不丢
- 缺点：模型 100~300MB；NAS 上已常驻 FunASR + VAD + 唤醒，CPU 争抢明显；
  建索引与查询都要跑推理，首字延迟风险大；还要引入 sqlite-vec 或 numpy 全表扫
- 结论：不作为 v1。`MemoryStore.search()` 是唯一检索入口，将来可在其内部加
  向量重排，不用改调用方

### 方案 C：每轮 LLM 提炼"记忆卡片"（mem_local_short 加强版）

每轮让 LLM 抽事实存成卡片，全量注入。

- 优点：注入内容短、可读
- 缺点：每轮一次 LLM 调用（延迟 + 费用）；有损压缩，答不了"那天具体说了什么"；
  卡片越攒越多后仍需要检索
- 结论：只借它的"会话备忘"部分（一次会话一次），不逐轮提炼

## 5. 设计

### 5.1 数据模型

```sql
PRAGMA journal_mode=WAL;
PRAGMA user_version=1;

CREATE TABLE IF NOT EXISTS docs (
  id        INTEGER PRIMARY KEY,
  role_id   TEXT NOT NULL,          -- device_id
  kind      TEXT NOT NULL,          -- 'turn' | 'session'
  ref       TEXT NOT NULL,          -- turn: assistant 消息 uniq_id；session: session_id
  session_id TEXT,
  ts        REAL NOT NULL,          -- unix 秒
  speaker_id TEXT,                  -- 声纹命中时的人物 id（见声纹设计），可为空
  text      TEXT NOT NULL,          -- 展示文本（含日期前缀）
  bigrams   TEXT NOT NULL,          -- 空格分隔的中文 bigram + 英文词
  unigrams  TEXT NOT NULL,          -- 空格分隔的中文单字（低权重召回）
  UNIQUE(kind, ref)
);
CREATE INDEX IF NOT EXISTS idx_docs_role_ts ON docs(role_id, ts);

CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
  bigrams, unigrams,
  content='docs', content_rowid='id', tokenize='unicode61'
);
-- INSERT/UPDATE/DELETE 三个触发器同步 docs_fts（标准 external content 写法）
```

- 中文分词不引入 jieba：CJK 连续段生成 **单字 + 相邻二字**；英文/数字按词切。
  二字组保证精度（"小鸭""苏州""金毛"），单字列以 1/4 权重补召回。
  bigram 方案对中文检索的召回/精度平衡接近分词，且无词典依赖、结果可复现。
- 一轮 = 一条 `turn` 文档：`text` 形如
  `[11-21 13:05] 用户: 我喜欢喝什么？\n小鸭: 你说过喜欢美式，不加糖。`
- 一个会话 = 一条 `session` 文档：2~3 句备忘，`text` 形如 `[11-20 备忘] ...`

### 5.2 写入路径

1. `record_turn(dialogue, session_id)`：助手回复完成（`connection.py` depth 0 处）
   时调用。取"最后一条 assistant 非临时消息 + 它之前最近的 user 消息"，按
   assistant 的 `uniq_id` 幂等插入。写入走**单线程队列**，语音主循环零阻塞。
2. `save_memory(msgs, session_id)`：断连时补写本次会话中漏掉的轮次（覆盖打断、
   异常退出），随后异步生成会话备忘：
   - **仅当本次会话有效轮次 ≥ `summary_min_turns`（默认 4）才生成**，避免
     2 分钟空闲断开导致大量"一句话备忘"和无效 LLM 调用
   - prompt 要求 2~3 句、保留人物/事实/偏好/约定/未完成事项，≤300 字
   - 默认复用主 LLM；配置 `llm: <名称>` 时使用专用实例
     （`_initialize_memory` 里现有的专用 LLM 分支改为对任意 provider 生效）
   - 失败只记日志，不影响其它数据
3. 过滤：跳过 `is_temporary` 消息、工具 JSON、空内容；每条消息截断 500 字。

### 5.3 自动注入

`query_memory(query)` 会被 `connection.py` 每轮同步调用（已有 `run_coroutine_threadsafe`）：

- 分词语句 < `min_query_chars`（默认 2）或命中纯问候表（"你好/在吗/嗯"）→ 返回 `""`
- MATCH 查询：取查询的 bigram（最多 24 个）OR 连接，`bm25(docs_fts, 1.0, 0.25)`
- 过滤：`role_id = 当前设备`；排除当前 `session_id`（已在上下文里）
- 排序：`score = -bm25 * (1 + 0.35 * exp(-age_days / half_life_days))`，
  会话备忘再乘 1.15；当前说话人（声纹命中）的历史再乘 1.3；
  取 `top_k_turns=4` + 最多 1 条备忘
- **弱匹配过滤**：候选返回后在 Python 侧算"查询 bigram 与文档 bigram 的重合数"，
  要求 ≥ `min_token_overlap`（默认 1；查询含 ≥6 个 bigram 时要求 2）。避免
  "我今天有点累"这种长句因为一个"什么/今天"就召回无关旧事
- **最近兜底**：若命中 < 2 条或最高分低于门槛，按时间取最近
  `recent_fallback_days`（默认 7 天）内的会话备忘 1 条 + 最近 2 轮问答。
  这是"我们刚才/上次聊了什么"这类没有内容关键词的问题能答上来的关键
- 输出（≤700 字，超长截断）：

```
<memory>
以下是过去对话里可能相关的片段（不是当前对话，可能已过时）：
[11-19 备忘] 用户养了一只金毛叫豆豆，最近在减肥。
[11-20 21:05] 用户: 豆豆最近吃什么？
             小鸭: 你上次说在给它换低脂粮。
仅供参考：不要主动复述，不要假装记得没提到的事。
</memory>
```

- 与上一轮注入完全相同的结果不重复注入（避免每轮复读）
- `dialogue.py` 兜底：system prompt 没有 `<memory>` 标签时，把块追加到末尾

### 5.4 `recall_memory` 工具

```
recall_memory(query: string, days: integer = 0, limit: integer = 8)
```

- 描述（给模型）：用户问起"上次/之前/以前/还记得吗/我们聊过什么"，或需要回忆
  旧事时调用；`query` 传关键词（人名、主题、物品），不要传整句；`days>0` 只看
  最近 N 天，`0` 为不限
- 返回：按时间倒序/相关度混合的片段，带日期；无结果返回"没有找到相关历史记录。"
- `query` 为空且 `days>0` 时，直接列该时间窗内最近的记录（"昨天聊了什么"兜底）
- 与自动注入共用 `MemoryStore` 单例（按 db_path 缓存），不重复开库

### 5.5 配置

```yaml
selected_module:
  Memory: mem_rag_history

Memory:
  mem_rag_history:
    type: mem_rag_history
    db_path: data/chat_memory.db
    top_k_turns: 4          # 自动注入的轮次条数
    max_chars: 700          # 注入内容上限（字符）
    half_life_days: 14      # 时间衰减半衰期
    min_query_chars: 2      # 短于该长度不检索
    include_session_summary: true
    summary_enabled: true
    summary_min_turns: 4    # 有效轮次不足不生成备忘
    summary_max_chars: 300
    llm: ""                 # 空 = 复用主 LLM；也可填 LLM 段里的名字
    recent_fallback_days: 7 # 无有效命中时回退最近几天
    min_token_overlap: 1
    retention_days: 0       # 0 = 永久保留
```

- 未配置的键全部有代码内默认值，NAS 的 `.config.yaml` 只需覆写 `db_path`
- `retention_days>0` 时，写入路径顺带按 `ts` 清理过期数据（每小时最多一次）

### 5.6 失败与并发

- 所有 DB 操作包在 try/except：异常 → 记日志 → 返回空记忆，对话继续
- 单写线程 + `busy_timeout=3000` + WAL；读用同一连接、`RLock` 保护
- 查询有硬上限：候选 3 倍 top_k、token 24 个、结果 700 字，避免慢查询拖住主循环
- 首次建库在 provider 初始化时完成，避免首轮对话触发建表抖动

### 5.7 身份与共享实例

`WebSocketServer` 全局只创建**一个** memory provider 实例，再交给每个
`ConnectionHandler`；`init_memory(role_id=...)` 只是覆盖实例上的 `role_id`。
多设备同时在线时，"最后一次连接"会赢，天然违反 §2 的隔离反目标。

处理：

- `base.py` 增加 `bind_context(role_id, session_id)`（默认 no-op，其它 provider 不受影响）
- `connection.py` 在**每次** `query_memory`、`record_turn`、`save_memory` 之前
  调用 `bind_context`；查询在服务端事件循环内同步完成，中间没有 await，读到的
  身份一定是本连接的
- `record_turn(msgs, session_id, role_id)` 与 `save_memory` 归档时显式带 `role_id`，
  不依赖实例状态
- 语音声纹当前未启用（`voiceprint.url` 为空），所以记忆按 `device_id` 隔离即可；
  仍预留 `speaker` 列（可为空），将来启用声纹后可按说话人过滤，无需重建索引
- 角色切换（`change_role`）不清空记忆：换的是人设，不是用户，鸭子应该继续记得他
- 若将来真要多设备并发且要求严格隔离，正确做法是每连接实例化 provider；
  v1 不做，文档留作后续项

### 5.8 部署前提

线上跑的是本仓库自建的 `xiaozhi-server-persona:1.3.2`（NAS 上用
`persona-build/Dockerfile.nas` 源码构建，经 `deploy.sh` 发布），不是仓库里那份
过时的 `docker-compose.nas.yml` 指向的上游镜像。本次改动仍需：
本地改代码 → 打 tar → scp 到 NAS → `docker build` → 重建容器；
数据库文件落在持久化挂载 `./data` 内，重建不丢。

## 6. 测试计划

单元（pytest，本地即可跑）：

- `tokenize`：纯中文 / 中英混排 / 标点 / 空串 / 超长输入
- store：插入幂等、按 role 隔离、BM25 命中、时间衰减改变排序、会话备忘可检索、
  `retention_days` 清理
- provider：问候语不检索、无结果返回空串、注入格式与长度上限、上一轮重复不重注
- `dialogue`：有 `<memory>` 标签时替换、无标签时追加（回归现有测试）
- 工具：`recall_memory` 正常/空结果/`days` 过滤/`limit` 上限

集成（NAS 容器内）：

1. 重启容器 → 对话两轮 → `docker exec` 查 `docs` 表有记录
2. 断连 2 分钟后重连 → 问"我们刚才聊了什么" → 命中会话备忘
3. 换一个新 `device_id`（或清库）→ 不出现别的设备内容
4. 对话中途打断 → 该轮仍被归档（`save_memory` 补写）
5. 观察日志：每轮注入耗时、注入块原文

## 7. 风险与取舍

| 风险 | 处理 |
|---|---|
| 中文二字组召回不到"一词多义" | 会话备忘兜底；预留向量重排接口 |
| 旧记忆被过度注入 | 700 字上限 + 问候不检索 + 重复不重注 + 提示词明确"可能已过时" |
| SQLite 写锁冲突 | 单写线程 + WAL + busy_timeout |
| 摘要调用失败/超时 | 只丢摘要，不丢原始轮次 |
| 隐私（对话全部落盘） | 仅本机文件、按设备隔离；提供 `tools/memory_cli.py` 查看/清空 |

## 8. 已定的实现取舍（审阅后确定）

- 记忆按 `device_id` 隔离；预留 `speaker` 列，声纹启用后再按说话人过滤
- 单实例 provider + 每次调用前 `bind_context`；多设备严格隔离留作后续
- 会话备忘只在有效轮次 ≥4 时生成，避免空闲断开产生大量一句话备忘
- 摘要默认用主 LLM，可通过 `llm:` 指定专用实例
- 检索无有效命中时回退"最近 7 天的备忘 + 最近 2 轮"，保证"上次聊了什么"能答

## 9. 留给实现者的决定

- `MemoryStore` 的具体文件拆分（建议 `store.py` / `tokenize.py` / `provider.py`）
- 摘要 prompt 的措辞与截断策略
- 后台写线程的批量提交大小（1 条/批即可）
- `tools/memory_cli.py` 是否随本次一起做（建议做，20 行）

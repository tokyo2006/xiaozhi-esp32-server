# 小鸭对话记忆系统 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让服务端把每轮对话归档到本地 SQLite，并在每轮自动注入相关历史、提供一个 `recall_memory` 查询工具。

**Architecture:** 新增 Memory provider `mem_rag_history`：中文二字组/单字预分词写入 FTS5，BM25 排序 + 时间衰减 + 会话备忘 + 最近兜底；写入走后台线程，失败降级为空记忆。

**Tech Stack:** Python 3.10、stdlib `sqlite3`（FTS5 已确认可用）、`numpy`（已有）、pytest。

**Spec:** `docs/superpowers/specs/2026-11-21-conversation-memory-design.md`

## Global Constraints

- 不新增重型依赖：禁止 jieba / torch / 向量库；只用标准库 + 已安装的 numpy。
- 所有 DB 操作失败必须降级为"无记忆"，不得抛到对话链路。
- 记忆按 `device_id` 隔离；每轮查询前绑定 `role_id` / `session_id`。
- 不得改变 `nomem` / `mem_local_short` / `mem0ai` / `powermem` 的现有行为。
- 测试从 `main/xiaozhi-server` 目录运行：`pytest tests/... -v`。
- 工作区已有无关改动；提交时只 `git add` 本任务涉及的文件。
- 服务端部署：本地改 → tar → scp 到 NAS → NAS `docker build`，不要在远端改代码。

## Review Focus

- 空串/纯寒暄（"你好""在吗"）不触发历史注入，避免旧事乱入。
- 没有关键词的"我们上次聊了什么"必须靠最近兜底答上来。
- 当前会话自己的轮次不能作为"历史"重复注入。
- 数据库文件损坏、只读或锁住时，对话继续且只记一条错误日志。
- 两个设备同时在线时，查询只能看到自己 `device_id` 的数据。

---

### Task 1: Provider 基类钩子与中文分词

**Files:**
- Modify: `core/providers/memory/base.py`
- Create: `core/providers/memory/mem_rag_history/tokenize.py`
- Test: `tests/core/providers/memory/test_tokenize.py`, `tests/core/providers/memory/test_base_hooks.py`

**Interfaces:**
- Produces:
  - `MemoryProviderBase.bind_context(role_id: str, session_id: str | None = None, speaker_id: str | None = None) -> None`
  - `MemoryProviderBase.record_turn(msgs, session_id: str | None = None, role_id: str | None = None, speaker_id: str | None = None) -> None`（默认 no-op）
  - `index_tokens(text: str) -> tuple[str, str]` → `(bigrams, unigrams)`，空格分隔
  - `query_terms(text: str, limit: int = 24) -> list[str]`
  - `fts_match(terms: list[str]) -> str`
  - `overlap_count(terms: list[str], doc_bigrams: str) -> int`

- [ ] **Step 1: 写失败测试**

```python
# tests/core/providers/memory/test_tokenize.py
from core.providers.memory.mem_rag_history.tokenize import (
    index_tokens, query_terms, fts_match, overlap_count,
)

def test_chinese_bigrams_and_unigrams():
    bigrams, unigrams = index_tokens("我喜欢喝美式咖啡")
    for t in ("我喜", "喜欢", "欢喝", "喝美", "美式", "式咖", "咖啡"):
        assert t in bigrams.split()
    assert {"我", "喜", "欢"} <= set(unigrams.split())

def test_ascii_words_are_indexed_lowercase():
    bigrams, _ = index_tokens("我用 iPhone 15 拍照")
    assert "iphone" in bigrams.split()
    assert "15" in bigrams.split()

def test_punctuation_only_is_empty():
    assert index_tokens("，。！？ ") == ("", "")

def test_query_terms_capped():
    assert len(query_terms("我们今天去苏州看金毛豆豆顺便喝美式咖啡")) <= 24

def test_fts_match_quotes_terms():
    assert fts_match(["喜欢", "美式"]) == '"喜欢" OR "美式"'

def test_overlap_count():
    assert overlap_count(["喜欢", "美式"], "我 喜欢 美式 咖啡") == 2
    assert overlap_count(["喜欢"], "今天 天气") == 0
```

```python
# tests/core/providers/memory/test_base_hooks.py
from core.providers.memory.base import MemoryProviderBase

class _P(MemoryProviderBase):
    async def save_memory(self, msgs, session_id=None): return None
    async def query_memory(self, query): return ""

def test_hooks_are_noop_and_bind_sets_identity():
    p = _P({})
    assert p.record_turn([], "s1", "d1", speaker_id="p1") is None
    p.bind_context("d1", "s1", speaker_id="p1")
    assert p.role_id == "d1"
    assert p.session_id == "s1"
    assert p.speaker_id == "p1"
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/providers/memory/test_tokenize.py tests/core/providers/memory/test_base_hooks.py -v`
Expected: FAIL（模块/方法不存在）

- [ ] **Step 3: 实现**

`base.py` 增加两个非抽象方法：

```python
def bind_context(self, role_id, session_id=None, speaker_id=None):
    self.role_id = role_id
    self.session_id = session_id
    self.speaker_id = speaker_id

def record_turn(self, msgs, session_id=None, role_id=None, speaker_id=None):
    return None
```

`tokenize.py`：
- 用 `unicodedata.normalize("NFKC", text).lower()` 归一化
- 扫字符：CJK（`\u4e00-\u9fff`）连续段产生单字和相邻二字；
  非 CJK 的 `[a-z0-9_]+` 作为整词放入 bigrams 列
- `query_terms` = bigrams 列去重后截断到 `limit`
- `fts_match` 用双引号包裹每个词并以 ` OR ` 连接；空列表返回空串
- `overlap_count` = `len(set(terms) & set(doc_bigrams.split()))`

- [ ] **Step 4: 通过**

Run: `pytest tests/core/providers/memory/test_tokenize.py tests/core/providers/memory/test_base_hooks.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add core/providers/memory/base.py core/providers/memory/mem_rag_history/tokenize.py tests/core/providers/memory/test_tokenize.py tests/core/providers/memory/test_base_hooks.py
git commit -m "feat(memory): add provider hooks and chinese ngram tokenizer"
```

---

### Task 2: MemoryStore 建库、写入与检索

**Files:**
- Create: `core/providers/memory/mem_rag_history/store.py`
- Test: `tests/core/providers/memory/test_store.py`

**Interfaces:**
- Produces:
  - `get_store(db_path: str) -> MemoryStore`（按绝对路径缓存单例）
  - `MemoryStore.bind(role_id: str, session_id: str | None, speaker_id: str | None = None) -> None`
  - `MemoryStore.add_turn(turn_uid: str, user_text: str, assistant_text: str, speaker_id: str | None = None, ts: float | None = None) -> bool`（重复 uid 返回 False）
  - `MemoryStore.add_session_summary(session_id: str, summary: str, ts: float | None = None) -> None`
  - `MemoryStore.search(query: str, top_k: int = 4, half_life_days: float = 14, min_overlap: int = 1, recent_fallback_days: float = 7, include_sessions: bool = True) -> list[str]`
  - `MemoryStore.recent(days: float, limit: int) -> list[str]`
  - `MemoryStore.prune(retention_days: float) -> int`

**表结构（与 spec §5.1 一致）：**

```sql
CREATE TABLE IF NOT EXISTS docs (
  id INTEGER PRIMARY KEY, role_id TEXT NOT NULL, kind TEXT NOT NULL,
  ref TEXT NOT NULL, session_id TEXT, ts REAL NOT NULL, speaker_id TEXT,
  text TEXT NOT NULL, bigrams TEXT NOT NULL, unigrams TEXT NOT NULL,
  UNIQUE(kind, ref)
);
CREATE INDEX IF NOT EXISTS idx_docs_role_ts ON docs(role_id, ts);
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
  bigrams, unigrams, content='docs', content_rowid='id', tokenize='unicode61'
);
-- docs 的 INSERT/DELETE/UPDATE 三个触发器同步 docs_fts（external content 标准写法）
```

- [ ] **Step 1: 写失败测试**

```python
# tests/core/providers/memory/test_store.py
import time, pytest
from core.providers.memory.mem_rag_history.store import MemoryStore

def _store(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.bind("dev1", "sess-new")
    return s

def test_add_turn_is_idempotent(tmp_path):
    s = _store(tmp_path)
    assert s.add_turn("u1", "我喜欢喝美式", "记住了") is True
    assert s.add_turn("u1", "我喜欢喝美式", "记住了") is False

def test_search_hits_relevant_turn_after_session_switch(tmp_path):
    s = _store(tmp_path)                      # 绑定的会话是 sess-new
    s.add_turn("u1", "我家金毛叫豆豆", "豆豆真可爱")   # 写入 sess-new
    s.add_turn("u2", "今天天气不错", "适合出去玩")
    s.bind("dev1", "sess-next")               # 换到新会话再查
    hits = s.search("豆豆", top_k=2)
    assert any("豆豆" in h for h in hits)

def test_current_session_turns_are_excluded(tmp_path):
    s = _store(tmp_path)                      # 当前会话 sess-new
    s.add_turn("u1", "我家金毛叫豆豆", "记住了")
    assert s.search("豆豆") == []             # 本会话内容已在上下文里，不重复召回
    s.bind("dev1", "sess-next")
    assert any("豆豆" in h for h in s.search("豆豆"))

def test_unbound_session_does_not_exclude(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.bind("dev1", None)                      # recall 工具没有会话概念
    s.add_turn("u1", "我家金毛叫豆豆", "记住了")
    assert any("豆豆" in h for h in s.search("豆豆"))

def test_role_isolation(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "我家金毛叫豆豆", "记住了")
    s.bind("dev2", "sess-x")
    assert s.search("豆豆") == []

def test_no_match_recent_fallback_returns_old_items(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "我家金毛叫豆豆", "记住了", ts=time.time() - 86400)
    s.bind("dev1", "sess-next")
    hits = s.search("上次聊了什么")
    assert any("豆豆" in h for h in hits)

def test_weak_match_is_dropped_when_fallback_disabled(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "今天天气不错", "适合出去玩")
    s.bind("dev1", "sess-next")
    assert s.search("我今天有点累", recent_fallback_days=0) == []

def test_session_summary_is_searchable(tmp_path):
    s = _store(tmp_path)
    s.add_session_summary("sess-old", "用户养了一只金毛叫豆豆")
    assert any("金毛" in h for h in s.search("豆豆"))

def test_prune_removes_expired(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "旧事", "好", ts=time.time() - 40 * 86400)
    assert s.prune(30) == 1

def test_same_speaker_history_is_boosted(tmp_path):
    s = _store(tmp_path)
    s.add_turn("u1", "豆豆今天洗澡了", "爸爸的回话", speaker_id="papa")
    s.add_turn("u2", "豆豆今天洗澡了", "妈妈的回话", speaker_id="mama")
    s.bind("dev1", "sess-next", speaker_id="mama")
    hits = s.search("豆豆")
    assert hits and "妈妈的回话" in hits[0]

def test_broken_db_degrades_to_empty(tmp_path):
    bad = tmp_path / "no_such_dir" / "x.db"
    s = MemoryStore(str(bad))          # 建库失败 -> 内部降级
    assert s.search("豆豆") == []
    assert s.recent(7, 3) == []
```

> 会话语义：`bind(role, session)` 时，`search` 排除 `session_id == 当前会话` 的轮次
> （这些内容已在实时上下文里）；`session is None` 时不做排除（供 `recall_memory` 用）。

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/providers/memory/test_store.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现**

- 连接参数：`check_same_thread=False`、`busy_timeout=3000`、`PRAGMA journal_mode=WAL`
- 一个 `threading.RLock` 保护所有读写；写入在同线程同步执行（单条 INSERT <1ms），**不要**再起线程（provider 负责异步）
- `text` 格式：`[MM-DD HH:MM] 用户: {user}\n             小鸭: {assistant}`
- `search`：
  1. `query_terms(query)`；为空返回 `[]`
  2. MATCH 查候选 `3 * top_k`，`role_id` 过滤，按 `bm25(docs_fts, 1.0, 0.25)` 升序
  3. 用 `overlap_count` 过滤弱匹配（`< min_overlap` 丢弃）
  4. 分数 `score = -bm25 * (1 + 0.35 * exp(-age_days / half_life_days))`；
     会话备忘 `kind='session'` 再乘 1.15；`doc.speaker_id == 当前 speaker_id`
     再乘 1.3（`speaker_id` 为空时不加权）
  5. 若有效命中 <2 且 `recent_fallback_days > 0`，追加 `recent(recent_fallback_days, 3)` 去重
  6. 返回 `top_k` 条 `text`
- `recent(days, limit)`：按 `ts DESC` 取 turn/session 混合
- `search` 的 `include_sessions=False` 时排除 `kind='session'`
- `add_turn` 把 `speaker_id` 一起写入
- 建库/查询任何异常：记录日志，标记 `self.broken=True` 并返回 `[]` / `0`

- [ ] **Step 4: 通过**

Run: `pytest tests/core/providers/memory/test_store.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add core/providers/memory/mem_rag_history/store.py tests/core/providers/memory/test_store.py
git commit -m "feat(memory): add sqlite fts store with bm25 and recency fallback"
```

---

### Task 3: provider 查询与注入

**Files:**
- Create: `core/providers/memory/mem_rag_history/__init__.py`
- Create: `core/providers/memory/mem_rag_history/mem_rag_history.py`
- Test: `tests/core/providers/memory/test_rag_provider_query.py`

**Interfaces:**
- Consumes: `MemoryProviderBase`（Task 1）、`get_store`（Task 2）
- Produces: `MemoryProvider(config: dict, summary_memory=None)`，实现
  `async query_memory(query: str) -> str`、
  `bind_context(role_id, session_id=None, speaker_id=None)`、
  `record_turn(msgs, session_id=None, role_id=None, speaker_id=None)`

**默认值（来自 spec）：** `top_k_turns=4`、`max_chars=700`、`half_life_days=14`、
`min_query_chars=2`、`recent_fallback_days=7`、`min_token_overlap=1`。

- [ ] **Step 1: 写失败测试**

```python
# tests/core/providers/memory/test_rag_provider_query.py
import asyncio
from core.utils.dialogue import Message
from core.providers.memory.mem_rag_history.mem_rag_history import MemoryProvider

def _msg(role, content):
    return Message(role=role, content=content)

def _p(tmp_path, **over):
    cfg = {"db_path": str(tmp_path / "m.db")}
    cfg.update(over)
    p = MemoryProvider(cfg, None)
    p.bind_context("dev1", "sess-new")
    return p

def test_greeting_returns_empty(tmp_path):
    p = _p(tmp_path)
    assert asyncio.run(p.query_memory("你好")) == ""

def test_empty_db_returns_empty(tmp_path):
    p = _p(tmp_path)
    assert asyncio.run(p.query_memory("我家金毛叫什么")) == ""

def test_hit_is_wrapped_and_capped(tmp_path):
    p = _p(tmp_path, max_chars=120)
    p.record_turn([_msg("u", "我家金毛叫豆豆"), _msg("a", "豆豆真可爱")], "s1", "dev1")
    out = asyncio.run(p.query_memory("豆豆叫什么"))
    assert out.startswith("以下是过去对话里可能相关的片段")
    assert "豆豆" in out
    assert len(out) <= 120

def test_duplicate_injection_is_skipped(tmp_path):
    p = _p(tmp_path)
    p.record_turn([_msg("u", "我家金毛叫豆豆"), _msg("a", "记住了")], "s1", "dev1")
    first = asyncio.run(p.query_memory("豆豆"))
    second = asyncio.run(p.query_memory("豆豆"))
    assert first != "" and second == ""
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/providers/memory/test_rag_provider_query.py -v`
Expected: FAIL

- [ ] **Step 3: 实现**

- `__init__(config, summary_memory=None)`：读取配置默认值；`db_path` 相对路径按项目根解析（参考 `get_project_dir()`）；调用 `get_store()`
- `bind_context(role_id, session_id=None, speaker_id=None)`：`super().bind_context(...)`
  后同步给 store
- `record_turn(msgs, session_id, role_id, speaker_id=None)`：先
  `store.bind(role_id or self.role_id, session_id, speaker_id)`，再取最后一条非临时
  assistant 与它前面最近的 user，按 assistant 的 `uniq_id` 调 `store.add_turn`；
  跳过 `is_temporary`、工具 JSON、空内容；单条截断 500 字
- `query_memory`：
  - `len(query.strip()) < min_query_chars` → `""`
  - 纯问候集合 `{"你好","您好","在吗","在不在","嗯","哈喽","hello","hi"}` → `""`
  - 检索时传入 `include_sessions=self.config.get("include_session_summary", True)`
  - 结果为空 → `""`
  - 组装文本（spec §5.3 原文）：

```
以下是过去对话里可能相关的片段（不是当前对话，可能已过时）：
{lines}
仅供参考：不要主动复述，不要假装记得没提到的事。
```

  - 超过 `max_chars` 时截断到 `max_chars` 内最后一个完整行
  - 与上一轮注入完全相同 → `""`（存 `self._last_injection`）

- [ ] **Step 4: 通过**

Run: `pytest tests/core/providers/memory/test_rag_provider_query.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add core/providers/memory/mem_rag_history/ tests/core/providers/memory/test_rag_provider_query.py
git commit -m "feat(memory): add rag history provider with prompt injection"
```

---

### Task 4: 归档与会话备忘

**Files:**
- Modify: `core/providers/memory/mem_rag_history/mem_rag_history.py`
- Test: `tests/core/providers/memory/test_rag_provider_save.py`

**Interfaces:**
- Consumes: Task 3 provider
- Produces: `async save_memory(msgs, session_id=None)`；内部
  `_archive(msgs, session_id, role_id)`、`_summarize(text, session_id)`

- [ ] **Step 1: 写失败测试**

```python
# tests/core/providers/memory/test_rag_provider_save.py
import asyncio, json
from core.providers.memory.mem_rag_history.mem_rag_history import MemoryProvider

class _FakeLLM:
    def __init__(self): self.prompts = []
    def response_no_stream(self, system, user, **kw):
        self.prompts.append((system, user))
        return "用户养了一只金毛叫豆豆，喜欢美式。"

def test_save_archives_turns_and_summarizes(tmp_path):
    p = MemoryProvider({"db_path": str(tmp_path / "m.db")}, None)
    p.init_memory("dev1", _FakeLLM())
    msgs = [_msg("u", "我家金毛叫豆豆"), _msg("a", "记住了"),
            _msg("u", "它喜欢什么"), _msg("a", "喜欢你")]
    asyncio.run(p.save_memory(msgs, "sess-1"))
    p.bind_context("dev1", "sess-2")
    assert "豆豆" in asyncio.run(p.query_memory("金毛"))
    assert p.llm.prompts and "备忘" in p.llm.prompts[0][0]

def test_session_below_min_turns_skips_summary(tmp_path):
    llm = _FakeLLM()
    p = MemoryProvider({"db_path": str(tmp_path / "m.db"), "summary_min_turns": 4}, None)
    p.init_memory("dev1", llm)
    asyncio.run(p.save_memory([_msg("u", "在吗"), _msg("a", "在")], "sess-1"))
    assert llm.prompts == []

def test_llm_failure_does_not_raise(tmp_path):
    class _Bad:
        def response_no_stream(self, *a, **k): raise RuntimeError("boom")
    p = MemoryProvider({"db_path": str(tmp_path / "m.db")}, None)
    p.init_memory("dev1", _Bad())
    asyncio.run(p.save_memory([_msg("u", x) for x in ["a","b","c","d"]], "s1"))
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/providers/memory/test_rag_provider_save.py -v`
Expected: FAIL

- [ ] **Step 3: 实现**

- `save_memory`：先 `_archive`（补写所有未入库轮次，覆盖打断/异常退出），再判断有效轮次 ≥ `summary_min_turns`（默认 4）
- 摘要 prompt（system，原文固定）：

```
请把下面这段对话压缩成 2~3 句中文备忘，供以后回忆使用。
保留：人物、地点、事实、用户偏好、做出的约定、未完成的事项。
不要评价，不要客套，不要编造。仅输出备忘正文。
```

  用户内容 = 按 `用户: ... / 小鸭: ...` 拼接的对话，单条截断 500 字
- 调用 `self.llm.response_no_stream(system, user, max_tokens=300, temperature=0.3)`，结果去空白、截断 `summary_max_chars`（默认 300）
- `store.add_session_summary(session_id, summary)`
- 任何异常只记日志

- [ ] **Step 4: 通过**

Run: `pytest tests/core/providers/memory/test_rag_provider_save.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add core/providers/memory/mem_rag_history/mem_rag_history.py tests/core/providers/memory/test_rag_provider_save.py
git commit -m "feat(memory): archive turns and write session summaries"
```

---

### Task 5: connection / dialogue 接线

**Files:**
- Modify: `core/connection.py:305-326, 975-1014, 1128-1136, ~1407`
- Modify: `core/utils/dialogue.py:126-133`
- Test: `tests/core/utils/test_dialogue_memory_fallback.py`

**Interfaces:**
- Consumes: `bind_context` / `record_turn`（Task 1）、provider（Task 3/4）
- Produces: 无新签名；行为变化

- [ ] **Step 1: 写失败测试**

```python
# tests/core/utils/test_dialogue_memory_fallback.py
from core.utils.dialogue import Dialogue

def test_memory_is_appended_when_prompt_has_no_tag():
    d = Dialogue()
    d.update_system_message("你是小鸭")
    msgs = d.get_llm_dialogue_with_memory("用户喜欢美式")
    system = msgs[0]["content"]
    assert "<memory>" in system and "用户喜欢美式" in system

def test_memory_replaces_existing_tag():
    d = Dialogue()
    d.update_system_message("你是小鸭<memory>旧</memory>")
    msgs = d.get_llm_dialogue_with_memory("新记忆")
    assert "<memory>\n新记忆\n</memory>" in msgs[0]["content"]
    assert "旧" not in msgs[0]["content"]
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/utils/test_dialogue_memory_fallback.py -v`
Expected: 第一个测试 FAIL

- [ ] **Step 3: 实现**

`dialogue.py`：`memory_str` 非空时，有 `<memory>` 标签则替换，否则
`full_prompt += "\n\n<memory>\n" + memory_str + "\n</memory>"`。

`connection.py`（`speaker` 是 `chat(self, query, depth=0, speaker=None)` 的入参，
`SpeakerIdentification` 或 None）：
1. `_initialize_memory` 末尾：`if hasattr(self.memory, "bind_context"): self.memory.bind_context(self.device_id, self.session_id)`
2. `chat` 里查记忆前（`memory_str` 赋值之前）：

```python
speaker_id = getattr(speaker, "speaker_id", None)
if self.memory is not None and hasattr(self.memory, "bind_context"):
    self.memory.bind_context(self.device_id, self.session_id, speaker_id=speaker_id)
```

3. `chat` 里 depth==0 写入 assistant 消息之后（`self.dialogue.put(Message(role="assistant", content=text_buff))` 那段）：

```python
if self.memory is not None:
    try:
        self.memory.record_turn(
            self.dialogue.dialogue, self.session_id, self.device_id,
            speaker_id=getattr(speaker, "speaker_id", None),
        )
    except Exception as exc:
        self.logger.bind(tag=TAG).debug(f"归档本轮对话失败: {exc}")
```

4. `_save_and_close` 调 `save_memory` 前先 `bind_context(self.device_id, self.session_id)`

所有调用都用 `hasattr` 或 `try/except` 保护，保证其它 provider 不受影响。

- [ ] **Step 4: 通过**

Run: `pytest tests/core/utils/test_dialogue_memory_fallback.py tests/core/utils/test_dialogue.py tests/test_memory.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add core/connection.py core/utils/dialogue.py tests/core/utils/test_dialogue_memory_fallback.py
git commit -m "feat(memory): wire bind/record/query into connection and prompt"
```

---

### Task 6: `recall_memory` 工具

**Files:**
- Create: `plugins_func/functions/recall_memory.py`
- Test: `tests/plugins_func/test_recall_memory.py`

**Interfaces:**
- Consumes: `get_store`、`MemoryStore.search/recent`
- Produces: 注册工具 `recall_memory(conn, query: str, days: int = 0, limit: int = 8)`

- [ ] **Step 1: 写失败测试**

```python
# tests/plugins_func/test_recall_memory.py
import time
from core.providers.memory.mem_rag_history.store import get_store
import plugins_func.functions.recall_memory as mod

class _Conn:
    def __init__(self, db): self.config = {"Memory": {"mem_rag_history": {"db_path": db}}}
    device_id = "dev1"

def test_recall_returns_matching_history(tmp_path):
    db = str(tmp_path / "m.db")
    s = get_store(db); s.bind("dev1", "s1")
    s.add_turn("u1", "我家金毛叫豆豆", "记住了")
    out = mod.recall_memory(_Conn(db), query="豆豆")
    assert "豆豆" in out.response

def test_recall_empty_returns_friendly_message(tmp_path):
    db = str(tmp_path / "m.db"); get_store(db)
    out = mod.recall_memory(_Conn(db), query="不存在的事情")
    assert "没有找到" in out.response

def test_recall_days_filter(tmp_path):
    db = str(tmp_path / "m.db"); s = get_store(db); s.bind("dev1", "s1")
    s.add_turn("u1", "很久以前的事", "嗯", ts=time.time() - 30 * 86400)
    out = mod.recall_memory(_Conn(db), query="很久", days=7)
    assert "没有找到" in out.response
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/plugins_func/test_recall_memory.py -v`
Expected: FAIL

- [ ] **Step 3: 实现**

- `ToolType.WAIT`；描述（原文）：

```
当用户问起过去聊过的事（上次/之前/以前/还记得吗/我们聊过什么），或需要回忆旧事时调用。
query 传关键词（人名、主题、物品），不要传整句；days>0 表示只看最近 N 天，0 为不限。
```

- `limit` 夹到 `1..20`
- db 路径从 `conn.config["Memory"][选中模块]["db_path"]` 取，缺省 `data/chat_memory.db`；
  用 `get_store(db_path)` 取单例，再 `bind(conn.device_id, None)`（工具没有会话概念）
- `query` 为空且 `days>0` → `store.recent(days, limit)`
- 结果用 `\n` 拼接，带日期前缀；空 → `ActionResponse(action=RESPONSE, result="", response="没有找到相关历史记录。")`
- 成功 → `response="我找到这些：\n" + text`

- [ ] **Step 4: 通过**

Run: `pytest tests/plugins_func/test_recall_memory.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add plugins_func/functions/recall_memory.py tests/plugins_func/test_recall_memory.py
git commit -m "feat(memory): add recall_memory tool"
```

---

### Task 7: 配置、插件加载与部署验证

**Files:**
- Modify: `config.yaml:260`（`Memory: nomem`）与 `Memory:` 段
- Modify: NAS `/vol2/docker/xiaozhi-server/data/.config.yaml`（线上配置，手工）
- No code test

- [ ] **Step 1: 本地配置**

`selected_module.Memory: mem_rag_history`，并在 `Memory:` 下新增：

```yaml
  mem_rag_history:
    type: mem_rag_history
    db_path: data/chat_memory.db
    top_k_turns: 4
    max_chars: 700
    half_life_days: 14
    min_query_chars: 2
    include_session_summary: true
    summary_enabled: true
    summary_min_turns: 4
    summary_max_chars: 300
    llm: ""
    recent_fallback_days: 7
    min_token_overlap: 1
    retention_days: 0
```

- [ ] **Step 2: 验证工具注册**

Run: `python -c "from plugins_func.loadplugins import auto_import_modules; from plugins_func.register import all_function_registry; auto_import_modules('plugins_func.functions'); print('recall_memory' in all_function_registry)"`
Expected: `True`

- [ ] **Step 3: 全量测试**

Run: `pytest tests -q`
Expected: 无新增失败

- [ ] **Step 4: 部署到 NAS 并做冒烟**

按现有流程：打 tar → scp → NAS `docker build -t xiaozhi-server-persona:1.3.3 .` → 改 compose 镜像 → `docker compose up -d`。

冒烟（在 NAS 上）：

```bash
docker exec xiaozhi-server sqlite3 data/chat_memory.db 'select count(*) from docs;'
docker logs --since 5m xiaozhi-server | grep -i "memory"
```

Expected：对话两轮后 `docs` 行数 >0；日志有注入记录。

- [ ] **Step 5: 提交**

```bash
git add config.yaml
git commit -m "chore(memory): enable mem_rag_history provider"
```

---

## 完成标准

- 重启容器后记忆仍在；"我们上次聊了什么"能命中会话备忘或最近轮次
- 每轮注入 ≤700 字，问候不触发；`recall_memory` 可被工具调用
- 旧 provider（`nomem` 等）行为不变，全量测试无回归

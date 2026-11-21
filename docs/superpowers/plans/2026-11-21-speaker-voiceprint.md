# 小鸭说话人识别与声纹管理页 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用 sherpa-onnx（CAM++）在服务端做说话人识别，并在 `:8003` 提供一个可录音、可定义人物、可测试识别的管理页。

**Architecture:** 新增 `core/speaker/`（embedder / store / admin_api）与本地 `LocalVoiceprintProvider`；识别结果走现有 `<speakers_info>` 注入链路；声纹向量存与记忆共用的 SQLite。

**Tech Stack:** Python 3.10、`sherpa_onnx 1.13.8`（容器内已确认有 `SpeakerEmbeddingExtractor`）、numpy、aiohttp、pytest。

**Spec:** `docs/superpowers/specs/2026-11-21-speaker-voiceprint-design.md`

## Global Constraints

- 不引入 torch / modelscope / MySQL / 新容器；模型是 28MB 的 CAM++ ONNX。
- 只存特征向量（float32[192]），不存原始音频。
- 模型缺失、音频非法、识别失败 → 一律降级为"未识别"，不得中断 ASR 或对话。
- 网页与接口默认只服务局域网；`admin_token` 非空时强制校验。
- 不改变远程声纹（`voiceprint.url`）的现有行为。
- 板端零改动。
- 测试从 `main/xiaozhi-server` 运行；提交时只 `git add` 本任务文件。

## Review Focus

- 陌生人说话不能被叫成已登记的人（阈值 + 空库保护）。
- 静音/不到 1.2 秒/非 WAV 音频不能被写进声纹库。
- 模型文件缺失时网页返回可读提示，对话正常继续。
- 两个人声纹相近时取最高分，不能并列都算命中。
- 页面在设置 `admin_token` 后，无 token 的请求必须被拒绝。

---

### Task 1: SpeakerStore（人物、样本、待登记任务）

**Files:**
- Create: `core/speaker/__init__.py`
- Create: `core/speaker/store.py`
- Test: `tests/core/speaker/test_store.py`

**Interfaces:**
- Produces `SpeakerStore`：

```python
class SpeakerStore:
    def __init__(self, db_path: str): ...
    def list_people(self) -> list[dict]           # id,name,description,samples,updated_at
    def get_person(self, person_id: str) -> dict | None
    def upsert_person(self, name: str, description: str, person_id: str | None = None) -> str
    def delete_person(self, person_id: str) -> bool
    def add_sample(self, person_id: str, embedding: np.ndarray, source: str) -> bool
    def match(self, embedding: np.ndarray, threshold: float) -> tuple[str | None, str | None, float]
    def set_pending(self, role_id: str, person_id: str, ttl: float = 120) -> str
    def get_pending(self, token: str) -> dict | None
    def consume_pending(self, role_id: str, embedding: np.ndarray, source: str = "duck") -> str | None
```

**表结构（spec §5.2）：** `speakers(id,name,description,created_at,updated_at)`、
`speaker_samples(id,speaker_id,embedding,source,created_at)` + 级联删除索引；
另加 `pending_enrollments(token,role_id,person_id,expires_at)`。

- [ ] **Step 1: 写失败测试**

```python
# tests/core/speaker/test_store.py
import numpy as np
from core.speaker.store import SpeakerStore

def _v(*xs):
    a = np.array(xs, dtype=np.float32)
    return a / np.linalg.norm(a)

def test_upsert_and_list(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "程序员，喜欢美式")
    rows = s.list_people()
    assert rows[0]["id"] == pid and rows[0]["samples"] == 0
    s.upsert_person("爸爸", "改过的描述", person_id=pid)
    assert s.get_person(pid)["description"] == "改过的描述"

def test_add_sample_and_match_max(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "")
    s.add_sample(pid, _v(1, 0, 0), "browser")
    s.add_sample(pid, _v(0.9, 0.1, 0), "duck")
    hit, name, score = s.match(_v(0.95, 0.05, 0), 0.6)
    assert hit == pid and name == "爸爸" and score > 0.99

def test_match_below_threshold_returns_none(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "")
    s.add_sample(pid, _v(1, 0, 0), "browser")
    hit, name, _ = s.match(_v(0, 1, 0), 0.6)
    assert hit is None and name is None

def test_match_on_empty_db(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    assert s.match(_v(1, 0, 0), 0.6) == (None, None, 0.0)

def test_two_similar_people_returns_one_best(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    a = s.upsert_person("爸爸", "")
    b = s.upsert_person("妈妈", "")
    s.add_sample(a, _v(1, 0, 0), "browser")
    s.add_sample(b, _v(0.98, 0.02, 0), "browser")
    hit, name, _ = s.match(_v(0.99, 0.01, 0), 0.5)
    assert hit == a and name == "爸爸"

def test_delete_cascades_samples(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("爸爸", "")
    s.add_sample(pid, _v(1, 0, 0), "browser")
    assert s.delete_person(pid) is True
    assert s.list_people() == []
    assert s.match(_v(1, 0, 0), 0.6)[0] is None

def test_pending_enrollment_consumed_once(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("妈妈", "")
    token = s.set_pending("dev1", pid, ttl=60)
    assert s.get_pending(token)["person_id"] == pid
    assert s.consume_pending("dev1", _v(1, 0, 0)) == pid
    assert s.consume_pending("dev1", _v(1, 0, 0)) is None
    assert s.get_person(pid)["samples"] == 1

def test_expired_pending_is_ignored(tmp_path):
    s = SpeakerStore(str(tmp_path / "s.db"))
    pid = s.upsert_person("妈妈", "")
    s.set_pending("dev1", pid, ttl=-1)
    assert s.consume_pending("dev1", _v(1, 0, 0)) is None
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/speaker/test_store.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现**

- `sqlite3`，`WAL`、`busy_timeout=3000`、`RLock`；建表在 `__init__`
- 向量存 `embedding.astype(np.float32).tobytes()`；读回 `np.frombuffer(blob, dtype=np.float32)`
- `match` 对每个人的所有样本算余弦（都做 L2 归一化），取最大分；
  最高分 `< threshold` 返回 `(None, None, score)`；空库返回 `(None, None, 0.0)`
- `consume_pending`：取该 `role_id` 未过期的最近一条，失败/过期返回 `None`
- 所有方法内部 try/except，异常记日志并返回空值

- [ ] **Step 4: 通过**

Run: `pytest tests/core/speaker/test_store.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add core/speaker/__init__.py core/speaker/store.py tests/core/speaker/test_store.py
git commit -m "feat(speaker): add speaker profile store with embeddings"
```

---

### Task 2: Embedder（WAV → 192 维向量）

**Files:**
- Create: `core/speaker/embedder.py`
- Test: `tests/core/speaker/test_embedder.py`

**Interfaces:**
- Produces:

```python
DEFAULT_MODEL = "models/speaker/campplus_zh_cn_16k.onnx"

class SpeakerEmbedder:
    def __init__(self, model_path: str, num_threads: int = 1,
                 min_audio_seconds: float = 1.2): ...
    @property
    def available(self) -> bool: ...
    def embed_wav(self, wav_bytes: bytes) -> np.ndarray | None: ...

def load_wav(wav_bytes: bytes, min_audio_seconds: float = 1.2) -> np.ndarray | None:
    """校验 16k/单声道/16bit、时长与静音；合法则返回 float32 样本，否则 None。"""

def get_embedder(model_path: str) -> SpeakerEmbedder:  # 进程级缓存
```

- [ ] **Step 1: 写失败测试**

```python
# tests/core/speaker/test_embedder.py
import io, os, wave
import numpy as np
import pytest
from core.speaker.embedder import SpeakerEmbedder, DEFAULT_MODEL, load_wav

def _wav(seconds=1.5, rate=16000, amp=3000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        n = int(seconds * rate)
        w.writeframes(b"".join(int(amp).to_bytes(2, "little", signed=True) for _ in range(n)))
    return buf.getvalue()

def test_invalid_audio_returns_none(tmp_path):
    e = SpeakerEmbedder(str(tmp_path / "missing.onnx"))
    assert e.available is False
    assert e.embed_wav(b"not a wav") is None

def test_load_wav_rejects_short_silence_and_wrong_rate():
    assert load_wav(_wav(seconds=0.5)) is None
    assert load_wav(_wav(seconds=2.0, amp=0)) is None
    assert load_wav(_wav(seconds=2.0, rate=8000)) is None
    assert load_wav(_wav(seconds=2.0)) is not None

def test_missing_model_returns_none(tmp_path):
    e = SpeakerEmbedder(str(tmp_path / "missing.onnx"))
    assert e.embed_wav(_wav()) is None

@pytest.mark.skipif(not os.path.exists(DEFAULT_MODEL), reason="CAM++ 模型未安装")
def test_embedding_is_normalized_192():
    e = SpeakerEmbedder(DEFAULT_MODEL)
    vec = e.embed_wav(_wav())
    assert vec is not None and vec.shape == (192,)
    assert abs(float(np.linalg.norm(vec)) - 1.0) < 1e-3
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/speaker/test_embedder.py -v`
Expected: FAIL（模块不存在），模型测试 SKIP

- [ ] **Step 3: 实现**

- `load_wav`：`wave` 读取，要求 `nchannels==1 and sampwidth==2 and framerate==16000`、
  时长 ≥ `min_audio_seconds`、`RMS ≥ 200`，否则返回 `None`；
  合法则返回 `np.frombuffer(frames, "<i2").astype(np.float32) / 32768.0`
- `sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=..., num_threads=..., provider="cpu")`
- `embed_wav`：先 `load_wav`，再
  `stream = extractor.create_stream(); stream.accept_waveform(16000, samples); stream.input_finished(); emb = extractor.compute(stream)`
- 返回前做 L2 归一化；长度为 0 或异常返回 `None`
- 模型不存在时 `available=False`，不抛异常；`get_embedder` 用模块级 dict 缓存

- [ ] **Step 4: 通过**

Run: `pytest tests/core/speaker/test_embedder.py -v`
Expected: PASS（模型测试 SKIP）

- [ ] **Step 5: 提交**

```bash
git add core/speaker/embedder.py tests/core/speaker/test_embedder.py
git commit -m "feat(speaker): add campplus wav embedder"
```

---

### Task 3: LocalVoiceprintProvider 与工厂

**Files:**
- Modify: `core/utils/voiceprint_provider.py`
- Test: `tests/core/speaker/test_local_provider.py`

**Interfaces:**
- Consumes: `SpeakerStore`、`SpeakerEmbedder`、`SpeakerIdentification`
- Produces:

```python
class LocalVoiceprintProvider:
    enabled: bool
    def __init__(self, config: dict, role_id: str | None = None,
                 embedder=None, store=None): ...
    async def identify_speaker_detail(self, audio_data: bytes, session_id: str) -> SpeakerIdentification | None

def build_voiceprint_provider(config: dict, role_id: str | None = None):
    """有 model_path → LocalVoiceprintProvider；否则 → 现有 VoiceprintProvider"""
```

**默认值：** `similarity_threshold=0.60`、`min_audio_seconds=1.2`、`db_path=data/chat_memory.db`。

- [ ] **Step 1: 写失败测试**

```python
# tests/core/speaker/test_local_provider.py
import asyncio, io, wave
import numpy as np
from core.speaker.store import SpeakerStore
from core.utils.voiceprint_provider import LocalVoiceprintProvider, build_voiceprint_provider

class _FakeEmbedder:
    available = True
    def __init__(self, vec): self.vec = vec
    def embed_wav(self, wav): return self.vec

def _v(*xs):
    a = np.array(xs, dtype=np.float32); return a / np.linalg.norm(a)

def _wav(seconds=2.0, amp=0):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes((int(amp).to_bytes(2, "little", signed=True)) * int(seconds * 16000))
    return buf.getvalue()

def _provider(tmp_path, vec, threshold=0.6):
    store = SpeakerStore(str(tmp_path / "s.db"))
    return LocalVoiceprintProvider(
        {"db_path": str(tmp_path / "s.db"), "similarity_threshold": threshold},
        role_id="dev1", embedder=_FakeEmbedder(vec), store=store,
    ), store

def test_unknown_when_no_people(tmp_path):
    p, _ = _provider(tmp_path, _v(1, 0, 0))
    out = asyncio.run(p.identify_speaker_detail(_wav(amp=3000), "s1"))
    assert out is None or out.name == "未知说话人"

def test_hit_returns_name(tmp_path):
    p, store = _provider(tmp_path, _v(1, 0, 0))
    pid = store.upsert_person("爸爸", "")
    store.add_sample(pid, _v(1, 0, 0), "browser")
    out = asyncio.run(p.identify_speaker_detail(_wav(amp=3000), "s1"))
    assert out.speaker_id == pid and out.name == "爸爸"

def test_below_threshold_is_unknown(tmp_path):
    p, store = _provider(tmp_path, _v(0, 1, 0))
    pid = store.upsert_person("爸爸", "")
    store.add_sample(pid, _v(1, 0, 0), "browser")
    out = asyncio.run(p.identify_speaker_detail(_wav(amp=3000), "s1"))
    assert out.speaker_id is None

def test_short_audio_skips_embedding(tmp_path):
    p, store = _provider(tmp_path, _v(1, 0, 0))
    pid = store.upsert_person("妈妈", ""); store.set_pending("dev1", pid)
    asyncio.run(p.identify_speaker_detail(_wav(0.5, amp=3000), "s1"))
    assert store.get_person(pid)["samples"] == 0

def test_pending_enrollment_consumes_sample(tmp_path):
    p, store = _provider(tmp_path, _v(1, 0, 0))
    pid = store.upsert_person("妈妈", ""); store.set_pending("dev1", pid)
    asyncio.run(p.identify_speaker_detail(_wav(2.0, amp=3000), "s1"))
    assert store.get_person(pid)["samples"] == 1

def test_silence_never_enters_library(tmp_path):
    p, store = _provider(tmp_path, _v(1, 0, 0))
    pid = store.upsert_person("妈妈", ""); store.set_pending("dev1", pid)
    out = asyncio.run(p.identify_speaker_detail(_wav(2.0, amp=0), "s1"))
    assert out is None
    assert store.get_person(pid)["samples"] == 0

def test_factory_prefers_local(tmp_path):
    cfg = {"model_path": "x.onnx", "db_path": str(tmp_path / "s.db")}
    assert isinstance(build_voiceprint_provider(cfg, role_id="dev1"), LocalVoiceprintProvider)
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/speaker/test_local_provider.py -v`
Expected: FAIL

- [ ] **Step 3: 实现**

- 构造：读默认值；`self._store`（未传则 `SpeakerStore(db_path)`）、`self._embedder`（未传则 `get_embedder(model_path)`）；`enabled = embedder.available`
- `identify_speaker_detail`：
  1. `load_wav(audio_data, min_audio_seconds)`；`None`（非法/过短/静音）→
     返回 `None`，**不消耗 pending**
  2. `embed_wav`；`None` → 返回 `None`
  3. `store.consume_pending(role_id, vec)` 静默执行（失败不影响识别）
  4. `store.match(vec, threshold)`；命中 → `SpeakerIdentification(pid, name)`，否则 `SpeakerIdentification(None, UNKNOWN_SPEAKER_NAME)`
- `build_voiceprint_provider`：`config.get("model_path")` 非空走本地，否则走原 `VoiceprintProvider`
- 日志只打 `id / score / elapsed_ms`

- [ ] **Step 4: 通过**

Run: `pytest tests/core/speaker/test_local_provider.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add core/utils/voiceprint_provider.py tests/core/speaker/test_local_provider.py
git commit -m "feat(speaker): add local campplus voiceprint provider"
```

---

### Task 4: 接线（connection + 称呼提示）

**Files:**
- Modify: `core/connection.py:788-800`
- Modify: `core/utils/dialogue.py:134-160`
- Test: `tests/core/speaker/test_speaker_prompt.py`

**Interfaces:**
- Consumes: `build_voiceprint_provider`（Task 3）
- Produces: 无新签名；`<speakers_info>` 增加称呼行为约束

- [ ] **Step 1: 写失败测试**

```python
# tests/core/speaker/test_speaker_prompt.py
from core.utils.dialogue import Dialogue

def test_speakers_info_asks_for_greeting_once():
    d = Dialogue()
    d.update_system_message("你是小鸭")
    cfg = {"speakers": ["test1,爸爸,程序员，喜欢美式"]}
    msgs = d.get_llm_dialogue_with_memory(None, cfg, "爸爸")
    system = msgs[0]["content"]
    assert "当前说话人：爸爸" in system
    assert "打招呼" in system
    assert "不要反复叫名字" in system

def test_no_speaker_injection_for_unknown():
    d = Dialogue()
    d.update_system_message("你是小鸭")
    msgs = d.get_llm_dialogue_with_memory(None, {}, "未知说话人")
    assert "<speakers_info>" not in msgs[0]["content"]
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/speaker/test_speaker_prompt.py -v`
Expected: 第一个 FAIL

- [ ] **Step 3: 实现**

`connection.py::_initialize_voiceprint`：

```python
from core.utils.voiceprint_provider import build_voiceprint_provider
...
provider = build_voiceprint_provider(voiceprint_config, role_id=self.device_id)
if provider is not None and provider.enabled:
    self.voiceprint_provider = provider
```

`dialogue.py` 生成 `<speakers_info>` 时追加两行（原文）：

```
首次回应时用「当前说话人」的称呼打个招呼；同一轮里不要反复叫名字。
可以结合描述（职业/爱好）自然地回应，但不要逐条复述。
```

- [ ] **Step 4: 通过**

Run: `pytest tests/core/speaker/test_speaker_prompt.py tests/core/utils/test_dialogue.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add core/connection.py core/utils/dialogue.py tests/core/speaker/test_speaker_prompt.py
git commit -m "feat(speaker): wire local voiceprint and greeting guidance"
```

---

### Task 5: 管理接口

**Files:**
- Create: `core/speaker/admin_api.py`
- Test: `tests/core/speaker/test_admin_api.py`

**Interfaces:**
- Produces `register_speaker_routes(app: web.Application, config: dict, *, store=None, embedder=None) -> None`

**接口（spec §5.4）：** `GET /speakers/api/list`、`POST /speakers/api/people`、
`DELETE /speakers/api/people/{id}`、`POST /speakers/api/people/{id}/samples`、
`POST /speakers/api/identify`、`POST /speakers/api/duck-enroll`、
`GET /speakers/api/duck-enroll/{token}`。

- [ ] **Step 1: 写失败测试**

```python
# tests/core/speaker/test_admin_api.py
import io, wave
import numpy as np
import pytest
from aiohttp import web, FormData
from aiohttp.test_utils import TestClient, TestServer
from core.speaker.store import SpeakerStore
import core.speaker.admin_api as admin

class _FakeEmbedder:
    available = True
    def embed_wav(self, wav): return np.array([1, 0, 0], dtype=np.float32)

def _wav(seconds=2.0, amp=3000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes((int(amp).to_bytes(2, "little", signed=True)) * int(seconds * 16000))
    return buf.getvalue()

async def _client(tmp_path, token=""):
    app = web.Application()
    admin.register_speaker_routes(
        app,
        {"db_path": str(tmp_path / "s.db"), "admin_token": token, "similarity_threshold": 0.6},
        store=SpeakerStore(str(tmp_path / "s.db")),
        embedder=_FakeEmbedder(),
    )
    return TestClient(TestServer(app))

async def test_create_list_delete(tmp_path):
    async with await _client(tmp_path) as c:
        r = await c.post("/speakers/api/people", json={"name": "爸爸", "description": "程序员"})
        pid = (await r.json())["id"]
        rows = await (await c.get("/speakers/api/list")).json()
        assert rows["people"][0]["name"] == "爸爸"
        assert (await c.delete(f"/speakers/api/people/{pid}")).status == 200

async def test_add_sample_and_identify(tmp_path):
    async with await _client(tmp_path) as c:
        pid = (await (await c.post("/speakers/api/people", json={"name": "爸爸", "description": ""})).json())["id"]
        form = FormData()
        form.add_field("file", _wav(), filename="a.wav", content_type="audio/wav")
        r = await c.post(f"/speakers/api/people/{pid}/samples", data=form)
        assert (await r.json())["samples"] == 1
        form = FormData()
        form.add_field("file", _wav(), filename="a.wav", content_type="audio/wav")
        scores = await (await c.post("/speakers/api/identify", data=form)).json()
        assert scores["best"]["name"] == "爸爸"

async def test_token_is_enforced(tmp_path):
    async with await _client(tmp_path, token="secret") as c:
        assert (await c.get("/speakers/api/list")).status == 401
        assert (await c.get("/speakers/api/list?token=secret")).status == 200

async def test_duck_enroll_flow(tmp_path):
    async with await _client(tmp_path) as c:
        pid = (await (await c.post("/speakers/api/people", json={"name": "妈妈", "description": ""})).json())["id"]
        token = (await (await c.post("/speakers/api/duck-enroll", json={"person_id": pid})).json())["token"]
        status = await (await c.get(f"/speakers/api/duck-enroll/{token}")).json()
        assert status["done"] is False
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/speaker/test_admin_api.py -v`
Expected: FAIL

- [ ] **Step 3: 实现**

- `POST /people`：`{"name","description","id?"}` → `{"id": ...}`；空 name → 400
- `samples`：multipart `file`；先 `load_wav(data, min_audio_seconds)`，不合法 →
  400 `{"error":"音频过短或没有声音，请重录"}`；再 `embed_wav`，失败 → 400 `{"error":"音频无法识别，请重录"}`
- `identify`：先 `load_wav`；不合法 → 400。合法则返回
  `{"scores":[{"name","score"}...],"best":{...}|null,"threshold":0.6}`
- `duck-enroll`：`{"person_id"}` → `{"token": ...}`；GET 返回 `{"done": bool, "person_id": ...}`
- 鉴权：`admin_token` 非空时接受 `?token=` 或 `X-Admin-Token`，否则 401
- 路由同时注册 `GET /speakers/`（Task 6 的页面）

- [ ] **Step 4: 通过**

Run: `pytest tests/core/speaker/test_admin_api.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add core/speaker/admin_api.py tests/core/speaker/test_admin_api.py
git commit -m "feat(speaker): add speaker admin rest api"
```

---

### Task 6: 管理页（录音 + 人物编辑 + 测试识别）

**Files:**
- Create: `core/speaker/page.py`（导出 `PAGE_HTML`）
- Modify: `core/speaker/admin_api.py`（`GET /speakers/` 返回页面）
- Modify: `core/http_server.py`（注册路由）
- Test: `tests/core/speaker/test_admin_page.py`

**Interfaces:**
- Consumes: Task 5 的接口
- Produces: `GET /speakers/` 返回 200 且在 `admin_token` 为空时可用

- [ ] **Step 1: 写失败测试**

```python
# tests/core/speaker/test_admin_page.py
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import core.speaker.admin_api as admin

async def test_page_renders(tmp_path):
    app = web.Application()
    admin.register_speaker_routes(app, {"db_path": str(tmp_path / "s.db")})
    async with TestClient(TestServer(app)) as c:
        r = await c.get("/speakers/")
        text = await r.text()
        assert r.status == 200 and "声纹管理" in text
        assert "duck-enroll" in text and "identify" in text
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/core/speaker/test_admin_page.py -v`
Expected: FAIL（页面未实现）

- [ ] **Step 3: 实现**

页面（纯 HTML + 原生 JS，无构建步骤）：

- 列表：称呼、描述、样本数、`[追加声纹] [编辑] [删除] [测试识别]`
- 新增：称呼输入、描述 textarea、录入方式单选（浏览器 / 鸭子）
- 浏览器录音：`MediaRecorder` 采集 → `decodeAudioData` → 降采样到 16k →
  16-bit PCM WAV → `POST samples`；少于 2 秒提示重录
- 鸭子录音：`POST duck-enroll` 拿 token，每 2 秒轮询直到 `done`
- 测试识别：上传一段录音 → 显示每人分数，并提示当前阈值
- 所有请求带 `?token=`（从页面 URL 查询参数读取并透传）

`http_server.py` 在现有 `app.add_routes([...])` 之后：

```python
from core.speaker.admin_api import register_speaker_routes
register_speaker_routes(app, self.config)
```

- [ ] **Step 4: 通过**

Run: `pytest tests/core/speaker/test_admin_page.py -v`
Expected: PASS

- [ ] **Step 5: 浏览器手测（本地起服务或部署后）**

打开 `http://<host>:8003/speakers/`，录 2 段，列表样本数增加，测试识别有分数。

- [ ] **Step 6: 提交**

```bash
git add core/speaker/page.py core/speaker/admin_api.py core/http_server.py tests/core/speaker/test_admin_page.py
git commit -m "feat(speaker): add speaker management web page"
```

---

### Task 7: 配置、模型供给与部署

**Files:**
- Modify: `config.yaml`（`voiceprint:` 段）
- NAS：`/vol2/docker/xiaozhi-server/docker-compose.yml`（新增模型挂载）
- NAS：`/vol2/docker/xiaozhi-server/data/.config.yaml`（同一段配置）

- [ ] **Step 1: 下载模型（本地 Mac）**

```bash
mkdir -p models/speaker
curl -L -o models/speaker/campplus_zh_cn_16k.onnx \
  https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx
ls -l models/speaker/campplus_zh_cn_16k.onnx   # 期望约 28,281,139 字节
```

- [ ] **Step 2: 配置**

```yaml
voiceprint:
  url: ""
  speakers: []
  similarity_threshold: 0.60
  model_path: models/speaker/campplus_zh_cn_16k.onnx
  db_path: data/chat_memory.db
  min_audio_seconds: 1.2
  admin_token: ""
```

- [ ] **Step 3: 部署**

- 模型 scp 到 NAS `models/speaker/`，compose 增加
  `./models/speaker:/opt/xiaozhi-esp32-server/models/speaker:ro`
- 服务端按现有流程构建 `xiaozhi-server-persona:1.3.3` 并重建容器

- [ ] **Step 4: 冒烟**

1. `curl -s http://192.168.50.189:8003/speakers/api/list` → `{"people":[]}`
2. 网页录 3 段 → `samples` 增加
3. 对鸭子说「你知道我是谁吗」→ 回答带称呼
4. 换一个人说话 → 称呼跟着换；陌生人 → 未知
5. 临时改名模型文件重启 → 网页提示不可用，对话正常

- [ ] **Step 5: 提交**

```bash
git add config.yaml
git commit -m "chore(speaker): enable local campplus voiceprint"
```

---

## 完成标准

- 网页可完成登记、追加样本、编辑、删除、测试识别
- 每句话识别耗时 <30ms；命中后回答带称呼
- 未登记/低分/短音频不会被误认，也不会入库
- 模型缺失时只降级，不影响语音对话

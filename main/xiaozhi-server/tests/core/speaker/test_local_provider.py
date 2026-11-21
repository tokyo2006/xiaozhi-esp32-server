import asyncio
import io
import wave

import numpy as np

from core.speaker.store import SpeakerStore
from core.utils.voiceprint_provider import LocalVoiceprintProvider, build_voiceprint_provider


class _FakeEmbedder:
    available = True

    def __init__(self, vec):
        self.vec = vec

    def embed_wav(self, wav):
        return self.vec


def _v(*xs):
    a = np.array(xs, dtype=np.float32)
    return a / np.linalg.norm(a)


def _wav(seconds=2.0, amp=0):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes((int(amp).to_bytes(2, "little", signed=True)) * int(seconds * 16000))
    return buf.getvalue()


def _provider(tmp_path, vec, threshold=0.6):
    store = SpeakerStore(str(tmp_path / "s.db"))
    p = LocalVoiceprintProvider(
        {"db_path": str(tmp_path / "s.db"), "similarity_threshold": threshold},
        role_id="dev1",
        embedder=_FakeEmbedder(vec),
        store=store,
    )
    return p, store


def test_unknown_when_no_people(tmp_path):
    p, _ = _provider(tmp_path, _v(1, 0, 0))
    out = asyncio.run(p.identify_speaker_detail(_wav(amp=3000), "s1"))
    assert out is None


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
    assert out is None


def test_short_audio_skips_embedding(tmp_path):
    p, store = _provider(tmp_path, _v(1, 0, 0))
    pid = store.upsert_person("妈妈", "")
    store.set_pending("dev1", pid)
    asyncio.run(p.identify_speaker_detail(_wav(0.5, amp=3000), "s1"))
    assert store.get_person(pid)["samples"] == 0


def test_pending_enrollment_consumes_sample(tmp_path):
    p, store = _provider(tmp_path, _v(1, 0, 0))
    pid = store.upsert_person("妈妈", "")
    store.set_pending("dev1", pid)
    asyncio.run(p.identify_speaker_detail(_wav(2.0, amp=3000), "s1"))
    assert store.get_person(pid)["samples"] == 1


def test_silence_never_enters_library(tmp_path):
    p, store = _provider(tmp_path, _v(1, 0, 0))
    pid = store.upsert_person("妈妈", "")
    store.set_pending("dev1", pid)
    out = asyncio.run(p.identify_speaker_detail(_wav(2.0, amp=0), "s1"))
    assert out is None
    assert store.get_person(pid)["samples"] == 0


def test_factory_prefers_local(tmp_path):
    cfg = {"model_path": "x.onnx", "db_path": str(tmp_path / "s.db")}
    assert isinstance(build_voiceprint_provider(cfg, role_id="dev1"), LocalVoiceprintProvider)


def test_people_for_prompt_lists_registered_profiles(tmp_path):
    p, store = _provider(tmp_path, _v(1, 0, 0))
    store.upsert_person("爸爸", "程序员，喜欢美式")
    rows = p.people_for_prompt()
    assert rows and rows[0].endswith(",爸爸,程序员，喜欢美式")


def test_duck_enrollment_keeps_audio_for_playback(tmp_path):
    from core.speaker import enroll_audio

    p, store = _provider(tmp_path, _v(1, 0, 0))
    pid = store.upsert_person("妈妈", "")
    token = store.set_pending("dev1", pid)
    wav = _wav(2.0, amp=3000)
    asyncio.run(p.identify_speaker_detail(wav, "s1"))
    assert enroll_audio.get(token) == wav

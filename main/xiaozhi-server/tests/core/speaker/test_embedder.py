import io
import os
import wave

import numpy as np
import pytest

from core.speaker.embedder import DEFAULT_MODEL, SpeakerEmbedder, load_wav


def _wav(seconds=1.5, rate=16000, amp=3000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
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


@pytest.mark.skipif(not os.path.exists(DEFAULT_MODEL), reason="CAM++ 模型未安装")
def test_embedding_is_normalized_192():
    e = SpeakerEmbedder(DEFAULT_MODEL)
    vec = e.embed_wav(_wav())
    assert vec is not None and vec.shape == (192,)
    assert abs(float(np.linalg.norm(vec)) - 1.0) < 1e-3

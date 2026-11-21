"""CAM++ 声纹特征提取（sherpa-onnx）。

模型与上游 voiceprint-api 同源（3D-Speaker CAM++，16k），但不需要 torch。
"""

from __future__ import annotations

import io
import os
import threading
import wave

import numpy as np

from config.config_loader import get_project_dir
from config.logger import setup_logging

TAG = __name__
logger = setup_logging()

DEFAULT_MODEL = "models/speaker/campplus_zh_cn_16k.onnx"
SAMPLE_RATE = 16000
MIN_RMS = 200.0


def load_wav(wav_bytes: bytes, min_audio_seconds: float = 1.2) -> np.ndarray | None:
    """校验 16k/单声道/16bit、时长与静音；合法则返回 float32 样本。"""
    if not wav_bytes:
        return None
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
                return None
            if wav.getframerate() != SAMPLE_RATE:
                return None
            frames = wav.readframes(wav.getnframes())
    except Exception:
        return None
    if not frames:
        return None
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if samples.size < max(1, int(min_audio_seconds * SAMPLE_RATE)):
        return None
    rms = float(np.sqrt(np.mean(samples * samples))) * 32768.0
    if rms < MIN_RMS:
        return None
    return samples


class SpeakerEmbedder:
    def __init__(
        self,
        model_path: str,
        num_threads: int = 1,
        min_audio_seconds: float = 1.2,
    ):
        self.model_path = model_path
        self.min_audio_seconds = min_audio_seconds
        self._lock = threading.Lock()
        self._extractor = None
        try:
            import sherpa_onnx
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"sherpa-onnx 不可用: {exc}")
            return
        if not model_path or not os.path.exists(model_path):
            logger.bind(tag=TAG).warning(f"声纹模型不存在: {model_path}")
            return
        try:
            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=model_path,
                num_threads=max(1, int(num_threads)),
                debug=False,
                provider="cpu",
            )
            self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        except Exception as exc:
            logger.bind(tag=TAG).error(f"加载声纹模型失败: {exc}")
            self._extractor = None

    @property
    def available(self) -> bool:
        return self._extractor is not None

    def embed_wav(self, wav_bytes: bytes) -> np.ndarray | None:
        if self._extractor is None:
            return None
        samples = load_wav(wav_bytes, self.min_audio_seconds)
        if samples is None:
            return None
        try:
            with self._lock:
                stream = self._extractor.create_stream()
                stream.accept_waveform(SAMPLE_RATE, samples)
                stream.input_finished()
                emb = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        except Exception as exc:
            logger.bind(tag=TAG).error(f"提取声纹失败: {exc}")
            return None
        if emb.size == 0:
            return None
        norm = float(np.linalg.norm(emb))
        if norm <= 0 or not np.isfinite(norm):
            return None
        return emb / norm


_EMBEDDERS: dict[str, SpeakerEmbedder] = {}
_EMBEDDERS_LOCK = threading.Lock()


def resolve_model_path(path: str) -> str:
    if not path:
        return ""
    if os.path.isabs(path):
        return path
    return os.path.join(get_project_dir(), path)


def get_embedder(model_path: str) -> SpeakerEmbedder:
    key = resolve_model_path(model_path or DEFAULT_MODEL)
    with _EMBEDDERS_LOCK:
        embedder = _EMBEDDERS.get(key)
        if embedder is None:
            embedder = SpeakerEmbedder(key)
            _EMBEDDERS[key] = embedder
        return embedder

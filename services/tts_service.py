"""
Silero TTS v5 CPU Voice Synthesis Service for NeonRoute.
Configured strictly for CPU-only offline operation to conserve the 8 GB VRAM budget.
Caches synthesized WAV files in data/cache/tts/ by SHA-256 content key.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import wave
from pathlib import Path
from typing import Any, List, Optional, Tuple

import config
from services.voice_text_adapter import prepare_speech_text, split_speech_segments
from utils.concurrency import get_voice_cpu_threads

logger = logging.getLogger("NeonRoute.TTSService")


class VoiceDependencyError(RuntimeError):
    """Raised when required optional voice runtime dependencies are missing."""


class VoiceModelMissingError(FileNotFoundError):
    """Raised when local Silero TTS v5 weights are missing from models/voice/."""


class TTSService:
    """
    Local CPU-only Silero TTS v5 engine with sentence segmentation,
    local abort_event preemption, and SHA-256 WAV caching in data/cache/tts/.
    """

    DEFAULT_MODEL_FILENAME = "silero_v5_ru.pt"
    ALT_MODEL_FILENAMES = ("silero_v5_ru.pt", "v5_ru.pt", "model.pt")

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        models_dir: Optional[Path] = None,
        cache_dir: Optional[Path] = None,
        speaker: str = "xenia",
        sample_rate: int = 48000,
        model_ver: str = "silero_v5_ru",
        cpu_threads: Optional[int] = None,
    ):
        self.base_url = base_url.rstrip("/") if isinstance(base_url, str) else ""
        self.models_dir = Path(models_dir) if models_dir is not None else Path(getattr(config, "VOICE_MODELS_DIR", config.LOCAL_MODELS_DIR / "voice"))
        self.cache_dir = Path(cache_dir) if cache_dir is not None else Path(getattr(config, "TTS_CACHE_DIR", config.DATA_DIR / "cache" / "tts"))
        self.speaker = speaker
        self.sample_rate = int(sample_rate)
        self.model_ver = model_ver
        self.cpu_threads = cpu_threads

        self._model_lock = threading.RLock()
        self._model: Any = None
        self._is_aborted = False

    def resolve_model_path(self) -> Optional[Path]:
        """Finds Silero TTS v5 weights inside models/voice/ without network access."""
        for name in self.ALT_MODEL_FILENAMES:
            cand = self.models_dir / name
            if cand.is_file():
                return cand
        return None

    def check_health(self) -> Tuple[bool, str]:
        """Reports local CPU Silero TTS v5 readiness."""
        model_path = self.resolve_model_path()
        if model_path is None:
            return False, "Silero TTS v5: веса не найдены (models/voice)"
        if self._model is not None:
            return True, f"Silero TTS v5 Online (CPU, {get_voice_cpu_threads(self.cpu_threads)} thr)"
        return True, "Silero TTS v5 Ready (CPU, lazy)"

    def abort(self) -> None:
        """Signals local synthesis cancellation (checked between segments)."""
        self._is_aborted = True

    def build_cache_key(
        self,
        normalized_text: str,
        *,
        speaker: Optional[str] = None,
        sample_rate: Optional[int] = None,
        speed: float = 1.0,
    ) -> str:
        spk = speaker or self.speaker
        sr = int(sample_rate or self.sample_rate)
        raw = f"{normalized_text}|{spk}|{sr}|{float(speed):.3f}|{self.model_ver}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get_cached_wav(self, cache_key: str) -> Optional[Path]:
        path = self.cache_dir / f"{cache_key}.wav"
        try:
            if path.is_file() and path.stat().st_size > 44:
                return path
        except OSError:
            pass
        return None

    def _ensure_model_loaded(self) -> Any:
        with self._model_lock:
            if self._model is not None:
                return self._model

            model_path = self.resolve_model_path()
            if model_path is None:
                raise VoiceModelMissingError(
                    f"Веса Silero TTS v5 не найдены в {self.models_dir}. "
                    "Скачайте модель в models/voice/silero_v5_ru.pt."
                )

            try:
                import torch
            except ImportError as exc:
                raise VoiceDependencyError(
                    "PyTorch (CPU) не установлен. Установите torch для локальной озвучки Silero TTS v5."
                ) from exc

            threads = get_voice_cpu_threads(self.cpu_threads)
            try:
                torch.set_num_threads(threads)
            except Exception as exc:
                logger.debug(f"[TTSService] torch.set_num_threads({threads}) warning: {exc}")

            logger.info(f"[TTSService] Loading Silero TTS v5 from {model_path} on CPU ({threads} threads)...")
            importer = torch.package.PackageImporter(str(model_path))
            model = importer.load_pickle("tts_models", "model")
            model.to(torch.device("cpu"))
            self._model = model
            return self._model

    @staticmethod
    def _check_aborted(abort_event: Optional[threading.Event], local_flag: bool) -> None:
        if local_flag or (abort_event is not None and abort_event.is_set()):
            raise InterruptedError("Синтез речи отменён.")

    def _synthesize_segment_pcm16(self, model: Any, segment: str, speaker: str, sample_rate: int) -> bytes:
        import numpy as np

        audio_tensor = model.apply_tts(
            text=segment,
            speaker=speaker,
            sample_rate=sample_rate,
        )
        if hasattr(audio_tensor, "detach"):
            arr = audio_tensor.detach().cpu().numpy()
        else:
            arr = np.asarray(audio_tensor, dtype=np.float32)

        arr = np.clip(arr, -1.0, 1.0)
        pcm16 = (arr * 32767.0).astype("<i2")
        return pcm16.tobytes()

    def _write_wav_atomic(self, target_path: Path, pcm_chunks: List[bytes], sample_rate: int) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.{os.urandom(3).hex()}.tmp")
        try:
            with wave.open(str(tmp_path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(sample_rate)
                for chunk in pcm_chunks:
                    wav.writeframes(chunk)
            os.replace(tmp_path, target_path)
            return target_path
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def synthesize(
        self,
        text: str,
        *,
        speaker: Optional[str] = None,
        sample_rate: Optional[int] = None,
        speed: float = 1.0,
        voice_mode: bool = False,
        mode: str = "assistant",
        abort_event: Optional[threading.Event] = None,
        ref_audio_path: Optional[str] = None,
        ref_text: Optional[str] = None,
    ) -> Path:
        """
        Synthesizes text into a cached WAV file in data/cache/tts/ using Silero TTS v5 on CPU.
        Checks abort_event between segments so barge-in cancels immediately.
        """
        del ref_audio_path, ref_text  # Legacy F5-TTS parameters kept for signature compatibility
        self._is_aborted = False
        self._check_aborted(abort_event, self._is_aborted)

        prepared = prepare_speech_text(text, voice_mode=voice_mode, mode=mode)
        if not prepared:
            raise ValueError("Пустой текст для озвучки после очистки.")

        spk = speaker or self.speaker
        sr = int(sample_rate or self.sample_rate)
        cache_key = self.build_cache_key(prepared, speaker=spk, sample_rate=sr, speed=speed)
        cached = self.get_cached_wav(cache_key)
        if cached is not None:
            logger.debug(f"[TTSService] Cache hit: {cached.name}")
            return cached

        segments = split_speech_segments(prepared, max_chars=350)
        if not segments:
            raise ValueError("Не удалось разбить текст на сегменты для озвучки.")

        model = self._ensure_model_loaded()
        pcm_chunks: List[bytes] = []

        for idx, segment in enumerate(segments):
            self._check_aborted(abort_event, self._is_aborted)
            logger.debug(f"[TTSService] Synthesizing segment {idx + 1}/{len(segments)} ({len(segment)} chars)")
            pcm_bytes = self._synthesize_segment_pcm16(model, segment, speaker=spk, sample_rate=sr)
            self._check_aborted(abort_event, self._is_aborted)
            pcm_chunks.append(pcm_bytes)

        output_path = self.cache_dir / f"{cache_key}.wav"
        return self._write_wav_atomic(output_path, pcm_chunks, sample_rate=sr)

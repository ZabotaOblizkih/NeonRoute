"""
CPU-only Speech-to-Text (ASR) Engine and Qt Microphone Adapter for NeonRoute.
- ASREngine: pure Python (no PyQt6), GigaAM (CPU/ONNX) primary + faster-whisper (int8 CPU) fallback.
- AudioInputService: thin QObject adapter for desktop microphone capture via VoiceWorker.
All heavy ML/audio imports are strictly lazy so the app starts cleanly without voice packages.
"""

from __future__ import annotations

import io
import logging
import threading
import wave
from pathlib import Path
from typing import Any, List, Optional, Tuple

import config
from services.voice_worker import VoiceTaskHandle, get_voice_worker
from utils.concurrency import get_voice_cpu_threads

logger = logging.getLogger("NeonRoute.STTService")


class ASRDependencyError(RuntimeError):
    """Raised when required optional ASR runtime packages are not installed."""


class ASRModelMissingError(FileNotFoundError):
    """Raised when local ASR weights are missing from models/voice/."""


class ASREngine:
    """
    Pure-Python CPU ASR engine (no PyQt6).
    Supports GigaAM ONNX (primary) and faster-whisper int8 (fallback) behind a single contract.
    """

    GIGAAM_SUBDIR = "gigaam"
    WHISPER_SUBDIR = "faster-whisper"

    def __init__(
        self,
        *,
        engine: str = "gigaam",
        models_dir: Optional[Path] = None,
        whisper_model_size: str = "base",
        language: str = "ru",
        cpu_threads: Optional[int] = None,
    ):
        self.engine = (engine or "gigaam").strip().lower()
        self.models_dir = Path(models_dir) if models_dir is not None else Path(getattr(config, "VOICE_MODELS_DIR", config.LOCAL_MODELS_DIR / "voice"))
        self.whisper_model_size = whisper_model_size
        self.language = language
        self.cpu_threads = cpu_threads

        self._lock = threading.RLock()
        self._gigaam_session: Any = None
        self._gigaam_vocab: Optional[List[str]] = None
        self._whisper_model: Any = None
        self._active_backend: Optional[str] = None

    @property
    def active_backend(self) -> Optional[str]:
        return self._active_backend

    def resolve_gigaam_dir(self) -> Optional[Path]:
        cand = self.models_dir / self.GIGAAM_SUBDIR
        if cand.is_dir() and any(cand.glob("*.onnx")):
            return cand
        return None

    def resolve_whisper_dir(self) -> Optional[Path]:
        cand = self.models_dir / self.WHISPER_SUBDIR
        if cand.is_dir() and (cand / "model.bin").is_file():
            return cand
        nested = cand / self.whisper_model_size
        if nested.is_dir() and (nested / "model.bin").is_file():
            return nested
        return None

    def check_health(self) -> Tuple[bool, str]:
        giga_dir = self.resolve_gigaam_dir()
        whisp_dir = self.resolve_whisper_dir()
        if giga_dir is not None:
            return True, f"GigaAM Ready (CPU, {get_voice_cpu_threads(self.cpu_threads)} thr)"
        if whisp_dir is not None:
            return True, f"Faster-Whisper Ready (CPU int8, {get_voice_cpu_threads(self.cpu_threads)} thr)"
        return False, "ASR: веса GigaAM / Faster-Whisper не найдены в models/voice"

    def _load_gigaam(self) -> Tuple[Any, List[str]]:
        with self._lock:
            if self._gigaam_session is not None and self._gigaam_vocab is not None:
                return self._gigaam_session, self._gigaam_vocab

            giga_dir = self.resolve_gigaam_dir()
            if giga_dir is None:
                raise ASRModelMissingError(f"ONNX-модель GigaAM не найдена в {self.models_dir / self.GIGAAM_SUBDIR}")

            try:
                import onnxruntime as ort
            except ImportError as exc:
                raise ASRDependencyError("onnxruntime не установлен для GigaAM CPU.") from exc

            onnx_files = sorted(giga_dir.glob("*.onnx"))
            model_file = next((p for p in onnx_files if "encoder" in p.name or "ctc" in p.name or "gigaam" in p.name), onnx_files[0])
            vocab_file = giga_dir / "vocab.txt"
            vocab: List[str] = []
            if vocab_file.is_file():
                vocab = [ln.rstrip("\r\n") for ln in vocab_file.read_text(encoding="utf-8").splitlines()]

            opts = ort.SessionOptions()
            threads = get_voice_cpu_threads(self.cpu_threads)
            opts.intra_op_num_threads = threads
            opts.inter_op_num_threads = 1
            session = ort.InferenceSession(str(model_file), sess_options=opts, providers=["CPUExecutionProvider"])
            self._gigaam_session = session
            self._gigaam_vocab = vocab
            self._active_backend = "gigaam"
            logger.info(f"[ASREngine] Loaded GigaAM ONNX from {model_file.name} ({threads} CPU threads).")
            return self._gigaam_session, self._gigaam_vocab

    def _load_whisper(self) -> Any:
        with self._lock:
            if self._whisper_model is not None:
                return self._whisper_model

            whisp_dir = self.resolve_whisper_dir()
            if whisp_dir is None:
                raise ASRModelMissingError(
                    f"Локальная модель faster-whisper не найдена в {self.models_dir / self.WHISPER_SUBDIR}"
                )

            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise ASRDependencyError("faster-whisper не установлен.") from exc

            threads = get_voice_cpu_threads(self.cpu_threads)
            model = WhisperModel(
                str(whisp_dir),
                device="cpu",
                compute_type="int8",
                cpu_threads=threads,
                local_files_only=True,
            )
            self._whisper_model = model
            self._active_backend = "faster_whisper"
            logger.info(f"[ASREngine] Loaded faster-whisper int8 from {whisp_dir} ({threads} CPU threads).")
            return self._whisper_model

    @staticmethod
    def _normalize_audio_to_float32_16k(audio_input: Any, sample_rate: int = 16000) -> Any:
        import numpy as np

        if isinstance(audio_input, (bytes, bytearray)):
            raw = bytes(audio_input)
            if raw[:4] == b"RIFF":
                with wave.open(io.BytesIO(raw), "rb") as wf:
                    sr = wf.getframerate()
                    channels = wf.getnchannels()
                    frames = wf.readframes(wf.getnframes())
                    arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
                    if channels > 1:
                        arr = arr.reshape(-1, channels).mean(axis=1)
                    sample_rate = sr
            else:
                arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        else:
            arr = np.asarray(audio_input, dtype=np.float32)
            if arr.ndim > 1:
                arr = arr.mean(axis=1)
            if arr.size > 0 and np.max(np.abs(arr)) > 1.5:
                arr = arr / 32768.0

        if sample_rate != 16000 and arr.size > 0:
            ratio = 16000.0 / float(sample_rate)
            target_len = max(1, int(round(arr.size * ratio)))
            x_old = np.linspace(0.0, 1.0, num=arr.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
            arr = np.interp(x_new, x_old, arr).astype(np.float32)

        return np.clip(arr, -1.0, 1.0).astype(np.float32)

    @staticmethod
    def _ctc_greedy_decode(logits: Any, vocab: List[str]) -> str:
        import numpy as np

        arr = np.asarray(logits)
        if arr.ndim == 3:
            arr = arr[0]
        token_ids = np.argmax(arr, axis=-1).tolist()
        blank_id = len(vocab) if vocab else 0
        decoded: List[str] = []
        prev_id = None
        for idx in token_ids:
            if idx != prev_id and idx != blank_id and 0 <= idx < len(vocab):
                decoded.append(vocab[idx])
            prev_id = idx
        return "".join(decoded).replace("▁", " ").strip()

    def _transcribe_with_gigaam(self, pcm_16k: Any, abort_event: Optional[threading.Event]) -> str:
        import numpy as np

        if abort_event is not None and abort_event.is_set():
            raise InterruptedError("Распознавание речи отменено.")

        session, vocab = self._load_gigaam()
        if abort_event is not None and abort_event.is_set():
            raise InterruptedError("Распознавание речи отменено.")

        input_meta = session.get_inputs()[0]
        inp_data = pcm_16k.reshape(1, -1).astype(np.float32)
        feed = {input_meta.name: inp_data}
        if len(session.get_inputs()) > 1:
            len_meta = session.get_inputs()[1]
            feed[len_meta.name] = np.array([inp_data.shape[1]], dtype=np.int64)

        outputs = session.run(None, feed)
        if abort_event is not None and abort_event.is_set():
            raise InterruptedError("Распознавание речи отменено.")

        if outputs and isinstance(outputs[0], str):
            return outputs[0].strip()
        return self._ctc_greedy_decode(outputs[0], vocab)

    def _transcribe_with_whisper(self, pcm_16k: Any, abort_event: Optional[threading.Event]) -> str:
        if abort_event is not None and abort_event.is_set():
            raise InterruptedError("Распознавание речи отменено.")

        model = self._load_whisper()
        segments, _ = model.transcribe(
            pcm_16k,
            language=self.language,
            beam_size=1,
            vad_filter=True,
        )
        parts: List[str] = []
        for seg in segments:
            if abort_event is not None and abort_event.is_set():
                raise InterruptedError("Распознавание речи отменено.")
            txt = getattr(seg, "text", "")
            if txt and txt.strip():
                parts.append(txt.strip())
        return " ".join(parts).strip()

    def transcribe_pcm(
        self,
        audio_input: Any,
        *,
        sample_rate: int = 16000,
        abort_event: Optional[threading.Event] = None,
    ) -> str:
        """
        Transcribes audio (PCM float32/int16 numpy array or WAV/PCM bytes) on CPU.
        Uses GigaAM as primary engine and falls back to faster-whisper int8 if configured/missing.
        """
        if abort_event is not None and abort_event.is_set():
            raise InterruptedError("Распознавание речи отменено.")

        pcm_16k = self._normalize_audio_to_float32_16k(audio_input, sample_rate=sample_rate)
        if getattr(pcm_16k, "size", 0) == 0:
            return ""

        if self.engine == "faster_whisper":
            return self._transcribe_with_whisper(pcm_16k, abort_event)

        # Primary: GigaAM, with clean fallback to faster-whisper when GigaAM is absent/uninstalled
        try:
            return self._transcribe_with_gigaam(pcm_16k, abort_event)
        except (ASRModelMissingError, ASRDependencyError) as primary_err:
            if self.engine == "gigaam_only":
                raise
            logger.info(f"[ASREngine] GigaAM unavailable ({primary_err}); trying faster-whisper fallback.")
            return self._transcribe_with_whisper(pcm_16k, abort_event)


# ---------------------------------------------------------------------------
# Thin Qt Desktop Microphone Adapter (delegates CPU ASR to VoiceWorker)
# ---------------------------------------------------------------------------

try:
    from PyQt6.QtCore import QObject, pyqtSignal
except ImportError:  # pragma: no cover - headless environments without PyQt6
    QObject = object  # type: ignore[misc, assignment]
    pyqtSignal = None  # type: ignore[assignment]


class _ASRBridge(QObject):
    if pyqtSignal is not None:
        done = pyqtSignal(str)
        error = pyqtSignal(str)


class AudioInputService(QObject):
    """
    Thin Qt microphone capture adapter for Desktop Push-to-Talk.
    Captures 16kHz mono PCM and offloads recognition to VoiceWorker + ASREngine.
    """

    if pyqtSignal is not None:
        recording_started = pyqtSignal()
        recording_stopped = pyqtSignal()
        transcription_ready = pyqtSignal(str)
        error_occurred = pyqtSignal(str)

    def __init__(
        self,
        model_size: str = "base",
        language: str = "ru",
        *,
        asr_engine: Optional[ASREngine] = None,
        sample_rate: int = 16000,
    ):
        super().__init__()
        self.model_size = model_size
        self.language = language
        self.sample_rate = int(sample_rate)
        self._asr_engine = asr_engine or ASREngine(whisper_model_size=model_size, language=language)

        self._is_recording = False
        self._tts_playing = False
        self._capture_sample_rate = int(sample_rate)
        self._frames: List[Any] = []
        self._stream: Any = None
        self._active_handle: Optional[VoiceTaskHandle] = None
        self._bridge = _ASRBridge(parent=self if isinstance(self, QObject) else None)
        if pyqtSignal is not None:
            self._bridge.done.connect(self.transcription_ready.emit)
            self._bridge.error.connect(self.error_occurred.emit)

    @property
    def is_recording(self) -> bool:
        return self._is_recording

    def set_tts_playing(self, playing: bool) -> None:
        self._tts_playing = bool(playing)

    def start_recording(self, force: bool = False) -> None:
        """Starts capturing microphone audio on desktop (blocks echo while TTS is playing unless forced)."""
        if self._is_recording:
            return
        if self._tts_playing and not force:
            logger.info("[AudioInputService] Microphone start ignored while TTS is playing (echo protection).")
            return
        try:
            import sounddevice as sd
        except ImportError as exc:
            msg = "Модуль sounddevice не установлен для захвата микрофона."
            logger.warning(f"[AudioInputService] {msg}: {exc}")
            if hasattr(self, "error_occurred"):
                self.error_occurred.emit(msg)
            return

        self._frames = []

        def _audio_cb(indata, frames, time_info, status):
            del frames, time_info, status
            if self._is_recording:
                self._frames.append(indata.copy())

        candidate_rates = [self.sample_rate]
        try:
            dev_info = sd.query_devices(kind="input")
            def_rate = int(round(float(dev_info.get("default_samplerate") or 0)))
            if def_rate > 0 and def_rate not in candidate_rates:
                candidate_rates.append(def_rate)
        except Exception:
            pass
        for fallback_sr in (48000, 44100):
            if fallback_sr not in candidate_rates:
                candidate_rates.append(fallback_sr)

        last_exc: Optional[Exception] = None
        for sr in candidate_rates:
            try:
                stream = sd.InputStream(
                    samplerate=sr,
                    channels=1,
                    dtype="float32",
                    callback=_audio_cb,
                )
                stream.start()
                self._stream = stream
                self._capture_sample_rate = sr
                self._is_recording = True
                logger.info(f"[AudioInputService] Microphone recording started ({sr} Hz).")
                if hasattr(self, "recording_started"):
                    self.recording_started.emit()
                return
            except Exception as exc:
                last_exc = exc

        self._stream = None
        self._is_recording = False
        msg = f"Не удалось открыть микрофон: {last_exc}"
        logger.error(f"[AudioInputService] {msg}")
        if hasattr(self, "error_occurred"):
            self.error_occurred.emit(msg)

    def stop_recording_and_transcribe(self) -> Optional[VoiceTaskHandle]:
        """Stops microphone capture and runs ASREngine on CPU VoiceWorker."""
        if not self._is_recording:
            return None
        self._is_recording = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception as exc:
                logger.debug(f"[AudioInputService] Stream close warning: {exc}")
            self._stream = None

        if hasattr(self, "recording_stopped"):
            self.recording_stopped.emit()

        if not self._frames:
            return None

        import numpy as np
        pcm = np.concatenate(self._frames, axis=0).reshape(-1)
        self._frames = []

        self._active_handle = get_voice_worker().submit_asr(
            self._asr_engine.transcribe_pcm,
            args=(pcm,),
            kwargs={"sample_rate": self._capture_sample_rate},
            on_done=lambda text: self._bridge.done.emit(text or ""),
            on_error=lambda exc: self._bridge.error.emit(str(exc)),
            preempt_previous=False,
        )
        return self._active_handle

    def cleanup(self) -> None:
        """Stops and closes active microphone stream without triggering ASR on shutdown."""
        self._is_recording = False
        self._frames = []
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception as exc:
                logger.debug(f"[AudioInputService] Cleanup stream warning: {exc}")
            self._stream = None

    def load_whisper_engine(self) -> None:
        """Pre-loads local ASR backend on CPU when requested."""
        try:
            if self._asr_engine.resolve_gigaam_dir() is not None:
                self._asr_engine._load_gigaam()
            else:
                self._asr_engine._load_whisper()
        except Exception as exc:
            logger.warning(f"[AudioInputService] ASR engine not loaded: {exc}")

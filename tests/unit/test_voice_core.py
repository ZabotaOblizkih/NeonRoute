"""
Unit & smoke tests for NeonRoute Step 1 CPU Voice Core:
- get_voice_cpu_threads()
- VoiceWorker isolation (no TaskQueueWorker / VRAMArbiter), local abort_event & generation_epoch
- Silero TTS v5 CPU service with segmentation, segment-level abort, and data/cache/tts/ caching
- prepare_speech_text() & split_speech_segments()
- ASREngine (GigaAM primary + faster-whisper fallback) without QObject/Qt dependency
- TaskLifecycleMixin._enqueue_tts_task() isolation from TaskQueueWorker
"""

from __future__ import annotations

import threading
import time
import wave
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from services.stt_service import ASREngine, ASRModelMissingError
from services.tts_service import TTSService, VoiceModelMissingError
from services.voice_text_adapter import prepare_speech_text, split_speech_segments
from services.voice_worker import VoiceWorker, shutdown_voice_worker
from utils.concurrency import get_voice_cpu_threads


def test_get_voice_cpu_threads_auto_and_override(monkeypatch):
    monkeypatch.setattr("os.cpu_count", lambda: 8)
    monkeypatch.delenv("NEONROUTE_VOICE_THREADS", raising=False)
    assert get_voice_cpu_threads() == 4

    monkeypatch.setenv("NEONROUTE_VOICE_THREADS", "2")
    assert get_voice_cpu_threads() == 2

    # Explicit override beats env var and clamps to cpu_count
    assert get_voice_cpu_threads(override=3) == 3
    assert get_voice_cpu_threads(override=99) == 8


def test_voice_worker_local_abort_and_epoch():
    worker = VoiceWorker(name="TestVoiceWorker")
    started = threading.Event()
    release = threading.Event()
    aborted_calls = []

    try:
        def _slow_task(abort_event: threading.Event):
            started.set()
            while not abort_event.is_set():
                if release.wait(timeout=0.01):
                    break
            if abort_event.is_set():
                raise InterruptedError("cancelled")
            return "done"

        h1 = worker.submit_tts(
            _slow_task,
            on_aborted=lambda: aborted_calls.append("h1"),
        )
        assert started.wait(timeout=2.0)

        # Preempt with a new task -> bumps epoch and sets h1.abort_event
        h2 = worker.submit_tts(lambda: "second", preempt_previous=True)
        assert h1.is_aborted
        assert h2.epoch > h1.epoch
        assert h2.future.result(timeout=2.0) == "second"
        assert "h1" in aborted_calls
    finally:
        release.set()
        worker.stop(timeout=1.5)


def test_prepare_speech_text_manual_vs_voice_mode():
    raw = (
        "<think>скрытые размышления</think>\n"
        "Привет! Вот **результат** [ссылка](https://example.com) и `inline_fn()`.\n"
        "```python\n"
        "def very_long_code():\n"
        "    return 42\n"
        "```\n"
        "Первое предложение итогов. Второе предложение итогов. "
        + ("Дополнительный длинный текст для проверки сжатия в голосовом режиме. " * 10)
        + "\n[IMAGE_PROMPT: neon city]\n<<TOOL:write_file>>"
    )

    manual = prepare_speech_text(raw, voice_mode=False, mode="assistant")
    assert "скрытые размышления" not in manual
    assert "IMAGE_PROMPT" not in manual
    assert "<<TOOL" not in manual
    assert "https://example.com" not in manual
    assert "Блок кода" in manual
    assert "Дополнительный длинный текст" in manual

    voice = prepare_speech_text(raw, voice_mode=True, mode="engineer", max_voice_chars=180)
    assert len(voice) <= 220
    assert "def very_long_code" not in voice
    assert "Привет!" in voice


def test_split_speech_segments_respects_max_chars():
    text = "Первое короткое предложение. Второе короткое предложение! " + ("слово " * 120)
    segments = split_speech_segments(text, max_chars=120)
    assert len(segments) >= 3
    assert all(len(seg) <= 120 for seg in segments)


def test_tts_service_cache_and_segment_abort(tmp_path: Path, monkeypatch):
    models_dir = tmp_path / "models" / "voice"
    cache_dir = tmp_path / "data" / "cache" / "tts"
    models_dir.mkdir(parents=True)

    svc = TTSService(models_dir=models_dir, cache_dir=cache_dir, speaker="xenia", sample_rate=48000)

    # Missing model raises VoiceModelMissingError cleanly
    with pytest.raises(VoiceModelMissingError):
        svc.synthesize("Привет мир")

    # Fake loaded Silero model (no torch/weights needed)
    call_count = 0

    class _FakeModel:
        def apply_tts(self, text: str, speaker: str, sample_rate: int):
            nonlocal call_count
            call_count += 1
            return np.zeros(int(sample_rate * 0.05), dtype=np.float32)

    svc._model = _FakeModel()

    wav1 = svc.synthesize("Привет! Это тест кэширования.")
    assert wav1.is_file()
    assert wav1.parent == cache_dir
    assert call_count == 1
    with wave.open(str(wav1), "rb") as wf:
        assert wf.getframerate() == 48000
        assert wf.getnchannels() == 1

    # Cache hit: must NOT invoke apply_tts again
    wav2 = svc.synthesize("Привет! Это тест кэширования.")
    assert wav2 == wav1
    assert call_count == 1

    # Segment-level abort: abort during first segment prevents synthesizing second segment
    abort_evt = threading.Event()
    calls_before = call_count

    class _AbortingModel:
        def apply_tts(self, text: str, speaker: str, sample_rate: int):
            nonlocal call_count
            call_count += 1
            abort_evt.set()
            return np.zeros(480, dtype=np.float32)

    svc._model = _AbortingModel()
    long_text = ("Первое длинное предложение для первого сегмента. " * 8) + "Второе предложение."
    with pytest.raises(InterruptedError):
        svc.synthesize(long_text, abort_event=abort_evt)
    assert call_count == calls_before + 1


def test_asr_engine_gigaam_primary_and_whisper_fallback(tmp_path: Path, monkeypatch):
    models_dir = tmp_path / "models" / "voice"
    models_dir.mkdir(parents=True)

    engine = ASREngine(engine="gigaam", models_dir=models_dir, language="ru")
    pcm = np.zeros(1600, dtype=np.float32)

    # Without any weights raises ASRModelMissingError
    with pytest.raises(ASRModelMissingError):
        engine.transcribe_pcm(pcm)

    # Mock GigaAM primary
    monkeypatch.setattr(engine, "_transcribe_with_gigaam", lambda arr, evt: "распознано gigaam")
    assert engine.transcribe_pcm(pcm) == "распознано gigaam"

    # Mock GigaAM missing -> falls back to faster-whisper
    def _missing_gigaam(arr, evt):
        raise ASRModelMissingError("no gigaam")

    monkeypatch.setattr(engine, "_transcribe_with_gigaam", _missing_gigaam)
    monkeypatch.setattr(engine, "_transcribe_with_whisper", lambda arr, evt: "распознано whisper")
    assert engine.transcribe_pcm(pcm) == "распознано whisper"

    # Respects abort_event immediately
    evt = threading.Event()
    evt.set()
    with pytest.raises(InterruptedError):
        engine.transcribe_pcm(pcm, abort_event=evt)


def test_enqueue_tts_task_isolated_from_task_queue(tmp_path: Path):
    from ui.controllers.task_lifecycle_controller import TaskLifecycleMixin

    class _DummyWindow(TaskLifecycleMixin):
        def __init__(self, wav_path: Path):
            self.current_mode = "assistant"
            self.task_queue = MagicMock()
            self.tts_service = MagicMock()
            self.tts_service.synthesize.return_value = wav_path
            self._active_tasks = {}

        def statusBar(self):
            return None

    wav_file = tmp_path / "ok.wav"
    wav_file.write_bytes(b"RIFF" + b"\x00" * 60)

    win = _DummyWindow(wav_file)
    bubble = MagicMock()
    try:
        handle = win._enqueue_tts_task("Привет, проверка!", bubble)
        res = handle.future.result(timeout=3.0)
        assert res == wav_file
        # TaskQueueWorker must NEVER be touched for CPU TTS
        win.task_queue.enqueue.assert_not_called()
    finally:
        shutdown_voice_worker(timeout=1.5)

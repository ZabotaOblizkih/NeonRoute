"""
Unit & integration tests for Step 2:
- VoiceSessionCoordinator (pc/mobile routing, live source switching, per-session RLock, request_id idempotency)
- mobile_server /media/audio/{cache_key} (ETag + HTTP Range + traversal guard)
- mobile_server /api/voice/transcribe & /api/voice/abort
- mobile_server /api/system/status (CPU voice status replacing F5-TTS 5010)
- mobile_server ToolEngine integration & SSE event ring-buffer replay
- Desktop barge-in (_on_stop_clicked without lm_client.abort) & echo protection
"""

from __future__ import annotations

import asyncio
import threading
import wave
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
from fastapi.testclient import TestClient

import config
from services.stt_service import AudioInputService
from services.voice_session_coordinator import VoiceSessionCoordinator
from services.voice_worker import shutdown_voice_worker


@pytest.fixture(autouse=True)
def _reset_voice_singletons():
    VoiceSessionCoordinator.reset_instance_for_tests()
    yield
    VoiceSessionCoordinator.reset_instance_for_tests()
    shutdown_voice_worker(timeout=1.5)


def test_coordinator_live_source_switch_and_interrupt():
    coord = VoiceSessionCoordinator.get_instance()
    interrupted = []
    coord.register_interrupt_hook("pc", lambda sid, reason: interrupted.append((sid, reason)))

    st = coord.get_session_state("s1")
    assert st.active_source == "pc"
    assert st.generation_epoch == 0

    switched, prev, epoch1 = coord.switch_source("s1", "mobile", voice_mode=True)
    assert switched is True
    assert prev == "pc"
    assert epoch1 == 1
    assert coord.resolve_delivery_target("s1") == "mobile"
    assert interrupted == [("s1", "source_switched:pc->mobile")]

    # Same source again does not re-bump epoch
    switched2, prev2, epoch2 = coord.switch_source("s1", "mobile")
    assert switched2 is False
    assert prev2 == "mobile"
    assert epoch2 == 1

    # Switch back to pc
    switched3, prev3, epoch3 = coord.switch_source("s1", "pc", voice_mode=False)
    assert switched3 is True
    assert prev3 == "mobile"
    assert epoch3 == 2
    assert coord.resolve_delivery_target("s1") == "pc"


def test_coordinator_per_session_guard_prevents_lost_updates():
    coord = VoiceSessionCoordinator.get_instance()
    shared = {"messages": []}

    def _append_worker(prefix: str):
        for i in range(25):
            with coord.session_guard("sess_race"):
                cur = list(shared["messages"])
                cur.append(f"{prefix}_{i}")
                shared["messages"] = cur

    t1 = threading.Thread(target=_append_worker, args=("pc",))
    t2 = threading.Thread(target=_append_worker, args=("mob",))
    t1.start()
    t2.start()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)

    assert len(shared["messages"]) == 50


def test_coordinator_request_id_idempotency_and_ttl(monkeypatch):
    now = [100.0]

    def _mono():
        now[0] += 0.001
        return now[0]

    monkeypatch.setattr("services.voice_session_coordinator.time.monotonic", _mono)
    coord = VoiceSessionCoordinator(max_requests=3, request_ttl_sec=10.0)

    is_dup, rec = coord.register_request("req-1", "s1", "mobile")
    assert is_dup is False
    assert rec is not None and rec.status == "in_flight"

    is_dup2, rec2 = coord.register_request("req-1", "s1", "mobile")
    assert is_dup2 is True
    assert rec2 is rec

    coord.mark_request_completed("req-1", message_id="m1", text="Готово", audio_url="/media/audio/abc123")
    done_rec = coord.get_request("req-1")
    assert done_rec is not None
    assert done_rec.status == "completed"
    assert done_rec.audio_url == "/media/audio/abc123"

    # Advance past TTL -> expires cleanly
    now[0] += 20.0
    assert coord.get_request("req-1") is None


def test_mobile_media_audio_etag_and_range(tmp_path: Path, monkeypatch):
    from mobile_server.api import app

    tts_cache = tmp_path / "data" / "cache" / "tts"
    tts_cache.mkdir(parents=True)
    monkeypatch.setattr(config, "TTS_CACHE_DIR", tts_cache, raising=False)

    key = "a" * 32
    wav_path = tts_cache / f"{key}.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x01\x02" * 200)

    client = TestClient(app)

    # Reject traversal / invalid keys
    assert client.get("/media/audio/..%2Fsecret").status_code in (400, 404)
    assert client.get("/media/audio/bad_key!").status_code == 400

    r_full = client.get(f"/media/audio/{key}")
    assert r_full.status_code == 200
    assert r_full.headers.get("accept-ranges") == "bytes"
    etag = r_full.headers.get("etag")
    assert etag

    # ETag 304
    r_304 = client.get(f"/media/audio/{key}", headers={"If-None-Match": etag})
    assert r_304.status_code == 304

    # HTTP Range 206
    r_range = client.get(f"/media/audio/{key}", headers={"Range": "bytes=0-15"})
    assert r_range.status_code == 206
    assert len(r_range.content) == 16
    assert r_range.headers.get("content-range", "").startswith("bytes 0-15/")


def test_mobile_voice_transcribe_and_abort(monkeypatch):
    from mobile_server.api import app
    from mobile_server.routes import voice as voice_route

    fake_asr = MagicMock()
    fake_asr.active_backend = "gigaam"
    fake_asr.transcribe_pcm.return_value = "проверка голоса"
    monkeypatch.setattr(voice_route, "_asr_engine", fake_asr)

    client = TestClient(app)

    # Upload raw 16kHz PCM bytes
    pcm = (np.zeros(800, dtype="<i2")).tobytes()
    r_tr = client.post("/api/voice/transcribe", content=pcm, headers={"Content-Type": "application/octet-stream"})
    assert r_tr.status_code == 200
    assert r_tr.json() == {"text": "проверка голоса", "backend": "gigaam"}

    # Abort voice without touching LMStudioClient
    r_ab = client.post("/api/voice/abort", json={"session_id": "s_mob", "client_source": "mobile"})
    assert r_ab.status_code == 200
    assert r_ab.json()["success"] is True
    assert r_ab.json()["generation_epoch"] >= 1


def test_mobile_system_status_reports_cpu_voice():
    from mobile_server.api import app

    client = TestClient(app)
    r = client.get("/api/system/status")
    assert r.status_code == 200
    names = [s["name"] for s in r.json()["services"]]
    assert any("Silero TTS v5" in n for n in names)
    assert all("F5-TTS" not in n for n in names)


def test_mobile_tool_engine_execution(monkeypatch):
    from mobile_server.services.chat_service import _execute_mobile_tool_calls
    from services.tool_engine import ToolEngine, ToolResult

    monkeypatch.setattr(ToolEngine, "set_active_session_id", lambda sid: None)
    monkeypatch.setattr(
        ToolEngine,
        "execute_tool_call",
        lambda call, session_id=None: ToolResult(tool_name=call.name, success=True, output="файл записан"),
    )

    raw = 'Сейчас запишу.\n<<TOOL:write_file filename="note.txt">>hello</TOOL>'
    clean, summaries = _execute_mobile_tool_calls("sess_tool", raw)
    assert "<<TOOL:" not in clean
    assert "Сейчас запишу." in clean
    assert any("write_file" in s and "файл записан" in s for s in summaries)


def test_session_event_ring_buffer_replay():
    from mobile_server.services.chat_service import (
        _session_event_history,
        publish_session_event,
        subscribe_session_events,
    )

    _session_event_history.pop("sess_replay", None)
    publish_session_event("sess_replay", "tts_ready", {"audio_url": "/media/audio/aaa", "n": 1})
    publish_session_event("sess_replay", "tts_ready", {"audio_url": "/media/audio/bbb", "n": 2})

    async def _collect():
        gen = subscribe_session_events("sess_replay", last_event_id=0)
        first = await gen.__anext__()  # connected
        second = await gen.__anext__()  # replayed 1
        third = await gen.__anext__()  # replayed 2
        await gen.aclose()
        return first, second, third

    c, e1, e2 = asyncio.run(_collect())
    assert c["event"] == "connected"
    assert e1["event"] == "tts_ready"
    assert e2["event"] == "tts_ready"
    assert "/media/audio/bbb" in e2["data"]


def test_echo_protection_and_barge_in_without_llm_abort():
    from ui.controllers.task_lifecycle_controller import TaskLifecycleMixin

    # Echo protection: AudioInputService ignores start_recording when TTS is playing (unless forced)
    svc = AudioInputService()
    svc.set_tts_playing(True)
    svc.start_recording(force=False)
    assert svc.is_recording is False

    # Barge-in / Stop without GPU task must NOT call abort_generation() / lm_client.abort()
    class _DummyWin(TaskLifecycleMixin):
        def __init__(self):
            self.task_queue = MagicMock()
            self.task_queue.current_task = None
            self.lm_client = MagicMock()
            self.abort_generation = MagicMock()
            self._force_reset_busy_state = MagicMock()

        def statusBar(self):
            return None

    win = _DummyWin()
    win._on_stop_clicked()
    win.abort_generation.assert_not_called()
    win.lm_client.abort.assert_not_called()


def test_audio_playback_coordinator_shutdown_all_cleans_all_registered_players():
    from ui.components.audio_player import AudioPlaybackCoordinator

    coord = AudioPlaybackCoordinator()
    p1 = MagicMock()
    p2 = MagicMock()
    coord.register_player(p1)
    coord.register_player(p2)
    coord.notify_playing(p1)

    cleaned = coord.shutdown_all()
    assert cleaned == 2
    assert coord.is_playing is False
    p1.cleanup.assert_called_once()
    p2.cleanup.assert_called_once()


def test_audio_input_service_cleanup_closes_stream_without_asr():
    svc = AudioInputService()
    mock_stream = MagicMock()
    svc._stream = mock_stream
    svc._is_recording = True
    svc._frames = [np.zeros(160, dtype=np.float32)]

    svc.cleanup()
    assert svc.is_recording is False
    assert svc._stream is None
    assert svc._frames == []
    mock_stream.stop.assert_called_once()
    mock_stream.close.assert_called_once()


def test_voice_tts_ready_persists_audio_path_across_sessions_and_handles_deleted_bubble(qapp, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QWidget
    from ui.controllers.task_lifecycle_controller import TaskLifecycleMixin
    from ui.builders.chat_bubble_builder import ChatBubbleBuilderMixin

    wav_file = tmp_path / "reply.wav"
    wav_file.write_bytes(b"RIFF0000WAVE")

    saved_inactive = {}
    monkeypatch.setattr(
        "ui.controllers.task_lifecycle_controller.SessionManager.load_session",
        lambda sid: {"id": sid, "messages": [{"id": "m1", "is_user": False, "text": "Привет", "audio_path": None}]},
    )
    monkeypatch.setattr(
        "ui.controllers.task_lifecycle_controller.SessionManager.save_session",
        lambda s: saved_inactive.update(s),
    )

    class _DummyHost(TaskLifecycleMixin, ChatBubbleBuilderMixin):
        def __init__(self, sess):
            self.current_session = sess
            self._save_current_session = MagicMock()
            self._status = MagicMock()
            self.chat_layout = MagicMock()

        def statusBar(self):
            return self._status

    # 1. Active session: attaches audio to widget and saves audio_path in current_session
    w1 = QWidget()
    w1.message_id = "m1"
    w1.original_text = "Привет"
    w1.attach_audio = MagicMock()
    host1 = _DummyHost({"id": "sess_A", "messages": [{"id": "m1", "is_user": False, "text": "Привет", "audio_path": None}]})
    try:
        host1._on_voice_tts_ready(w1, wav_file, {"session_id": "sess_A", "message_id": "m1", "message_text": "Привет"})
        w1.attach_audio.assert_called_once_with(wav_file)
        assert host1.current_session["messages"][0]["audio_path"] == str(wav_file.resolve())
        host1._save_current_session.assert_called_once()
    finally:
        w1.deleteLater()

    # 2. User switched to sess_B while TTS was synthesizing for sess_A (old widget deleted) -> saves to sess_A on disk
    w_old = QWidget()
    w_old.message_id = "m1"
    w_old.deleteLater()
    qapp.processEvents()
    host2 = _DummyHost({"id": "sess_B", "messages": []})
    host2._on_voice_tts_ready(w_old, wav_file, {"session_id": "sess_A", "message_id": "m1", "message_text": "Привет"})
    assert saved_inactive["id"] == "sess_A"
    assert saved_inactive["messages"][0]["audio_path"] == str(wav_file.resolve())
    host2._save_current_session.assert_not_called()

    # 3. Bubble deleted in the SAME session via _remove_message_widget -> no crash, audio cleaned up, nothing persisted
    w_del = QWidget()
    w_del.message_id = "m1"
    w_del.audio_widget = MagicMock()
    w_del.audio_path = wav_file
    host3 = _DummyHost({"id": "sess_A", "messages": [{"id": "m1", "is_user": False, "text": "Привет", "audio_path": None}]})
    host3._remove_message_widget(w_del)
    assert w_del._is_deleted is True
    assert w_del.audio_path is None
    assert w_del.audio_widget is None
    qapp.processEvents()
    host3._on_voice_tts_ready(w_del, wav_file, {"session_id": "sess_A", "message_id": "m1", "message_text": "Привет"})
    assert host3.current_session["messages"][0]["audio_path"] is None
    host3._save_current_session.assert_not_called()

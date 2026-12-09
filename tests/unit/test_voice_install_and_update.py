"""
Unit & integration tests for Step 3:
- Direct WAV/PCM decode bypass without ffmpeg
- Local-first ffmpeg.exe lookup & resumable Range (206) *.part download/cancel preservation
- scripts/download_voice_models.py (--skip-voice, --offline, --if-missing)
- install.bat checks (IS_EMBEDDED SKIP_PIP guard, CPU torch index, NEONROUTE_SKIP_VOICE)
- Integrity perimeter exclusions (models/voice/, data/cache/tts/) & lazy imports without voice pkgs
- External mobile_server lock check in UpdatesDialog & EnvironmentDoctor.check_missing_voice()
- AudioPlaybackCoordinator single-active-player & /api/chat/stream request_id replay
"""

from __future__ import annotations

import io
import os
import wave
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from mobile_server.routes import voice as voice_route
from scripts import build_release, download_voice_models
from services.environment_doctor import EnvironmentDoctor
from services.ffmpeg_downloader import (
    download_file_with_resume,
    resolve_ffmpeg_executable,
)
from services.integrity_service import is_path_in_integrity_perimeter
from services.voice_session_coordinator import VoiceSessionCoordinator
from services.voice_worker import shutdown_voice_worker


@pytest.fixture(autouse=True)
def _cleanup():
    VoiceSessionCoordinator.reset_instance_for_tests()
    yield
    VoiceSessionCoordinator.reset_instance_for_tests()
    shutdown_voice_worker(timeout=1.5)


def test_wav_bypass_without_ffmpeg_and_compressed_requires_ffmpeg(monkeypatch):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 100)
    wav_bytes = buf.getvalue()

    # Even if ffmpeg is completely absent, WAV must pass directly without calling ffmpeg
    monkeypatch.setattr("services.ffmpeg_downloader.resolve_ffmpeg_executable", lambda: None)
    assert voice_route._convert_to_wav_if_needed(wav_bytes, filename="rec.wav", content_type="audio/wav") == wav_bytes

    # Compressed WebM without ffmpeg must raise clear HTTP 415 diagnostic
    webm_magic = b"\x1a\x45\xdf\xa3" + b"\x00" * 32
    with pytest.raises(HTTPException) as exc_info:
        voice_route._convert_to_wav_if_needed(webm_magic, filename="voice.webm", content_type="audio/webm")
    assert exc_info.value.status_code == 415
    assert "ffmpeg" in str(exc_info.value.detail).lower()


def test_resolve_ffmpeg_executable_prefers_local_bin(tmp_path: Path, monkeypatch):
    local_bin = tmp_path / "bin"
    local_bin.mkdir(parents=True)
    local_ff = local_bin / "ffmpeg.exe"
    local_ff.write_bytes(b"MZ" + b"\x00" * 64)

    monkeypatch.setattr("services.ffmpeg_downloader.config.LOCAL_BIN_DIR", local_bin, raising=False)
    monkeypatch.setattr("services.ffmpeg_downloader.shutil.which", lambda _: r"C:\Windows\System32\ffmpeg.exe")

    resolved = resolve_ffmpeg_executable(base_dir=tmp_path)
    assert resolved == local_ff.resolve()


def test_download_file_with_resume_preserves_part_and_resumes_206(tmp_path: Path, monkeypatch):
    dest = tmp_path / "model.bin"
    part = tmp_path / "model.bin.part"
    full_payload = b"0123456789ABCDEF" * 128  # 2048 bytes

    # 1. First attempt drops mid-stream -> .part must be preserved
    class _DropResp:
        status_code = 200
        headers = {"Content-Length": str(len(full_payload))}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_content(self, chunk_size=131072):
            yield full_payload[:512]
            raise ConnectionError("network drop")

    monkeypatch.setattr("services.ffmpeg_downloader.requests.get", lambda *a, **kw: _DropResp())
    with pytest.raises(RuntimeError):
        download_file_with_resume("https://example.invalid/model.bin", dest, max_retries=1)

    assert not dest.exists()
    assert part.is_file() and part.stat().st_size == 512

    # 2. Second attempt sends Range: bytes=512- and resumes via 206 Partial Content
    seen_ranges = []

    class _ResumeResp:
        status_code = 206
        headers = {"Content-Length": str(len(full_payload) - 512)}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_content(self, chunk_size=131072):
            yield full_payload[512:]

    def _fake_get(url, headers=None, **kw):
        seen_ranges.append((headers or {}).get("Range"))
        return _ResumeResp()

    monkeypatch.setattr("services.ffmpeg_downloader.requests.get", _fake_get)
    out = download_file_with_resume(
        "https://example.invalid/model.bin",
        dest,
        max_retries=1,
        validate_fn=lambda p: p.stat().st_size == len(full_payload),
    )
    assert seen_ranges == ["bytes=512-"]
    assert out == dest
    assert dest.read_bytes() == full_payload
    assert not part.exists()


def test_download_voice_models_cli_flags(tmp_path: Path, monkeypatch):
    voice_dir = tmp_path / "models" / "voice"
    # --skip-voice exits 0 without touching disk/network
    assert download_voice_models.main(["--skip-voice", "--target-dir", str(voice_dir)]) == 0

    # NEONROUTE_SKIP_VOICE=1 exits 0
    monkeypatch.setenv("NEONROUTE_SKIP_VOICE", "1")
    assert download_voice_models.main(["--target-dir", str(voice_dir)]) == 0
    monkeypatch.delenv("NEONROUTE_SKIP_VOICE", raising=False)

    # --offline does not make network calls even when weights are missing
    monkeypatch.setattr(
        "services.ffmpeg_downloader.requests.get",
        lambda *a, **kw: pytest.fail("Network call forbidden in --offline mode"),
    )
    assert download_voice_models.main(["--offline", "--target-dir", str(voice_dir)]) == 0

    # --if-missing succeeds when weights already exist locally
    voice_dir.mkdir(parents=True, exist_ok=True)
    (voice_dir / "silero_v5_ru.pt").write_bytes(b"\x00" * 2048)
    (voice_dir / "faster-whisper" / "base").mkdir(parents=True, exist_ok=True)
    (voice_dir / "faster-whisper" / "base" / "model.bin").write_bytes(b"\x00" * 128)
    assert download_voice_models.main(["--if-missing", "--target-dir", str(voice_dir)]) == 0


def test_install_bat_voice_safeguards():
    install_text = Path("install.bat").read_text(encoding="utf-8")
    setup_env_text = Path("scripts/setup_environment.py").read_text(encoding="utf-8")
    assert "NEONROUTE_SKIP_VOICE" in install_text
    assert "--skip-voice" in install_text
    assert "scripts\\setup_environment.py --step voice" in install_text
    assert "https://download.pytorch.org/whl/cpu" in setup_env_text
    assert "requirements-voice.txt" in setup_env_text
    assert "download_voice_models.py" in setup_env_text
    # Ensure IS_EMBEDDED checks voice modules before setting SKIP_PIP=1
    assert "onnxruntime, faster_whisper, sounddevice, scipy" in install_text
    assert "scipy" in Path("requirements-voice.txt").read_text(encoding="utf-8")
    # Ensure pip self-upgrade is skipped when pip --version already succeeds
    assert "-m pip --version" in install_text


def test_integrity_exclusions_and_build_release_ast_audit():
    assert is_path_in_integrity_perimeter("models/voice/silero_v5_ru.pt") is False
    assert is_path_in_integrity_perimeter("data/cache/tts/abcdef1234567890.wav") is False
    assert is_path_in_integrity_perimeter("config.json") is False
    assert is_path_in_integrity_perimeter("data/memory.db") is False

    ok, missing_errors, _opt = build_release.audit_ast_dependencies(Path("."))
    assert ok, f"AST dependency audit failed: {missing_errors}"


def test_environment_doctor_voice_check_and_external_mobile_guard(monkeypatch):
    # Simulate missing onnxruntime
    orig_find_spec = __import__("importlib.util").util.find_spec

    def _fake_find_spec(name, *a, **kw):
        if name == "onnxruntime":
            return None
        return orig_find_spec(name, *a, **kw)

    monkeypatch.setattr("services.environment_doctor.importlib.util.find_spec", _fake_find_spec)
    missing = EnvironmentDoctor.check_missing_voice()
    assert any(m["key"] == "onnxruntime" for m in missing)

    from ui.dialogs.updates_dialog import UpdatesDialog

    monkeypatch.setattr("mobile_server.api.is_mobile_server_running", lambda: False)
    monkeypatch.setattr("mobile_server.api._is_port_listening", lambda port: True)
    assert UpdatesDialog._is_external_mobile_server_active() is True


def test_audio_playback_coordinator_stops_previous_player():
    from ui.components.audio_player import AudioPlaybackCoordinator

    coord = AudioPlaybackCoordinator()
    p1 = MagicMock()
    p2 = MagicMock()

    coord.notify_playing(p1)
    assert coord.is_playing is True
    coord.notify_playing(p2)
    p1.player.stop.assert_called_once()
    assert coord.is_playing is True
    coord.interrupt_all()
    p2.player.stop.assert_called_once()
    assert coord.is_playing is False


def test_mobile_chat_stream_request_id_replay_no_duplicate_llm(monkeypatch):
    from mobile_server.api import app

    coord = VoiceSessionCoordinator.get_instance()
    coord.register_request("dup-req-42", "sess_dup", "mobile")
    coord.mark_request_completed(
        "dup-req-42",
        message_id="m42",
        text="Кэшированный ответ",
        audio_url="/media/audio/deadbeef12345678",
    )

    # Ensure stream_chat_sse is never called for a completed duplicate request_id
    monkeypatch.setattr(
        "mobile_server.routes.chat.stream_chat_sse",
        lambda *a, **kw: pytest.fail("Duplicate LLM/TTS stream must not be started"),
    )

    client = TestClient(app)
    r = client.post(
        "/api/chat/stream",
        json={
            "session_id": "sess_dup",
            "text": "Привет",
            "mode": "assistant",
            "client_source": "mobile",
            "request_id": "dup-req-42",
            "voice_mode": True,
        },
    )
    assert r.status_code == 200
    assert "Кэшированный ответ" in r.text
    assert "tts_ready" in r.text
    assert "/media/audio/deadbeef12345678" in r.text

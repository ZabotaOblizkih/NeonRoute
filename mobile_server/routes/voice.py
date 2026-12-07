"""
Voice routes for Mobile Gateway:
- POST /api/voice/transcribe : CPU ASR (GigaAM / faster-whisper) via VoiceWorker
- POST /api/voice/abort      : Instant barge-in / TTS cancellation without aborting LLM
- GET  /api/voice/status     : Local CPU TTS + ASR readiness
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request

from mobile_server.schemas import VoiceAbortRequest, VoiceTranscribeResponse
from services.stt_service import ASRDependencyError, ASREngine, ASRModelMissingError
from services.tts_service import TTSService
from services.voice_session_coordinator import VoiceSessionCoordinator
from services.voice_worker import get_voice_worker

logger = logging.getLogger("NeonRoute.MobileServer.Voice")
router = APIRouter()

_asr_engine: Optional[ASREngine] = None
_tts_service: Optional[TTSService] = None


def get_mobile_asr_engine() -> ASREngine:
    global _asr_engine
    if _asr_engine is None:
        _asr_engine = ASREngine()
    return _asr_engine


def get_mobile_tts_service() -> TTSService:
    global _tts_service
    if _tts_service is None:
        _tts_service = TTSService()
    return _tts_service


def _is_compressed_audio(raw_bytes: bytes, filename: str = "", content_type: str = "") -> bool:
    """Detects compressed audio containers (WebM/OGG/Opus/MP3/MP4) vs WAV/raw PCM."""
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
        return False
    if raw_bytes[:4] in (b"\x1a\x45\xdf\xa3", b"OggS") or raw_bytes[:3] == b"ID3" or raw_bytes[4:8] == b"ftyp":
        return True
    lower_name = (filename or "").lower()
    lower_ct = (content_type or "").lower()
    if lower_name.endswith(".wav") or "audio/wav" in lower_ct or "audio/pcm" in lower_ct or "audio/l16" in lower_ct:
        return False
    return (
        lower_name.endswith((".webm", ".ogg", ".opus", ".m4a", ".mp3"))
        or any(k in lower_ct for k in ("webm", "ogg", "opus", "mp4", "mpeg"))
    )


def _convert_to_wav_if_needed(raw_bytes: bytes, filename: str = "", content_type: str = "") -> bytes:
    """
    Passes standard WAV and raw 16kHz PCM directly to ASREngine without invoking ffmpeg.
    Uses local-first resolve_ffmpeg_executable() only for compressed containers (WebM/OGG/MP3/MP4).
    """
    if not _is_compressed_audio(raw_bytes, filename=filename, content_type=content_type):
        return raw_bytes

    from services.ffmpeg_downloader import resolve_ffmpeg_executable
    ffmpeg_path = resolve_ffmpeg_executable()
    if ffmpeg_path is None:
        raise HTTPException(
            status_code=415,
            detail=(
                "Сжатый формат аудио требует ffmpeg.exe (положите в bin/ffmpeg.exe или "
                "отправьте WAV/PCM 16kHz)."
            ),
        )

    with tempfile.TemporaryDirectory(prefix="nr_asr_") as tmp_dir:
        src = Path(tmp_dir) / (Path(filename).name if filename else "input.webm")
        dst = Path(tmp_dir) / "output.wav"
        src.write_bytes(raw_bytes)
        proc = subprocess.run(
            [str(ffmpeg_path), "-y", "-i", str(src), "-ac", "1", "-ar", "16000", "-f", "wav", str(dst)],
            capture_output=True,
            timeout=15,
        )
        if proc.returncode != 0 or not dst.is_file():
            raise HTTPException(status_code=400, detail="Не удалось декодировать аудиопоток через ffmpeg.")
        return dst.read_bytes()


@router.get("/status")
async def voice_status():
    tts_ok, tts_msg = await asyncio.to_thread(get_mobile_tts_service().check_health)
    asr_ok, asr_msg = await asyncio.to_thread(get_mobile_asr_engine().check_health)
    return {
        "tts": {"ready": tts_ok, "status": tts_msg},
        "asr": {"ready": asr_ok, "status": asr_msg},
    }


@router.post("/abort")
async def abort_voice_output(req: Optional[VoiceAbortRequest] = None):
    """
    Immediately aborts active CPU TTS playback/synthesis (barge-in)
    without calling LMStudioClient.abort() or cancelling LLM/Forge generation.
    """
    coordinator = VoiceSessionCoordinator.get_instance()
    if req and req.session_id:
        epoch = await asyncio.to_thread(
            coordinator.interrupt_session,
            req.session_id,
            f"mobile_abort:{req.client_source}",
        )
    else:
        epoch = await asyncio.to_thread(get_voice_worker().bump_epoch)

    return {"success": True, "generation_epoch": epoch}


@router.post("/transcribe", response_model=VoiceTranscribeResponse)
async def transcribe_voice(
    request: Request,
    sample_rate: int = 16000,
    filename: str = "",
) -> VoiceTranscribeResponse:
    """
    Accepts raw WAV/PCM/WebM audio bytes from mobile client (zero python-multipart dependency)
    and transcribes it on CPU via VoiceWorker + ASREngine.
    """
    raw_bytes = await request.body()
    fname = filename or request.headers.get("x-audio-filename", "")
    ctype = request.headers.get("content-type", "")

    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Пустой аудиобуфер.")

    audio_payload = await asyncio.to_thread(_convert_to_wav_if_needed, raw_bytes, fname, ctype)
    engine = get_mobile_asr_engine()

    def _run_asr():
        handle = get_voice_worker().submit_asr(
            engine.transcribe_pcm,
            args=(audio_payload,),
            kwargs={"sample_rate": int(sample_rate)},
        )
        return handle.future.result(timeout=60.0)

    try:
        text = await asyncio.to_thread(_run_asr)
    except (ASRModelMissingError, ASRDependencyError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except InterruptedError as exc:
        raise HTTPException(status_code=499, detail=str(exc)) from exc

    return VoiceTranscribeResponse(text=text or "", backend=engine.active_backend)

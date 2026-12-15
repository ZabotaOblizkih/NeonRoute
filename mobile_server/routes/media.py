"""
Media serving routes: avatars and generated images with ETag support.
"""

import hashlib
import re
from pathlib import Path
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

import config
from config import (
    CHARACTERS_DIR, OUTPUTS_DIR, ASSETS_DIR, DATA_DIR, AVATARS_DIR,
    DEFAULT_ASSISTANT_AVATAR, DEFAULT_ENGINEER_AVATAR, DEFAULT_ROLEPLAY_AVATAR
)
from services.mode_coordinator import AppMode
from services.session_manager import SessionManager
from services.user_profile_manager import UserProfileManager

router = APIRouter()


def _generate_fallback_svg(title: str = "NR", color: str = "#00e5ff", bg: str = "#121422") -> str:
    """Generates an aesthetic SVG avatar fallback."""
    initials = "".join([part[0] for part in title.split() if part])[:2].upper() or "NR"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100">
  <defs>
    <radialGradient id="avatarGlow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="{color}" stop-opacity="0.35"/>
      <stop offset="100%" stop-color="{bg}" stop-opacity="1"/>
    </radialGradient>
  </defs>
  <rect width="100" height="100" rx="50" fill="url(#avatarGlow)" stroke="{color}" stroke-width="3" stroke-opacity="0.6"/>
  <text x="50" y="58" font-family="-apple-system, BlinkMacSystemFont, sans-serif" font-size="34" font-weight="700" fill="{color}" text-anchor="middle" dominant-baseline="middle">{initials}</text>
</svg>"""


def _svg_response(request: Request, title: str, color: str) -> Response:
    svg_data = _generate_fallback_svg(title, color=color)
    etag = f'"{hashlib.sha256(svg_data.encode("utf-8")).hexdigest()[:16]}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "public, max-age=3600"})
    return Response(
        content=svg_data,
        media_type="image/svg+xml",
        headers={"ETag": etag, "Cache-Control": "public, max-age=3600"},
    )


def _file_response(request: Request, path: Path) -> Response:
    try:
        stat = path.stat()
        etag = f'"{hashlib.sha256(f"{stat.st_mtime}_{stat.st_size}".encode()).hexdigest()[:16]}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "public, max-age=3600"})
        return FileResponse(str(path), headers={"ETag": etag, "Cache-Control": "public, max-age=3600"})
    except OSError:
        return FileResponse(str(path))


@router.get("/avatar/{session_id}")
async def get_session_avatar(session_id: str, request: Request):
    """
    Returns the avatar image for a given chat session.
    Safe fallbacks to character avatar, Elaria avatar, or mode-styled SVG.
    """
    char_name = "Элария"
    data = SessionManager.load_session(session_id)

    if isinstance(data, dict):
        mode = AppMode.from_session(data)

        if mode == AppMode.ROLEPLAY:
            char_data = data.get("character_data") or {}
            char_name = char_data.get("name") or "Персонаж"
            cid = data.get("character_id") or char_data.get("id")
            avatar_path = SessionManager.resolve_character_avatar_path(character_id=cid, char_data=char_data)
            if avatar_path:
                return _file_response(request, Path(avatar_path))
            if DEFAULT_ROLEPLAY_AVATAR.exists():
                return _file_response(request, DEFAULT_ROLEPLAY_AVATAR)
            return _svg_response(request, char_name, color="#ff007f")

        if mode == AppMode.ENGINEER:
            asst_av = data.get("assistant_avatar_path")
            if asst_av and Path(asst_av).exists():
                return _file_response(request, Path(asst_av))
            for cand in (DEFAULT_ENGINEER_AVATAR, ASSETS_DIR / "elaria_engineer.png", ASSETS_DIR / "elaria_avatar.png", CHARACTERS_DIR / "elaria.png"):
                if cand and cand.exists():
                    return _file_response(request, cand)
            return _svg_response(request, "ENG", color="#ff9100")

        asst_av = data.get("assistant_avatar_path")
        if asst_av and Path(asst_av).exists():
            return _file_response(request, Path(asst_av))
        for cand in (DEFAULT_ASSISTANT_AVATAR, ASSETS_DIR / "elaria_avatar.png", CHARACTERS_DIR / "elaria.png"):
            if cand and cand.exists():
                return _file_response(request, cand)
        return _svg_response(request, "EL", color="#00e5ff")

    return _svg_response(request, char_name, color="#00e5ff")


@router.get("/character-avatar/{character_id}")
async def get_character_avatar(character_id: str, request: Request):
    """
    Returns the avatar image for a character by card ID or filename stem.
    """
    cid = character_id.strip()
    avatar_path = SessionManager.resolve_character_avatar_path(character_id=cid)
    if avatar_path:
        return _file_response(request, Path(avatar_path))
    return _svg_response(request, cid, color="#ff007f")


@router.get("/user-avatar/{target}")
async def get_user_profile_avatar(target: str, request: Request):
    """
    Returns the avatar image for assistant_user ('assistant') or an RP persona ID.
    """
    clean_target = target.strip()
    profiles = UserProfileManager.load_user_profiles()
    raw_path = None
    label = "U"

    if clean_target == "assistant":
        asst = profiles.get("assistant_user") or {}
        raw_path = asst.get("avatar_path")
        label = str(asst.get("name") or "User")
    else:
        personas = (profiles.get("rp_settings") or {}).get("personas") or {}
        pdata = personas.get(clean_target) or {}
        raw_path = pdata.get("avatar_path")
        label = str(pdata.get("name") or clean_target)

    if raw_path:
        cand = Path(str(raw_path)).resolve()
        allowed_roots = (CHARACTERS_DIR.resolve(), DATA_DIR.resolve(), AVATARS_DIR.resolve())
        if cand.exists() and cand.is_file() and any(root in cand.parents for root in allowed_roots):
            return _file_response(request, cand)

    color = "#00e5ff" if clean_target == "assistant" else "#f472b6"
    return _svg_response(request, label, color=color)


@router.get("/image")
async def get_image_file(path: str = Query(..., description="Absolute path to generated image")):
    """
    Safely serves generated images within OUTPUTS_DIR or CHARACTERS_DIR.
    """
    try:
        target = Path(path).resolve()
        outputs_res = OUTPUTS_DIR.resolve()
        chars_res = CHARACTERS_DIR.resolve()

        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="Image file not found")

        if not (outputs_res in target.parents or chars_res in target.parents):
            raise HTTPException(status_code=403, detail="Access outside media directory is denied")

        return FileResponse(target)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


_RE_AUDIO_KEY = re.compile(r"^[a-fA-F0-9]{16,64}$")


@router.get("/audio/{cache_key}")
async def get_cached_tts_audio(cache_key: str, request: Request):
    """
    Safely serves cached Silero TTS WAV files from data/cache/tts/ with ETag and HTTP Range support.
    """
    clean_key = cache_key[:-4] if cache_key.lower().endswith(".wav") else cache_key
    if not _RE_AUDIO_KEY.match(clean_key):
        raise HTTPException(status_code=400, detail="Invalid audio cache key")

    tts_cache_dir = Path(getattr(config, "TTS_CACHE_DIR", config.DATA_DIR / "cache" / "tts")).resolve()
    target = (tts_cache_dir / f"{clean_key}.wav").resolve()
    if tts_cache_dir not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="Audio file not found")

    stat = target.stat()
    file_size = stat.st_size
    etag = f'"{clean_key}_{file_size}"'
    base_headers = {
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "Cache-Control": "public, max-age=86400",
    }

    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=base_headers)

    range_header = request.headers.get("range")
    if range_header and range_header.startswith("bytes="):
        spec = range_header[6:].strip()
        if "," in spec:
            raise HTTPException(status_code=416, detail="Multiple ranges not supported")
        start_str, _, end_str = spec.partition("-")
        try:
            if start_str == "":
                suffix_len = int(end_str)
                start = max(0, file_size - suffix_len)
                end = file_size - 1
            else:
                start = int(start_str)
                end = int(end_str) if end_str else file_size - 1
        except ValueError as exc:
            raise HTTPException(status_code=416, detail="Invalid Range header") from exc

        if start < 0 or end >= file_size or start > end:
            raise HTTPException(
                status_code=416,
                detail="Requested Range Not Satisfiable",
                headers={"Content-Range": f"bytes */{file_size}"},
            )

        chunk_len = end - start + 1

        def _iter_range():
            with open(target, "rb") as f:
                f.seek(start)
                remaining = chunk_len
                while remaining > 0:
                    data = f.read(min(65536, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    yield data

        headers = {
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(chunk_len),
        }
        return StreamingResponse(_iter_range(), status_code=206, media_type="audio/wav", headers=headers)

    return FileResponse(str(target), media_type="audio/wav", headers=base_headers)

"""
Local FFmpeg Locator & Resumable Range Downloader for NeonRoute.
- Searches project/runtime directories first before falling back to shutil.which('ffmpeg').
- Supports resumable .part downloads with HTTP Range (206 Partial Content),
  preserving .part on network drop/cancel and validating archive/binary before atomic replace.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Callable, Optional, Tuple

import requests

import config

logger = logging.getLogger("NeonRoute.FFmpegDownloader")

DEFAULT_FFMPEG_WIN64_URL = os.environ.get(
    "NEONROUTE_FFMPEG_URL",
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
)


def resolve_ffmpeg_executable(base_dir: Optional[Path] = None) -> Optional[Path]:
    """
    Finds ffmpeg.exe locally in project/runtime directories first,
    then falls back to system PATH via shutil.which('ffmpeg').
    Never mutates system PATH.
    """
    root = Path(base_dir) if base_dir is not None else Path(config.BASE_DIR)
    bin_dir = Path(getattr(config, "LOCAL_BIN_DIR", root / "bin"))

    candidates = (
        bin_dir / "ffmpeg.exe",
        bin_dir / "ffmpeg" / "ffmpeg.exe",
        root / "runtime" / "ffmpeg" / "ffmpeg.exe",
        root / "runtime" / "ffmpeg" / "bin" / "ffmpeg.exe",
        root / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
    )
    for cand in candidates:
        try:
            if cand.is_file() and cand.stat().st_size > 0:
                return cand.resolve()
        except OSError:
            continue

    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        p = Path(sys_ffmpeg)
        if p.is_file():
            return p
    return None


def download_file_with_resume(
    url: str,
    dest_path: Path,
    *,
    max_retries: int = 3,
    timeout: float = 30.0,
    chunk_size: int = 131072,
    validate_fn: Optional[Callable[[Path], bool]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Path:
    """
    Downloads `url` into `dest_path` using a `.part` file with HTTP Range (206) resume.
    Preserves `.part` on interruption/network error so subsequent calls can resume.
    Atomically moves validated `.part` -> `dest_path`.
    """
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest.with_name(dest.name + ".part")

    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        if cancel_check and cancel_check():
            raise InterruptedError("Загрузка отменена пользователем (файл .part сохранён для докачки).")

        existing_bytes = part_path.stat().st_size if part_path.is_file() else 0
        headers = {"User-Agent": "NeonRoute-Downloader"}
        if existing_bytes > 0:
            headers["Range"] = f"bytes={existing_bytes}-"

        try:
            with requests.get(url, headers=headers, stream=True, timeout=timeout) as resp:
                status = resp.status_code
                if status == 416 and existing_bytes > 0:
                    # Range not satisfiable -> check if already complete or restart
                    if validate_fn is None or validate_fn(part_path):
                        os.replace(part_path, dest)
                        return dest
                    part_path.unlink(missing_ok=True)
                    existing_bytes = 0
                    continue

                if status not in (200, 206):
                    raise RuntimeError(f"HTTP {status} при загрузке {url}")

                is_resuming = (status == 206 and existing_bytes > 0)
                mode = "ab" if is_resuming else "wb"
                base_offset = existing_bytes if is_resuming else 0
                content_len = int(resp.headers.get("Content-Length") or 0)
                total_bytes = (base_offset + content_len) if content_len > 0 else 0
                downloaded = base_offset

                with open(part_path, mode) as f:
                    for chunk in resp.iter_content(chunk_size=chunk_size):
                        if cancel_check and cancel_check():
                            raise InterruptedError("Загрузка отменена пользователем (файл .part сохранён).")
                        if not chunk:
                            continue
                        f.write(chunk)
                        downloaded += len(chunk)
                        if progress_cb:
                            progress_cb(downloaded, total_bytes)

            if validate_fn is not None and not validate_fn(part_path):
                part_path.unlink(missing_ok=True)
                raise ValueError(f"Скачанный файл не прошёл проверку целостности: {part_path.name}")

            os.replace(part_path, dest)
            return dest

        except InterruptedError:
            raise
        except Exception as exc:
            last_err = exc
            logger.warning(f"[Downloader] Попытка {attempt}/{max_retries} для {dest.name} не удалась: {exc}")

    raise RuntimeError(f"Не удалось скачать {dest.name} после {max_retries} попыток: {last_err}")


def _extract_ffmpeg_from_zip(zip_path: Path, target_exe: Path) -> bool:
    if not zipfile.is_zipfile(zip_path):
        return False
    with zipfile.ZipFile(zip_path, "r") as zf:
        member = next(
            (name for name in zf.namelist() if name.lower().endswith("/ffmpeg.exe") or name.lower() == "ffmpeg.exe"),
            None,
        )
        if not member:
            return False
        target_exe.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="nr_ff_ext_") as tmp_dir:
            tmp_exe = Path(tmp_dir) / "ffmpeg.exe"
            with zf.open(member, "r") as src, open(tmp_exe, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if tmp_exe.stat().st_size < 1024:
                return False
            os.replace(tmp_exe, target_exe)
            return True


def download_ffmpeg_if_missing(
    target_dir: Optional[Path] = None,
    *,
    if_missing: bool = True,
    offline: bool = False,
    url: Optional[str] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Tuple[bool, str]:
    """
    Ensures portable ffmpeg.exe is present in bin/ (or returns existing local/PATH ffmpeg).
    Never raises on network errors when used in soft/on-demand mode.
    """
    if if_missing:
        existing = resolve_ffmpeg_executable()
        if existing is not None:
            return True, f"ffmpeg найден: {existing}"

    if offline:
        return False, "ffmpeg.exe не найден локально (офлайн-режим)."

    dest_dir = Path(target_dir) if target_dir is not None else Path(config.LOCAL_BIN_DIR)
    dest_exe = dest_dir / "ffmpeg.exe"
    zip_dest = dest_dir / "ffmpeg_portable.zip"
    dl_url = url or DEFAULT_FFMPEG_WIN64_URL

    try:
        download_file_with_resume(
            dl_url,
            zip_dest,
            validate_fn=zipfile.is_zipfile,
            cancel_check=cancel_check,
            progress_cb=progress_cb,
        )
        ok = _extract_ffmpeg_from_zip(zip_dest, dest_exe)
        zip_dest.unlink(missing_ok=True)
        if ok and dest_exe.is_file():
            return True, f"ffmpeg.exe установлен в {dest_exe}"
        return False, "В скачанном архиве не найден ffmpeg.exe."
    except Exception as exc:
        return False, str(exc)

"""
scripts/download_voice_models.py
================================
On-demand CLI downloader & verifier for NeonRoute CPU voice assets:
- Silero TTS v5 weights -> models/voice/silero_v5_ru.pt
- GigaAM / Faster-Whisper ASR presence check -> models/voice/
- Optional portable ffmpeg.exe -> bin/ffmpeg.exe (with Range/*.part resume)

Flags:
  --if-missing    Skip download if assets already exist locally
  --offline       Verify local models/voice/ only without any network requests
  --skip-voice    Skip voice asset download
  --with-ffmpeg   Also ensure portable ffmpeg.exe in bin/
  --target-dir    Custom voice models directory (default: models/voice/)
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Callable, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import config
from services.ffmpeg_downloader import download_ffmpeg_if_missing, download_file_with_resume

DEFAULT_SILERO_V5_URL = os.environ.get(
    "NEONROUTE_SILERO_V5_URL",
    "https://models.silero.ai/models/tts/ru/v5_ru.pt",
)
DEFAULT_WHISPER_REPO = os.environ.get(
    "NEONROUTE_WHISPER_REPO",
    "Systran/faster-whisper-base",
)


def is_silero_installed(voice_dir: Path) -> bool:
    for name in ("silero_v5_ru.pt", "v5_ru.pt", "model.pt"):
        p = voice_dir / name
        if p.is_file() and p.stat().st_size > 1024:
            return True
    return False


def is_asr_installed(voice_dir: Path) -> bool:
    giga_dir = voice_dir / "gigaam"
    if giga_dir.is_dir() and any(giga_dir.glob("*.onnx")):
        return True
    whisp_dir = voice_dir / "faster-whisper"
    if whisp_dir.is_dir() and ((whisp_dir / "model.bin").is_file() or any(whisp_dir.glob("*/model.bin"))):
        return True
    return False


def _validate_torch_package(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 102400


def _make_cli_progress(label: str) -> Callable[[int, int], None]:
    last_print = [0.0]
    start_t = [None]
    progress_file = os.environ.get("NEONROUTE_INSTALL_PROGRESS_FILE", "").strip()

    def _format_speed(bps: float) -> str:
        if bps >= 1024 * 1024:
            return f"{bps / (1024 * 1024):.1f} МБ/с"
        if bps >= 1024:
            return f"{bps / 1024:.0f} КБ/с"
        return f"{bps:.0f} Б/с"

    def _format_eta(seconds: float) -> str:
        sec = max(0, int(round(seconds)))
        mins, rem = divmod(sec, 60)
        hrs, mins = divmod(mins, 60)
        if hrs > 0:
            return f"{hrs}:{mins:02d}:{rem:02d}"
        return f"{mins}:{rem:02d}"

    def _cb(downloaded: int, total: int) -> None:
        now = time.monotonic()
        if start_t[0] is None and downloaded > 0:
            start_t[0] = now
        if total > 0 and downloaded < total and (now - last_print[0]) < 0.2:
            return
        last_print[0] = now

        speed_str = ""
        bps = 0.0
        if downloaded > 0 and start_t[0] is not None:
            elapsed = max(0.05, now - start_t[0])
            bps = downloaded / elapsed
            speed_str = _format_speed(bps)

        dl_mb = downloaded / (1024 * 1024)
        if total > 0:
            tot_mb = total / (1024 * 1024)
            pct = min(100.0, (downloaded / total) * 100.0)
            line = f"{label}: [{pct:5.1f}%] ({dl_mb:.1f} / {tot_mb:.1f} МБ)"
        else:
            line = f"{label}: {dl_mb:.1f} МБ"
        if speed_str:
            line += f" — {speed_str}"
            if total > 0 and bps > 0 and downloaded < total:
                line += f" • ост. {_format_eta((total - downloaded) / bps)}"

        if progress_file:
            try:
                Path(progress_file).write_text(line, encoding="utf-8")
            except Exception:
                pass
        print(f"\r  {line}   ", end="", flush=True)

    return _cb


def ensure_silero_v5(
    voice_dir: Path,
    *,
    if_missing: bool = True,
    offline: bool = False,
    url: str = DEFAULT_SILERO_V5_URL,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Tuple[bool, str]:
    voice_dir.mkdir(parents=True, exist_ok=True)
    if if_missing and is_silero_installed(voice_dir):
        return True, f"Silero TTS v5 уже установлен в {voice_dir}"
    if offline:
        return False, f"Silero TTS v5 не найден в {voice_dir} (офлайн-режим)."

    dest = voice_dir / "silero_v5_ru.pt"
    try:
        download_file_with_resume(
            url,
            dest,
            validate_fn=_validate_torch_package,
            progress_cb=progress_cb,
        )
        return True, f"Silero TTS v5 загружен в {dest}"
    except Exception as exc:
        return False, f"Не удалось загрузить Silero TTS v5 ({url}): {exc}"


def ensure_asr_model(
    voice_dir: Path,
    *,
    if_missing: bool = True,
    offline: bool = False,
    whisper_repo: str = DEFAULT_WHISPER_REPO,
) -> Tuple[bool, str]:
    voice_dir.mkdir(parents=True, exist_ok=True)
    if if_missing and is_asr_installed(voice_dir):
        return True, f"Локальные веса ASR найдены в {voice_dir}"
    if offline:
        return False, f"Локальные веса ASR не найдены в {voice_dir} (офлайн-режим)."

    target_dir = voice_dir / "faster-whisper" / "base"
    try:
        from huggingface_hub import snapshot_download
        target_dir.mkdir(parents=True, exist_ok=True)
        print(f"[INFO] Загрузка модели распознавания речи ({whisper_repo}) в {target_dir} ...")
        snapshot_download(
            repo_id=whisper_repo,
            local_dir=str(target_dir),
            local_dir_use_symlinks=False,
        )
        if is_asr_installed(voice_dir):
            return True, f"Модель ASR загружена в {target_dir}"
        return False, f"Не найдены веса model.bin после загрузки в {target_dir}"
    except Exception as exc:
        return False, f"Не удалось загрузить модель ASR ({whisper_repo}): {exc}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Загрузчик голосовых весов NeonRoute (CPU)")
    parser.add_argument("--if-missing", action="store_true", help="Пропустить загрузку, если веса уже есть")
    parser.add_argument("--offline", action="store_true", help="Только локальная проверка без сети")
    parser.add_argument("--skip-voice", action="store_true", help="Пропустить загрузку голосового контура")
    parser.add_argument("--with-ffmpeg", action="store_true", help="Проверить/скачать портативный ffmpeg.exe")
    parser.add_argument("--target-dir", type=str, default=None, help="Путь к папке моделей (по умолчанию models/voice/)")
    args = parser.parse_args(argv)

    if args.skip_voice or os.environ.get("NEONROUTE_SKIP_VOICE") == "1":
        print("[INFO] Загрузка голосового контура пропущена (--skip-voice / NEONROUTE_SKIP_VOICE=1).")
        return 0

    voice_dir = Path(args.target_dir).resolve() if args.target_dir else Path(
        getattr(config, "VOICE_MODELS_DIR", config.LOCAL_MODELS_DIR / "voice")
    )

    silero_cb = None if args.offline else _make_cli_progress("Silero TTS v5")
    if not args.offline and not (args.if_missing and is_silero_installed(voice_dir)):
        print("[INFO] Загрузка Silero TTS v5 в models/voice/ ...")
    silero_ok, silero_msg = ensure_silero_v5(
        voice_dir,
        if_missing=args.if_missing,
        offline=args.offline,
        progress_cb=silero_cb,
    )
    if silero_cb is not None and not (args.if_missing and "уже установлен" in silero_msg):
        print()
    print(f"[{'OK' if silero_ok else 'WARNING'}] {silero_msg}")

    asr_ok, asr_msg = ensure_asr_model(
        voice_dir,
        if_missing=args.if_missing,
        offline=args.offline,
    )
    print(f"[{'OK' if asr_ok else 'WARNING'}] {asr_msg}")

    ff_ok = True
    if args.with_ffmpeg:
        ff_cb = None if args.offline else _make_cli_progress("FFmpeg")
        if not args.offline:
            print("[INFO] Проверка/загрузка портативного ffmpeg.exe ...")
        ff_ok, ff_msg = download_ffmpeg_if_missing(
            if_missing=args.if_missing,
            offline=args.offline,
            progress_cb=ff_cb,
        )
        if ff_cb is not None and "найден:" not in ff_msg:
            print()
        print(f"[{'OK' if ff_ok else 'WARNING'}] {ff_msg}")

    if not args.offline and (not silero_ok or not asr_ok or (args.with_ffmpeg and not ff_ok)):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""
scripts/download_llama_server.py
================================
CLI утилита для автоматической или ручной загрузки llama-server.exe в папку bin/.
Поддерживает флаги:
  --if-missing    Ничего не делать, если bin/llama-server.exe уже установлен
  --vendor        Принудительный выбор типа сборки (nvidia / amd / intel / cpu)
  --target-dir    Пользовательский путь назначения (по умолчанию bin/)
  --skip-llama    Принудительный пропуск скачивания
"""

import argparse
import os
import sys
import time
from pathlib import Path

# Корень проекта
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import config
from services.llama_downloader import (
    is_llama_server_installed,
    download_and_extract_llama_server,
    resolve_required_build,
)


def main():
    parser = argparse.ArgumentParser(description="Автозагрузчик llama-server для NeonRoute")
    parser.add_argument("--if-missing", action="store_true", help="Пропустить, если llama-server уже установлен")
    parser.add_argument("--vendor", type=str, default=None, help="Принудительный вендор (nvidia, amd, intel, cpu)")
    parser.add_argument("--target-dir", type=str, default=None, help="Целевая директория (по умолчанию bin/)")
    parser.add_argument("--skip-llama", action="store_true", help="Пропустить скачивание")
    args = parser.parse_args()

    # Проверка переменной окружения или флага пропуска
    if args.skip_llama or os.environ.get("NEONROUTE_SKIP_LLAMA") == "1":
        print("[INFO] Скачивание llama-server пропущено по запросу пользователя (--skip-llama / NEONROUTE_SKIP_LLAMA=1).")
        sys.exit(0)

    target_path = Path(args.target_dir).resolve() if args.target_dir else config.LOCAL_BIN_DIR

    if args.if_missing and is_llama_server_installed(target_path):
        print(f"[OK] llama-server.exe уже установлен в {target_path}, скачивание не требуется.")
        sys.exit(0)

    build_type = resolve_required_build(args.vendor)
    print("=======================================================")
    print("        NeonRoute - Загрузчик движка llama-server")
    print("=======================================================")
    print(f"  Целевая папка : {target_path}")
    print(f"  Тип сборки    : {build_type.upper()}")
    print("  Поиск релизов на GitHub ggml-org/llama.cpp ...")

    progress_file = os.environ.get("NEONROUTE_INSTALL_PROGRESS_FILE", "").strip()
    dl_state = {"t0": None, "last_t": 0.0, "last_cur": 0}

    def _write_progress_file(text: str) -> None:
        if not progress_file:
            return
        try:
            Path(progress_file).write_text(text, encoding="utf-8")
        except Exception:
            pass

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

    def _progress(msg, cur, tot):
        now = time.monotonic()
        if dl_state["t0"] is None and cur > 0:
            dl_state["t0"] = now
            dl_state["last_t"] = now
            dl_state["last_cur"] = cur

        speed_str = ""
        bps = 0.0
        if cur > 0 and dl_state["t0"] is not None:
            elapsed = max(0.05, now - dl_state["t0"])
            bps = cur / elapsed
            speed_str = _format_speed(bps)

        if tot > 0:
            pct = (cur / tot) * 100
            line = f"{msg} [{pct:.1f}%] ({cur / (1024*1024):.1f}/{tot / (1024*1024):.1f} МБ)"
            if speed_str:
                line += f" — {speed_str}"
                if bps > 0 and cur < tot:
                    line += f" • ост. {_format_eta((tot - cur) / bps)}"
            if cur >= tot or (now - dl_state["last_t"]) >= 0.2:
                dl_state["last_t"] = now
                _write_progress_file(line)
            print(f"\r  {line}   ", end="", flush=True)
        else:
            if (now - dl_state["last_t"]) >= 0.2:
                dl_state["last_t"] = now
                _write_progress_file(f"{msg} ({speed_str})" if speed_str else str(msg))
            print(f"\r  {msg}", end="", flush=True)

    success, info = download_and_extract_llama_server(
        target_dir=target_path,
        vendor=args.vendor,
        progress_callback=_progress
    )
    print()

    if success:
        print(f"[SUCCESS] {info}")
        sys.exit(0)
    else:
        if args.if_missing:
            print(f"[WARNING] Не удалось автоматически загрузить llama-server: {info}")
            print("[INFO] Вы можете загрузить его позже в меню: Параметры и настройки -> Движок LLM.")
            sys.exit(1)
        else:
            print(f"[ERROR] Ошибка загрузки llama-server: {info}", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()

"""
scripts/apply_staged_update.py
==============================
Внешний автономный скрипт применения staged-обновления или отката к предыдущей версии
после полного завершения процесса NeonRoute (исключает WinError 32 и рассинхрон sys.modules).
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import subprocess
import sys
import time
from pathlib import Path


def _wait_for_pid_exit(pid: int, timeout_sec: float = 20.0) -> None:
    """Ожидает полного завершения процесса pid до timeout_sec секунд."""
    if pid <= 0:
        return
    if os.name == "nt":
        SYNCHRONIZE = 0x00100000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if handle:
            try:
                kernel32.WaitForSingleObject(handle, int(timeout_sec * 1000))
            finally:
                kernel32.CloseHandle(handle)
        time.sleep(0.35)
        return

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
            time.sleep(0.2)
        except OSError:
            break


def _setup_logger(base_dir: Path) -> logging.Logger:
    logs_dir = base_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "updater.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    fmt = logging.Formatter("[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s")

    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setFormatter(fmt)
    root_logger.addHandler(fh)
    return logging.getLogger("NeonRoute.ExternalUpdater")


def _relaunch_app(base_dir: Path, python_exe: str, entry_script: str, logger: logging.Logger) -> None:
    if not python_exe or not entry_script:
        return
    entry_path = Path(entry_script)
    if not entry_path.is_file():
        logger.warning(f"Точка входа для перезапуска не найдена: {entry_path}")
        return

    cmd = [python_exe, str(entry_path)]
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    try:
        subprocess.Popen(
            cmd,
            cwd=str(base_dir),
            close_fds=True,
            creationflags=creationflags,
        )
        logger.info(f"NeonRoute перезапущен: {cmd}")
    except Exception as e:
        logger.error(f"Не удалось перезапустить NeonRoute: {e}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NeonRoute external staged updater")
    parser.add_argument("--base-dir", required=True, help="Путь к корню NeonRoute")
    parser.add_argument("--mode", choices=("update", "rollback"), required=True)
    parser.add_argument("--wait-pid", type=int, default=0, help="PID процесса NeonRoute для ожидания")
    parser.add_argument("--relaunch-exe", default="", help="Интерпретатор Python для перезапуска")
    parser.add_argument("--relaunch-script", default="", help="Путь к main.py для перезапуска")
    args = parser.parse_args(argv)

    base_dir = Path(args.base_dir).resolve()
    logger = _setup_logger(base_dir)
    logger.info(f"Запуск внешнего апдейтера: mode={args.mode}, wait_pid={args.wait_pid}, base={base_dir}")

    if args.wait_pid > 0:
        _wait_for_pid_exit(args.wait_pid)

    if str(base_dir) not in sys.path:
        sys.path.insert(0, str(base_dir))

    from services.integrity_service import apply_staged_update, rollback_to_previous_version

    if args.mode == "update":
        res = apply_staged_update(base_dir)
    else:
        res = rollback_to_previous_version(base_dir)

    if res.rolled_back or res.locked_files or res.errors or res.missing_in_archive:
        logger.error(
            f"Операция {args.mode} завершилась с проблемами: "
            f"rolled_back={res.rolled_back}, locked={res.locked_files}, "
            f"errors={res.errors}, missing={res.missing_in_archive}"
        )
        _relaunch_app(base_dir, args.relaunch_exe, args.relaunch_script, logger)
        return 1

    logger.info(f"Операция {args.mode} успешно выполнена ({len(res.applied_files)} файлов).")
    _relaunch_app(base_dir, args.relaunch_exe, args.relaunch_script, logger)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

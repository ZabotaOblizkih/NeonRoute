"""
scripts/download_dsh.py
=======================
CLI-утилита для установки автономного CLI DeepSeek Harness (@deepseek-ai/dsh) в bin/dsh.
Поддерживает флаги:
  --if-missing    Ничего не делать, если CLI (lib/bin.js) уже установлен
  --target-dir    Пользовательский путь назначения (по умолчанию bin/dsh)
  --version       Версия или тег npm-пакета (по умолчанию 0.3.0-rc.3)
  --skip-dsh      Принудительный пропуск установки
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import config

DEFAULT_DSH_PACKAGE = "@deepseek-ai/dsh"
DEFAULT_DSH_VERSION = "0.3.0-rc.3"


def find_dsh_cli_entrypoint(target_dir: Path) -> Optional[Path]:
    for candidate in (
        target_dir / "lib" / "bin.js",
        target_dir / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js",
    ):
        if candidate.is_file():
            return candidate
    return None


def find_node_and_npm() -> Tuple[Optional[str], Optional[str]]:
    node_exe = shutil.which("node")
    npm_exe = shutil.which("npm.cmd") or shutil.which("npm")
    return node_exe, npm_exe


def is_dsh_installed(target_dir: Path) -> bool:
    return find_dsh_cli_entrypoint(target_dir) is not None


def _write_install_progress(text: str) -> None:
    progress_file = os.environ.get("NEONROUTE_INSTALL_PROGRESS_FILE", "").strip()
    if not progress_file:
        return
    try:
        p = Path(progress_file)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text.strip() + "\n", encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


from services.dsh_agent_runtime import cleanup_incomplete_dsh_install


def install_dsh(
    target_dir: Path,
    version: str = DEFAULT_DSH_VERSION,
) -> Tuple[bool, str]:
    node_exe, npm_exe = find_node_and_npm()
    if not node_exe or not npm_exe:
        missing = []
        if not node_exe:
            missing.append("node")
        if not npm_exe:
            missing.append("npm")
        msg = (
            f"Не найден(ы) в PATH: {', '.join(missing)}. "
            "Установите Node.js 24+ (https://nodejs.org/) или задайте DSH_NODE_EXECUTABLE."
        )
        _write_install_progress(f"Ошибка: {msg}")
        return False, msg

    target_dir.mkdir(parents=True, exist_ok=True)
    # Если прошлая установка прервалась и оставила битый node_modules без lib/bin.js —
    # очищаем его перед повтором (скачанные пакеты остаются в кэше npm).
    if (target_dir / "node_modules").exists() and find_dsh_cli_entrypoint(target_dir) is None:
        _write_install_progress("Очистка незавершённой установки перед повтором...")
        cleanup_incomplete_dsh_install(target_dir, keep_cache=True)

    pkg_json = target_dir / "package.json"
    if not pkg_json.is_file():
        pkg_json.write_text(
            json.dumps({"name": "neonroute-dsh", "private": True}, indent=2) + "\n",
            encoding="utf-8",
        )

    pkg_spec = f"{DEFAULT_DSH_PACKAGE}@{version}"
    _write_install_progress(f"Установка {pkg_spec} через npm...")
    cmd = [
        npm_exe,
        "install",
        pkg_spec,
        "--no-audit",
        "--no-fund",
        "--prefer-offline",
        "--fetch-retries=3",
        "--fetch-retry-mintimeout=5000",
        "--fetch-retry-maxtimeout=30000",
        "--prefix",
        str(target_dir),
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    proc = subprocess.run(
        cmd,
        cwd=str(target_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
    )
    if proc.returncode != 0:
        cleanup_incomplete_dsh_install(target_dir, keep_cache=True)
        detail = (proc.stderr or proc.stdout or "").strip()
        tail = "\n".join(detail.splitlines()[-10:]) if detail else "нет вывода npm"
        _write_install_progress(f"Ошибка npm install (код {proc.returncode})")
        return False, f"npm install {pkg_spec} завершился с кодом {proc.returncode}:\n{tail}"

    cli_entry = find_dsh_cli_entrypoint(target_dir)
    if cli_entry is None:
        cleanup_incomplete_dsh_install(target_dir, keep_cache=True)
        return False, f"Пакет установлен, но точка входа lib/bin.js не найдена в {target_dir}."

    _write_install_progress("Проверка версии @deepseek-ai/dsh...")
    ver_proc = subprocess.run(
        [node_exe, str(cli_entry), "--version"],
        cwd=str(target_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=creationflags,
    )
    if ver_proc.returncode != 0:
        cleanup_incomplete_dsh_install(target_dir, keep_cache=True)
        detail = (ver_proc.stderr or ver_proc.stdout or "").strip()[:300]
        return False, f"Установленный CLI не прошёл проверку --version (код {ver_proc.returncode}): {detail}"

    detected = (ver_proc.stdout or "").strip().splitlines()[-1].strip() if ver_proc.stdout else version
    _write_install_progress(f"Готово: @deepseek-ai/dsh {detected}")
    return True, f"@deepseek-ai/dsh {detected} установлен ({cli_entry})"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Установщик @deepseek-ai/dsh для NeonRoute")
    parser.add_argument("--if-missing", action="store_true", help="Пропустить, если CLI уже установлен")
    parser.add_argument("--target-dir", type=str, default=None, help="Целевая директория (по умолчанию bin/dsh)")
    parser.add_argument("--version", type=str, default=DEFAULT_DSH_VERSION, help="Версия или тег npm (по умолчанию 0.3.0-rc.3)")
    parser.add_argument("--skip-dsh", action="store_true", help="Принудительно пропустить установку")
    args = parser.parse_args(argv)

    if args.skip_dsh or os.environ.get("NEONROUTE_SKIP_DSH") == "1":
        print("[INFO] Установка @deepseek-ai/dsh пропущена (--skip-dsh / NEONROUTE_SKIP_DSH=1).")
        return 0

    default_dir = Path(config.LOCAL_BIN_DIR) / "dsh"
    target_path = Path(args.target_dir).resolve() if args.target_dir else default_dir

    if args.if_missing and is_dsh_installed(target_path):
        entry = find_dsh_cli_entrypoint(target_path)
        print(f"[OK] @deepseek-ai/dsh уже установлен ({entry}), установка не требуется.")
        return 0

    print("=======================================================")
    print("     NeonRoute - Установка DeepSeek Harness CLI")
    print("=======================================================")
    print(f"  Целевая папка : {target_path}")
    print(f"  Пакет         : {DEFAULT_DSH_PACKAGE}@{args.version}")

    ok, info = install_dsh(target_path, version=args.version)
    if ok:
        print(f"[SUCCESS] {info}")
        return 0

    print(f"[ERROR] {info}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
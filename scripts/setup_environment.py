"""
scripts/setup_environment.py
============================
Unified CLI environment & component installer for NeonRoute.
Used both by install.bat (system Python / venv) and Inno Setup (runtime/python).

Steps:
  deps  - Install Python dependencies from requirements.txt (uses wheels/ if present)
  llama - Download bin/llama-server.exe via scripts/download_llama_server.py --if-missing
  voice - Install CPU PyTorch + requirements-voice.txt and download voice models + ffmpeg
  dsh   - Install @deepseek-ai/dsh CLI into bin/dsh via scripts/download_dsh.py --if-missing
  all   - Run deps, plus optional llama (--with-llama) and voice (--with-voice)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_BASE_DIR = Path(__file__).resolve().parent.parent


def _resolve_base_dir(raw_base_dir: Optional[str]) -> Path:
    if raw_base_dir:
        return Path(raw_base_dir).resolve()
    return DEFAULT_BASE_DIR


def _build_clean_python_env(base_dir: Path) -> Dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    # Prevent host user-site packages from masking missing packages in embedded runtime
    exe_norm = str(Path(sys.executable).resolve()).lower()
    if f"{os.sep}runtime{os.sep}python{os.sep}" in exe_norm:
        env["PYTHONNOUSERSITE"] = "1"
        env.pop("PYTHONPATH", None)
        env.pop("VIRTUAL_ENV", None)
    else:
        existing_pp = env.get("PYTHONPATH", "")
        base_str = str(base_dir)
        env["PYTHONPATH"] = f"{base_str}{os.pathsep}{existing_pp}" if existing_pp else base_str
    return env


def _load_state(state_path: Path) -> Dict[str, Any]:
    if state_path.is_file():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"steps": {}}


def _save_step_state(
    state_path: Path,
    step_name: str,
    status: str,
    exit_code: int = 0,
    detail: str = "",
) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state = _load_state(state_path)
        steps = state.setdefault("steps", {})
        steps[step_name] = {
            "status": status,
            "exit_code": int(exit_code),
            "detail": detail,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        tmp_path = state_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, state_path)
    except Exception:
        pass


_PIP_DOWNLOADING_RE = re.compile(r"Downloading\s+([^\s(]+)(?:\s+\(([^)]+)\))?")
_PIP_COLLECTING_RE = re.compile(r"Collecting\s+([^\s(]+)")
_PIP_PROGRESS_RE = re.compile(
    r"(\d+(?:\.\d+)?/\d+(?:\.\d+)?\s*(?:kB|MB|GB|B))\s+"
    r"(\d+(?:\.\d+)?\s*(?:kB|MB|GB|B)/s)"
    r"(?:\s+eta\s+(\d+:\d+(?::\d+)?))?",
    re.I,
)
_PIP_SPEED_ONLY_RE = re.compile(r"(\d+(?:\.\d+)?\s*(?:kB|MB|GB|B)/s)", re.I)


def _write_progress_text(progress_file: str, text: str) -> None:
    if not progress_file or not text:
        return
    try:
        p = Path(progress_file)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    except Exception:
        pass


def _parse_pip_progress_line(line: str, current_pkg: str) -> Tuple[str, Optional[str]]:
    clean = line.strip()
    if not clean:
        return current_pkg, None

    m_dl = _PIP_DOWNLOADING_RE.search(clean)
    if m_dl:
        pkg_name = Path(m_dl.group(1)).name.split("-")[0]
        size_part = f" ({m_dl.group(2)})" if m_dl.group(2) else ""
        return pkg_name, f"Скачивание {pkg_name}{size_part}..."

    m_prog = _PIP_PROGRESS_RE.search(clean)
    if m_prog:
        size_prog, speed, eta_raw = m_prog.group(1), m_prog.group(2), m_prog.group(3)
        speed_ru = speed.replace("MB/s", "МБ/с").replace("kB/s", "КБ/с").replace("GB/s", "ГБ/с")
        size_ru = size_prog.replace("MB", "МБ").replace("kB", "КБ").replace("GB", "ГБ")
        prefix = f"{current_pkg}: " if current_pkg else ""
        eta_part = ""
        if eta_raw:
            eta_clean = eta_raw[2:] if eta_raw.startswith("0:") and eta_raw.count(":") == 2 else eta_raw
            eta_part = f" • ост. {eta_clean}"
        return current_pkg, f"{prefix}{size_ru} — {speed_ru}{eta_part}"

    m_spd = _PIP_SPEED_ONLY_RE.search(clean)
    if m_spd:
        speed_ru = m_spd.group(1).replace("MB/s", "МБ/с").replace("kB/s", "КБ/с").replace("GB/s", "ГБ/с")
        prefix = f"{current_pkg}: " if current_pkg else "Загрузка: "
        return current_pkg, f"{prefix}{speed_ru}"

    m_col = _PIP_COLLECTING_RE.search(clean)
    if m_col:
        return m_col.group(1), f"Подготовка {m_col.group(1)}..."

    if clean.startswith("Installing collected packages"):
        return "", "Установка скачанных пакетов..."

    return current_pkg, None


def _run_subprocess(cmd: List[str], cwd: Path, env: Dict[str, str]) -> int:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    progress_file = env.get("NEONROUTE_INSTALL_PROGRESS_FILE", "").strip()
    is_pip_install = len(cmd) >= 4 and cmd[1:4] == ["-m", "pip", "install"]

    if not progress_file or not is_pip_install:
        proc = subprocess.run(cmd, cwd=str(cwd), env=env, creationflags=creationflags)
        return int(proc.returncode)

    pip_cmd = list(cmd)
    if "--progress-bar" not in pip_cmd:
        pip_cmd.insert(4, "--progress-bar")
        pip_cmd.insert(5, "on")

    proc = subprocess.Popen(
        pip_cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=creationflags,
    )
    current_pkg = ""
    buf = []
    assert proc.stdout is not None
    while True:
        ch = proc.stdout.read(1)
        if not ch:
            if buf:
                line = "".join(buf)
                sys.stdout.write(line + "\n")
                sys.stdout.flush()
                current_pkg, status_text = _parse_pip_progress_line(line, current_pkg)
                if status_text:
                    _write_progress_text(progress_file, status_text)
            break
        if ch in ("\r", "\n"):
            if buf:
                line = "".join(buf)
                buf.clear()
                if ch == "\n":
                    sys.stdout.write(line + "\n")
                    sys.stdout.flush()
                current_pkg, status_text = _parse_pip_progress_line(line, current_pkg)
                if status_text:
                    _write_progress_text(progress_file, status_text)
        else:
            buf.append(ch)
    return int(proc.wait())


def _has_local_wheels(base_dir: Path) -> Optional[Path]:
    wheels_dir = base_dir / "wheels"
    if wheels_dir.is_dir() and any(wheels_dir.glob("*.whl")):
        return wheels_dir
    return None


def run_step_deps(base_dir: Path, env: Dict[str, str]) -> Tuple[bool, int, str]:
    req_path = base_dir / "requirements.txt"
    if not req_path.is_file():
        msg = f"Файл зависимостей не найден: {req_path}"
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, 1, msg

    pip_base = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-warn-script-location",
        "--disable-pip-version-check",
    ]
    wheels_dir = _has_local_wheels(base_dir)
    if wheels_dir is not None:
        print(f"[OFFLINE] Установка зависимостей из локального кэша wheels ({wheels_dir})...")
        cmd = [*pip_base, "--no-index", "--find-links", str(wheels_dir), "-r", str(req_path)]
    else:
        print("[ONLINE] Установка зависимостей Python из PyPI (requirements.txt)...")
        cmd = [*pip_base, "--default-timeout", "60", "--retries", "3", "-r", str(req_path)]

    rc = _run_subprocess(cmd, base_dir, env)
    if rc != 0:
        msg = (
            f"Ошибка установки Python-зависимостей из requirements.txt (код {rc}). "
            "Проверьте подключение к сети / PyPI или целостность папки wheels/."
        )
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, rc, msg

    print("[OK] Зависимости Python (requirements.txt) установлены.")
    return True, 0, "Установлено"


def run_step_llama(base_dir: Path, env: Dict[str, str]) -> Tuple[bool, int, str]:
    dl_script = base_dir / "scripts" / "download_llama_server.py"
    if not dl_script.is_file():
        msg = f"Скрипт загрузки llama-server не найден: {dl_script}"
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, 1, msg

    print("[INFO] Проверка и загрузка движка llama-server.exe (GitHub ggml-org/llama.cpp)...")
    rc = _run_subprocess([sys.executable, str(dl_script), "--if-missing"], base_dir, env)
    if rc != 0:
        msg = (
            f"Не удалось загрузить llama-server.exe с GitHub Releases (код {rc}). "
            "Проверьте доступ к github.com или скачайте движок позже в настройках NeonRoute."
        )
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, rc, msg

    return True, 0, "Установлено / загружено"


def run_step_voice(base_dir: Path, env: Dict[str, str]) -> Tuple[bool, int, str]:
    voice_req = base_dir / "requirements-voice.txt"
    if not voice_req.is_file():
        msg = f"Файл голосовых зависимостей не найден: {voice_req}"
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, 1, msg

    pip_base = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-warn-script-location",
        "--disable-pip-version-check",
    ]
    wheels_dir = _has_local_wheels(base_dir)
    if wheels_dir is not None:
        print(f"[OFFLINE] Установка CPU PyTorch и requirements-voice.txt из wheels ({wheels_dir})...")
        pip_cmd = [*pip_base, "--no-index", "--find-links", str(wheels_dir), "torch", "-r", str(voice_req)]
    else:
        print("[ONLINE] Установка CPU PyTorch (download.pytorch.org/whl/cpu) и requirements-voice.txt...")
        pip_cmd = [
            *pip_base,
            "--default-timeout",
            "60",
            "--retries",
            "3",
            "--extra-index-url",
            "https://download.pytorch.org/whl/cpu",
            "torch",
            "-r",
            str(voice_req),
        ]

    rc_pip = _run_subprocess(pip_cmd, base_dir, env)
    if rc_pip != 0:
        msg = (
            f"Ошибка установки голосовых пакетов (CPU PyTorch / requirements-voice.txt, код {rc_pip}). "
            "Проверьте доступ к PyPI / download.pytorch.org."
        )
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, rc_pip, msg

    dl_script = base_dir / "scripts" / "download_voice_models.py"
    if not dl_script.is_file():
        msg = f"Скрипт загрузки голосовых моделей не найден: {dl_script}"
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, 1, msg

    dl_flags = ["--if-missing", "--offline"] if wheels_dir is not None else ["--if-missing", "--with-ffmpeg"]
    print("[INFO] Проверка и загрузка голосовых моделей (Silero TTS v5 / Whisper / FFmpeg)...")
    rc_dl = _run_subprocess([sys.executable, str(dl_script), *dl_flags], base_dir, env)
    if rc_dl != 0:
        msg = (
            f"Ошибка загрузки голосовых моделей или FFmpeg (код {rc_dl}). "
            "Проверьте подключение к models.silero.ai / huggingface.co / github.com."
        )
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, rc_dl, msg

    return True, 0, "Установлено / загружено"



def run_step_dsh(base_dir: Path, env: Dict[str, str]) -> Tuple[bool, int, str]:
    dl_script = base_dir / "scripts" / "download_dsh.py"
    if not dl_script.is_file():
        msg = f"Скрипт установки @deepseek-ai/dsh не найден: {dl_script}"
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, 1, msg

    print("[INFO] Проверка и установка @deepseek-ai/dsh CLI в bin/dsh ...")
    rc = _run_subprocess([sys.executable, str(dl_script), "--if-missing"], base_dir, env)
    if rc != 0:
        msg = (
            f"Не удалось установить @deepseek-ai/dsh (код {rc}). "
            "Проверьте наличие Node.js / npm в PATH и доступ к registry.npmjs.org."
        )
        print(f"[ERROR] {msg}", file=sys.stderr)
        return False, rc, msg

    return True, 0, "Установлено"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="NeonRoute unified environment setup CLI")
    parser.add_argument(
        "--step",
        choices=("all", "deps", "llama", "voice", "dsh"),
        default="all",
        help="Setup step to execute (default: all)",
    )
    parser.add_argument("--base-dir", type=str, default=None, help="NeonRoute root directory")
    parser.add_argument("--state-file", type=str, default=None, help="Path to install_state.json")
    parser.add_argument("--progress-file", type=str, default=None, help="Path to live single-line progress text file")
    parser.add_argument("--done-file", type=str, default=None, help="Path to write exit code upon completion")
    parser.add_argument("--pid-file", type=str, default=None, help="Path to write active process PID during execution")
    parser.add_argument("--with-llama", action="store_true", help="Include llama-server download when --step all")
    parser.add_argument("--with-voice", action="store_true", help="Include CPU voice stack when --step all")
    parser.add_argument("--with-dsh", action="store_true", help="Include @deepseek-ai/dsh CLI when --step all")
    parser.add_argument("--skip-llama", action="store_true", help="Skip llama-server download")
    parser.add_argument("--skip-voice", action="store_true", help="Skip voice stack installation")
    parser.add_argument("--skip-dsh", action="store_true", help="Skip @deepseek-ai/dsh CLI installation")
    parser.add_argument("--no-pip", action="store_true", help="Skip pip install in deps step")
    args = parser.parse_args(argv)

    base_dir = _resolve_base_dir(args.base_dir)
    state_path = Path(args.state_file).resolve() if args.state_file else (base_dir / "logs" / "install_state.json")
    env = _build_clean_python_env(base_dir)
    if args.progress_file:
        env["NEONROUTE_INSTALL_PROGRESS_FILE"] = str(Path(args.progress_file).resolve())

    skip_llama = args.skip_llama or os.environ.get("NEONROUTE_SKIP_LLAMA") == "1"
    skip_voice = args.skip_voice or os.environ.get("NEONROUTE_SKIP_VOICE") == "1"
    skip_dsh = args.skip_dsh or os.environ.get("NEONROUTE_SKIP_DSH") == "1"

    def _run_selected() -> int:
        if args.step == "deps":
            if args.no_pip:
                _save_step_state(state_path, "deps", "skipped", 0, "Пред-установлено")
                return 0
            ok, rc, msg = run_step_deps(base_dir, env)
            _save_step_state(state_path, "deps", "ok" if ok else "error", rc, msg)
            return 0 if ok else (rc or 1)

        if args.step == "llama":
            if skip_llama:
                _save_step_state(state_path, "llama", "skipped", 0, "Пропущено пользователем")
                return 0
            ok, rc, msg = run_step_llama(base_dir, env)
            _save_step_state(state_path, "llama", "ok" if ok else "error", rc, msg)
            return 0 if ok else (rc or 1)

        if args.step == "voice":
            if skip_voice:
                _save_step_state(state_path, "voice", "skipped", 0, "Пропущено пользователем")
                return 0
            ok, rc, msg = run_step_voice(base_dir, env)
            _save_step_state(state_path, "voice", "ok" if ok else "error", rc, msg)
            return 0 if ok else (rc or 1)

        if args.step == "dsh":
            if skip_dsh:
                _save_step_state(state_path, "dsh", "skipped", 0, "Пропущено пользователем")
                return 0
            ok, rc, msg = run_step_dsh(base_dir, env)
            _save_step_state(state_path, "dsh", "ok" if ok else "error", rc, msg)
            return 0 if ok else (rc or 1)

        # --step all
        if not args.no_pip:
            ok, rc, msg = run_step_deps(base_dir, env)
            _save_step_state(state_path, "deps", "ok" if ok else "error", rc, msg)
            if not ok:
                return rc or 1
        else:
            _save_step_state(state_path, "deps", "skipped", 0, "Пред-установлено")

        if args.with_llama and not skip_llama:
            ok, rc, msg = run_step_llama(base_dir, env)
            _save_step_state(state_path, "llama", "ok" if ok else "error", rc, msg)
            if not ok:
                return rc or 1
        else:
            _save_step_state(state_path, "llama", "skipped", 0, "Пропущено")

        if args.with_voice and not skip_voice:
            ok, rc, msg = run_step_voice(base_dir, env)
            _save_step_state(state_path, "voice", "ok" if ok else "error", rc, msg)
            if not ok:
                return rc or 1
        else:
            _save_step_state(state_path, "voice", "skipped", 0, "Пропущено")

        if args.with_dsh and not skip_dsh:
            ok, rc, msg = run_step_dsh(base_dir, env)
            _save_step_state(state_path, "dsh", "ok" if ok else "error", rc, msg)
            if not ok:
                return rc or 1
        else:
            _save_step_state(state_path, "dsh", "skipped", 0, "Пропущено")

        return 0

    pid_path: Optional[Path] = None
    if args.pid_file:
        try:
            pid_path = Path(args.pid_file).resolve()
            pid_path.parent.mkdir(parents=True, exist_ok=True)
            pid_path.write_text(str(os.getpid()), encoding="utf-8")
        except Exception:
            pid_path = None

    exit_code = 1
    try:
        exit_code = _run_selected()
        return exit_code
    finally:
        if pid_path is not None:
            try:
                pid_path.unlink(missing_ok=True)
            except Exception:
                pass
        if args.done_file:
            try:
                done_path = Path(args.done_file).resolve()
                done_path.parent.mkdir(parents=True, exist_ok=True)
                done_path.write_text(str(exit_code), encoding="utf-8")
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())

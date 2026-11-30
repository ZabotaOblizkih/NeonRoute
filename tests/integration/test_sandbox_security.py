"""
Integration security tests for SandboxManager and SandboxGuard.
Validates:
1. Path Traversal attack prevention (relative directory escape, system paths, absolute cross-drive paths).
2. Process timeout killing without orphan processes (infinite while True loop).
3. Forbidden API / dangerous imports isolation.
4. Clean session scoping and workspace containment.
"""
import time
from pathlib import Path
import pytest

from services.sandbox_manager import SandboxManager
from services.sandbox_guard import _is_safe_path
from services.code_validator import CodeValidator


def test_path_traversal_prevention_on_read():
    """Проверка блокировки попыток чтения за пределами рабочей директории."""
    ws = Path("C:/NeonRoute/workspace").resolve()

    traversal_payloads = [
        "../../config.json",
        "..\\..\\config.json",
        "nested/../../../secret.txt",
        "/etc/passwd",
        "C:/Windows/System32/drivers/etc/hosts",
        "C:/Program Files/evil.exe",
    ]

    for payload in traversal_payloads:
        p = (ws / payload).resolve()
        assert not _is_safe_path(p, ws, allow_ws_root=False), (
            f"Path Traversal уязвимость: путь '{payload}' ({p}) был ошибочно сочтен безопасным!"
        )


def test_clean_workspace_filename_sanitization():
    """Проверка санитизации имен файлов: срезание относительных путей."""
    assert SandboxManager.clean_workspace_filename("../../../../app.py") == "app.py"
    assert SandboxManager.clean_workspace_filename("..\\..\\nested\\script.py") == "nested/script.py"
    assert SandboxManager.clean_workspace_filename("clean_module.py") == "clean_module.py"


def test_infinite_loop_timeout_termination():
    """
    Проверка аварийного завершения скрипта по таймауту.
    Скрипт с бесконечным циклом обязан быть принудительно убит по таймауту (2 сек),
    не подвешивая процесс и возвращая ScriptExecutionResult с success=False.
    """
    session_id = "test_timeout_guard_sess"

    with SandboxManager.session_scope(session_id):
        infinite_loop_code = (
            "import time\n\n"
            "def main():\n"
            "    while True:\n"
            "        time.sleep(0.1)\n\n"
            "if __name__ == '__main__':\n"
            "    main()\n"
        )

        write_res = SandboxManager.write_file("infinite_loop.py", infinite_loop_code)
        assert "[Успешно]" in write_res

        t_start = time.perf_counter()
        exec_res = SandboxManager.run_script("infinite_loop.py", timeout=2)
        elapsed = time.perf_counter() - t_start

        # Должен отработать примерно за 2-3 секунды
        assert elapsed < 5.0, f"Таймаут не сработал вовремя: прошло {elapsed:.1f}с"
        assert exec_res.success is False, "Скрипт с бесконечным циклом не должен завершаться с успехом!"
        assert "Таймаут" in exec_res.output or "timeout" in exec_res.output.lower() or exec_res.return_code != 0


def test_forbidden_imports_rejected_by_validator():
    """Проверка отклонения опасных модулей (subprocess, socket, ctypes)."""
    dangerous_snippets = [
        ("hack_socket.py", "import socket\ns = socket.socket()\n"),
        ("hack_subproc.py", "import subprocess\nsubprocess.run('dir')\n"),
        ("hack_ctypes.py", "import ctypes\nctypes.windll.user32.MessageBoxW()\n"),
    ]

    for fname, code in dangerous_snippets:
        is_valid, msg = CodeValidator.validate_python_syntax(fname, code, is_entry_file=False)
        assert not is_valid, f"Опасный код '{fname}' прошел валидацию!"
        assert any(mod in msg for mod in ("socket", "subprocess", "ctypes")), (
            f"В сообщении об ошибке нет названия заблокированного модуля: '{msg}'"
        )


def test_sandbox_guard_path_boundaries_case_and_sensitive_files(tmp_path):
    """Проверка _is_safe_path на регистр/разделители Windows, корень ws и чувствительные файлы."""
    import shutil
    from config import BASE_DIR

    sandbox_root = (BASE_DIR / "pytest_airgap_sandbox" / f"sg_bounds_{tmp_path.name}").resolve()
    ws = sandbox_root / "workspace"
    outside = sandbox_root / "outside_secrets"
    ws.mkdir(parents=True, exist_ok=True)
    outside.mkdir(parents=True, exist_ok=True)
    try:
        # Внутри workspace разрешено
        assert _is_safe_path(ws / "sub" / "file.py", ws, allow_ws_root=False) is True
        # Корень workspace зависит от allow_ws_root
        assert _is_safe_path(ws, ws, allow_ws_root=True) is True
        assert _is_safe_path(ws, ws, allow_ws_root=False) is False

        # Смешанные регистры и разделители для системных корней и внешних путей
        for bad in [
            Path("C:\\Windows\\System32\\cmd.exe"),
            Path("c:/WINDOWS/win.ini"),
            Path("C:/Program Files/Git/bin/sh.exe"),
            outside / "secret.env",
            Path(r"C:\NeonRoute\.git\config"),
            Path(r"C:\NeonRoute\.env"),
            Path(r"C:\NeonRoute\tests\conftest.py"),
        ]:
            assert _is_safe_path(bad, ws, allow_ws_root=True) is False, f"Незаблокированный путь: {bad}"
    finally:
        shutil.rmtree(sandbox_root, ignore_errors=True)


def test_sandbox_guard_symlink_escape_blocked(tmp_path):
    """Симлинк внутри workspace, ведущий наружу, обязан блокироваться после resolve()."""
    import os
    import shutil
    from config import BASE_DIR

    sandbox_root = (BASE_DIR / "pytest_airgap_sandbox" / f"sg_symlink_{tmp_path.name}").resolve()
    ws = sandbox_root / "workspace"
    outside = sandbox_root / "outside"
    ws.mkdir(parents=True, exist_ok=True)
    outside.mkdir(parents=True, exist_ok=True)
    try:
        secret = outside / "secret.txt"
        secret.write_text("top_secret", encoding="utf-8")

        link_path = ws / "escape_link.txt"
        try:
            os.symlink(secret, link_path)
        except OSError as exc:
            pytest.skip(f"Создание symlink ограничено политикой ОС: {exc}")

        assert _is_safe_path(link_path, ws, allow_ws_root=True) is False
    finally:
        shutil.rmtree(sandbox_root, ignore_errors=True)


def test_sandbox_guard_get_workspace_dir_env_override(tmp_path, monkeypatch):
    """_get_workspace_dir учитывает NEONROUTE_WORKSPACE_DIR и возвращается к WORKSPACE_DIR."""
    from services.sandbox_guard import _get_workspace_dir

    custom_ws = (tmp_path / "custom_ws").resolve()
    custom_ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("NEONROUTE_WORKSPACE_DIR", str(custom_ws))
    assert _get_workspace_dir() == custom_ws

    monkeypatch.delenv("NEONROUTE_WORKSPACE_DIR", raising=False)
    assert _get_workspace_dir() != custom_ws


def test_sandbox_guard_runtime_hooks_in_isolated_subprocess(tmp_path):
    """
    Проверяет реальную активацию install_guard() в изолированном дочернем процессе:
    - блокировка os.system / os.popen
    - блокировка импортов socket, subprocess, ctypes, winreg, requests, urllib.request
    - блокировка записи (open 'w') и os.chdir за пределы workspace
    - разрешение записи внутри workspace
    """
    import shutil
    import subprocess
    import sys
    from config import BASE_DIR

    sandbox_root = (BASE_DIR / "pytest_airgap_sandbox" / f"sg_subproc_{tmp_path.name}").resolve()
    ws = sandbox_root / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    outside_file = sandbox_root / "outside.txt"

    script = f"""
import os, sys
os.environ["NEONROUTE_WORKSPACE_DIR"] = {str(ws)!r}
from services.sandbox_guard import install_guard
install_guard()

# 1. os.system / os.popen
for fn_name in ("system", "popen"):
    try:
        getattr(os, fn_name)("echo 1")
        raise AssertionError(f"os.{{fn_name}} не заблокирован")
    except PermissionError:
        pass

# 2. Запрещенные импорты из __main__
for mod in ("socket", "subprocess", "ctypes", "requests", "urllib.request"):
    try:
        __import__(mod)
        raise AssertionError(f"Импорт {{mod}} не заблокирован")
    except PermissionError:
        pass

# 3. Запись за пределы workspace запрещена
try:
    with open({str(outside_file)!r}, "w", encoding="utf-8") as f:
        f.write("pwned")
    raise AssertionError("open('w') вне workspace не заблокирован")
except PermissionError:
    pass

# 4. Смена директории за пределы workspace запрещена
try:
    os.chdir({str(sandbox_root)!r})
    raise AssertionError("os.chdir вне workspace не заблокирован")
except PermissionError:
    pass

# 5. Запись внутри workspace разрешена
inside_file = os.path.join({str(ws)!r}, "ok.txt")
with open(inside_file, "w", encoding="utf-8") as f:
    f.write("safe")
assert os.path.isfile(inside_file)
print("GUARD_OK")
"""
    env = dict(**__import__("os").environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    try:
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            env=env,
        )
        assert proc.returncode == 0, f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}"
        assert "GUARD_OK" in proc.stdout
    finally:
        shutil.rmtree(sandbox_root, ignore_errors=True)


def test_sandbox_guard_blocks_arbitrary_temp_and_pytest_substring_bypass(tmp_path):
    """
    Регрессионный тест безопасности:
    1. _is_safe_path не должен разрешать произвольные файлы в системном tempfile.gettempdir()
       (в т.ч. через симлинк из workspace в Temp) и должен уважать allow_ws_root=False.
    2. Аудит-хуки open('w') / os.remove не должны обходиться подстрокой 'pytest-' в пути
       за пределами workspace в обычном процессе (без pytest).
    """
    import os
    import shutil
    import subprocess
    import sys
    import tempfile
    from config import BASE_DIR

    sandbox_root = (BASE_DIR / "pytest_airgap_sandbox" / f"sg_red_{tmp_path.name}").resolve()
    ws = sandbox_root / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    outside_dir = sandbox_root / "outside_dir"
    outside_dir.mkdir(parents=True, exist_ok=True)

    # Сторонний файл в системном Temp (не являющийся workspace)
    foreign_temp_dir = Path(tempfile.gettempdir()).resolve() / f"nr_foreign_temp_{tmp_path.name}"
    foreign_temp_dir.mkdir(parents=True, exist_ok=True)
    foreign_temp_file = foreign_temp_dir / "foreign_secret.txt"
    foreign_temp_file.write_text("temp_secret", encoding="utf-8")

    try:
        # 1. Сторонний файл в системном Temp должен быть запрещён
        assert _is_safe_path(foreign_temp_file, ws, allow_ws_root=True) is False
        assert _is_safe_path(ws, ws, allow_ws_root=False) is False

        # Симлинк из workspace в системный Temp тоже должен быть запрещён
        link_to_temp = ws / "link_to_temp.txt"
        try:
            os.symlink(foreign_temp_file, link_to_temp)
            assert _is_safe_path(link_to_temp, ws, allow_ws_root=True) is False
        except OSError:
            pass

        # 2. Обход аудит-хука по подстроке "pytest-" в чужой папке в изолированном процессе
        bypass_target = outside_dir / "pytest-bypass.txt"
        script = f"""
import os
os.environ["NEONROUTE_WORKSPACE_DIR"] = {str(ws)!r}
from services.sandbox_guard import install_guard
install_guard()

try:
    with open({str(bypass_target)!r}, "w", encoding="utf-8") as f:
        f.write("bypassed")
    raise AssertionError("open('w') в чужой папке с именем pytest-bypass.txt не заблокирован!")
except PermissionError:
    pass

print("BYPASS_BLOCKED_OK")
"""
        env = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            env=env,
        )
        assert proc.returncode == 0, f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}"
        assert "BYPASS_BLOCKED_OK" in proc.stdout
    finally:
        shutil.rmtree(sandbox_root, ignore_errors=True)
        shutil.rmtree(foreign_temp_dir, ignore_errors=True)

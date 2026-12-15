"""
Изолированные unit-тесты динамического флага --skip-torch-cuda-test:
отпечаток (драйвер + окружение torch + сборка Forge), персистентный статус
cuda_test в data/forge_capabilities.json, решение resolve_forge_startup_flags,
точная фиксация verified и однократный retry без флага.
"""

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import config
from services.art_director.vram_policy import (
    CUDA_TEST_STATUS_INVALID,
    CUDA_TEST_STATUS_KEY,
    CUDA_TEST_STATUS_UNVERIFIED_NO_DRIVER,
    CUDA_TEST_STATUS_VERIFIED,
    compute_forge_cuda_env_fingerprint,
    get_forge_cuda_test_status,
    resolve_forge_cuda_test_decision,
    resolve_forge_startup_flags,
    set_forge_cuda_test_status,
)
from services.process_manager import ProcessManager


# ---------------------------------------------------------------------------
# Изолированное окружение
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)


@pytest.fixture(autouse=True)
def _isolate_capabilities(tmp_path, monkeypatch):
    """Никакие записи cuda_test/nowebui не должны попадать в реальный data/."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")


def _make_fake_forge(tmp_path: Path, *, with_torch: bool = True, torch_version: str = "2.7.0+cu128") -> tuple[Path, Path, Path]:
    forge_root = tmp_path / "forge_app"
    cmd_args = forge_root / "modules" / "cmd_args.py"
    cmd_args.parent.mkdir(parents=True, exist_ok=True)
    cmd_args.write_text('parser.add_argument("--api", action="store_true")\n', encoding="utf-8")

    launcher = forge_root / "forge_launcher.bat"
    launcher.write_text("@echo off\nset COMMANDLINE_ARGS=%*\npython.exe launch.py %*\n", encoding="utf-8")

    py = forge_root / "system" / "python" / "python.exe"
    py.parent.mkdir(parents=True, exist_ok=True)
    py.touch()

    if with_torch:
        site = forge_root / "system" / "python" / "Lib" / "site-packages"
        (site / "torch").mkdir(parents=True, exist_ok=True)
        (site / "torch" / "__init__.py").write_text("# torch\n", encoding="utf-8")
        dist = site / "torch-2.7.0+cu128.dist-info"
        dist.mkdir(parents=True, exist_ok=True)
        (dist / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: torch\nVersion: {torch_version}\n", encoding="utf-8"
        )

    cap_path = tmp_path / "data" / "forge_capabilities.json"
    return forge_root, launcher, cap_path


def _set_driver(monkeypatch, value: str):
    monkeypatch.setattr(
        "services.art_director.vram_policy._detect_gpu_driver_version",
        lambda: value,
    )


def _patch_common(monkeypatch, driver: str = "576.02"):
    """Общие моки тяжёлых/системных вызовов resolve_forge_startup_flags."""
    monkeypatch.setattr(
        "core.forge_locator.check_forge_environment_ready",
        lambda **kwargs: (True, "OK", []),
    )
    monkeypatch.setattr(
        "services.art_director.vram_policy.resolve_hardware_vram_budget",
        lambda *a, **kw: (8.0, 700),
    )
    monkeypatch.setattr(
        "services.art_director.vram_policy.should_enable_pin_shared_memory",
        lambda **kw: (True, "OK"),
    )
    _set_driver(monkeypatch, driver)


def _mark_verified(forge_root, launcher, cap_path, driver="576.02"):
    fp, bd = compute_forge_cuda_env_fingerprint(forge_root=forge_root, launcher_path=launcher)
    assert bd["environ_complete"] is True
    set_forge_cuda_test_status(
        CUDA_TEST_STATUS_VERIFIED,
        reason="test",
        fingerprint=fp,
        driver=driver,
        environ_complete=True,
        forge_root=forge_root,
        launcher_path=launcher,
        capabilities_path=cap_path,
    )
    return fp


# ---------------------------------------------------------------------------
# 1. Отпечаток
# ---------------------------------------------------------------------------

def test_fingerprint_combines_driver_env_and_build_without_subprocess(tmp_path, monkeypatch):
    forge_root, launcher, _ = _make_fake_forge(tmp_path)
    _set_driver(monkeypatch, "576.02")

    with patch("services.art_director.vram_policy.subprocess.run") as mock_run:
        fp1, bd1 = compute_forge_cuda_env_fingerprint(forge_root=forge_root, launcher_path=launcher)
        fp2, bd2 = compute_forge_cuda_env_fingerprint(forge_root=forge_root, launcher_path=launcher)

    mock_run.assert_not_called()  # драйвер пришёл из NVML (замокан), nvidia-smi не запускался
    assert fp1 == fp2
    assert bd1["driver"] == "576.02"
    assert bd1["environ_complete"] is True
    assert bd1["incomplete_reason"] == ""
    assert "build:" in fp1 and "env:" in fp1 and "driver:" in fp1
    assert "torch_version:2.7.0+cu128" in fp1


def test_fingerprint_changes_on_driver_change(tmp_path, monkeypatch):
    forge_root, launcher, _ = _make_fake_forge(tmp_path)
    _set_driver(monkeypatch, "576.02")
    fp1, _ = compute_forge_cuda_env_fingerprint(forge_root=forge_root, launcher_path=launcher)
    _set_driver(monkeypatch, "577.10")
    fp2, _ = compute_forge_cuda_env_fingerprint(forge_root=forge_root, launcher_path=launcher)
    assert fp1 != fp2


def test_fingerprint_changes_on_torch_metadata_version_without_mtime_change(tmp_path, monkeypatch):
    """pip install с неизменным mtime файла, но другой Version: в METADATA инвалидирует."""
    forge_root, launcher, _ = _make_fake_forge(tmp_path, torch_version="2.7.0+cu128")
    _set_driver(monkeypatch, "576.02")
    fp1, _ = compute_forge_cuda_env_fingerprint(forge_root=forge_root, launcher_path=launcher)

    meta = forge_root / "system" / "python" / "Lib" / "site-packages" / "torch-2.7.0+cu128.dist-info" / "METADATA"
    st = meta.stat()
    meta.write_text("Metadata-Version: 2.1\nName: torch\nVersion: 2.7.0+cu121\n", encoding="utf-8")
    # Возвращаем прежний mtime_ns, чтобы проверить именно вклад Version-строки
    os.utime(meta, ns=(st.st_atime_ns, st.st_mtime_ns))
    # Но size изменился → также участвует в отпечатке; главное — fp изменился
    fp2, _ = compute_forge_cuda_env_fingerprint(forge_root=forge_root, launcher_path=launcher)
    assert fp1 != fp2
    assert "torch_version:2.7.0+cu121" in fp2


def test_fingerprint_marks_incomplete_when_torch_missing(tmp_path, monkeypatch):
    forge_root, launcher, _ = _make_fake_forge(tmp_path, with_torch=False)
    _set_driver(monkeypatch, "576.02")
    fp, bd = compute_forge_cuda_env_fingerprint(forge_root=forge_root, launcher_path=launcher)
    assert bd["environ_complete"] is False
    assert bd["incomplete_reason"]
    assert fp.startswith("driver:576.02|env:incomplete:")


def test_fingerprint_incomplete_when_python_missing(tmp_path, monkeypatch):
    forge_root, launcher, _ = _make_fake_forge(tmp_path)
    (forge_root / "system" / "python" / "python.exe").unlink()
    _set_driver(monkeypatch, "576.02")
    _, bd = compute_forge_cuda_env_fingerprint(forge_root=forge_root, launcher_path=launcher)
    assert bd["environ_complete"] is False
    assert "python" in bd["incomplete_reason"]


def test_driver_detection_empty_when_nvml_and_smi_unavailable(monkeypatch):
    from services.art_director import vram_policy as vp

    monkeypatch.setattr(vp, "subprocess", MagicMock())
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name: None)
    # pynvml может отсутствовать или падать; эмулируем импорт-ошибку
    import sys
    monkeypatch.setitem(sys.modules, "pynvml", None)
    assert vp._detect_gpu_driver_version() == ""


def test_driver_detection_falls_back_to_nvidia_smi(monkeypatch):
    from services.art_director import vram_policy as vp
    import shutil

    monkeypatch.setitem(__import__("sys").modules, "pynvml", None)
    monkeypatch.setattr(shutil, "which", lambda name: r"C:\fake\nvidia-smi.exe")
    fake_proc = MagicMock(returncode=0, stdout="576.02\n")
    monkeypatch.setattr(vp.subprocess, "run", lambda cmd, **kw: fake_proc)
    assert vp._detect_gpu_driver_version() == "576.02"


# ---------------------------------------------------------------------------
# 2. Хранилище статуса
# ---------------------------------------------------------------------------

def test_set_status_persists_top_level_key_and_driver_downgrade(tmp_path):
    cap_path = tmp_path / "data" / "forge_capabilities.json"
    entry = set_forge_cuda_test_status(
        CUDA_TEST_STATUS_VERIFIED,
        reason="ok",
        fingerprint="fp1",
        driver="576.02",
        environ_complete=True,
        capabilities_path=cap_path,
    )
    assert entry["status"] == CUDA_TEST_STATUS_VERIFIED
    data = json.loads(cap_path.read_text(encoding="utf-8"))
    assert CUDA_TEST_STATUS_KEY in data
    assert data[CUDA_TEST_STATUS_KEY]["driver"] == "576.02"

    # Без драйвера verified понижается до unverified_no_driver
    entry2 = set_forge_cuda_test_status(
        CUDA_TEST_STATUS_VERIFIED,
        reason="ok",
        fingerprint="fp1",
        driver="",
        environ_complete=True,
        capabilities_path=cap_path,
    )
    assert entry2["status"] == CUDA_TEST_STATUS_UNVERIFIED_NO_DRIVER
    assert get_forge_cuda_test_status(capabilities_path=cap_path)["status"] == CUDA_TEST_STATUS_UNVERIFIED_NO_DRIVER


def test_set_status_does_not_overwrite_nowebui_entries(tmp_path):
    from services.art_director.vram_policy import set_forge_nowebui_status, get_forge_nowebui_status

    cap_path = tmp_path / "data" / "forge_capabilities.json"
    forge_root = tmp_path / "forge_app"
    (forge_root / "modules").mkdir(parents=True)
    (forge_root / "modules" / "cmd_args.py").write_text("--api", encoding="utf-8")

    set_forge_nowebui_status("verified", reason="x", forge_root=forge_root, capabilities_path=cap_path)
    set_forge_cuda_test_status("verified", reason="y", fingerprint="fp", driver="1.0", environ_complete=True, capabilities_path=cap_path)

    assert get_forge_nowebui_status(forge_root=forge_root, capabilities_path=cap_path) == "verified"
    data = json.loads(cap_path.read_text(encoding="utf-8"))
    assert len(data) == 2
    assert CUDA_TEST_STATUS_KEY in data


def test_corrupted_capabilities_file_is_tolerated(tmp_path):
    cap_path = tmp_path / "data" / "forge_capabilities.json"
    cap_path.parent.mkdir(parents=True, exist_ok=True)
    cap_path.write_text("{not json", encoding="utf-8")
    assert get_forge_cuda_test_status(capabilities_path=cap_path) is None
    set_forge_cuda_test_status("verified", driver="576.02", fingerprint="fp", environ_complete=True, capabilities_path=cap_path)
    assert get_forge_cuda_test_status(capabilities_path=cap_path)["status"] == "verified"


# ---------------------------------------------------------------------------
# 3. Решение resolve_forge_startup_flags
# ---------------------------------------------------------------------------

def test_no_record_means_no_skip_and_meta_fields(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)

    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path
    )
    assert "--skip-torch-cuda-test" not in flags
    assert meta["skip_torch_cuda_test"] is False
    assert meta["skip_torch_cuda_test_reason"]
    assert meta["cuda_test_fingerprint"].startswith("driver:576.02|")
    assert meta["cuda_test_driver"] == "576.02"
    assert meta["cuda_test_environ_complete"] is True


def test_verified_matching_fingerprint_adds_skip(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)
    _mark_verified(forge_root, launcher, cap_path)

    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path
    )
    assert flags.count("--skip-torch-cuda-test") == 1
    assert meta["skip_torch_cuda_test"] is True


def test_verified_but_new_driver_omits_skip(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch, driver="576.02")
    _mark_verified(forge_root, launcher, cap_path, driver="576.02")

    _set_driver(monkeypatch, "577.10")  # обновился драйвер
    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path
    )
    assert "--skip-torch-cuda-test" not in flags
    assert meta["skip_torch_cuda_test"] is False


def test_verified_but_torch_updated_omits_skip(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)
    _mark_verified(forge_root, launcher, cap_path)

    # Символически «pip install»: меняем METADATA у torch
    meta_file = forge_root / "system" / "python" / "Lib" / "site-packages" / "torch-2.7.0+cu128.dist-info" / "METADATA"
    meta_file.write_text("Metadata-Version: 2.1\nName: torch\nVersion: 2.7.0+cu129\n", encoding="utf-8")
    st = meta_file.stat()
    os.utime(meta_file, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))

    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path
    )
    assert "--skip-torch-cuda-test" not in flags
    assert meta["skip_torch_cuda_test"] is False


def test_verified_but_build_changed_omits_skip(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)
    _mark_verified(forge_root, launcher, cap_path)

    cmd_args = forge_root / "modules" / "cmd_args.py"
    st = cmd_args.stat()
    os.utime(cmd_args, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path
    )
    assert "--skip-torch-cuda-test" not in flags
    assert meta["skip_torch_cuda_test"] is False


def test_verified_but_no_driver_omits_skip(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)
    _mark_verified(forge_root, launcher, cap_path)

    _set_driver(monkeypatch, "")
    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path
    )
    assert "--skip-torch-cuda-test" not in flags
    assert meta["skip_torch_cuda_test"] is False


def test_verified_but_incomplete_environ_omits_skip(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)
    _mark_verified(forge_root, launcher, cap_path)

    # Убираем torch из site-packages → отпечаток неполный
    import shutil
    shutil.rmtree(forge_root / "system" / "python" / "Lib" / "site-packages" / "torch")
    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path
    )
    assert "--skip-torch-cuda-test" not in flags
    assert meta["skip_torch_cuda_test"] is False
    assert meta["cuda_test_environ_complete"] is False


def test_explicit_override_true_and_false(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)

    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path,
        skip_torch_cuda_test=True,
    )
    assert "--skip-torch-cuda-test" in flags
    assert meta["skip_torch_cuda_test"] is True

    _mark_verified(forge_root, launcher, cap_path)
    flags2, meta2 = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path,
        skip_torch_cuda_test=False,
    )
    assert "--skip-torch-cuda-test" not in flags2
    assert meta2["skip_torch_cuda_test"] is False


def test_user_extra_arg_is_stripped_when_decision_is_no(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)

    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path,
        extra_args=["--skip-torch-cuda-test", "--xformers"],
    )
    assert "--skip-torch-cuda-test" not in flags
    assert "--xformers" in flags
    assert meta["skip_torch_cuda_test"] is False


def test_status_invalid_after_failed_launch_omits_skip(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)
    fp = _mark_verified(forge_root, launcher, cap_path)
    set_forge_cuda_test_status(
        CUDA_TEST_STATUS_INVALID, reason="crash",
        fingerprint=fp, driver="576.02", environ_complete=True,
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path,
    )
    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path
    )
    assert "--skip-torch-cuda-test" not in flags
    assert meta["skip_torch_cuda_test"] is False


def test_resolve_decision_returns_breakdown(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _set_driver(monkeypatch, "576.02")
    should_skip, reason, fp, bd = resolve_forge_cuda_test_decision(
        forge_root=forge_root, launcher_path=launcher, capabilities_path=cap_path
    )
    assert should_skip is False
    assert "cuda_test" in reason
    assert bd["driver"] == "576.02"
    assert fp.startswith("driver:576.02|")


# ---------------------------------------------------------------------------
# 4. ProcessManager: фиксация verified и retry без флага
# ---------------------------------------------------------------------------

def _pm_env(forge_root, launcher, monkeypatch):
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "FORGE_LAUNCHER_PATH", launcher)
    monkeypatch.setattr("services.process_manager.FORGE_LAUNCHER_PATH", launcher)
    monkeypatch.setattr("services.process_manager.LOGS_DIR", forge_root.parent / "logs")


def _fake_popen_factory(captured_cmds, crash_first=False):
    def fake_popen(cmd, *args, **kwargs):
        captured_cmds.append(list(cmd))
        proc = MagicMock()
        proc.pid = 4000 + len(captured_cmds)
        proc.poll.return_value = 1 if (crash_first and len(captured_cmds) == 1) else None
        proc.stdout.readline.side_effect = [""]
        return proc
    return fake_popen


def _patch_pm_launch(monkeypatch, pm, fake_popen, handshake=True):
    import services.process_manager as pm_mod
    monkeypatch.setattr(pm, "is_forge_running", lambda: False)
    monkeypatch.setattr(pm, "is_port_open", lambda *a, **kw: False)
    monkeypatch.setattr(pm_mod, "_get_win32_hidden_process_flags", lambda **kw: (None, 0))
    monkeypatch.setattr("services.asset_validator.AssetValidator.log_validation_summary", lambda: None)
    monkeypatch.setattr("services.process_manager.Win32JobManager.get_instance", lambda: MagicMock(assign_process=MagicMock(return_value=True)))
    monkeypatch.setattr("services.process_manager.verify_forge_http_handshake", lambda *a, **kw: handshake)
    monkeypatch.setattr("subprocess.Popen", fake_popen)
    monkeypatch.setattr(pm, "_run_forge_stop", lambda: None)


def test_successful_start_records_verified_with_driver(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _pm_env(forge_root, launcher, monkeypatch)
    _patch_common(monkeypatch)

    pm = ProcessManager()
    captured = []
    _patch_pm_launch(monkeypatch, pm, _fake_popen_factory(captured))

    pm._run_forge_start()

    assert len(captured) == 1
    assert "--skip-torch-cuda-test" not in captured[0]  # первый запуск — без флага
    entry = get_forge_cuda_test_status(capabilities_path=cap_path)
    assert entry is not None
    assert entry["status"] == CUDA_TEST_STATUS_VERIFIED
    assert entry["driver"] == "576.02"


def test_successful_start_does_not_record_verified_without_driver(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _pm_env(forge_root, launcher, monkeypatch)
    _patch_common(monkeypatch, driver="")

    pm = ProcessManager()
    captured = []
    _patch_pm_launch(monkeypatch, pm, _fake_popen_factory(captured))

    pm._run_forge_start()
    assert get_forge_cuda_test_status(capabilities_path=cap_path) is None


def test_crash_with_skip_flag_retries_once_without_flag_and_invalidates(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _pm_env(forge_root, launcher, monkeypatch)
    _patch_common(monkeypatch)
    _mark_verified(forge_root, launcher, cap_path)

    pm = ProcessManager()
    captured = []
    _patch_pm_launch(monkeypatch, pm, _fake_popen_factory(captured, crash_first=True))

    pm._run_forge_start()

    assert len(captured) == 2
    assert "--skip-torch-cuda-test" in captured[0]
    assert "--skip-torch-cuda-test" not in captured[1]
    # второй (ретрайный) запуск успешен → запись снова verified
    assert get_forge_cuda_test_status(capabilities_path=cap_path)["status"] == CUDA_TEST_STATUS_VERIFIED


def test_crash_with_skip_flag_and_retry_fails_leaves_invalid(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _pm_env(forge_root, launcher, monkeypatch)
    _patch_common(monkeypatch)
    _mark_verified(forge_root, launcher, cap_path)

    pm = ProcessManager()
    captured = []

    def always_crash(cmd, *args, **kwargs):
        captured.append(list(cmd))
        proc = MagicMock()
        proc.pid = 5000 + len(captured)
        proc.poll.return_value = 1
        proc.stdout.readline.side_effect = [""]
        return proc

    _patch_pm_launch(monkeypatch, pm, always_crash)

    pm._run_forge_start()

    assert len(captured) == 2  # ровно один retry, без бесконечной рекурсии
    assert "--skip-torch-cuda-test" in captured[0]
    assert "--skip-torch-cuda-test" not in captured[1]
    assert get_forge_cuda_test_status(capabilities_path=cap_path)["status"] == CUDA_TEST_STATUS_INVALID


def test_shutdown_requested_does_not_retry_or_invalidate(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _pm_env(forge_root, launcher, monkeypatch)
    _patch_common(monkeypatch)
    _mark_verified(forge_root, launcher, cap_path)

    pm = ProcessManager()
    pm._is_shutdown_requested = lambda: True
    captured = []
    _patch_pm_launch(monkeypatch, pm, _fake_popen_factory(captured, crash_first=True))

    pm._run_forge_start()

    assert len(captured) == 1
    assert "--skip-torch-cuda-test" in captured[0]
    assert get_forge_cuda_test_status(capabilities_path=cap_path)["status"] == CUDA_TEST_STATUS_VERIFIED


def test_timeout_with_skip_flag_retries_without_flag_and_logs_tail(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _pm_env(forge_root, launcher, monkeypatch)
    _patch_common(monkeypatch)
    _mark_verified(forge_root, launcher, cap_path)

    pm = ProcessManager()
    captured = []
    # Первый запуск: процесс «жив», но handshake всегда False → таймаут.
    # Второй (ретрайный) запуск: handshake True → успех.

    def fake_handshake(*a, **kw):
        return len(captured) >= 2

    _patch_pm_launch(monkeypatch, pm, _fake_popen_factory(captured), handshake=False)
    monkeypatch.setattr("services.process_manager.verify_forge_http_handshake", fake_handshake)

    # Монотонно растущее время, чтобы цикл таймаута завершился за 1-2 итерации
    _t = {"v": 1000.0}
    def fake_time():
        _t["v"] += 30.0
        return _t["v"]
    monkeypatch.setattr("services.process_manager.time.time", fake_time)

    pm._run_forge_start()

    assert len(captured) == 2
    assert "--skip-torch-cuda-test" in captured[0]
    assert "--skip-torch-cuda-test" not in captured[1]


def test_forge_client_invalidates_cuda_test_on_runtime_cuda_error(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _pm_env(forge_root, launcher, monkeypatch)
    _set_driver(monkeypatch, "576.02")
    _mark_verified(forge_root, launcher, cap_path)

    from services.forge_client import ForgeClient
    client = ForgeClient(base_url="http://127.0.0.1:7860")
    assert client._invalidate_cuda_test_if_cuda_error(
        "CUDA error: no kernel image is available for execution on the device"
    ) is True
    assert get_forge_cuda_test_status(capabilities_path=cap_path)["status"] == CUDA_TEST_STATUS_INVALID

    # Простые HTTP-ошибки не сбрасывают запись
    _mark_verified(forge_root, launcher, cap_path)
    assert client._invalidate_cuda_test_if_cuda_error("HTTP 500: internal error") is False
    assert get_forge_cuda_test_status(capabilities_path=cap_path)["status"] == CUDA_TEST_STATUS_VERIFIED


# ---------------------------------------------------------------------------
# 5. Лаунчер: единый источник правды
# ---------------------------------------------------------------------------

def test_create_forge_launcher_bat_has_no_skip_torch_cuda_test(tmp_path):
    from services.forge_downloader import create_forge_launcher_bat

    forge_dir = tmp_path / "custom_forge"
    (forge_dir / "webui").mkdir(parents=True)
    (forge_dir / "webui" / "launch.py").write_text("print('ok')", encoding="utf-8")

    content = create_forge_launcher_bat(forge_dir).read_text(encoding="utf-8")
    assert "--skip-torch-cuda-test" not in content
    assert "set FALLBACK_ARGS=" in content
    assert "--skip-install" in content


def test_create_forge_launcher_bat_preserves_other_fallback_args(tmp_path):
    from services.forge_downloader import create_forge_launcher_bat

    forge_dir = tmp_path / "custom_forge"
    (forge_dir / "webui").mkdir(parents=True)
    (forge_dir / "webui" / "launch.py").write_text("print('ok')", encoding="utf-8")

    content = create_forge_launcher_bat(forge_dir).read_text(encoding="utf-8")
    for flag in ("--api", "--port 7860", "--listen", "--cuda-malloc", "--opt-sdp-attention",
                 "--no-download-sd-model", "--no-hashing", "--disable-nan-check"):
        assert flag in content


# ---------------------------------------------------------------------------
# 6. Единая сводка и логирование причины --skip-torch-cuda-test
# ---------------------------------------------------------------------------

def test_forge_cuda_test_summary_and_diagnostics_single_source(tmp_path, monkeypatch):
    from services.art_director.vram_policy import (
        build_forge_cuda_test_summary,
        collect_forge_startup_diagnostics,
        format_forge_cuda_test_summary,
        set_forge_cuda_test_status,
    )

    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _patch_common(monkeypatch)
    _set_driver(monkeypatch, "576.02")
    _mark_verified(forge_root, launcher, cap_path)

    diag_verified = collect_forge_startup_diagnostics(
        capabilities_path=cap_path,
        forge_root=forge_root,
        launcher_path=launcher,
    )
    assert "--skip-torch-cuda-test" in diag_verified["flags"]
    cuda_v = diag_verified["cuda_test"]
    assert cuda_v["skip_torch_cuda_test"] is True
    assert cuda_v["status"] == CUDA_TEST_STATUS_VERIFIED
    assert cuda_v["driver"] == "576.02"
    assert cuda_v["environ_complete"] is True
    assert cuda_v["cuda_test_fingerprint"]
    assert "skip_torch_cuda_test=True" in diag_verified["cuda_line"]
    assert "driver=576.02" in diag_verified["cuda_line"]
    assert "environ_complete=True" in diag_verified["cuda_line"]
    assert diag_verified["cuda_line"] in diag_verified["summary_line"]

    set_forge_cuda_test_status(
        CUDA_TEST_STATUS_INVALID,
        reason="crash during startup",
        fingerprint=cuda_v["cuda_test_fingerprint"],
        driver="576.02",
        environ_complete=True,
        capabilities_path=cap_path,
        forge_root=forge_root,
        launcher_path=launcher,
    )
    diag_invalid = collect_forge_startup_diagnostics(
        capabilities_path=cap_path,
        forge_root=forge_root,
        launcher_path=launcher,
    )
    assert "--skip-torch-cuda-test" not in diag_invalid["flags"]
    assert diag_invalid["cuda_test"]["status"] == CUDA_TEST_STATUS_INVALID
    assert "skip_torch_cuda_test=False" in diag_invalid["cuda_line"]
    assert "status=invalid" in diag_invalid["cuda_line"]
    assert format_forge_cuda_test_summary(
        build_forge_cuda_test_summary(capabilities_path=cap_path, forge_root=forge_root, launcher_path=launcher)
    ) == diag_invalid["cuda_line"]


def test_run_forge_start_and_retry_log_cuda_decision_reason_and_tail(tmp_path, monkeypatch, caplog):
    import logging
    import config

    forge_root, launcher, cap_path = _make_fake_forge(tmp_path)
    _pm_env(forge_root, launcher, monkeypatch)
    _patch_common(monkeypatch)
    _set_driver(monkeypatch, "576.02")
    _mark_verified(forge_root, launcher, cap_path)

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("services.process_manager.LOGS_DIR", logs_dir)
    monkeypatch.setattr(config, "LOGS_DIR", logs_dir)

    pm = ProcessManager()
    captured = []
    base_factory = _fake_popen_factory(captured, crash_first=True)

    def popen_with_log(cmd, *args, **kwargs):
        if len(captured) == 0:
            (logs_dir / "forge.log").write_text(
                "init line\nCUDA error line from first crash\n",
                encoding="utf-8",
            )
        return base_factory(cmd, *args, **kwargs)

    _patch_pm_launch(monkeypatch, pm, popen_with_log)
    with caplog.at_level(logging.INFO):
        pm._run_forge_start()

    messages = "\n".join(r.getMessage() for r in caplog.records)
    assert "Стартовые флаги Forge:" in messages
    assert "skip_torch_cuda_test=True" in messages
    assert "driver=576.02" in messages
    assert "environ_complete=True" in messages
    assert "status=invalid" in messages
    assert "skip_torch_cuda_test=False" in messages
    assert "Хвост logs/forge.log первого запуска:" in messages
    assert "CUDA error line from first crash" in messages

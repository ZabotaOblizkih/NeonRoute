"""
Unit tests for Forge --nowebui auto-detection, fingerprint caching,
Level 2 API/extension verification, and Circuit Breaker fallback.
"""

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import config
from services.art_director.vram_policy import (
    check_forge_nowebui_support,
    compute_forge_build_fingerprint,
    get_forge_nowebui_status,
    resolve_forge_startup_flags,
)
from services.process_manager import ProcessManager


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)


def _make_fake_forge(tmp_path: Path, with_nowebui: bool = True, with_adetailer: bool = True) -> tuple[Path, Path, Path]:
    forge_root = tmp_path / "forge_app"
    cmd_args = forge_root / "modules" / "cmd_args.py"
    cmd_args.parent.mkdir(parents=True, exist_ok=True)
    if with_nowebui:
        cmd_args.write_text('parser.add_argument("--nowebui", action="store_true")\n', encoding="utf-8")
    else:
        cmd_args.write_text('parser.add_argument("--api", action="store_true")\n', encoding="utf-8")

    launcher = forge_root / "forge_launcher.bat"
    launcher.write_text("@echo off\nset COMMANDLINE_ARGS=%*\npython.exe launch.py %*\n", encoding="utf-8")

    if with_adetailer:
        ad_script = forge_root / "extensions" / "adetailer" / "scripts" / "!adetailer.py"
        ad_script.parent.mkdir(parents=True, exist_ok=True)
        ad_script.write_text("# adetailer\n", encoding="utf-8")

    cap_path = tmp_path / "data" / "forge_capabilities.json"
    return forge_root, launcher, cap_path


def test_fresh_forge_root_with_nowebui_adds_flag_and_caches_unverified(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path, with_nowebui=True)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")

    with patch("core.forge_locator.check_forge_environment_ready", return_value=(True, "OK", [])), \
         patch("services.art_director.vram_policy.resolve_hardware_vram_budget", return_value=(8.0, 700)), \
         patch("services.art_director.vram_policy.should_enable_pin_shared_memory", return_value=(True, "OK")):
        flags, meta = resolve_forge_startup_flags(
            forge_root=forge_root,
            launcher_path=launcher,
            capabilities_path=cap_path,
        )

    assert "--nowebui" in flags
    assert meta["nowebui"] is True
    assert get_forge_nowebui_status(forge_root=forge_root, capabilities_path=cap_path) == "unverified"
    assert cap_path.is_file()


def test_legacy_forge_root_without_nowebui_caches_unsupported(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path, with_nowebui=False)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")

    with patch("core.forge_locator.check_forge_environment_ready", return_value=(True, "OK", [])), \
         patch("services.art_director.vram_policy.resolve_hardware_vram_budget", return_value=(8.0, 700)), \
         patch("services.art_director.vram_policy.should_enable_pin_shared_memory", return_value=(True, "OK")):
        flags, meta = resolve_forge_startup_flags(
            forge_root=forge_root,
            launcher_path=launcher,
            capabilities_path=cap_path,
        )

    assert "--nowebui" not in flags
    assert meta["nowebui"] is False
    assert get_forge_nowebui_status(forge_root=forge_root, capabilities_path=cap_path) == "unsupported"


def test_successful_nowebui_start_verifies_scripts_and_caches_verified(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path, with_nowebui=True, with_adetailer=True)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "FORGE_LAUNCHER_PATH", launcher)
    monkeypatch.setattr("services.process_manager.FORGE_LAUNCHER_PATH", launcher)
    monkeypatch.setattr("services.process_manager.LOGS_DIR", tmp_path / "logs")

    pm = ProcessManager()
    captured_cmds = []

    def fake_popen(cmd, *args, **kwargs):
        captured_cmds.append(list(cmd))
        proc = MagicMock()
        proc.pid = 1111
        proc.poll.return_value = None
        proc.stdout.readline.side_effect = [""]
        return proc

    scripts_resp = MagicMock(status_code=200)
    scripts_resp.json.return_value = {"txt2img": ["adetailer", "controlnet"], "img2img": ["adetailer"]}

    with patch.object(pm, "is_forge_running", return_value=False), \
         patch.object(pm, "is_port_open", return_value=False), \
         patch("services.asset_validator.AssetValidator.log_validation_summary"), \
         patch("core.forge_locator.check_forge_environment_ready", return_value=(True, "OK", [])), \
         patch("services.art_director.vram_policy.resolve_hardware_vram_budget", return_value=(8.0, 700)), \
         patch("services.art_director.vram_policy.should_enable_pin_shared_memory", return_value=(True, "OK")), \
         patch("subprocess.Popen", side_effect=fake_popen), \
         patch("services.process_manager.Win32JobManager.get_instance", return_value=MagicMock(assign_process=MagicMock(return_value=True))), \
         patch("services.process_manager.verify_forge_http_handshake", return_value=True), \
         patch("requests.get", return_value=scripts_resp):
        pm._run_forge_start()

    assert len(captured_cmds) == 1
    assert "--nowebui" in captured_cmds[0]
    assert get_forge_nowebui_status(forge_root=forge_root, capabilities_path=cap_path) == "verified"


def test_circuit_breaker_restarts_without_nowebui_when_adetailer_missing(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path, with_nowebui=True, with_adetailer=True)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "FORGE_LAUNCHER_PATH", launcher)
    monkeypatch.setattr("services.process_manager.FORGE_LAUNCHER_PATH", launcher)
    monkeypatch.setattr("services.process_manager.LOGS_DIR", tmp_path / "logs")

    pm = ProcessManager()
    captured_cmds = []

    def fake_popen(cmd, *args, **kwargs):
        captured_cmds.append(list(cmd))
        proc = MagicMock()
        proc.pid = 2000 + len(captured_cmds)
        proc.poll.return_value = None
        proc.stdout.readline.side_effect = [""]
        return proc

    # /sdapi/v1/scripts missing adetailer despite extensions/adetailer on disk
    bad_scripts_resp = MagicMock(status_code=200)
    bad_scripts_resp.json.return_value = {"txt2img": ["controlnet"]}

    with patch.object(pm, "is_forge_running", return_value=False), \
         patch.object(pm, "is_port_open", return_value=False), \
         patch.object(pm, "_run_forge_stop") as mock_stop, \
         patch("services.asset_validator.AssetValidator.log_validation_summary"), \
         patch("core.forge_locator.check_forge_environment_ready", return_value=(True, "OK", [])), \
         patch("services.art_director.vram_policy.resolve_hardware_vram_budget", return_value=(8.0, 700)), \
         patch("services.art_director.vram_policy.should_enable_pin_shared_memory", return_value=(True, "OK")), \
         patch("subprocess.Popen", side_effect=fake_popen), \
         patch("services.process_manager.Win32JobManager.get_instance", return_value=MagicMock(assign_process=MagicMock(return_value=True))), \
         patch("services.process_manager.verify_forge_http_handshake", return_value=True), \
         patch("requests.get", return_value=bad_scripts_resp):
        pm._run_forge_start()

    assert len(captured_cmds) == 2
    assert "--nowebui" in captured_cmds[0]
    assert "--nowebui" not in captured_cmds[1]
    mock_stop.assert_called_once()
    assert get_forge_nowebui_status(forge_root=forge_root, capabilities_path=cap_path) == "unsupported"


def test_circuit_breaker_restarts_without_nowebui_when_process_crashes(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path, with_nowebui=True, with_adetailer=False)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "FORGE_LAUNCHER_PATH", launcher)
    monkeypatch.setattr("services.process_manager.FORGE_LAUNCHER_PATH", launcher)
    monkeypatch.setattr("services.process_manager.LOGS_DIR", tmp_path / "logs")

    pm = ProcessManager()
    captured_cmds = []

    def fake_popen(cmd, *args, **kwargs):
        captured_cmds.append(list(cmd))
        proc = MagicMock()
        proc.pid = 3000 + len(captured_cmds)
        # First launch crashes immediately, fallback launch stays alive
        proc.poll.return_value = 1 if len(captured_cmds) == 1 else None
        proc.stdout.readline.side_effect = [""]
        return proc

    with patch.object(pm, "is_forge_running", return_value=False), \
         patch.object(pm, "is_port_open", return_value=False), \
         patch.object(pm, "_run_forge_stop") as mock_stop, \
         patch("services.asset_validator.AssetValidator.log_validation_summary"), \
         patch("core.forge_locator.check_forge_environment_ready", return_value=(True, "OK", [])), \
         patch("services.art_director.vram_policy.resolve_hardware_vram_budget", return_value=(8.0, 700)), \
         patch("services.art_director.vram_policy.should_enable_pin_shared_memory", return_value=(True, "OK")), \
         patch("subprocess.Popen", side_effect=fake_popen), \
         patch("services.process_manager.Win32JobManager.get_instance", return_value=MagicMock(assign_process=MagicMock(return_value=True))), \
         patch("services.process_manager.verify_forge_http_handshake", return_value=True):
        pm._run_forge_start()

    assert len(captured_cmds) == 2
    assert "--nowebui" in captured_cmds[0]
    assert "--nowebui" not in captured_cmds[1]
    mock_stop.assert_called_once()
    assert get_forge_nowebui_status(forge_root=forge_root, capabilities_path=cap_path) == "unsupported"


def test_fingerprint_invalidation_on_cmd_args_update(tmp_path, monkeypatch):
    forge_root, launcher, cap_path = _make_fake_forge(tmp_path, with_nowebui=False)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")

    assert check_forge_nowebui_support(forge_root=forge_root, capabilities_path=cap_path) is False
    fp_old, cmd_args_path = compute_forge_build_fingerprint(forge_root=forge_root)
    assert get_forge_nowebui_status(forge_root=forge_root, capabilities_path=cap_path) == "unsupported"

    # Simulate Forge update: cmd_args.py now has --nowebui and new size / mtime_ns
    cmd_args_path.write_text('parser.add_argument("--nowebui", action="store_true")\n', encoding="utf-8")
    st = cmd_args_path.stat()
    os.utime(cmd_args_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    fp_new, _ = compute_forge_build_fingerprint(forge_root=forge_root)
    assert fp_new != fp_old
    assert check_forge_nowebui_support(forge_root=forge_root, capabilities_path=cap_path) is True
    assert get_forge_nowebui_status(forge_root=forge_root, capabilities_path=cap_path) == "unverified"


def test_forge_progress_200_log_filter_keeps_errors_and_model_logs():
    assert ProcessManager._is_forge_progress_200_log(
        'INFO:     127.0.0.1:54321 - "GET /sdapi/v1/progress?skip_current_image=true HTTP/1.1" 200 OK'
    ) is True
    assert ProcessManager._is_forge_progress_200_log(
        'INFO:     127.0.0.1:54321 - "GET /sdapi/v1/progress HTTP/1.1" 500 Internal Server Error'
    ) is False
    assert ProcessManager._is_forge_progress_200_log(
        "Loading Model: {'checkpoint_info': {'filename': 'VXP_XL.safetensors'}}"
    ) is False
    assert ProcessManager._is_forge_progress_200_log(
        "ADetailer: face_yolov8m.pt detected 1 face"
    ) is False


def test_forge_client_get_models_ttl_cache_avoids_duplicate_requests():
    from services.forge_client import ForgeClient

    client = ForgeClient(base_url="http://127.0.0.1:7860")
    models_resp = MagicMock(status_code=200)
    models_resp.json.return_value = [{"title": "dreamshaper_8.safetensors", "model_name": "dreamshaper_8", "filename": "dreamshaper_8.safetensors"}]
    opts_resp = MagicMock(status_code=200)
    opts_resp.json.return_value = {"sd_model_checkpoint": "dreamshaper_8.safetensors"}

    def fake_get(url, timeout=2.5):
        if url.endswith("/sdapi/v1/sd-models"):
            return models_resp
        return opts_resp

    with patch("requests.get", side_effect=fake_get) as mock_get:
        first = client.get_models()
        assert len(first) == 1
        assert client.set_model("dreamshaper_8.safetensors") is True

    sd_models_calls = [c for c in mock_get.call_args_list if c.args[0].endswith("/sdapi/v1/sd-models")]
    assert len(sd_models_calls) == 1


def test_nowebui_cached_verified_logs_only_debug(tmp_path, monkeypatch, caplog):
    import logging
    from services.art_director.vram_policy import set_forge_nowebui_status

    forge_root, launcher, cap_path = _make_fake_forge(tmp_path, with_nowebui=True)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    set_forge_nowebui_status("verified", reason="API and scripts verified", forge_root=forge_root, capabilities_path=cap_path)

    with caplog.at_level(logging.DEBUG, logger="NeonRoute.VRAMPolicy"), \
         caplog.at_level(logging.DEBUG, logger="NeonRoute.ForgeSetup"), \
         patch("core.forge_locator.check_forge_environment_ready", return_value=(True, "OK", [])), \
         patch("services.art_director.vram_policy.resolve_hardware_vram_budget", return_value=(8.0, 700)), \
         patch("services.art_director.vram_policy.should_enable_pin_shared_memory", return_value=(True, "OK")):
        flags, meta = resolve_forge_startup_flags(
            forge_root=forge_root,
            launcher_path=launcher,
            capabilities_path=cap_path,
        )

    assert "--nowebui" in flags
    assert meta["nowebui"] is True
    nowebui_info_or_warn = [
        r for r in caplog.records
        if "--nowebui" in r.getMessage() and r.levelno >= logging.INFO
    ]
    nowebui_debug = [
        r for r in caplog.records
        if "--nowebui" in r.getMessage() and r.levelno == logging.DEBUG
    ]
    assert len(nowebui_info_or_warn) == 0
    assert len(nowebui_debug) == 1

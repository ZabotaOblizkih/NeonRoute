"""
Consolidated unit tests for KV Slot Lifecycle, Host RAM OOM Guards,
and llama-server CLI / crash diagnostics.
"""

import ctypes
import json
import sys
import threading
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from services.layer_budgeter import LayerBudgeter
from services.lm_studio import LMStudioClient, LlamaServerStartupError
from services.process_manager import ProcessManager, ServerState
from services.service_state import ServiceStateStore
from services.telemetry import ContextSnapshot, SessionMetrics
from services.telemetry_store import TelemetryStore


@pytest.fixture(autouse=True)
def fast_sleep_and_airgap(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)


@pytest.fixture
def mock_kv_dir(tmp_path, monkeypatch):
    kv_dir = tmp_path / "kv_slots"
    kv_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("services.process_manager.KV_SLOTS_DIR", kv_dir)
    return kv_dir


@pytest.fixture
def isolated_session_storage(tmp_path, monkeypatch):
    import services.session_manager as sm

    monkeypatch.setattr(sm, "HISTORY_DIR", tmp_path / "history")
    monkeypatch.setattr(sm, "OUTPUTS_DIR", tmp_path / "outputs")
    monkeypatch.setattr(
        "utils.config_manager.ConfigManager.load_config",
        staticmethod(lambda: {"cloud_api": {"enabled": False}}),
    )
    sm.SessionManager._sessions_cache.clear()
    sm.SessionManager.set_active_session(None)
    try:
        yield tmp_path
    finally:
        sm.SessionManager._sessions_cache.clear()
        sm.SessionManager.set_active_session(None)


def test_clear_kv_slot_cache_removes_dump_and_metadata(mock_kv_dir):
    pm = ProcessManager()
    slot_file = mock_kv_dir / "evicted_slot_0.bin"
    meta_file = mock_kv_dir / "slot_metadata.json"
    slot_file.write_bytes(b"dummy_slot_data")
    meta_file.write_text('{"dummy": true}', encoding="utf-8")

    pm.clear_kv_slot_cache()
    assert not slot_file.exists()
    assert not meta_file.exists()


def test_clear_kv_slot_cache_async_runs_in_background(mock_kv_dir):
    pm = ProcessManager()
    slot_file = mock_kv_dir / "evicted_slot_0.bin"
    meta_file = mock_kv_dir / "slot_metadata.json"
    slot_file.write_bytes(b"dummy_slot_data")
    meta_file.write_text('{"dummy": true}', encoding="utf-8")

    worker = pm.clear_kv_slot_cache_async(reason="async_test")
    assert isinstance(worker, threading.Thread)
    assert worker.daemon is True
    worker.join(timeout=1.0)

    assert not worker.is_alive()
    assert not slot_file.exists()
    assert not meta_file.exists()


def test_successful_kv_slot_save_and_restore_cycle(mock_kv_dir):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._current_running_port = 1234
    pm._current_running_model_path = "C:/models/gemma-4-12b.gguf"
    pm._current_running_ctx = 14336
    pm._current_running_ngl = 99
    pm._current_total_layers = 48
    pm._current_running_ctk = "q8_0"
    pm._current_running_ctv = "q4_0"
    pm._current_running_fa = "on"

    old_dump = mock_kv_dir / "evicted_slot_0_old11111.bin"
    old_dump.write_bytes(b"old1")

    fake_mtime = 1700000000.0
    mock_get_resp = MagicMock(status_code=200)
    mock_get_resp.json.return_value = [{"id": 0, "is_processing": False}]
    mock_save_resp = MagicMock(status_code=200)

    with patch("requests.get", return_value=mock_get_resp), \
         patch("requests.post", return_value=mock_save_resp) as mock_post, \
         patch("services.server_config.ServerConfigResolver.resolve_model_path", return_value=Path("C:/models/gemma-4-12b.gguf")), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("os.path.getmtime", return_value=fake_mtime):
        assert pm._save_kv_slot_for_eviction() is True
        saved_filename = mock_post.call_args.kwargs["json"]["filename"]
        assert saved_filename.startswith("evicted_slot_0_")
        assert saved_filename != old_dump.name
        assert mock_post.call_args.kwargs["timeout"] >= 15.0

    meta_file = mock_kv_dir / "slot_metadata.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    assert meta["gpu_layers"] == 48

    slot_file = mock_kv_dir / saved_filename
    slot_file.write_bytes(b"llama_slot_kv_binary_content")
    pm.clear_kv_slot_cache(keep_filename=saved_filename)
    assert slot_file.exists()
    assert not old_dump.exists()

    mock_restore_resp = MagicMock(status_code=200)
    with patch("requests.post", return_value=mock_restore_resp) as mock_post_restore:
        assert pm._restore_kv_slot_after_start(meta) is True
        assert mock_post_restore.call_args.args[0] == "http://127.0.0.1:1234/slots/0?action=restore"
        assert mock_post_restore.call_args.kwargs["json"]["filename"] == saved_filename

    assert not meta_file.exists()
    pm.clear_kv_slot_cache()
    assert not slot_file.exists()


@pytest.mark.parametrize("mismatched_key,mismatched_val", [
    ("model_path", "C:/models/qwen-2.5-7b.gguf"),
    ("model_mtime", 1800000000.0),
    ("context_length", 24576),
    ("gpu_layers", 47),
    ("kv_cache_type_v", "q8_0"),
    ("flash_attn", "off"),
])
def test_kv_slot_invalidation_on_parameter_change(mock_kv_dir, mismatched_key, mismatched_val):
    pm = ProcessManager()
    slot_file = mock_kv_dir / "evicted_slot_0.bin"
    meta_file = mock_kv_dir / "slot_metadata.json"
    slot_file.write_bytes(b"slot_binary")

    saved_meta = {
        "model_path": "C:/models/gemma-4-12b.gguf",
        "model_mtime": 1700000000.0,
        "context_length": 14336,
        "gpu_layers": 99,
        "kv_cache_type_k": "q8_0",
        "kv_cache_type_v": "q4_0",
        "flash_attn": "on",
    }
    meta_file.write_text(json.dumps(saved_meta), encoding="utf-8")

    expected_meta = dict(saved_meta)
    expected_meta[mismatched_key] = mismatched_val

    with patch("requests.post") as mock_post:
        assert pm._restore_kv_slot_after_start(expected_meta) is False
        mock_post.assert_not_called()

    assert not meta_file.exists()
    pm.clear_kv_slot_cache()
    assert not slot_file.exists()


def test_anomalous_dump_size_rejected_and_cache_purged(mock_kv_dir):
    pm = ProcessManager()
    huge_dump = mock_kv_dir / "evicted_slot_0_huge.bin"
    with open(huge_dump, "wb") as f:
        f.truncate(3 * 1024 * 1024 * 1024)

    meta_file = mock_kv_dir / "slot_metadata.json"
    meta = {
        "filename": "evicted_slot_0_huge.bin",
        "model_path": "C:/models/test.gguf",
        "model_mtime": 100.0,
        "context_length": 8192,
        "gpu_layers": 48,
        "kv_cache_type_k": "q8_0",
        "kv_cache_type_v": "q8_0",
        "flash_attn": "on",
    }
    meta_file.write_text(json.dumps(meta), encoding="utf-8")

    with patch("services.layer_budgeter.LayerBudgeter.estimate_kv_cache_mb", return_value=500.0), \
         patch("psutil.virtual_memory", return_value=MagicMock(available=4 * 1024 * 1024 * 1024)), \
         patch.object(pm, "erase_kv_slot_sync") as mock_erase, \
         patch("requests.post") as mock_post:
        assert pm._restore_kv_slot_after_start(meta) is False
        mock_post.assert_not_called()
        mock_erase.assert_called_once_with(slot_id=0)

    assert not meta_file.exists()
    pm.clear_kv_slot_cache()
    assert not huge_dump.exists()


def test_swa_checkpointed_dump_restored_within_aware_limit(mock_kv_dir):
    pm = ProcessManager()
    slot_file = mock_kv_dir / "evicted_slot_0_swa.bin"
    with open(slot_file, "wb") as f:
        f.truncate(int(1413.7 * 1024 * 1024))

    meta = {
        "filename": "evicted_slot_0_swa.bin",
        "model_path": "C:/models/gemma-4-12b.gguf",
        "model_mtime": 100.0,
        "context_length": 28672,
        "gpu_layers": 48,
        "kv_cache_type_k": "q8_0",
        "kv_cache_type_v": "q8_0",
        "flash_attn": "on",
        "mtp_enabled": False,
        "mtp_draft_max": 0,
    }
    meta_file = mock_kv_dir / "slot_metadata.json"
    meta_file.write_text(json.dumps(meta), encoding="utf-8")

    swa_meta = {
        "total_layers": 48,
        "sliding_window": 1024,
        "sliding_window_pattern": [True] * 40 + [False] * 8,
        "head_count_kv": [8] * 40 + [1] * 8,
        "key_length": 512,
        "value_length": 512,
        "key_length_swa": 256,
        "value_length_swa": 256,
    }
    mock_restore_resp = MagicMock(status_code=200)
    with patch.object(LayerBudgeter, "parse_gguf_metadata", return_value=swa_meta), \
         patch.object(LayerBudgeter, "estimate_kv_cache_mb", return_value=567.0), \
         patch("psutil.virtual_memory", return_value=MagicMock(available=10 * 1024 * 1024 * 1024)), \
         patch.object(pm, "erase_kv_slot_sync") as mock_erase, \
         patch("requests.post", return_value=mock_restore_resp) as mock_post:
        assert pm._restore_kv_slot_after_start(meta) is True
        mock_post.assert_called_once()
        assert mock_post.call_args.args[0].endswith("/slots/0?action=restore")
        mock_erase.assert_not_called()

    assert not slot_file.exists()
    assert not meta_file.exists()


def test_swa_checkpointed_dump_above_aware_limit_rejected(mock_kv_dir):
    pm = ProcessManager()
    huge_dump = mock_kv_dir / "evicted_slot_0_swa_huge.bin"
    with open(huge_dump, "wb") as f:
        f.truncate(400 * 1024 * 1024)

    meta = {
        "filename": "evicted_slot_0_swa_huge.bin",
        "model_path": "C:/models/gemma-4-12b.gguf",
        "model_mtime": 100.0,
        "context_length": 512,
        "gpu_layers": 48,
        "kv_cache_type_k": "q8_0",
        "kv_cache_type_v": "q8_0",
        "flash_attn": "on",
    }
    meta_file = mock_kv_dir / "slot_metadata.json"
    meta_file.write_text(json.dumps(meta), encoding="utf-8")

    swa_meta = {
        "total_layers": 48,
        "sliding_window": 1024,
        "sliding_window_pattern": [True] * 40 + [False] * 8,
        "head_count_kv": [8] * 40 + [1] * 8,
        "key_length": 512,
        "value_length": 512,
        "key_length_swa": 256,
        "value_length_swa": 256,
    }
    with patch.object(LayerBudgeter, "parse_gguf_metadata", return_value=swa_meta), \
         patch.object(LayerBudgeter, "estimate_kv_cache_mb", return_value=100.0), \
         patch("psutil.virtual_memory", return_value=MagicMock(available=10 * 1024 * 1024 * 1024)), \
         patch.object(pm, "erase_kv_slot_sync") as mock_erase, \
         patch("requests.post") as mock_post:
        assert pm._restore_kv_slot_after_start(meta) is False
        mock_post.assert_not_called()
        mock_erase.assert_called_once_with(slot_id=0)

    assert not huge_dump.exists()
    assert not meta_file.exists()


def test_kv_slot_save_and_restore_fault_tolerance(mock_kv_dir):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._llama_process.poll.return_value = None
    pm._current_running_port = 1234
    pm._current_running_model_path = "C:/models/test.gguf"

    mock_idle_resp = MagicMock(status_code=200)
    mock_idle_resp.json.return_value = [{"id": 0, "is_processing": False}]
    with patch("requests.get", return_value=mock_idle_resp), \
         patch("requests.post", side_effect=requests.Timeout("Connection timeout")):
        assert pm._save_kv_slot_for_eviction() is False
        assert not (mock_kv_dir / "slot_metadata.json").exists()

    with patch.object(pm, "_save_kv_slot_for_eviction", return_value=False), \
         patch.object(pm, "_kill_llama_server_instance") as mock_kill:
        assert pm.evict_llm_for_forge_sync() is True
        mock_kill.assert_called_once_with(for_forge_eviction=True)

    slot_file = mock_kv_dir / "evicted_slot_0_test.bin"
    meta_file = mock_kv_dir / "slot_metadata.json"
    slot_file.write_bytes(b"data")
    meta = {
        "filename": "evicted_slot_0_test.bin",
        "model_path": "C:/models/test.gguf",
        "model_mtime": 100.0,
        "context_length": 8192,
        "kv_cache_type_k": "q8_0",
        "kv_cache_type_v": "q8_0",
        "gpu_layers": 48,
        "flash_attn": "on",
    }
    meta_file.write_text(json.dumps(meta), encoding="utf-8")

    def _post_router(url, *args, **kwargs):
        if "action=restore" in url:
            raise requests.exceptions.ReadTimeout("Restore timed out")
        return MagicMock(status_code=200)

    with patch("services.process_manager.ProcessManager.is_port_open", return_value=True), \
         patch("requests.post", side_effect=_post_router) as mock_post:
        assert pm._restore_kv_slot_after_start(meta) is False
        urls = [call[0][0] for call in mock_post.call_args_list]
        assert any("action=restore" in u for u in urls)
        assert any("action=erase" in u for u in urls)


@pytest.mark.parametrize("log_text", [
    "ggml_backend_cuda_host_buffer_type: failed to allocate 512.0 MB\nerror loading model: unable to allocate CUDA_Host buffer\n",
    "error loading model: bad allocation\n",
])
def test_host_ram_oom_classification(tmp_path, monkeypatch, log_text):
    pm = ProcessManager()
    log_file = tmp_path / "llama_server.log"
    log_file.write_text(log_text, encoding="utf-8")
    monkeypatch.setattr("services.process_manager.LOGS_DIR", tmp_path)

    err_msg, is_oom = pm._extract_llama_startup_error()
    assert is_oom is True
    assert pm.is_host_ram_oom_failure is True
    assert pm.is_vram_oom_failure is False
    assert "Host RAM Out of Memory" in err_msg


def test_host_ram_oom_retry_and_exhaustion(tmp_path, monkeypatch):
    pm = ProcessManager()
    LMStudioClient._instance = None
    lms_client = LMStudioClient()
    lms_client.set_process_manager(pm)

    model_file = tmp_path / "test_model.gguf"
    model_file.write_text("gguf_bytes")
    monkeypatch.setattr("services.server_config.ServerConfigResolver.resolve_model_path", lambda m: model_file)
    monkeypatch.setattr(lms_client, "is_model_loaded", lambda m: False)
    monkeypatch.setattr(lms_client, "check_health", lambda: (False, ""))

    pm.is_host_ram_oom_failure = True
    pm.is_vram_oom_failure = False
    pm.last_error = "Host RAM Out of Memory: unable to allocate CUDA_Host buffer"

    start_calls = []

    def mock_start_ok_on_retry(model_identifier=None, context_length=None, gpu_layers=None, skip_kv_restore=False, **kwargs):
        start_calls.append({
            "gpu_layers": gpu_layers,
            "skip_kv_restore": skip_kv_restore,
            "force_no_pinned": getattr(pm, "_force_cuda_no_pinned", False),
        })
        return len(start_calls) > 1

    pm.start_llama_server_sync = mock_start_ok_on_retry
    assert lms_client.ensure_model_loaded(preferred_model="test_model", gpu_ratio="1.0") is True
    assert len(start_calls) == 2
    assert start_calls[1]["skip_kv_restore"] is True
    assert start_calls[1]["gpu_layers"] == start_calls[0]["gpu_layers"]
    assert start_calls[1]["force_no_pinned"] is True

    pm.start_llama_server_sync = lambda **kwargs: False
    with pytest.raises(LlamaServerStartupError) as exc_info:
        lms_client.ensure_model_loaded(preferred_model="test_model", gpu_ratio="1.0")
    assert "GGML_CUDA_NO_PINNED=1" in str(exc_info.value)


def test_connection_error_diagnostics_on_crashed_headless_server(monkeypatch):
    pm = ProcessManager()
    pm._server_state = ServerState.READY
    LMStudioClient._instance = None
    lms_client = LMStudioClient()
    lms_client.set_process_manager(pm)

    mock_proc = MagicMock()
    mock_proc.poll.return_value = 3221225477
    pm._llama_process = mock_proc
    pm.last_error = "Access violation in tensor compute"

    monkeypatch.setattr(pm, "has_headless_server", lambda: True)
    monkeypatch.setattr(lms_client, "is_model_loaded", lambda m: True)
    lms_client._last_loaded_model_id = "test-model"
    lms_client._current_loaded_ctx = 16384
    monkeypatch.setattr(
        lms_client._persistent_session,
        "post",
        lambda *a, **k: (_ for _ in ()).throw(requests.exceptions.ConnectionError("WinError 10054")),
    )

    with pytest.raises(ConnectionError) as exc_info:
        lms_client.chat_completion(model="test-model", context_length=8192, messages=[{"role": "user", "content": "hi"}])
    assert "Локальный процесс llama-server аварийно завершился (код 3221225477)" in str(exc_info.value)


def test_layer_budgeter_ram_not_clamped_by_small_pagefile(monkeypatch):
    class FakeMemoryStatus:
        def __init__(self, phys_mb, pagefile_mb):
            self.ullAvailPhys = int(phys_mb * 1024 * 1024)
            self.ullAvailPageFile = int(pagefile_mb * 1024 * 1024)

    fake_stat = FakeMemoryStatus(phys_mb=6000.0, pagefile_mb=800.0)

    def mock_global_mem_status(byref_stat):
        byref_stat._obj.ullAvailPhys = fake_stat.ullAvailPhys
        byref_stat._obj.ullAvailPageFile = fake_stat.ullAvailPageFile
        return 1

    monkeypatch.setattr(sys, "platform", "win32")
    if hasattr(ctypes, "windll"):
        monkeypatch.setattr(ctypes.windll.kernel32, "GlobalMemoryStatusEx", mock_global_mem_status)
    assert LayerBudgeter.get_available_host_memory_mb() >= 6000.0


def test_process_manager_ubatch_and_asymmetric_kv_cli_flags(caplog):
    pm = ProcessManager()
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"status": "ok"}

    for fa_enabled, exp_ctk, exp_ctv, exp_cache_arg in [
        (True, "q8_0", "q4_0", "q8_0_q4_0"),
        (False, "f16", "f16", "f16"),
    ]:
        captured_cmd = []

        def fake_popen(cmd, *args, **kwargs):
            captured_cmd.extend(cmd)
            mp = MagicMock()
            mp.poll.return_value = None
            mp.pid = 9999
            mp.stdout.readline.side_effect = ["HTTP server listening\n", ""]
            return mp

        with patch("services.process_manager.ServerConfigResolver.resolve_server_exe", return_value=Path("C:/bin/llama-server.exe")), \
             patch("services.process_manager.ServerConfigResolver.resolve_model_path", return_value=Path("C:/models/test.gguf")), \
             patch("services.process_manager.ServerConfigResolver.resolve_mmproj_for_model", return_value=None), \
             patch("services.process_manager.ServerConfigResolver.resolve_cuda_dir", return_value=None), \
             patch("services.process_manager.ServerConfigResolver.load_ini", return_value={"ubatch_size": "256"}), \
             patch("utils.config_manager.ConfigManager.load_config", return_value={"kv_cache_type": "q8_0_q4_0", "flash_attention_enabled": fa_enabled}), \
             patch.object(pm, "inspect_port_occupant", return_value=(False, None, None)), \
             patch.object(LayerBudgeter, "calculate_layer_offload", return_value=(40, True, "OK", {})) as mock_budget, \
             patch("subprocess.Popen", side_effect=fake_popen), \
             patch("pathlib.Path.exists", return_value=True), \
             patch("requests.get", return_value=mock_resp):
            pm.start_llama_server_sync(model_identifier="test_model", context_length=8192)

        assert captured_cmd[captured_cmd.index("-b") + 1] == "512"
        assert captured_cmd[captured_cmd.index("-ub") + 1] == "256"
        assert captured_cmd[captured_cmd.index("-ctk") + 1] == exp_ctk
        assert captured_cmd[captured_cmd.index("-ctv") + 1] == exp_ctv
        assert mock_budget.call_args.kwargs.get("cache_type") == exp_cache_arg
        assert mock_budget.call_args.kwargs.get("ubatch_size") == 256


def test_save_kv_slot_waits_for_slot_idle(mock_kv_dir):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._llama_process.poll.return_value = None
    pm._current_running_port = 1234
    pm._current_running_model_path = "C:/models/gemma-3-12b.gguf"

    call_sequence = []
    lock_acquired_during_get = []

    def fake_get(url, timeout=0.3):
        call_sequence.append(("GET", url))
        # Verify _process_lock is not held while polling /slots
        can_acquire = pm._process_lock.acquire(blocking=False)
        lock_acquired_during_get.append(can_acquire)
        if can_acquire:
            pm._process_lock.release()
        resp = MagicMock(status_code=200)
        if len(call_sequence) < 2:
            resp.json.return_value = [{"id": 0, "is_processing": True}]
        else:
            resp.json.return_value = [{"id": 0, "is_processing": False}]
        return resp

    def fake_post(url, json=None, timeout=15.0):
        call_sequence.append(("POST", url))
        return MagicMock(status_code=200)

    with patch("requests.get", side_effect=fake_get), \
         patch("requests.post", side_effect=fake_post), \
         patch("services.server_config.ServerConfigResolver.resolve_model_path", return_value=Path("C:/models/gemma-3-12b.gguf")), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("os.path.getmtime", return_value=1700000000.0):
        assert pm._save_kv_slot_for_eviction() is True

    assert call_sequence == [
        ("GET", "http://127.0.0.1:1234/slots"),
        ("GET", "http://127.0.0.1:1234/slots"),
        ("POST", "http://127.0.0.1:1234/slots/0?action=save"),
    ]
    assert all(lock_acquired_during_get)
    assert (mock_kv_dir / "slot_metadata.json").exists()


@pytest.mark.parametrize("get_behavior", [
    "http_404",
    "conn_error",
    "timeout",
    "bad_json",
])
def test_save_kv_slot_idle_wait_handles_404_and_network_errors(mock_kv_dir, get_behavior):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._llama_process.poll.return_value = None
    pm._current_running_port = 1234
    pm._current_running_model_path = "C:/models/gemma-3-12b.gguf"

    def fake_get(url, timeout=0.3):
        if get_behavior == "http_404":
            return MagicMock(status_code=404)
        if get_behavior == "conn_error":
            raise requests.exceptions.ConnectionError("refused")
        if get_behavior == "timeout":
            raise requests.exceptions.Timeout("timed out")
        resp = MagicMock(status_code=200)
        resp.json.side_effect = ValueError("invalid json")
        return resp

    with patch("requests.get", side_effect=fake_get), \
         patch("requests.post", return_value=MagicMock(status_code=200)) as mock_post, \
         patch("services.server_config.ServerConfigResolver.resolve_model_path", return_value=Path("C:/models/gemma-3-12b.gguf")), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("os.path.getmtime", return_value=1700000000.0):
        assert pm._save_kv_slot_for_eviction() is True
        mock_post.assert_called_once()


@pytest.mark.parametrize("busy_payload,idle_payload", [
    ([{"id": 0, "is_processing": True}], [{"id": 0, "is_processing": False}]),
    ([{"id": 0, "state": 1}], [{"id": 0, "state": 0}]),
    ({"slots": [{"id": 0, "state": 1}]}, {"slots": [{"id": 0, "state": 0}]}),
    ({"0": {"is_processing": True}}, {"0": {}}),
])
def test_save_kv_slot_slot_state_variants(busy_payload, idle_payload):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._llama_process.poll.return_value = None

    responses = [
        MagicMock(status_code=200, json=lambda p=busy_payload: p),
        MagicMock(status_code=200, json=lambda p=idle_payload: p),
    ]
    with patch("requests.get", side_effect=responses) as mock_get:
        assert pm._wait_slot_idle(port=1234, slot_id=0, timeout_s=1.5) is True
        assert mock_get.call_count == 2


def test_save_kv_slot_retries_on_transient_500_then_succeeds(mock_kv_dir):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._llama_process.poll.return_value = None
    pm._current_running_port = 1234
    pm._current_running_model_path = "C:/models/gemma-4-12b.gguf"

    mock_idle_resp = MagicMock(status_code=200)
    mock_idle_resp.json.return_value = [{"id": 0, "is_processing": False}]
    resp_500 = MagicMock(status_code=500, text="Unable to save slot: incomplete context checkpoints")
    resp_200 = MagicMock(status_code=200)

    with patch("requests.get", return_value=mock_idle_resp), \
         patch("requests.post", side_effect=[resp_500, resp_200]) as mock_post, \
         patch("services.server_config.ServerConfigResolver.resolve_model_path", return_value=Path("C:/models/gemma-4-12b.gguf")), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("os.path.getmtime", return_value=1700000000.0):
        assert pm._save_kv_slot_for_eviction() is True
        assert mock_post.call_count == 2
        assert (mock_kv_dir / "slot_metadata.json").exists()


def test_save_kv_slot_fails_cleanly_after_retry_exhaustion(mock_kv_dir):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._llama_process.poll.return_value = None
    pm._server_state = ServerState.READY
    pm._current_running_port = 1234
    pm._current_running_model_path = "C:/models/gemma-4-12b.gguf"

    mock_idle_resp = MagicMock(status_code=200)
    mock_idle_resp.json.return_value = [{"id": 0, "is_processing": False}]
    resp_500 = MagicMock(status_code=500, text="Unable to save slot: incomplete context checkpoints")
    resp_503 = MagicMock(status_code=503, text="Slot busy")

    with patch("requests.get", return_value=mock_idle_resp), \
         patch("requests.post", side_effect=[resp_500, resp_503, resp_500]) as mock_post, \
         patch("services.server_config.ServerConfigResolver.resolve_model_path", return_value=Path("C:/models/gemma-4-12b.gguf")), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("os.path.getmtime", return_value=1700000000.0), \
         patch.object(pm, "_kill_llama_server_instance") as mock_kill:
        assert pm.evict_llm_for_forge_sync() is True
        assert mock_post.call_count == 3
        mock_kill.assert_called_once_with(for_forge_eviction=True)

    assert not (mock_kv_dir / "slot_metadata.json").exists()


@pytest.mark.parametrize("active_ctx,expected_step", [
    (4096, "512"),
    (8192, "512"),
    (14336, "896"),
    (24576, "1536"),
    (65536, "2048"),
])
def test_swa_checkpoint_min_step_adaptive_calculation(tmp_path, active_ctx, expected_step):
    from services.server_config import ServerConfigResolver, _CHECKPOINT_MIN_STEP_SUPPORT_CACHE

    fake_exe = tmp_path / "llama-server.exe"
    fake_exe.write_text("exe")
    _CHECKPOINT_MIN_STEP_SUPPORT_CACHE.clear()

    with patch.object(
        ServerConfigResolver,
        "_probe_server_help",
        return_value=(str(fake_exe).lower(), "  --checkpoint-min-step N  min step"),
    ):
        args = ServerConfigResolver.resolve_swa_checkpoint_args(
            server_exe=fake_exe,
            active_ctx=active_ctx,
            is_swa=True,
        )
        assert args == ["--checkpoint-min-step", expected_step]
        assert ServerConfigResolver.resolve_swa_checkpoint_args(
            server_exe=fake_exe,
            active_ctx=active_ctx,
            is_swa=False,
        ) == []


def test_swa_checkpoint_min_step_skipped_for_legacy_binary_and_injected_in_cli(tmp_path):
    from services.server_config import ServerConfigResolver, _CHECKPOINT_MIN_STEP_SUPPORT_CACHE

    legacy_exe = tmp_path / "llama-server-old.exe"
    legacy_exe.write_text("old")
    modern_exe = tmp_path / "llama-server-new.exe"
    modern_exe.write_text("new")
    _CHECKPOINT_MIN_STEP_SUPPORT_CACHE.clear()

    with patch.object(
        ServerConfigResolver,
        "_probe_server_help",
        return_value=(str(legacy_exe).lower(), "  --ctx-size N"),
    ):
        assert ServerConfigResolver.resolve_swa_checkpoint_args(
            server_exe=legacy_exe,
            active_ctx=14336,
            is_swa=True,
        ) == []

    pm = ProcessManager()
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"status": "ok"}
    captured_cmd = []

    def fake_popen(cmd, *args, **kwargs):
        captured_cmd.extend(cmd)
        mp = MagicMock()
        mp.poll.return_value = None
        mp.pid = 9999
        mp.stdout.readline.side_effect = ["HTTP server listening\n", ""]
        return mp

    with patch("services.process_manager.ServerConfigResolver.resolve_server_exe", return_value=modern_exe), \
         patch("services.process_manager.ServerConfigResolver.resolve_model_path", return_value=Path("C:/models/gemma-4.gguf")), \
         patch("services.process_manager.ServerConfigResolver.resolve_mmproj_for_model", return_value=None), \
         patch("services.process_manager.ServerConfigResolver.resolve_cuda_dir", return_value=None), \
         patch("services.process_manager.ServerConfigResolver.load_ini", return_value={}), \
         patch("services.process_manager.ServerConfigResolver._probe_server_help", return_value=(str(modern_exe).lower(), "--checkpoint-min-step --load-mode")), \
         patch("utils.config_manager.ConfigManager.load_config", return_value={"flash_attention_enabled": True}), \
         patch.object(pm, "inspect_port_occupant", return_value=(False, None, None)), \
         patch.object(LayerBudgeter, "parse_gguf_metadata", return_value={"sliding_window": 1024}), \
         patch.object(LayerBudgeter, "calculate_layer_offload", return_value=(40, True, "OK", {})), \
         patch("subprocess.Popen", side_effect=fake_popen), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("requests.get", return_value=mock_resp):
        pm.start_llama_server_sync(model_identifier="gemma-4", context_length=14336)

    assert "--checkpoint-min-step" in captured_cmd
    assert captured_cmd[captured_cmd.index("--checkpoint-min-step") + 1] == "896"


@pytest.mark.parametrize(
    "reason",
    ["app_shutdown", "forge_eviction", "slot_cache_cleared", "session_switch"],
)
def test_kv_cache_invalidation_preserves_session_context(
    mock_kv_dir,
    isolated_session_storage,
    reason,
):
    from services.session_manager import SessionManager
    from ui.main_window import MainWindow

    session = SessionManager.create_session(
        mode="assistant",
        title="KV context",
        model_id="model-a",
    )
    sid = session["id"]
    ctx = ContextSnapshot(
        session_id=sid,
        turn_id="turn-1",
        limit_tokens=28672,
        used_tokens=1200,
        reserved_output_tokens=4096,
        source="server_usage",
        system_tokens=800,
        history_tokens=1400,
        limit_source="mode_config",
        runtime_limit_tokens=28672,
        model_id="model-a",
        backend_kind="llama_server",
        context_epoch=0,
    )
    session["metrics"] = SessionMetrics(
        session_id=sid,
        context_epoch=0,
        last_context=ctx,
    ).to_dict()
    SessionManager.save_session(session)

    store = TelemetryStore(ServiceStateStore())
    store.bind_session(session)
    assert store.snapshot().context is not None

    fake_window = SimpleNamespace(current_session=session, telemetry_store=store)
    MainWindow._on_kv_cache_invalidated(fake_window, reason)

    snapshot = store.snapshot()
    assert snapshot.context is not None
    assert snapshot.context.limit_tokens == 28672

    reloaded = SessionManager.load_session(sid)
    assert reloaded is not None
    persisted = SessionMetrics.from_dict(reloaded.get("metrics"), session_id=sid)
    assert persisted.last_context is not None
    assert persisted.last_context.limit_tokens == 28672
    assert persisted.last_context.used_tokens == 1200


def test_clear_kv_slot_cache_suppresses_signal_for_keep_or_emit_false(mock_kv_dir):
    pm = ProcessManager()
    signals = []
    pm.kv_cache_invalidated.connect(signals.append)

    keep_file = mock_kv_dir / "evicted_slot_0_keep.bin"
    other_file = mock_kv_dir / "evicted_slot_0_other.bin"
    meta_file = mock_kv_dir / "slot_metadata.json"
    keep_file.write_bytes(b"keep")
    other_file.write_bytes(b"other")
    meta_file.write_text('{"filename": "evicted_slot_0_keep.bin"}', encoding="utf-8")

    pm.clear_kv_slot_cache(keep_filename=keep_file.name, reason="forge_eviction")
    assert keep_file.exists()
    assert not other_file.exists()
    assert meta_file.exists()
    assert signals == []

    pm.clear_kv_slot_cache(reason="app_shutdown", emit_signal=False)
    assert not keep_file.exists()
    assert not meta_file.exists()
    assert signals == []

    pm.clear_kv_slot_cache(reason="slot_cache_cleared")
    assert signals == ["slot_cache_cleared"]


def test_shutdown_all_preserves_saved_slot_with_short_save_timeout(monkeypatch):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._llama_process.poll.return_value = None
    pm._server_state = ServerState.READY
    save_mock = MagicMock(return_value=True)
    monkeypatch.setattr(pm, "_save_kv_slot_for_eviction", save_mock)
    monkeypatch.setattr(pm, "_kill_llama_server_instance", MagicMock())
    monkeypatch.setattr(pm, "unload_all_lms_models", MagicMock())
    monkeypatch.setattr("services.process_manager.psutil.process_iter", lambda *a, **k: [])

    pm.shutdown_all(session_id="sess-shutdown", preserve_kv_slot=True)

    save_mock.assert_called_once_with(
        session_id="sess-shutdown",
        http_timeout=4.0,
        max_attempts=1,
        idle_timeout_s=1.0,
    )
    pm._kill_llama_server_instance.assert_called_once_with(
        for_forge_eviction=False,
        preserve_kv_slot=True,
    )
    pm.unload_all_lms_models.assert_called_once_with()


def test_failed_slot_save_leaves_existing_metadata_and_removes_partial_dump(mock_kv_dir):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._llama_process.poll.return_value = None
    pm._current_running_port = 1234
    pm._current_running_model_path = "C:/models/new-model.gguf"
    pm._current_running_ctx = 8192
    pm._current_running_ngl = 32
    pm._current_total_layers = 32
    pm._current_running_ctk = "q8_0"
    pm._current_running_ctv = "q8_0"
    pm._current_running_fa = "on"

    old_bin = mock_kv_dir / "evicted_slot_0_old.bin"
    old_bin.write_bytes(b"old")
    meta_file = mock_kv_dir / "slot_metadata.json"
    old_meta = '{"filename": "evicted_slot_0_old.bin", "session_id": "sess-old"}'
    meta_file.write_text(old_meta, encoding="utf-8")

    idle_resp = MagicMock(status_code=200)
    idle_resp.json.return_value = [{"id": 0, "is_processing": False}]
    failed_resp = MagicMock(status_code=500, text="save failed")

    with patch("requests.get", return_value=idle_resp), \
         patch("requests.post", return_value=failed_resp) as mock_post, \
         patch("services.server_config.ServerConfigResolver.resolve_model_path", return_value=Path("C:/models/new-model.gguf")):
        assert pm._save_kv_slot_for_eviction(
            session_id="sess-new",
            http_timeout=4.0,
            max_attempts=1,
            idle_timeout_s=1.0,
        ) is False
        assert mock_post.call_args.kwargs["timeout"] == 4.0

    assert meta_file.read_text(encoding="utf-8") == old_meta
    assert list(mock_kv_dir.glob("evicted_slot_0_*.bin")) == [old_bin]


@pytest.mark.parametrize(
    "mismatch_field,mismatch_value",
    [
        ("model_path", "other-directory/model.gguf"),
        ("session_id", "sess-other"),
    ],
)
def test_kv_restore_rejects_full_path_or_session_mismatch(
    mock_kv_dir,
    tmp_path,
    mismatch_field,
    mismatch_value,
):
    pm = ProcessManager()
    saved_model = (tmp_path / "models-a" / "model.gguf").resolve()
    other_model = (tmp_path / "models-b" / "model.gguf").resolve()
    slot_file = mock_kv_dir / "evicted_slot_0_test.bin"
    slot_file.write_bytes(b"slotdata")
    meta_file = mock_kv_dir / "slot_metadata.json"
    saved_meta = {
        "filename": slot_file.name,
        "model_path": str(saved_model),
        "model_mtime": 100.0,
        "context_length": 8192,
        "gpu_layers": 32,
        "kv_cache_type_k": "q8_0",
        "kv_cache_type_v": "q8_0",
        "flash_attn": "on",
        "mtp_enabled": False,
        "mtp_draft_max": 0,
        "session_id": "sess-current",
    }
    meta_file.write_text(json.dumps(saved_meta), encoding="utf-8")

    expected_meta = dict(saved_meta)
    if mismatch_field == "model_path":
        expected_meta["model_path"] = str(other_model)
    else:
        expected_meta["session_id"] = mismatch_value

    with patch("requests.post") as mock_post:
        assert pm._restore_kv_slot_after_start(expected_meta) is False
        mock_post.assert_not_called()

    assert not meta_file.exists()
    assert not slot_file.exists()


def test_saved_kv_slot_survives_new_process_manager_and_full_restore(
    mock_kv_dir,
    tmp_path,
    monkeypatch,
):
    model_file = tmp_path / "model.gguf"
    model_file.write_bytes(b"gguf-model")
    server_exe = tmp_path / "llama-server.exe"
    server_exe.write_bytes(b"exe")

    def fake_get(url, timeout=0.35, **kwargs):
        resp = MagicMock(status_code=200)
        if url.endswith("/slots"):
            resp.json.return_value = [{"id": 0, "is_processing": False}]
        else:
            resp.json.return_value = {"data": [{"id": "model.gguf"}]}
        return resp

    def fake_post(url, json=None, timeout=5.0, **kwargs):
        resp = MagicMock(status_code=200)
        if "action=save" in url:
            (mock_kv_dir / json["filename"]).write_bytes(b"slot-bytes")
        return resp

    monkeypatch.setattr("requests.get", fake_get)
    monkeypatch.setattr("requests.post", fake_post)
    monkeypatch.setattr(
        "services.process_manager.ServerConfigResolver.resolve_model_path",
        lambda *_a, **_k: model_file,
    )

    pm1 = ProcessManager()
    pm1._llama_process = MagicMock()
    pm1._llama_process.poll.return_value = None
    pm1._current_running_port = 1234
    pm1._current_running_model_path = str(model_file)
    pm1._current_running_ctx = 8192
    pm1._current_running_ngl = 48
    pm1._current_total_layers = 48
    pm1._current_running_ctk = "q8_0"
    pm1._current_running_ctv = "q8_0"
    pm1._current_running_fa = "on"
    assert pm1._save_kv_slot_for_eviction(session_id="sess-persist") is True

    meta_file = mock_kv_dir / "slot_metadata.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    slot_file = mock_kv_dir / meta["filename"]
    assert meta["model_path"] == str(model_file.resolve())
    assert meta["session_id"] == "sess-persist"
    assert slot_file.exists()

    pm2 = ProcessManager()
    assert meta_file.exists()
    assert slot_file.exists()
    pm2.set_active_session_id("sess-persist")

    monkeypatch.setattr(
        "services.process_manager.ServerConfigResolver.resolve_server_exe",
        lambda *_a, **_k: server_exe,
    )
    monkeypatch.setattr(
        "services.process_manager.ServerConfigResolver.resolve_server_profile_for_model",
        lambda *_a, **_k: "standard",
    )
    monkeypatch.setattr(
        "services.process_manager.ServerConfigResolver.resolve_mmproj_for_model",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "services.process_manager.ServerConfigResolver.resolve_cuda_dir",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "services.process_manager.ServerConfigResolver.resolve_mmap_disable_args",
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr(
        "services.process_manager.ServerConfigResolver.resolve_mtp_draft_for_model",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "services.process_manager.ServerConfigResolver.load_ini",
        lambda: {
            "host": "127.0.0.1",
            "port": 1234,
            "default_context": 8192,
        },
    )
    monkeypatch.setattr(
        "services.layer_budgeter.LayerBudgeter.parse_gguf_metadata",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        "utils.config_manager.ConfigManager.load_config",
        staticmethod(
            lambda: {
                "kv_cache_type": "q8_0_q8_0",
                "flash_attention_enabled": True,
                "mtp_enabled": False,
            }
        ),
    )
    monkeypatch.setattr("services.process_manager.psutil.process_iter", lambda *a, **k: [])
    pm2.inspect_port_occupant = lambda *_a, **_k: (False, None, None)
    pm2.is_port_open = lambda *_a, **_k: False

    fake_proc = MagicMock()
    fake_proc.pid = 9999
    fake_proc.poll.return_value = None
    fake_proc.stdout.readline.side_effect = ["", ""]
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: fake_proc)

    try:
        ok = pm2.start_llama_server_sync(
            model_identifier=str(model_file),
            context_length=8192,
            gpu_layers=48,
        )
    finally:
        try:
            if pm2._llama_log_file and not pm2._llama_log_file.closed:
                pm2._llama_log_file.close()
        except Exception:
            pass

    assert ok is True
    assert pm2.server_state == ServerState.READY
    assert not meta_file.exists()
    assert not slot_file.exists()

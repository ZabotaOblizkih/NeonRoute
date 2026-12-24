from pathlib import Path
from unittest.mock import MagicMock

import services.process_manager as pm_mod
from services.process_manager import ProcessManager, ServerState


VULKAN_OOM_LOG = """===== NeonRoute llama-server start: process_generation=1 pid=10700 started_at=1798150479.523 =====
0.00.045.769 I srv  llama_server: initializing ...
0.00.054.510 I srv    load_model: loading model 'Gemma-4-E2B-Uncensored-HauhauCS-Aggressive-Q4_K_P.gguf'
0.00.904.404 W load: override 'tokenizer.ggml.add_bos_token' to 'true' for Gemma4
0.01.554.749 E llama_model_load: error loading model: vk::Queue::submit: ErrorOutOfDeviceMemory
0.01.554.763 E llama_model_load_from_file_impl: failed to load model
0.01.566.985 E cmn  common_init_: failed to load model 'Gemma-4-E2B-Uncensored-HauhauCS-Aggressive-Q4_K_P.gguf'
0.01.566.992 E srv    load_model: failed to load model, 'Gemma-4-E2B-Uncensored-HauhauCS-Aggressive-Q4_K_P.gguf'
0.01.641.786 I srv    operator(): operator(): cleaning up before exit...
0.01.698.744 E srv  server_run_i: exiting due to model loading error
"""


def _write_llama_log(tmp_path: Path, monkeypatch, content: str) -> None:
    (tmp_path / "llama_server.log").write_text(content, encoding="utf-8")
    monkeypatch.setattr(pm_mod, "LOGS_DIR", tmp_path)


def test_extract_llama_startup_error_detects_vulkan_oom(tmp_path, monkeypatch):
    _write_llama_log(tmp_path, monkeypatch, VULKAN_OOM_LOG)
    pm = ProcessManager()

    msg, is_oom = pm._extract_llama_startup_error()

    assert is_oom is True
    assert pm.is_vram_oom_failure is True
    assert pm.is_host_ram_oom_failure is False
    assert "VRAM Out of Memory" in msg
    assert "ErrorOutOfDeviceMemory" in msg
    assert "exiting due to model loading error" not in msg


def test_extract_llama_startup_error_prefers_specific_oom_line_over_generic_error(tmp_path, monkeypatch):
    log = (
        "0.01.100 E ggml_cuda_init: cudaMalloc failed: out of memory\n"
        "0.01.200 E srv  server_run_i: exiting due to model loading error\n"
    )
    _write_llama_log(tmp_path, monkeypatch, log)
    pm = ProcessManager()

    msg, is_oom = pm._extract_llama_startup_error()

    assert is_oom is True
    assert pm.is_vram_oom_failure is True
    assert "CUDA Out of Memory" in msg
    assert "cudaMalloc failed" in msg
    assert "exiting due to model loading error" not in msg


def test_extract_llama_startup_error_detects_host_ram_oom(tmp_path, monkeypatch):
    log = (
        "0.01.100 E ggml_backend: std::bad_alloc\n"
        "0.01.200 E srv  server_run_i: exiting due to model loading error\n"
    )
    _write_llama_log(tmp_path, monkeypatch, log)
    pm = ProcessManager()

    msg, is_oom = pm._extract_llama_startup_error()

    assert is_oom is True
    assert pm.is_host_ram_oom_failure is True
    assert pm.is_vram_oom_failure is False
    assert "bad_alloc" in msg


def test_compute_vram_oom_retry_ngl():
    assert pm_mod.compute_vram_oom_retry_ngl(attempted_ngl=16, fallback_ngl=None) == 12
    assert pm_mod.compute_vram_oom_retry_ngl(attempted_ngl=2, fallback_ngl=None) == 0
    assert pm_mod.compute_vram_oom_retry_ngl(attempted_ngl=0, fallback_ngl=None) is None
    assert pm_mod.compute_vram_oom_retry_ngl(attempted_ngl=None, fallback_ngl=20) == 16


def test_run_lms_start_retries_once_on_vram_oom(monkeypatch):
    pm = ProcessManager()
    pm.lm_client = MagicMock()
    pm.lm_client._last_loaded_model_id = "gemma-4-e2b.gguf"
    pm.lm_client._current_loaded_ctx = 20480
    pm._server_state = ServerState.STOPPED

    monkeypatch.setattr(pm, "has_headless_server", lambda: True)
    monkeypatch.setattr(pm, "is_lm_studio_running", lambda: False)

    calls = []

    def fake_start(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            pm._last_attempted_ngl = 16
            pm.is_vram_oom_failure = True
            return False
        pm.is_vram_oom_failure = False
        return True

    monkeypatch.setattr(pm, "start_llama_server_sync", fake_start)

    emitted = []
    monkeypatch.setattr(pm, "_safe_emit", lambda *args: emitted.append(args))

    pm._run_lms_start()

    assert len(calls) == 2
    assert calls[0]["model_identifier"] == "gemma-4-e2b.gguf"
    assert calls[0]["context_length"] == 20480
    assert calls[1]["gpu_layers"] == 12
    assert calls[1]["context_length"] == 20480
    assert ("action_completed", "lms_start", True, "LLM сервер успешно запущен.") in emitted


def test_run_lms_start_does_not_retry_on_non_oom_error(monkeypatch):
    pm = ProcessManager()
    pm.lm_client = MagicMock()
    pm.lm_client._last_loaded_model_id = "gemma-4-e2b.gguf"
    pm.lm_client._current_loaded_ctx = 20480
    pm._server_state = ServerState.STOPPED

    monkeypatch.setattr(pm, "has_headless_server", lambda: True)
    monkeypatch.setattr(pm, "is_lm_studio_running", lambda: False)

    calls = []

    def fake_start(**kwargs):
        calls.append(kwargs)
        pm._last_attempted_ngl = 16
        pm.is_vram_oom_failure = False
        return False

    monkeypatch.setattr(pm, "start_llama_server_sync", fake_start)

    emitted = []
    monkeypatch.setattr(pm, "_safe_emit", lambda *args: emitted.append(args))

    pm._run_lms_start()

    assert len(calls) == 1
    assert ("action_completed", "lms_start", False, "Не удалось запустить LLM сервер.") in emitted


def test_run_lms_load_retries_once_on_vram_oom(monkeypatch):
    pm = ProcessManager()
    monkeypatch.setattr(pm, "has_headless_server", lambda: True)
    monkeypatch.setattr(pm, "_set_server_state", lambda *args, **kwargs: None)

    calls = []

    def fake_start(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            pm._last_attempted_ngl = 16
            pm.is_vram_oom_failure = True
            return False
        pm.is_vram_oom_failure = False
        return True

    monkeypatch.setattr(pm, "start_llama_server_sync", fake_start)

    emitted = []
    pm.action_completed.connect(lambda *args: emitted.append(args))

    pm._run_lms_load("gemma-4-e2b.gguf", device_mode="Auto")

    assert len(calls) == 2
    assert calls[1]["gpu_layers"] == 12
    assert emitted[-1][:2] == ("lms_load", True)


def test_restart_llama_server_async_retries_once_on_vram_oom(monkeypatch):
    pm = ProcessManager()
    pm.lm_client = MagicMock()
    pm.lm_client._last_loaded_model_id = "gemma-4-e2b.gguf"

    calls = []

    def fake_start(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            pm._last_attempted_ngl = 16
            pm.is_vram_oom_failure = True
            return False
        pm.is_vram_oom_failure = False
        return True

    monkeypatch.setattr(pm, "start_llama_server_sync", fake_start)

    emitted = []
    pm.action_completed.connect(lambda *args: emitted.append(args))

    class ImmediateThread:
        def __init__(self, target, daemon=True):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr(pm_mod.threading, "Thread", ImmediateThread)

    pm.restart_llama_server_async()

    assert len(calls) == 2
    assert calls[0]["force_restart"] is True
    assert calls[1]["force_restart"] is True
    assert calls[1]["gpu_layers"] == 12
    assert emitted[-1][:2] == ("lms_restart", True)

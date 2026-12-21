"""Tests for ProcessManager runtime context evidence and process generations."""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock

import pytest
import requests

from services.layer_budgeter import LayerBudgeter
from services.process_manager import (
    ProcessManager,
    RuntimeContextEvidence,
)
from services.server_config import ServerConfigResolver
from utils.config_manager import ConfigManager
import services.process_manager as process_manager_module


@pytest.fixture
def start_harness(tmp_path, monkeypatch):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    model = tmp_path / "runtime-model.gguf"
    model.write_bytes(b"GGUF")
    server_exe = tmp_path / "llama-server.exe"
    server_exe.write_bytes(b"EXE")

    monkeypatch.setattr(process_manager_module, "LOGS_DIR", logs_dir)
    monkeypatch.setattr(
        ServerConfigResolver,
        "resolve_server_exe",
        lambda *_a, **_k: server_exe,
    )
    monkeypatch.setattr(
        ServerConfigResolver,
        "resolve_model_path",
        lambda *_a, **_k: model,
    )
    monkeypatch.setattr(
        ServerConfigResolver,
        "resolve_server_profile_for_model",
        lambda *_a, **_k: "standard",
    )
    monkeypatch.setattr(
        ServerConfigResolver,
        "resolve_mmproj_for_model",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        ServerConfigResolver,
        "resolve_cuda_dir",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        ServerConfigResolver,
        "resolve_mmap_disable_args",
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr(
        ServerConfigResolver,
        "resolve_mtp_draft_for_model",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        ServerConfigResolver,
        "resolve_swa_checkpoint_args",
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr(
        ServerConfigResolver,
        "load_ini",
        lambda: {
            "host": "127.0.0.1",
            "port": 1234,
            "default_context": 8192,
            "gpu_layers": 99,
            "flash_attn": "on",
            "cache_type_k": "q8_0",
            "cache_type_v": "q8_0",
            "parallel_slots": 1,
            "no_mmap": True,
        },
    )
    monkeypatch.setattr(
        ConfigManager,
        "load_config",
        staticmethod(
            lambda: {
                "kv_cache_type": "q8_0",
                "flash_attention_enabled": True,
                "mtp_enabled": False,
            }
        ),
    )
    monkeypatch.setattr(
        LayerBudgeter,
        "parse_gguf_metadata",
        staticmethod(lambda _path: {}),
    )
    monkeypatch.setattr(
        "services.process_manager.Win32JobManager.get_instance",
        lambda: MagicMock(assign_process=MagicMock(return_value=False)),
    )
    return {
        "model": model,
        "logs_dir": logs_dir,
    }


def _fake_process_factory(pids):
    spawned = []

    def _spawn(*_args, **_kwargs):
        proc = MagicMock()
        proc.pid = pids[len(spawned)]
        proc.poll.return_value = None
        proc.stdout.readline.return_value = ""
        spawned.append(proc)
        return proc

    return _spawn, spawned


def _start_once(pm, model, monkeypatch, force_restart=True):
    monkeypatch.setattr(
        pm,
        "inspect_port_occupant",
        lambda _port: (False, None, None),
    )
    monkeypatch.setattr(pm, "_wait_for_server_ready", lambda **_kwargs: True)
    monkeypatch.setattr(
        pm,
        "_restore_kv_slot_after_start",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        pm,
        "_query_runtime_context_from_props",
        lambda **_kwargs: False,
    )
    monkeypatch.setattr(
        pm,
        "_kill_llama_server_instance",
        MagicMock(return_value=None),
    )
    return pm.start_llama_server_sync(
        model_identifier=str(model),
        context_length=8192,
        gpu_layers=48,
        force_restart=force_restart,
    )


def test_process_generation_restart_resets_evidence_and_appends_marker(
    start_harness,
    monkeypatch,
):
    pm = ProcessManager()
    log_path = start_harness["logs_dir"] / "llama_server.log"
    log_path.write_text("seed-log-line\n", encoding="utf-8")

    pm._process_generation = 7
    pm._runtime_context = RuntimeContextEvidence(
        context_tokens=4096,
        source="server_props",
        generation=7,
        slots_total=1,
    )

    spawn, _ = _fake_process_factory([2222, 2223])
    monkeypatch.setattr(subprocess, "Popen", spawn)
    try:
        assert _start_once(pm, start_harness["model"], monkeypatch) is True
        assert pm._process_generation == 8
        assert pm._runtime_context == RuntimeContextEvidence(
            context_tokens=8192,
            source="process_args",
            generation=8,
            slots_total=None,
        )
        assert pm._current_running_pid == 2222
        assert pm._current_running_started_at is not None

        pm._runtime_context = RuntimeContextEvidence(
            context_tokens=16384,
            source="server_props",
            generation=8,
            slots_total=1,
        )
        assert _start_once(pm, start_harness["model"], monkeypatch) is True
        assert pm._process_generation == 9
        assert pm._runtime_context == RuntimeContextEvidence(
            context_tokens=8192,
            source="process_args",
            generation=9,
            slots_total=None,
        )
        assert pm._current_running_pid == 2223
    finally:
        try:
            if pm._llama_log_file and not pm._llama_log_file.closed:
                pm._llama_log_file.close()
        except Exception:
            pass

    log_text = log_path.read_text(encoding="utf-8")
    assert log_text.startswith("seed-log-line\n")
    assert log_text.count("NeonRoute llama-server start") == 2
    assert "process_generation=8 pid=2222 started_at=" in log_text
    assert "process_generation=9 pid=2223 started_at=" in log_text


def test_props_success_sets_server_props_and_failure_keeps_process_args(
    monkeypatch,
):
    pm = ProcessManager()
    pm._process_generation = 4
    pm._runtime_context = RuntimeContextEvidence(
        context_tokens=8192,
        source="process_args",
        generation=4,
        slots_total=None,
    )
    response = MagicMock(status_code=200)
    response.json.return_value = {
        "default_generation_settings": {"n_ctx": 16384},
        "total_slots": 2,
    }
    monkeypatch.setattr("requests.get", lambda *_a, **_k: response)

    assert pm._query_runtime_context_from_props(
        host="127.0.0.1",
        port=1234,
        generation=4,
        fallback_context_tokens=8192,
    ) is True
    assert pm._runtime_context == RuntimeContextEvidence(
        context_tokens=16384,
        source="server_props",
        generation=4,
        slots_total=2,
    )

    pm._process_generation = 5
    pm._runtime_context = RuntimeContextEvidence(
        context_tokens=4096,
        source="process_args",
        generation=5,
        slots_total=None,
    )

    def _timeout(*_args, **_kwargs):
        raise requests.Timeout("props timeout")

    monkeypatch.setattr("requests.get", _timeout)
    assert pm._query_runtime_context_from_props(
        host="127.0.0.1",
        port=1234,
        generation=5,
        fallback_context_tokens=4096,
    ) is False
    assert pm._runtime_context == RuntimeContextEvidence(
        context_tokens=4096,
        source="process_args",
        generation=5,
        slots_total=None,
    )


def test_stale_slots_response_does_not_overwrite_server_props(monkeypatch):
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._llama_process.poll.return_value = None
    pm._process_generation = 6
    pm._runtime_context = RuntimeContextEvidence(
        context_tokens=16384,
        source="server_props",
        generation=6,
        slots_total=7,
    )
    response = MagicMock(status_code=200)
    response.json.return_value = [
        {"id": 0, "is_processing": False, "n_ctx": 9999},
        {"id": 1, "is_processing": False},
    ]
    monkeypatch.setattr("requests.get", lambda *_a, **_k: response)

    assert pm._wait_slot_idle(
        port=1234,
        slot_id=0,
        timeout_s=0.1,
        generation=5,
    ) is True
    assert pm._runtime_context == RuntimeContextEvidence(
        context_tokens=16384,
        source="server_props",
        generation=6,
        slots_total=7,
    )

    assert pm._wait_slot_idle(
        port=1234,
        slot_id=0,
        timeout_s=0.1,
        generation=6,
    ) is True
    assert pm._runtime_context.context_tokens == 16384
    assert pm._runtime_context.source == "server_props"
    assert pm._runtime_context.generation == 6
    assert pm._runtime_context.slots_total == 2

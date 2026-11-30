"""
Unit tests for SSOT context resolution in LMStudioClient and idempotent
llama-server startup guards in ProcessManager (preventing cold-start race
and redundant model reload on the first user turn).
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from services.layer_budgeter import LayerBudgeter
from services.lm_studio import LMStudioClient
from services.process_manager import ProcessManager, ServerState
from services.server_config import ServerConfigResolver
from utils.config_manager import ConfigManager


@pytest.fixture
def dummy_gguf(tmp_path: Path) -> Path:
    model_file = tmp_path / "Qwen3.5-9B-Test-Q4_K_M.gguf"
    model_file.write_bytes(b"GGUF")
    return model_file


def test_ensure_model_loaded_uses_layer_budgeter_when_ctx_omitted(monkeypatch, dummy_gguf):
    monkeypatch.setattr(ConfigManager, "load_config", staticmethod(lambda: {"context_length_assistant": 14336}))
    monkeypatch.setattr(ServerConfigResolver, "resolve_model_path", staticmethod(lambda m: dummy_gguf))
    monkeypatch.setattr(ServerConfigResolver, "load_ini", staticmethod(lambda: {"gpu_layers": 99}))
    monkeypatch.setattr(LayerBudgeter, "_resolve_model_path_safe", classmethod(lambda cls, m: dummy_gguf))
    monkeypatch.setattr(LayerBudgeter, "_get_manual_context_override", classmethod(lambda cls, m, resolved_path=None: 28672))
    monkeypatch.setattr(LayerBudgeter, "get_effective_model_context", classmethod(lambda cls, m, cache_type=None: 28672))
    monkeypatch.setattr(LayerBudgeter, "parse_gguf_metadata", staticmethod(lambda p: {"total_layers": 32}))

    mock_pm = MagicMock()
    mock_pm.has_headless_server.return_value = True
    mock_pm.server_state = ServerState.STOPPED
    mock_pm.is_vram_oom_failure = False
    mock_pm.is_host_ram_oom_failure = False
    mock_pm.is_oom_failure = False
    mock_pm.start_llama_server_sync.return_value = True

    client = LMStudioClient()
    client.set_process_manager(mock_pm)
    client._is_model_unloaded = True

    assert client.ensure_model_loaded(preferred_model=dummy_gguf.name) is True
    mock_pm.start_llama_server_sync.assert_called_once_with(
        model_identifier=dummy_gguf.name,
        context_length=28672,
        gpu_layers=99,
    )
    assert client._current_loaded_ctx == 28672


def test_ensure_model_loaded_skips_health_check_when_server_starting(monkeypatch, dummy_gguf):
    monkeypatch.setattr(ConfigManager, "load_config", staticmethod(lambda: {"context_length_assistant": 14336}))
    monkeypatch.setattr(ServerConfigResolver, "resolve_model_path", staticmethod(lambda m: dummy_gguf))
    monkeypatch.setattr(ServerConfigResolver, "load_ini", staticmethod(lambda: {"gpu_layers": 99}))
    monkeypatch.setattr(LayerBudgeter, "_resolve_model_path_safe", classmethod(lambda cls, m: dummy_gguf))
    monkeypatch.setattr(LayerBudgeter, "_get_manual_context_override", classmethod(lambda cls, m, resolved_path=None: 28672))
    monkeypatch.setattr(LayerBudgeter, "get_effective_model_context", classmethod(lambda cls, m, cache_type=None: 28672))
    monkeypatch.setattr(LayerBudgeter, "parse_gguf_metadata", staticmethod(lambda p: {"total_layers": 32}))

    mock_pm = MagicMock()
    mock_pm.has_headless_server.return_value = True
    mock_pm.server_state = ServerState.STARTING
    mock_pm.is_vram_oom_failure = False
    mock_pm.is_host_ram_oom_failure = False
    mock_pm.is_oom_failure = False
    mock_pm.start_llama_server_sync.return_value = True

    client = LMStudioClient()
    client.set_process_manager(mock_pm)
    client._is_model_unloaded = False

    health_mock = MagicMock(side_effect=AssertionError("check_health should not be called during STARTING"))
    monkeypatch.setattr(client, "check_health", health_mock)

    assert client.ensure_model_loaded(preferred_model=dummy_gguf.name) is True
    health_mock.assert_not_called()
    mock_pm.start_llama_server_sync.assert_called_once()


def _setup_running_pm(monkeypatch, dummy_gguf: Path, running_ctx: int = 28672):
    pm = ProcessManager()
    proc = MagicMock()
    proc.poll.return_value = None
    pm._llama_process = proc
    pm._server_state = ServerState.READY
    pm._current_running_model_path = str(dummy_gguf)
    pm._current_running_ctx = running_ctx
    pm._current_running_ctk = "q8_0"
    pm._current_running_ctv = "q8_0"
    pm._current_running_fa = "on"
    pm._current_running_mtp = False
    pm._current_running_mtp_draft_max = 0
    pm._current_running_port = 1234
    pm._current_running_ngl = 32

    client = LMStudioClient()
    pm.lm_client = client

    monkeypatch.setattr(
        ServerConfigResolver,
        "load_ini",
        staticmethod(lambda: {"port": 1234, "default_context": 14336, "flash_attn": "on"}),
    )
    monkeypatch.setattr(ServerConfigResolver, "resolve_model_path", staticmethod(lambda m: dummy_gguf))
    monkeypatch.setattr(
        ConfigManager,
        "load_config",
        staticmethod(lambda: {"kv_cache_type": "q8_0", "flash_attention_enabled": True, "mtp_enabled": False}),
    )
    monkeypatch.setattr(LayerBudgeter, "parse_gguf_metadata", staticmethod(lambda p: {"has_mtp": False}))
    monkeypatch.setattr(LayerBudgeter, "get_effective_model_context", classmethod(lambda cls, m, cache_type=None: 28672))
    return pm, client


def test_start_llama_server_sync_idempotent_skip(monkeypatch, dummy_gguf):
    pm, client = _setup_running_pm(monkeypatch, dummy_gguf, running_ctx=28672)
    kill_mock = MagicMock()
    monkeypatch.setattr(pm, "_kill_llama_server_instance", kill_mock)

    assert pm.start_llama_server_sync(model_identifier=dummy_gguf.name, context_length=14336) is True
    kill_mock.assert_not_called()
    assert client._is_model_unloaded is False
    assert client._last_loaded_model_id == dummy_gguf.stem
    assert client._current_loaded_ctx == 28672


def test_is_same_llama_server_running_detects_ctx_or_kv_change(monkeypatch, dummy_gguf):
    pm, _ = _setup_running_pm(monkeypatch, dummy_gguf, running_ctx=14336)
    assert pm._is_same_llama_server_running(model_identifier=dummy_gguf.name, context_length=28672) is False

    pm._current_running_ctx = 28672
    assert pm._is_same_llama_server_running(model_identifier=dummy_gguf.name, context_length=28672) is True

    monkeypatch.setattr(
        ConfigManager,
        "load_config",
        staticmethod(lambda: {"kv_cache_type": "f16", "flash_attention_enabled": True, "mtp_enabled": False}),
    )
    assert pm._is_same_llama_server_running(model_identifier=dummy_gguf.name, context_length=28672) is False


def test_start_llama_server_sync_force_restart_bypasses_idempotency(monkeypatch, dummy_gguf):
    pm, _ = _setup_running_pm(monkeypatch, dummy_gguf, running_ctx=28672)
    kill_mock = MagicMock()
    monkeypatch.setattr(pm, "_kill_llama_server_instance", kill_mock)
    monkeypatch.setattr(pm, "inspect_port_occupant", lambda port: (False, None, None))
    monkeypatch.setattr(ServerConfigResolver, "resolve_model_path", staticmethod(lambda m: None))

    # force_restart=True должен дойти до _kill_llama_server_instance(), а не пропустить перезапуск
    assert pm.start_llama_server_sync(model_identifier=dummy_gguf.name, force_restart=True) is False
    kill_mock.assert_called_once()

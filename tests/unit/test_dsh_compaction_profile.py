"""Проверки профиля штатного сжатия контекста DSH для режима «Инженер»."""

from unittest.mock import MagicMock

import pytest

from services.dsh_agent_runtime import (
    DSH_MODEL_ID,
    DSH_PROVIDER,
    DshAgentRuntime,
    _build_dsh_compaction_policy,
    _render_dsh_compaction_patch,
)
from services.dsh_model_gateway import DshModelGateway


def _make_runtime(tmp_path, monkeypatch, **kwargs):
    monkeypatch.setattr(
        DshModelGateway,
        "base_url",
        property(lambda self: "http://127.0.0.1:12345/v1"),
    )
    return DshAgentRuntime(
        MagicMock(),
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh_home",
        dsh_install_dir=tmp_path / "dsh",
        dsh_node_executable="node",
        **kwargs,
    )


@pytest.mark.parametrize(
    ("context_window", "max_tokens"),
    [
        (4096, 512),
        (8192, 4096),
        (14336, 4096),
        (28672, 4096),
        (32000, 4096),
        (32000, 12288),
    ],
)
def test_compaction_policy_is_valid_for_small_context_windows(
    context_window,
    max_tokens,
):
    policy = _build_dsh_compaction_policy(context_window, max_tokens)

    assert policy is not None
    assert policy["provider"] == DSH_PROVIDER
    assert policy["model"] == DSH_MODEL_ID
    assert policy["headroomTokens"] < context_window - max_tokens
    assert policy["headroomTokens"] != 65536

    threshold = min(
        int(context_window * policy["thresholdRatio"]),
        context_window - max_tokens - policy["headroomTokens"],
    )
    assert threshold > 0
    assert policy["retainTokens"] < threshold
    assert policy["maxTokens"] > 0


def test_compaction_policy_disabled_when_window_leaves_no_message_budget():
    policy = _build_dsh_compaction_policy(4096, 4096)

    assert policy is None
    patch = _render_dsh_compaction_patch(policy)
    assert "- id: compaction-basic" in patch
    assert "auto: false" in patch
    assert "modelPolicies" not in patch


@pytest.mark.parametrize("manual_context", [12288, 16384, 28672])
def test_manual_context_window_is_written_to_profile_unchanged(
    tmp_path,
    monkeypatch,
    manual_context,
):
    cfg = {
        "engineer_model_name": "fake-engineer.gguf",
        "context_length_engineer": 28672,
    }
    monkeypatch.setattr(
        "utils.config_manager.ConfigManager.load_config",
        lambda: cfg,
    )
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {
            "temperature": 0.2,
            "max_tokens": 512,
            "context_length": manual_context,
        },
    )
    runtime = _make_runtime(
        tmp_path,
        monkeypatch,
        session={
            "id": "sess-manual",
            "is_custom_sampling": True,
            "sampling_params": {"context_length": manual_context},
            "model_id": "fake-engineer.gguf",
        },
    )

    context_window, max_tokens = runtime._resolve_generation_profile()
    assert context_window == manual_context

    patch_path = runtime._write_profile(context_window, max_tokens)
    text = patch_path.read_text(encoding="utf-8")
    assert f"contextWindow: {manual_context}" in text
    assert "- id: compaction-basic" in text
    assert "auto: true" in text
    assert f"provider: {DSH_PROVIDER}" in text
    assert f"model: {DSH_MODEL_ID}" in text
    assert "headroomTokens: 65536" not in text


def test_explicit_runtime_context_limit_has_priority(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "utils.config_manager.ConfigManager.load_config",
        lambda: {
            "engineer_model_name": "fake-engineer.gguf",
            "context_length_engineer": 28672,
        },
    )
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {"temperature": 0.2, "max_tokens": 512, "context_length": 8192},
    )
    runtime = _make_runtime(
        tmp_path,
        monkeypatch,
        context_limit=12288,
        context_limit_source="manual",
        session={
            "id": "sess-explicit",
            "model_id": "fake-engineer.gguf",
        },
    )

    context_window, _ = runtime._resolve_generation_profile()

    assert context_window == 12288

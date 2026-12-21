"""Tests for the shared manual model-context ceiling (PR #1)."""

from __future__ import annotations

import pytest

from services.context_resolver import resolve_context_window
from services.layer_budgeter import LayerBudgeter
from utils.config_manager import ConfigManager


@pytest.fixture
def override_model(tmp_path, monkeypatch):
    model = tmp_path / "manual-context-model.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        LayerBudgeter,
        "_resolve_model_path_safe",
        classmethod(lambda cls, _model: model),
    )
    return model


@pytest.mark.parametrize(
    "manual_ctx,native_ctx,expected,native_known,clamped_by_native",
    [
        (32768, 16384, 16384, True, True),
        (30000, 16384, 16384, True, True),
        (40000, 32768, 28672, True, True),
        (20000, None, 20000, False, False),
        (32768, None, 28672, False, False),
    ],
)
def test_model_override_ceiling_parity(
    override_model,
    monkeypatch,
    manual_ctx,
    native_ctx,
    expected,
    native_known,
    clamped_by_native,
):
    cfg = {
        "model_context_overrides": {
            override_model.name: manual_ctx,
        },
    }
    metadata = (
        {"context_length": native_ctx}
        if native_ctx is not None
        else {}
    )
    monkeypatch.setattr(
        LayerBudgeter,
        "parse_gguf_metadata",
        staticmethod(lambda _path: dict(metadata)),
    )
    monkeypatch.setattr(
        ConfigManager,
        "load_config",
        staticmethod(lambda: cfg),
    )

    layer_value = LayerBudgeter.get_effective_model_context(override_model)
    ceiling = LayerBudgeter.get_manual_context_ceiling(
        override_model,
        manual_ctx,
    )
    resolution = resolve_context_window(
        mode="assistant",
        model_name=str(override_model),
        app_config=cfg,
    )

    assert layer_value == expected
    assert ceiling.context_tokens == expected
    assert ceiling.native_ctx_known is native_known
    assert ceiling.clamped_by_native is clamped_by_native
    assert resolution.limit_tokens == expected
    assert resolution.source == "model_override"
    assert resolution.native_ctx_known is native_known
    assert resolution.clamped_by_native is clamped_by_native

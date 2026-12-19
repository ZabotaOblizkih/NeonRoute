"""Unit contracts for telemetry DTOs, cache rules, context limits and persistence."""

from __future__ import annotations

import time

import pytest

from services.telemetry import (
    CacheState,
    ContextSnapshot,
    SESSION_METRICS_SCHEMA_VERSION,
    SessionMetrics,
    TelemetryContext,
    TurnMetrics,
    build_cache_state,
    context_usage_segments,
    extract_cached_tokens,
    resolve_context_limit,
)
from services.telemetry_store import TelemetryStore
from services.service_state import ServiceStateStore
from ui.common.notification_presenter import LegacyStatusBarAdapter, NotificationPresenter


def _session_metrics(session_id: str) -> SessionMetrics:
    return SessionMetrics(session_id=session_id)


def _turn(
    session_id: str = "sess-1",
    *,
    service: bool = False,
    model_id: str = "model-a",
) -> TurnMetrics:
    now = time.time()
    cache = build_cache_state(
        session_id=session_id,
        model_id=model_id,
        backend_kind="llama_server",
        is_cloud=False,
        cache_n=80,
        prompt_n=20,
        cache_n_known=True,
        prompt_n_known=True,
        prompt_tokens=100,
    )
    return TurnMetrics(
        session_id=session_id,
        turn_id="turn-1",
        request_id="req-1",
        purpose="dialog",
        is_service=service,
        model_id=model_id,
        backend_kind="llama_server",
        started_at=now - 1,
        finished_at=now,
        queue_wait_ms=12.0,
        ttft_ms=200.0,
        decode_ms=800.0,
        total_ms=1000.0,
        tokens_per_second=62.5,
        prompt_tokens=100,
        completion_tokens=50,
        usage_source="server_usage",
        cache=cache,
        context=ContextSnapshot(
            session_id=session_id,
            turn_id="turn-1",
            limit_tokens=28000,
            limit_source="mode_config",
            used_tokens=1000,
            reserved_output_tokens=4000,
            source="server_usage",
            runtime_limit_tokens=28672,
            breakdown_source="estimate",
        ),
        steps=1,
    )


@pytest.fixture
def isolated_session_storage(tmp_path, monkeypatch):
    import config
    import services.session_manager as sm

    monkeypatch.setattr(sm, "HISTORY_DIR", tmp_path / "history")
    monkeypatch.setattr(sm, "OUTPUTS_DIR", tmp_path / "outputs")
    monkeypatch.setattr(sm, "CHARACTERS_DIR", tmp_path / "characters", raising=False)
    monkeypatch.setattr(config, "OUTPUTS_DIR", tmp_path / "outputs")
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path / "workspace")
    monkeypatch.setattr(config, "AUDIO_DIR", tmp_path / "audio")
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


def _create_context_session(mode: str = "assistant", model_id: str = "model-a") -> dict:
    from services.session_manager import SessionManager

    session = SessionManager.create_session(
        mode=mode,
        title=f"Context {mode}",
        model_id=model_id,
    )
    SessionManager.save_session(session)
    SessionManager.record_turn_metrics(_turn(session["id"], model_id=model_id))
    loaded = SessionManager.load_session(session["id"])
    assert loaded is not None
    return loaded


def test_cache_state_source_is_optional_and_never_fake_zero():
    local = build_cache_state(
        session_id="s1",
        model_id="m1",
        backend_kind="llama_server",
        is_cloud=False,
        cache_n=80,
        prompt_n=20,
        cache_n_known=True,
        prompt_n_known=True,
        prompt_tokens=100,
    )
    assert local.source == "server_usage"
    assert local.hit_rate == pytest.approx(0.8)

    local_missing = build_cache_state(
        session_id="s1",
        model_id="m1",
        backend_kind="llama_server",
        is_cloud=False,
        prompt_tokens=100,
    )
    assert local_missing.source == "none"
    assert local_missing.hit_rate is None

    cloud_missing = build_cache_state(
        session_id="s1",
        model_id="cloud/m",
        backend_kind="cloud",
        is_cloud=True,
        prompt_tokens=100,
        cached_tokens=None,
    )
    assert cloud_missing.source == "none"
    assert cloud_missing.hit_rate is None
    assert cloud_missing.key == ("s1", "cloud/m", "cloud")

    cloud = build_cache_state(
        session_id="s1",
        model_id="cloud/m",
        backend_kind="cloud",
        is_cloud=True,
        prompt_tokens=400,
        cached_tokens=300,
    )
    assert cloud.source == "server_usage"
    assert cloud.hit_rate == pytest.approx(0.75)


def test_extract_cached_tokens_provider_variants():
    assert extract_cached_tokens({"prompt_tokens_details": {"cached_tokens": 12}}) == 12
    assert extract_cached_tokens({"cache_read_input_tokens": 7}) == 7
    assert extract_cached_tokens({"prompt_cache_hit_tokens": 9}) == 9
    assert extract_cached_tokens({"prompt_tokens": 100}) is None
    assert extract_cached_tokens(None) is None


def test_session_metrics_roundtrip_and_corruption_fallback():
    metrics = _session_metrics("s1").add_turn(_turn("s1"))
    assert metrics.turns == 1
    assert metrics.total_prompt_tokens == 100
    assert metrics.average_ttft_ms == pytest.approx(200.0)
    assert metrics.average_tokens_per_second == pytest.approx(62.5)

    raw = metrics.to_dict()
    loaded = SessionMetrics.from_dict(raw, session_id="s1")
    assert loaded.turns == 1
    assert loaded.last_context is not None
    assert loaded.last_context.limit_tokens == 28000
    assert loaded.last_context.limit_source == "mode_config"
    assert loaded.last_context.runtime_limit_tokens == 28672
    assert loaded.last_context.has_limit_mismatch is True
    assert loaded.last_turn is not None
    # KV-cache is live-only: the persisted aggregate survives, but the cache
    # state is invalidated on reload so UI and SessionMetrics both show "—".
    assert loaded.last_turn.cache is None
    assert loaded.cache_hit_rate is None
    assert loaded.total_cached_tokens == 80

    assert SessionMetrics.from_dict("broken", session_id="s1").turns == 0
    assert SessionMetrics.from_dict({"schema_version": 999, "turns": 4}, session_id="s1").turns == 0
    assert loaded.to_dict()["schema_version"] == SESSION_METRICS_SCHEMA_VERSION


def test_context_usage_segments_returns_none_when_limit_is_zero_or_negative():
    for limit in (0, -1):
        context = ContextSnapshot(
            limit_tokens=limit,
            used_tokens=10,
            reserved_output_tokens=5,
            system_tokens=3,
            history_tokens=4,
        )
        assert context.free_tokens == 0
        assert context_usage_segments(context) is None
    assert context_usage_segments(None) is None


def test_context_usage_segments_handles_zero_used_and_zero_reserve():
    context = ContextSnapshot(
        limit_tokens=1000,
        used_tokens=0,
        reserved_output_tokens=0,
        system_tokens=50,
        history_tokens=50,
    )
    result = context_usage_segments(context)
    assert result is not None
    assert dict(result["segments"]) == pytest.approx(
        {"system": 0.0, "history": 0.0, "reserve": 0.0, "free": 1.0}
    )
    assert result["overflow"] is False
    assert context.free_tokens == 1000


def test_context_usage_segments_split_used_by_estimate_when_estimates_exceed_used():
    context = ContextSnapshot(
        limit_tokens=1000,
        used_tokens=100,
        reserved_output_tokens=200,
        system_tokens=80,
        history_tokens=80,
    )
    result = context_usage_segments(context)
    assert result is not None
    ratios = dict(result["segments"])
    assert ratios["system"] == pytest.approx(0.05)
    assert ratios["history"] == pytest.approx(0.05)
    assert ratios["reserve"] == pytest.approx(0.2)
    assert ratios["free"] == pytest.approx(0.7)
    assert sum(ratios.values()) == pytest.approx(1.0)
    assert result["overflow"] is False
    assert context.free_tokens == 700


def test_context_usage_segments_clamps_estimates_over_the_limit():
    context = ContextSnapshot(
        limit_tokens=100,
        used_tokens=1000,
        reserved_output_tokens=0,
        system_tokens=900,
        history_tokens=900,
    )
    result = context_usage_segments(context)
    assert result is not None
    ratios = dict(result["segments"])
    assert ratios["system"] == pytest.approx(0.5)
    assert ratios["history"] == pytest.approx(0.5)
    assert ratios["reserve"] == pytest.approx(0.0)
    assert ratios["free"] == pytest.approx(0.0)
    assert sum(ratios.values()) == pytest.approx(1.0)
    assert result["overflow"] is True
    assert context.free_tokens == 0


def test_context_usage_segments_clamps_negative_values():
    context = ContextSnapshot(
        limit_tokens=100,
        used_tokens=-10,
        reserved_output_tokens=-20,
        system_tokens=-5,
        history_tokens=-5,
    )
    result = context_usage_segments(context)
    assert result is not None
    ratios = dict(result["segments"])
    assert ratios == pytest.approx(
        {"system": 0.0, "history": 0.0, "reserve": 0.0, "free": 1.0}
    )
    assert result["overflow"] is False
    assert context.free_tokens == 100


def test_context_usage_segments_handles_reserve_overflow():
    context = ContextSnapshot(
        limit_tokens=100,
        used_tokens=70,
        reserved_output_tokens=50,
        system_tokens=20,
        history_tokens=30,
    )
    result = context_usage_segments(context)
    assert result is not None
    ratios = dict(result["segments"])
    assert ratios["system"] == pytest.approx(0.28)
    assert ratios["history"] == pytest.approx(0.42)
    assert ratios["reserve"] == pytest.approx(0.30)
    assert ratios["free"] == pytest.approx(0.0)
    assert sum(ratios.values()) == pytest.approx(1.0)
    assert result["overflow"] is True
    assert context.free_tokens == 0


def test_context_usage_segments_keeps_occupied_remainder_without_estimates():
    context = ContextSnapshot(
        limit_tokens=100,
        used_tokens=30,
        reserved_output_tokens=10,
        system_tokens=0,
        history_tokens=0,
    )
    result = context_usage_segments(context)
    assert result is not None
    ratios = dict(result["segments"])
    assert ratios["system"] == pytest.approx(0.0)
    assert ratios["history"] == pytest.approx(0.30)
    assert ratios["reserve"] == pytest.approx(0.10)
    assert ratios["free"] == pytest.approx(0.60)
    assert sum(ratios.values()) == pytest.approx(1.0)
    assert result["overflow"] is False


def test_context_snapshot_limit_source_and_free_space_with_reserve():
    context = ContextSnapshot(
        session_id="s1",
        turn_id="t1",
        limit_tokens=14336,
        limit_source="mode_config",
        runtime_limit_tokens=28672,
        used_tokens=2032,
        reserved_output_tokens=4096,
        source="server_usage",
        breakdown_source="estimate",
        system_tokens=1049,
        history_tokens=1955,
    )
    assert context.has_limit_mismatch is True
    assert max(0, context.limit_tokens - context.used_tokens - context.reserved_output_tokens) == 8208

    loaded = ContextSnapshot.from_dict(context.to_dict())
    assert loaded is not None
    assert loaded.limit_source == "mode_config"
    assert loaded.runtime_limit_tokens == 28672
    assert loaded.source == "server_usage"
    assert loaded.breakdown_source == "estimate"

    legacy = ContextSnapshot.from_dict({"limit_tokens": 8192, "used_tokens": 100})
    assert legacy is None

    # Explicit server-reported zero stays a valid measurement, not an unknown.
    zero = build_cache_state(
        session_id="s1",
        model_id="m1",
        backend_kind="llama_server",
        is_cloud=False,
        cache_n=0,
        prompt_n=100,
        cache_n_known=True,
        prompt_n_known=True,
        prompt_tokens=100,
    )
    assert zero.source == "server_usage"
    assert zero.hit_rate == 0.0

    zero_cloud = build_cache_state(
        session_id="s1",
        model_id="cloud/m",
        backend_kind="cloud",
        is_cloud=True,
        prompt_tokens=100,
        cached_tokens=0,
    )
    assert zero_cloud.source == "server_usage"
    assert zero_cloud.hit_rate == 0.0


def test_cache_hit_rate_matches_active_snapshot_after_reload():
    metrics = SessionMetrics(session_id="sess-1").add_turn(_turn("sess-1"))
    assert metrics.cache_hit_rate == pytest.approx(0.8)

    store = TelemetryStore(ServiceStateStore())
    store.bind_session({"id": "sess-1", "metrics": metrics.to_dict()})
    snap = store.snapshot()
    assert snap.cache is None
    assert snap.session.cache_hit_rate is None
    assert snap.session.last_turn is not None
    assert snap.session.last_turn.cache is None
    assert snap.session.total_cached_tokens == 80


def test_telemetry_store_excludes_service_turns(monkeypatch):
    from services.session_manager import SessionManager

    called = {"count": 0}

    def _unexpected(turn):
        called["count"] += 1
        return _session_metrics("sess-1")

    monkeypatch.setattr(SessionManager, "record_turn_metrics", staticmethod(_unexpected))
    store = TelemetryStore(ServiceStateStore())
    store.bind_session({"id": "sess-1", "metrics": _session_metrics("sess-1").to_dict()})
    assert store.record_turn_metrics(_turn(service=True)) is None
    assert store.record_turn_metrics(
        TurnMetrics(
            session_id="sess-1",
            turn_id="t",
            request_id="r",
            purpose="memory",
            is_service=True,
        )
    ) is None
    assert called["count"] == 0
    assert store.snapshot().session.turns == 0


def test_telemetry_store_cache_invalidation(monkeypatch):
    from services.session_manager import SessionManager

    metrics = _session_metrics("sess-1")
    monkeypatch.setattr(
        SessionManager,
        "record_turn_metrics",
        staticmethod(lambda turn: metrics.add_turn(turn)),
    )
    store = TelemetryStore(ServiceStateStore())
    store.bind_session({"id": "sess-1", "metrics": metrics.to_dict()})
    store.record_turn_metrics(_turn("sess-1"))
    snap = store.snapshot()
    assert snap.cache is not None
    assert snap.cache.source == "server_usage"
    assert snap.session.cache_hit_rate == pytest.approx(0.8)
    assert snap.session.turns == 1

    store.invalidate_cache(session_id="sess-1", reason="model_changed")
    snap = store.snapshot()
    assert snap.cache is None
    assert snap.session.cache_hit_rate is None
    assert snap.session.last_turn is not None
    assert snap.session.last_turn.cache is None
    assert store.snapshot().revision > 0


def test_resolve_context_limit_priority_and_28000():
    custom_session = {
        "id": "s1",
        "is_custom_sampling": True,
        "sampling_params": {"context_length": 28000},
    }
    cfg = {"context_length_assistant": 14336}
    limit = resolve_context_limit(
        mode="assistant",
        model_name="model.gguf",
        session=custom_session,
        app_config=cfg,
    )
    assert limit.source == "chat_override"
    assert limit.limit_tokens == 28000

    limit = resolve_context_limit(
        mode="assistant",
        model_name="model.gguf",
        session={"id": "s2", "is_custom_sampling": False, "sampling_params": {}},
        app_config={"context_length_assistant": 28000},
    )
    assert limit.source == "mode_config"
    assert limit.limit_tokens == 28000

    class _FakeBudgeter:
        @staticmethod
        def get_effective_model_context(_model):
            return 32768

    import services.layer_budgeter as lb
    original = lb.LayerBudgeter
    lb.LayerBudgeter = _FakeBudgeter
    try:
        limit = resolve_context_limit(
            mode="assistant",
            model_name="model.gguf",
            session={"id": "s3", "is_custom_sampling": False, "sampling_params": {}},
            app_config={},
        )
    finally:
        lb.LayerBudgeter = original
    assert limit.source == "model_default"
    assert limit.limit_tokens == 28672  # hardware ceiling, never above 28K config


def test_resolve_context_limit_applies_model_overrides_and_cloud(monkeypatch, tmp_path):
    import services.layer_budgeter as lb

    model_file = tmp_path / "model.gguf"
    model_file.write_bytes(b"")

    class _FakeBudgeter:
        effective_ctx = 7680

        @staticmethod
        def _resolve_model_path_safe(_model):
            return model_file

        @classmethod
        def _get_manual_context_override(cls, _model, resolved_path=None):
            return cls.effective_ctx

        @classmethod
        def get_effective_model_context(cls, _model):
            return cls.effective_ctx

    monkeypatch.setattr(lb, "LayerBudgeter", _FakeBudgeter)
    cfg = {"context_length_assistant": 14336}
    smaller = resolve_context_limit(
        mode="assistant",
        model_name="model.gguf",
        session={"id": "s1", "is_custom_sampling": False, "sampling_params": {}},
        app_config=cfg,
    )
    assert smaller.limit_tokens == 7680
    assert smaller.source == "model_override"

    _FakeBudgeter.effective_ctx = 28672
    larger = resolve_context_limit(
        mode="assistant",
        model_name="model.gguf",
        session={"id": "s1", "is_custom_sampling": False, "sampling_params": {}},
        app_config=cfg,
    )
    assert larger.limit_tokens == 28672
    assert larger.source == "model_override"

    cfg_override = {
        "context_length_assistant": 14336,
        "model_context_overrides": {"model.gguf": 7680},
    }
    explicit_override = resolve_context_limit(
        mode="assistant",
        model_name="model.gguf",
        session={"id": "s1", "is_custom_sampling": False, "sampling_params": {}},
        app_config=cfg_override,
    )
    assert explicit_override.limit_tokens == 7680
    assert explicit_override.source == "model_override"

    cloud_cfg = {
        "context_length_assistant": 14336,
        "cloud_api": {
            "enabled": True,
            "model_id": "provider/model",
            "context_length": 131072,
        },
    }
    cloud = resolve_context_limit(
        mode="assistant",
        model_name="cloud::openrouter::provider/model",
        session={"id": "s2", "is_custom_sampling": False, "sampling_params": {}},
        app_config=cloud_cfg,
    )
    assert cloud.cloud_active is True
    assert cloud.limit_tokens == 131072
    assert cloud.source == "cloud_api"


@pytest.mark.parametrize("mode", ["assistant", "roleplay", "engineer"])
def test_model_override_beats_mode_config_for_all_modes(mode):
    base_cfg = {
        f"context_length_{mode}": 14336,
        "model_context_overrides": {"model.gguf": 28672},
    }
    session = {
        "id": f"s-{mode}",
        "mode": mode,
        "is_custom_sampling": False,
        "sampling_params": {},
    }
    high = resolve_context_limit(
        mode=mode,
        model_name="model.gguf",
        session=session,
        app_config=base_cfg,
    )
    assert high.limit_tokens == 28672
    assert high.source == "model_override"
    assert high.trim_threshold_tokens == int(28672 * 0.9)

    low_cfg = {
        f"context_length_{mode}": 14336,
        "model_context_overrides": {"model.gguf": 7680},
    }
    low = resolve_context_limit(
        mode=mode,
        model_name="model.gguf",
        session=session,
        app_config=low_cfg,
    )
    assert low.limit_tokens == 7680
    assert low.source == "model_override"
    assert low.trim_threshold_tokens == int(7680 * 0.9)

    chat_session = {
        "id": f"s-{mode}-chat",
        "mode": mode,
        "is_custom_sampling": True,
        "sampling_params": {"context_length": 12288},
    }
    chat = resolve_context_limit(
        mode=mode,
        model_name="model.gguf",
        session=chat_session,
        app_config=base_cfg,
    )
    assert chat.limit_tokens == 12288
    assert chat.source == "chat_override"
    assert chat.trim_threshold_tokens == int(12288 * 0.9)


@pytest.mark.parametrize("mode", ["assistant", "roleplay", "engineer"])
def test_token_budget_passes_configured_limit_trim_threshold_and_source(mode):
    from services.token_budget_manager import TokenBudgetManager

    configured = 14336
    trim = int(configured * 0.9)
    decision = TokenBudgetManager.calculate_context_budget(
        1000,
        mode=mode,
        configured_limit=configured,
        trim_threshold=trim,
        response_reserve_tokens=2048,
        source="model_override",
    )
    assert decision.configured_limit == configured
    assert decision.trim_threshold == trim
    assert decision.trim_threshold_tokens == trim
    assert decision.response_reserve_tokens == 2048
    assert decision.source == "model_override"
    data = decision.to_dict()
    assert data["configured_limit"] == configured
    assert data["trim_threshold"] == trim
    assert data["response_reserve_tokens"] == 2048
    assert data["source"] == "model_override"


@pytest.mark.parametrize("mode", ["assistant", "roleplay", "engineer"])
def test_context_window_builder_respects_trim_threshold_for_all_modes(mode):
    from services.context_window_builder import ContextWindowBuilder
    from services.token_budget_manager import TokenBudgetManager

    history = [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"Сообщение {i}: " + "слово " * 80,
        }
        for i in range(80)
    ]
    kwargs = {
        "history": history,
        "mode": mode,
        "is_roleplay": mode == "roleplay",
        "is_engineer": mode == "engineer",
        "user_name": "Иван",
    }
    if mode == "roleplay":
        from services.tavern_parser import CharacterCard

        kwargs["character_card"] = CharacterCard(name="Каэли", first_mes="Привет, путник!")

    configured = 12000
    trim = int(configured * 0.9)
    messages = ContextWindowBuilder.get_lm_studio_messages(
        configured_limit=configured,
        trim_threshold=trim,
        max_context_tokens=configured,
        response_reserve_tokens=1024,
        **kwargs,
    )
    total_tokens = sum(TokenBudgetManager.estimate_message_tokens(m) for m in messages)
    assert total_tokens <= trim


def test_legacy_v1_session_metrics_drop_stale_context():
    metrics = _session_metrics("s1").add_turn(_turn("s1"))
    raw = metrics.to_dict()
    raw["schema_version"] = 1
    raw["last_context"] = {
        "session_id": "s1",
        "turn_id": "turn-1",
        "limit_tokens": 8192,
        "used_tokens": 100,
    }
    loaded = SessionMetrics.from_dict(raw, session_id="s1")
    assert loaded.turns == 1
    assert loaded.last_context is None


def test_store_invalidate_context_clears_snapshot_and_session_mirror():
    metrics = _session_metrics("s1").add_turn(_turn("s1"))
    store = TelemetryStore(ServiceStateStore())
    store.bind_session({"id": "s1", "metrics": metrics.to_dict()})
    before = store.snapshot()
    assert before.context is not None

    store.invalidate_context("model_changed")
    snap = store.snapshot()
    assert snap.context is None
    assert snap.session.last_context is None
    assert snap.session.last_turn is not None
    assert snap.session.last_turn.context is None
    assert snap.last_turn is not None
    assert snap.last_turn.context is None
    assert snap.revision > before.revision


def test_mode_transition_restores_target_context_and_preserves_switch_back_cache(monkeypatch):
    from types import SimpleNamespace

    from services.mode_coordinator import AppMode, ModeCoordinator

    old_session = {
        "id": "sess-old",
        "mode": "assistant",
        "model_id": "model-a",
        "metrics": _session_metrics("sess-old").add_turn(_turn("sess-old")).to_dict(),
    }
    target_session = {
        "id": "sess-roleplay",
        "mode": "roleplay",
        "model_id": "model-a",
        "metrics": _session_metrics("sess-roleplay").add_turn(_turn("sess-roleplay")).to_dict(),
    }
    store = TelemetryStore(ServiceStateStore())
    store.bind_session(old_session)
    store.bind_session(target_session)
    store.bind_session(old_session)
    mw = SimpleNamespace(
        current_mode="assistant",
        _is_switching_session=False,
        chat_history=[],
        current_session=old_session,
        telemetry_store=store,
    )
    coordinator = ModeCoordinator(mw)
    monkeypatch.setattr(coordinator, "_teardown_current_mode", lambda: None)
    monkeypatch.setattr(coordinator, "_boot_target_mode", lambda mode, session_data=None: None)
    monkeypatch.setattr(
        coordinator,
        "_find_latest_session_for_mode",
        lambda mode: target_session,
    )

    def _mount_session(_target_mode, session_data, is_new=False):
        mw.current_session = session_data
        store.bind_session(session_data)

    monkeypatch.setattr(coordinator, "_mount_session", _mount_session)
    assert coordinator.transition_to(AppMode.ROLEPLAY) is True
    snap = store.snapshot()
    assert snap.session_id == "sess-roleplay"
    assert snap.context is not None
    assert snap.context.session_id == "sess-roleplay"
    assert snap.session.last_context is not None

    store.bind_session(old_session)
    restored = store.snapshot()
    assert restored.session_id == "sess-old"
    assert restored.context is not None
    assert restored.context.session_id == "sess-old"


def test_model_switch_invalidates_context():
    from types import SimpleNamespace

    from ui.controllers.session_controller import SessionControllerMixin

    store = TelemetryStore(ServiceStateStore())
    store.set_context(
        ContextSnapshot(
            session_id="s1",
            turn_id="turn-1",
            limit_tokens=14336,
            limit_source="mode_config",
            used_tokens=100,
            source="estimate",
        )
    )
    fake = SimpleNamespace(
        _is_generation_busy=lambda: False,
        current_session={
            "id": "s1",
            "mode": "assistant",
            "is_custom_model": False,
            "model_id": "",
        },
        _resolve_session_mode_str=lambda _sess: "assistant",
        _save_current_session=lambda: None,
        _sync_chat_model_selector_ui=lambda: None,
        active_lms_model="",
        lm_client=SimpleNamespace(_last_loaded_model_id=None),
        telemetry_store=store,
    )
    SessionControllerMixin._on_chat_model_override_selected(fake, "new-model.gguf")
    assert store.snapshot().context is None
    assert store.snapshot().session.last_context is None


def test_notification_presenter_routes_to_channels():
    toasts = []
    dispatched = []
    presenter = NotificationPresenter(
        window=None,
        toast_fn=lambda **kwargs: toasts.append(kwargs),
        parent=None,
    )
    presenter.notification_dispatched.connect(
        lambda channel, kind, text: dispatched.append((channel, kind, text))
    )
    presenter.notify("⚠️ Ошибка доступа", 3000)
    presenter.notify("⏳ Запуск сервера", 0)
    presenter.notify("Служебная заметка", 3000)
    presenter.notify("Профиль обновлён", 3000)
    assert [item[0] for item in dispatched] == ["toast", "header", "log", "toast"]
    assert dispatched[-1] == ("toast", "success", "Профиль обновлён")
    assert len(toasts) == 2


def test_legacy_status_adapter_still_accepts_qt_show_message_signature():
    dispatched = []
    presenter = NotificationPresenter(window=None, toast_fn=lambda **_: None, parent=None)
    presenter.notification_dispatched.connect(
        lambda channel, kind, text: dispatched.append((channel, kind, text))
    )
    bar = object()
    adapter = LegacyStatusBarAdapter(presenter, bar)
    adapter.showMessage("⚠️ Forge выключен", 6000)
    assert dispatched and dispatched[0][0] == "toast"
    assert bool(adapter) is True


def test_service_state_store_is_single_source_with_deduplication():
    store = ServiceStateStore()
    revisions = []
    store.snapshot_changed.connect(lambda rev, _states: revisions.append(rev))
    store.set_state("forge", True, "SD Forge Online")
    store.set_state("forge", True, "SD Forge Online")
    assert store.is_online("forge") is True
    assert len(revisions) == 1
    store.set_state("forge", False, "SD Forge Offline")
    assert store.is_online("forge") is False
    assert len(revisions) == 2


def test_session_metrics_persist_across_reload(tmp_path, monkeypatch):
    import services.session_manager as sm
    from services.session_manager import SessionManager

    monkeypatch.setattr(sm, "HISTORY_DIR", tmp_path / "history")
    monkeypatch.setattr(sm, "OUTPUTS_DIR", tmp_path / "outputs")
    SessionManager._sessions_cache.clear()
    SessionManager.set_active_session(None)
    try:
        sess = SessionManager.create_session(mode="assistant", title="Metrics persistence")
        sid = sess["id"]
        updated = SessionManager.record_turn_metrics(_turn(sid))
        assert updated is not None
        assert updated.turns == 1
        assert (tmp_path / "history" / f"chat_{sid}.json").exists()

        # Simulate a fresh process/cache: only the persisted session file remains.
        SessionManager._sessions_cache.clear()
        SessionManager.set_active_session(None)
        loaded = SessionManager.load_session(sid)
        assert loaded is not None
        restored = SessionMetrics.from_dict(loaded.get("metrics"), session_id=sid)
        assert restored.turns == 1
        assert restored.total_prompt_tokens == 100
        assert restored.last_turn is not None
        assert restored.last_context is not None
        assert restored.last_context.limit_tokens == 28000
    finally:
        SessionManager.set_active_session(None)
        SessionManager._sessions_cache.clear()


def test_restart_same_session_restores_context_and_tokens(isolated_session_storage):
    import services.session_manager as sm
    from services.session_manager import SessionManager

    session = _create_context_session(mode="assistant", model_id="model-a")
    sid = session["id"]

    # Simulate a fresh process: only the persisted session remains.
    sm.SessionManager._sessions_cache.clear()
    sm.SessionManager.set_active_session(None)
    loaded = SessionManager.load_session(sid)
    assert loaded is not None

    store = TelemetryStore(ServiceStateStore())
    store.bind_session(loaded)
    snap = store.snapshot()
    assert snap.session_id == sid
    assert snap.context is not None
    assert snap.context.session_id == sid
    assert snap.context.model_id == "model-a"
    assert snap.context.backend_kind == "llama_server"
    assert snap.session.total_tokens == 150
    assert snap.session.last_context is not None
    assert snap.session.last_context.limit_tokens == 28000


def test_session_switch_restores_each_context_without_cross_session_leak(isolated_session_storage):
    from services.session_manager import SessionManager

    session_a = _create_context_session(mode="assistant", model_id="model-a")
    session_b = _create_context_session(mode="roleplay", model_id="model-a")
    store = TelemetryStore(ServiceStateStore())

    store.bind_session(session_a)
    snap_a = store.snapshot()
    assert snap_a.session_id == session_a["id"]
    assert snap_a.context is not None
    assert snap_a.context.session_id == session_a["id"]

    store.bind_session(session_b)
    snap_b = store.snapshot()
    assert snap_b.session_id == session_b["id"]
    assert snap_b.context is not None
    assert snap_b.context.session_id == session_b["id"]
    assert snap_b.context.session_id != session_a["id"]
    assert snap_b.session.total_tokens == 150

    # Switching back restores the cached target context instead of dropping it.
    store.bind_session(SessionManager.load_session(session_a["id"]))
    snap_back = store.snapshot()
    assert snap_back.session_id == session_a["id"]
    assert snap_back.context is not None
    assert snap_back.context.session_id == session_a["id"]
    assert snap_back.context.session_id != session_b["id"]
    assert set(store._context_cache) == {session_a["id"], session_b["id"]}


def test_model_switch_invalidates_active_context_and_accepts_only_new_model_context(
    isolated_session_storage,
):
    import services.session_manager as sm
    from services.session_manager import SessionManager

    session = _create_context_session(mode="assistant", model_id="model-a")
    sid = session["id"]
    store = TelemetryStore(ServiceStateStore())
    store.bind_session(session)
    assert store.snapshot().context is not None

    # Even before explicit invalidation, context from model-a must not be
    # presented for a session that now uses model-b.
    stale_view = dict(session)
    stale_view["model_id"] = "model-b"
    store.bind_session(stale_view)
    assert store.snapshot().context is None

    store.bind_session(session)
    assert store.snapshot().context is not None
    session["model_id"] = "model-b"
    store.invalidate_context("model_changed")
    assert store.snapshot().context is None

    reloaded = SessionManager.load_session(sid)
    assert reloaded is not None
    persisted_metrics = SessionMetrics.from_dict(reloaded.get("metrics"), session_id=sid)
    assert persisted_metrics.last_context is None
    assert persisted_metrics.context_invalidated_at is not None

    fresh_store = TelemetryStore(ServiceStateStore())
    fresh_store.bind_session(reloaded)
    assert fresh_store.snapshot().context is None

    new_turn = _turn(sid, model_id="model-b")
    updated = SessionManager.record_turn_metrics(new_turn)
    assert updated is not None
    assert updated.last_context is not None
    assert updated.last_context.model_id == "model-b"
    assert updated.context_epoch == persisted_metrics.context_epoch

    sm.SessionManager._sessions_cache.clear()
    sm.SessionManager.set_active_session(None)
    fresh_store.bind_session(SessionManager.load_session(sid))
    snap = fresh_store.snapshot()
    assert snap.context is not None
    assert snap.context.model_id == "model-b"
    assert snap.context.session_id == sid


def test_short_session_model_keeps_full_context_across_reload(
    isolated_session_storage,
    monkeypatch,
):
    import services.session_manager as sm
    from services.session_manager import SessionManager
    from dataclasses import replace

    short_model = "gemma-4-12B-it-uncensored-heretic.IQ4_XS"
    full_model = (
        "gemma-4-12b-vision-it-uncensored/"
        "gemma-4-12B-it-uncensored-heretic.IQ4_XS.gguf"
    )
    monkeypatch.setattr(
        "utils.config_manager.ConfigManager.load_config",
        staticmethod(
            lambda: {
                "assistant_model_name": full_model,
                "cloud_api": {"enabled": False},
            }
        ),
    )
    session = SessionManager.create_session(
        mode="assistant",
        title="Short and full model id",
        model_id=short_model,
    )
    sid = session["id"]
    SessionManager.save_session(session)

    turn = _turn(sid, model_id=full_model)
    turn = replace(
        turn,
        context=replace(
            turn.context,
            model_id=full_model,
            backend_kind="llama_server",
        ),
    )
    updated = SessionManager.record_turn_metrics(turn)
    assert updated is not None
    assert updated.last_context is not None
    assert updated.last_context.model_id == full_model
    assert updated.last_turn is not None
    assert updated.last_turn.context is not None
    assert updated.total_prompt_tokens == 100

    # Fresh process: only the persisted session remains.
    sm.SessionManager._sessions_cache.clear()
    sm.SessionManager.set_active_session(None)
    loaded = SessionManager.load_session(sid)
    assert loaded is not None
    assert loaded["model_id"] == short_model
    restored = SessionMetrics.from_dict(loaded.get("metrics"), session_id=sid)
    assert restored.last_context is not None
    assert restored.last_context.model_id == full_model

    store = TelemetryStore(ServiceStateStore())
    store.bind_session(loaded)
    assert store._active_session_model == full_model
    snap = store.snapshot()
    assert snap.context is not None
    assert snap.context.session_id == sid
    assert snap.context.model_id == full_model
    assert snap.session.last_context is not None


def test_session_switch_restores_short_model_context_without_cross_leak(
    isolated_session_storage,
):
    import services.session_manager as sm
    from services.session_manager import SessionManager
    from dataclasses import replace

    pairs = [
        ("alpha", "dir/alpha.gguf", "assistant"),
        ("beta", "other/SubDir/beta.gguf", "roleplay"),
    ]
    created = []
    for short_model, full_model, mode in pairs:
        session = SessionManager.create_session(
            mode=mode,
            title=f"Switch {mode}",
            model_id=short_model,
        )
        sid = session["id"]
        SessionManager.save_session(session)
        turn = _turn(sid, model_id=full_model)
        turn = replace(
            turn,
            context=replace(
                turn.context,
                model_id=full_model,
                backend_kind="llama_server",
            ),
        )
        updated = SessionManager.record_turn_metrics(turn)
        assert updated is not None
        assert updated.last_context is not None
        created.append((sid, full_model))

    sm.SessionManager._sessions_cache.clear()
    sm.SessionManager.set_active_session(None)
    loaded_a = SessionManager.load_session(created[0][0])
    loaded_b = SessionManager.load_session(created[1][0])
    assert loaded_a is not None and loaded_b is not None

    store = TelemetryStore(ServiceStateStore())
    store.bind_session(loaded_a)
    snap_a = store.snapshot()
    assert snap_a.context is not None
    assert snap_a.context.session_id == created[0][0]
    assert snap_a.context.model_id == created[0][1]

    store.bind_session(loaded_b)
    snap_b = store.snapshot()
    assert snap_b.context is not None
    assert snap_b.context.session_id == created[1][0]
    assert snap_b.context.model_id == created[1][1]

    store.bind_session(loaded_a)
    snap_back = store.snapshot()
    assert snap_back.context is not None
    assert snap_back.context.session_id == created[0][0]
    assert snap_back.context.model_id == created[0][1]


def test_custom_model_mismatch_still_drops_context_and_keeps_tokens_cache(
    isolated_session_storage,
    monkeypatch,
):
    from services.session_manager import SessionManager

    session = SessionManager.create_session(
        mode="assistant",
        title="Explicit model guard",
        model_id="model-a",
        is_custom_model=True,
    )
    sid = session["id"]
    SessionManager.save_session(session)
    updated = SessionManager.record_turn_metrics(_turn(sid, model_id="model-b"))
    assert updated is not None
    assert updated.last_context is None
    assert updated.last_turn is not None
    assert updated.last_turn.context is None
    assert updated.last_turn.cache is not None
    assert updated.total_prompt_tokens == 100
    assert updated.total_completion_tokens == 50

    # The live store guard mirrors the explicit custom-model rule when the
    # persistence layer is bypassed.
    live_session = SessionManager.create_session(
        mode="assistant",
        title="Explicit model guard live",
        model_id="model-a",
        is_custom_model=True,
    )
    live_sid = live_session["id"]
    SessionManager.save_session(live_session)
    store = TelemetryStore(ServiceStateStore())
    store.bind_session(live_session)
    assert store._active_session_model == "model-a"
    monkeypatch.setattr(
        SessionManager,
        "record_turn_metrics",
        staticmethod(
            lambda turn_obj: SessionMetrics.from_dict(
                live_session.get("metrics"),
                session_id=live_sid,
            ).add_turn(turn_obj)
        ),
    )
    store.record_turn_metrics(_turn(live_sid, model_id="model-b"))
    snap = store.snapshot()
    assert snap.context is None
    assert snap.session.last_context is None
    assert snap.cache is not None
    assert snap.cache.hit_rate == pytest.approx(0.8)


def test_model_invalidation_preserves_other_session_context_cache(isolated_session_storage):
    from services.session_manager import SessionManager

    session_a = _create_context_session(mode="assistant", model_id="model-a")
    session_b = _create_context_session(mode="roleplay", model_id="model-a")
    store = TelemetryStore(ServiceStateStore())
    store.bind_session(session_a)
    store.bind_session(session_b)
    store.bind_session(session_a)
    assert session_a["id"] in store._context_cache
    assert session_b["id"] in store._context_cache

    store.invalidate_context("model_changed")
    assert store.snapshot().context is None
    assert session_a["id"] not in store._context_cache
    assert session_b["id"] in store._context_cache

    store.bind_session(SessionManager.load_session(session_b["id"]))
    snap_b = store.snapshot()
    assert snap_b.session_id == session_b["id"]
    assert snap_b.context is not None
    assert snap_b.context.session_id == session_b["id"]

    store.bind_session(SessionManager.load_session(session_a["id"]))
    assert store.snapshot().context is None
    loaded_b = SessionManager.load_session(session_b["id"])
    assert SessionMetrics.from_dict(loaded_b.get("metrics"), session_id=session_b["id"]).last_context is not None


def test_delete_session_clears_context_caches_and_blocks_late_background_turns(
    isolated_session_storage,
):
    import services.session_manager as sm
    from services.session_manager import SessionManager

    active = _create_context_session(mode="assistant", model_id="model-a")
    inactive = _create_context_session(mode="roleplay", model_id="model-a")
    store = TelemetryStore(ServiceStateStore())
    store.bind_session(active)
    store.bind_session(inactive)
    store.bind_session(active)
    assert active["id"] in store._context_cache
    assert inactive["id"] in store._context_cache

    # Deleting an inactive session removes only its cached context.
    assert SessionManager.delete_session(inactive["id"]) is True
    assert inactive["id"] not in store._context_cache
    assert store.snapshot().session_id == active["id"]
    assert store.snapshot().context is not None
    assert store.snapshot().context.session_id == active["id"]
    assert SessionManager.load_session(inactive["id"]) is None

    # A late turn from the deleted inactive chat must not resurrect it or touch
    # the active chat's context.
    store.record_turn_metrics(_turn(inactive["id"], model_id="model-a"))
    assert not (sm.HISTORY_DIR / f"chat_{inactive['id']}.json").exists()
    assert store.snapshot().session_id == active["id"]
    assert store.snapshot().context is not None
    assert store.snapshot().context.session_id == active["id"]

    # Direct service deletion of the active session also clears live telemetry.
    assert SessionManager.delete_session(active["id"]) is True
    snap = store.snapshot()
    assert snap.session_id is None
    assert snap.context is None
    assert store._context_cache == {}
    assert active["id"] not in sm.SessionManager._sessions_cache

    store.record_turn_metrics(_turn(active["id"], model_id="model-a"))
    assert not (sm.HISTORY_DIR / f"chat_{active['id']}.json").exists()
    assert SessionManager.load_session(active["id"]) is None
    assert store.snapshot().context is None


def test_lm_client_emits_telemetry_only_for_correlated_user_turns(monkeypatch):
    import json
    from unittest.mock import MagicMock

    from services import lm_studio as lm_mod
    from services.lm_studio import LMStudioClient

    # The generation hot path must no longer call the NVML helper.
    monkeypatch.setattr(
        lm_mod,
        "_get_vram_telemetry_str",
        lambda: (_ for _ in ()).throw(AssertionError("NVML hot path must not be called")),
    )

    old_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient()
    try:
        client.process_manager = MagicMock()
        client.process_manager.has_headless_server.return_value = True
        client._last_loaded_model_id = "test-model"
        client._is_model_unloaded = False
        client._current_loaded_ctx = 16384
        client._current_loaded_ctx_confirmed = True
        client._current_ctx = 8192
        client.is_model_loaded = MagicMock(return_value=True)

        final_chunk = json.dumps({
            "choices": [],
            "usage": {
                "prompt_tokens": 1500,
                "completion_tokens": 30,
                "prompt_tokens_details": {"cached_tokens": 1400},
            },
            "timings": {"cache_n": 1420, "prompt_n": 80},
        })
        sse_lines = [
            b'data: {"choices": [{"delta": {"content": "Hi"}}]}',
            f"data: {final_chunk}".encode("utf-8"),
            b"data: [DONE]",
        ]

        def _response():
            resp = MagicMock()
            resp.status_code = 200
            resp.iter_lines.return_value = sse_lines
            resp.content = b"{}"
            resp.text = "{}"
            resp.encoding = "utf-8"
            return resp

        monkeypatch.setattr(client._persistent_session, "post", lambda *a, **kw: _response())

        emitted = []
        client.generation_telemetry.connect(lambda metrics: emitted.append(metrics))

        # Background/auxiliary call: no TelemetryContext -> no user-turn metric.
        client.chat_completion(
            messages=[{"role": "user", "content": "service"}],
            model="test-model",
            context_length=8192,
            stream=True,
            emit_signal=False,
            purpose="memory_fact_extraction",
        )
        assert emitted == []

        ctx = TelemetryContext(
            session_id="sess-1",
            turn_id="turn-1",
            request_id="req-1",
            purpose="dialog",
            is_service=False,
            enqueued_at_mono=time.perf_counter(),
            context_limit_source="mode_config",
        )
        client.chat_completion(
            messages=[{"role": "user", "content": "hello"}],
            model="test-model",
            stream=True,
            emit_signal=False,
            context_length=8192,
            telemetry_context=ctx,
        )
        assert len(emitted) == 1
        turn = emitted[0]
        assert isinstance(turn, TurnMetrics)
        assert turn.session_id == "sess-1"
        assert turn.request_id == "req-1"
        assert turn.prompt_tokens == 1500
        assert turn.completion_tokens == 30
        assert turn.cache is not None
        assert turn.cache.source == "server_usage"
        assert turn.cache.hit_rate == pytest.approx(1420 / 1500.0)
        assert turn.context is not None
        assert turn.context.limit_tokens == 8192
        assert turn.context.limit_source == "mode_config"
        assert turn.context.runtime_limit_tokens == 16384
        assert turn.context.has_limit_mismatch is True
        # The client must not invent step/tool counts without a real producer.
        assert turn.steps is None
        assert turn.tool_duration_ms is None
        assert turn.tool_calls is None
        assert turn.ttft_ms is not None
        assert turn.total_ms is not None
    finally:
        LMStudioClient._instance = old_instance


def test_lm_client_cloud_snapshot_does_not_report_target_as_loaded(monkeypatch):
    import json
    from unittest.mock import MagicMock

    from services.lm_studio import LMStudioClient

    old_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient()
    try:
        cloud_cfg = {
            "enabled": True,
            "base_url": "https://example.test/v1",
            "api_key": "test-key",
            "model_id": "provider/model",
            "context_length": 131072,
        }
        monkeypatch.setattr(client, "_resolve_cloud_target", lambda _model, _cfg: dict(cloud_cfg))
        final_chunk = json.dumps(
            {
                "choices": [],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            }
        )
        sse_lines = [
            b'data: {"choices": [{"delta": {"content": "Hi"}}]}',
            f"data: {final_chunk}".encode("utf-8"),
            b"data: [DONE]",
        ]

        def _response():
            resp = MagicMock()
            resp.status_code = 200
            resp.iter_lines.return_value = iter(sse_lines)
            resp.content = b"{}"
            resp.text = "{}"
            resp.encoding = "utf-8"
            return resp

        monkeypatch.setattr(client._persistent_session, "post", lambda *a, **kw: _response())
        emitted = []
        client.generation_telemetry.connect(lambda metrics: emitted.append(metrics))
        ctx = TelemetryContext(
            session_id="sess-cloud",
            turn_id="turn-cloud",
            request_id="req-cloud",
            context_limit_source="cloud_api",
        )
        client.chat_completion(
            messages=[{"role": "user", "content": "hello cloud"}],
            model="cloud::openrouter::provider/model",
            context_length=131072,
            stream=True,
            emit_signal=False,
            telemetry_context=ctx,
        )
        assert len(emitted) == 1
        context = emitted[0].context
        assert context is not None
        assert context.limit_tokens == 131072
        assert context.limit_source == "cloud_api"
        assert context.runtime_limit_tokens is None
        assert context.has_limit_mismatch is False
    finally:
        LMStudioClient._instance = old_instance


def test_lm_client_shrinks_large_max_tokens_at_window_tail(monkeypatch):
    import json
    from unittest.mock import MagicMock

    from services.lm_studio import LMStudioClient
    from services.session_manager import SessionManager

    old_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient()
    try:
        client.process_manager = MagicMock()
        client.process_manager.has_headless_server.return_value = True
        client._last_loaded_model_id = "test-model"
        client._is_model_unloaded = False
        client._current_loaded_ctx = 14336
        client._current_loaded_ctx_confirmed = True
        client._current_ctx = 14336
        client.is_model_loaded = MagicMock(return_value=True)
        client.ensure_model_loaded = MagicMock(return_value=True)
        client._resolve_cloud_target = lambda _model, _cfg: None

        monkeypatch.setattr(
            SessionManager,
            "_estimate_message_tokens",
            staticmethod(lambda m: 14150 if m.get("role") == "user" else 0),
        )
        final_chunk = json.dumps(
            {
                "choices": [],
                "usage": {"prompt_tokens": 14150, "completion_tokens": 10},
            }
        )
        sse_lines = [
            b'data: {"choices": [{"delta": {"content": "Hi"}}]}',
            f"data: {final_chunk}".encode("utf-8"),
            b"data: [DONE]",
        ]

        def _response():
            resp = MagicMock()
            resp.status_code = 200
            resp.iter_lines.return_value = iter(sse_lines)
            resp.content = b"{}"
            resp.text = "{}"
            resp.encoding = "utf-8"
            return resp

        captured = {}

        def _post(*_args, **kwargs):
            captured.update(kwargs)
            return _response()

        monkeypatch.setattr(client._persistent_session, "post", _post)
        client.chat_completion(
            messages=[{"role": "user", "content": "x " * 100}],
            model="test-model",
            context_length=14336,
            max_tokens=12288,
            stream=True,
            emit_signal=False,
            is_roleplay=False,
        )
        payload = captured.get("json") or {}
        sent_max = int(payload.get("max_tokens") or 0)
        assert 128 <= sent_max < 12288
        assert payload.get("model") == "test-model"
    finally:
        LMStudioClient._instance = old_instance


def test_lm_client_snapshot_records_fallback_launched_model(monkeypatch):
    import json
    from unittest.mock import MagicMock

    from services.lm_studio import LMStudioClient

    old_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient()
    try:
        client.process_manager = MagicMock()
        client.process_manager.has_headless_server.return_value = True
        client.process_manager.current_model_path = (
            r"C:\models\Melody1437-12B-v0.5.i1-IQ3_XS_hb16.gguf"
        )
        client._last_loaded_model_id = "requested-model.gguf"
        client._is_model_unloaded = False
        client._current_loaded_ctx = 8192
        client._current_loaded_ctx_confirmed = True
        client._current_ctx = 8192
        client.is_model_loaded = MagicMock(return_value=True)
        client.ensure_model_loaded = MagicMock(return_value=True)
        client._resolve_cloud_target = lambda _model, _cfg: None

        final_chunk = json.dumps(
            {
                "choices": [],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            }
        )
        sse_lines = [
            b'data: {"choices": [{"delta": {"content": "Hi"}}]}',
            f"data: {final_chunk}".encode("utf-8"),
            b"data: [DONE]",
        ]

        def _response():
            resp = MagicMock()
            resp.status_code = 200
            resp.iter_lines.return_value = iter(sse_lines)
            resp.content = b"{}"
            resp.text = "{}"
            resp.encoding = "utf-8"
            return resp

        monkeypatch.setattr(client._persistent_session, "post", lambda *a, **kw: _response())
        emitted = []
        client.generation_telemetry.connect(lambda metrics: emitted.append(metrics))
        ctx = TelemetryContext(
            session_id="sess-fallback",
            turn_id="turn-fallback",
            request_id="req-fallback",
            context_limit_source="model_override",
        )
        client.chat_completion(
            messages=[{"role": "user", "content": "hello"}],
            model="requested-model.gguf",
            context_length=8192,
            stream=True,
            emit_signal=False,
            telemetry_context=ctx,
        )
        assert len(emitted) == 1
        context = emitted[0].context
        assert context is not None
        assert context.model_id == "Melody1437-12B-v0.5.i1-IQ3_XS_hb16.gguf"
        assert context.requested_model_id == "requested-model.gguf"
        assert emitted[0].model_id == "Melody1437-12B-v0.5.i1-IQ3_XS_hb16.gguf"
    finally:
        LMStudioClient._instance = old_instance


def test_lm_client_rejects_prompt_overflow_before_request(monkeypatch):
    from unittest.mock import MagicMock

    from services.lm_studio import LMStudioClient, PromptBudgetExceededError

    old_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient()
    try:
        client.process_manager = MagicMock()
        client.process_manager.has_headless_server.return_value = True
        client._last_loaded_model_id = "test-model"
        client._is_model_unloaded = False
        client._current_loaded_ctx = 4096
        client._current_loaded_ctx_confirmed = True
        client._current_ctx = 4096
        client.is_model_loaded = MagicMock(return_value=True)
        client.ensure_model_loaded = MagicMock(return_value=True)
        post = MagicMock(side_effect=AssertionError("request must not be sent on prompt overflow"))
        monkeypatch.setattr(client._persistent_session, "post", post)

        with pytest.raises(PromptBudgetExceededError):
            client.chat_completion(
                messages=[{"role": "user", "content": "x " * 15000}],
                model="test-model",
                context_length=4096,
                stream=True,
                emit_signal=False,
            )
        post.assert_not_called()
    finally:
        LMStudioClient._instance = old_instance

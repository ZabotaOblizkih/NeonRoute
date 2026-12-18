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
    extract_cached_tokens,
    resolve_context_limit,
)
from services.telemetry_store import TelemetryStore
from services.service_state import ServiceStateStore
from ui.common.notification_presenter import LegacyStatusBarAdapter, NotificationPresenter


def _session_metrics(session_id: str) -> SessionMetrics:
    return SessionMetrics(session_id=session_id)


def _turn(session_id: str = "sess-1", *, service: bool = False) -> TurnMetrics:
    now = time.time()
    cache = build_cache_state(
        session_id=session_id,
        model_id="model-a",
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
        model_id="model-a",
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
    assert legacy is not None
    assert legacy.limit_source == "unknown"
    assert legacy.runtime_limit_tokens is None
    assert legacy.has_limit_mismatch is False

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
    assert [item[0] for item in dispatched] == ["toast", "header", "log"]
    assert len(toasts) == 1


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

"""PR #2 telemetry contracts: pending state, provenance, and call aggregation."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from services.lm_studio import (
    LMStudioClient,
    _apply_sse_usage_and_timings,
    _new_sse_usage_state,
)
from services.service_state import ServiceStateStore
from services.telemetry import (
    CacheState,
    ContextSnapshot,
    SessionMetrics,
    TelemetryContext,
    TurnMetrics,
    build_cache_state,
)
from services.telemetry_store import TelemetryStore


def test_local_cache_falls_back_to_usage_cached_tokens_without_estimate():
    state = build_cache_state(
        session_id="s1",
        model_id="local-model",
        backend_kind="lm_studio",
        is_cloud=False,
        cache_n_known=False,
        prompt_n_known=False,
        prompt_tokens=200,
        cached_tokens=150,
    )
    assert state.source == "server_usage"
    assert state.known is True
    assert state.pending is False
    assert state.cached_tokens == 150
    assert state.prompt_tokens == 200
    assert state.hit_rate == pytest.approx(0.75)
    assert state.cache_n is None
    assert state.prompt_n is None

    missing = build_cache_state(
        session_id="s1",
        model_id="local-model",
        backend_kind="lm_studio",
        is_cloud=False,
        prompt_tokens=200,
    )
    assert missing.source == "none"
    assert missing.known is False
    assert missing.hit_rate is None

    pending = build_cache_state(
        session_id="s1",
        model_id="local-model",
        backend_kind="llama_server",
        is_cloud=False,
        pending=True,
        process_generation=3,
        runtime_context_source="server_props",
    )
    assert pending.source == "pending"
    assert pending.pending is True
    assert pending.known is False
    assert pending.hit_rate is None
    assert pending.reason == "awaiting_response"
    assert pending.process_generation == 3

    estimated = CacheState(
        session_id="s1",
        model_id="local-model",
        backend_kind="llama_server",
        cached_tokens=90,
        prompt_tokens=100,
        hit_rate=0.9,
        source="estimate",
    )
    metrics = SessionMetrics(session_id="s1").add_turn(
        _make_turn(
            "s1",
            "turn-est",
            "req-est",
            cache=estimated,
        )
    )
    assert metrics.cache_hit_rate is None
    assert metrics.total_cached_tokens == 0
    assert metrics.total_cached_tokens_known is False


def test_sse_helper_extracts_server_model_and_raw_timings():
    state = _new_sse_usage_state()
    _apply_sse_usage_and_timings(
        {
            "model": "server-model",
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "prompt_tokens_details": {"cached_tokens": 70},
            },
            "timings": {"cache_n": 60, "prompt_n": 40},
        },
        state,
    )
    assert state["server_model_id"] == "server-model"
    assert state["prompt_tokens"] == 100
    assert state["completion_tokens"] == 10
    assert state["cached_tokens"] == 70
    assert state["cache_n"] == 60
    assert state["prompt_n"] == 40


def test_lm_client_records_server_model_mismatch_and_runtime_provenance(monkeypatch):
    old_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient()
    try:
        client.process_manager = SimpleNamespace(
            has_headless_server=lambda: True,
            _process_generation=7,
            _runtime_context=SimpleNamespace(source="server_props"),
        )
        client._resolve_cloud_target = lambda _model, _cfg: None
        client._last_loaded_model_id = "requested-model"
        client._is_model_unloaded = False
        client._current_loaded_ctx = 16384
        client._current_loaded_ctx_confirmed = True
        client._current_ctx = 8192
        client.is_model_loaded = MagicMock(return_value=True)

        final_chunk = json.dumps(
            {
                "model": "server-model",
                "choices": [],
                "usage": {
                    "prompt_tokens": 1500,
                    "completion_tokens": 30,
                },
                "timings": {"cache_n": 1420, "prompt_n": 80},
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

        monkeypatch.setattr(
            client._persistent_session,
            "post",
            lambda *_a, **_k: _response(),
        )
        emitted = []
        client.generation_telemetry.connect(lambda metrics: emitted.append(metrics))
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
            model="requested-model",
            context_length=8192,
            stream=True,
            emit_signal=False,
            telemetry_context=ctx,
        )

        assert len(emitted) == 1
        turn = emitted[0]
        assert turn.requested_model_id == "requested-model"
        assert turn.server_model_id == "server-model"
        assert turn.model_id == "requested-model"
        assert turn.model_mismatch is True
        assert turn.process_generation == 7
        assert turn.runtime_context_source == "server_props"
        assert turn.llm_calls == 1
        assert turn.aggregation_scope == "llm_call"
        assert turn.cache is not None
        assert turn.cache.cache_n == 1420
        assert turn.cache.prompt_n == 80
        assert turn.cache.known is True
        assert turn.cache.process_generation == 7
        assert turn.cache.runtime_context_source == "server_props"
        assert turn.cache.requested_model_id == "requested-model"
        assert turn.cache.server_model_id == "server-model"
        assert turn.context is not None
        assert turn.context.request_id == "req-1"
        assert turn.context.process_generation == 7
        assert turn.context.runtime_context_source == "server_props"
        assert turn.context.server_model_id == "server-model"
        assert turn.context.model_mismatch is True
    finally:
        LMStudioClient._instance = old_instance


def test_begin_request_preserves_configured_context_and_drops_stale_runtime_facts():
    store = TelemetryStore(ServiceStateStore())
    store.bind_session({"id": "s1", "metrics": {}})

    first = store.begin_request(
        session_id="s1",
        turn_id="turn-1",
        request_id="req-1",
        configured_limit=8192,
        limit_source="mode_config",
        model_id="model-a",
        requested_model_id="model-a",
        backend_kind="llama_server",
        process_generation=4,
        runtime_context_source="server_props",
        runtime_limit_tokens=28672,
        reserved_output_tokens=512,
    )
    assert first.context is not None
    assert first.context.pending is True
    assert first.context.source == "pending"
    assert first.context.configured_limit == 8192
    assert first.context.limit_source == "mode_config"
    assert first.context.model_id == "model-a"
    assert first.context.backend_kind == "llama_server"
    assert first.context.process_generation == 4
    assert first.context.request_id == "req-1"
    assert first.cache is not None
    assert first.cache.pending is True
    assert first.cache.source == "pending"
    assert first.cache.known is False
    assert first.cache.hit_rate is None
    assert first.cache.reason == "awaiting_response"
    assert first.cache.process_generation == 4
    assert first.session.turns == 0
    assert first.session.llm_calls == 0

    second = store.begin_request(
        session_id="s1",
        turn_id="turn-2",
        request_id="req-2",
        configured_limit=16384,
        limit_source="chat_override",
        model_id="model-a",
        backend_kind="llama_server",
        process_generation=5,
    )
    assert second.context is not None
    assert second.context.process_generation == 5
    assert second.context.configured_limit == 16384
    assert second.context.runtime_limit_tokens is None
    assert second.context.pending is True
    assert second.cache is not None
    assert second.cache.process_generation == 5
    assert second.cache.pending is True
    assert second.cache.hit_rate is None


def test_generation_mismatch_clears_live_session_runtime_facts():
    metrics = SessionMetrics(session_id="s1").add_turn(
        _make_turn(
            "s1",
            "turn-1",
            "req-1",
            context=_context("s1", "turn-1", generation=4),
            cache=build_cache_state(
                session_id="s1",
                model_id="model-a",
                backend_kind="llama_server",
                is_cloud=False,
                cache_n=80,
                prompt_n=20,
                cache_n_known=True,
                prompt_n_known=True,
                prompt_tokens=100,
                process_generation=4,
                runtime_context_source="server_props",
            ),
        )
    )
    store = TelemetryStore(ServiceStateStore())
    store.bind_session({"id": "s1", "metrics": metrics.to_dict()})
    before = store.snapshot()
    assert before.context is not None
    assert before.session.last_context is not None

    pending = store.begin_request(
        session_id="s1",
        configured_limit=8192,
        limit_source="mode_config",
        model_id="model-a",
        backend_kind="llama_server",
        process_generation=5,
    )
    assert pending.context is not None
    assert pending.context.process_generation == 5
    assert pending.session.last_context is None
    assert pending.session.last_turn is not None
    assert pending.session.last_turn.cache is None


def test_session_separates_turns_and_llm_calls_and_marks_dsh_scope():
    metrics = SessionMetrics(session_id="s1")
    first = _make_turn(
        "s1",
        "turn-1",
        "req-1",
        cache=build_cache_state(
            session_id="s1",
            model_id="model-a",
            backend_kind="llama_server",
            is_cloud=False,
            cache_n=80,
            prompt_n=20,
            cache_n_known=True,
            prompt_n_known=True,
            prompt_tokens=100,
            process_generation=4,
        ),
    )
    second = _make_turn(
        "s1",
        "turn-1",
        "req-2",
        cache=build_cache_state(
            session_id="s1",
            model_id="model-a",
            backend_kind="llama_server",
            is_cloud=False,
            cache_n=40,
            prompt_n=10,
            cache_n_known=True,
            prompt_n_known=True,
            prompt_tokens=50,
            process_generation=4,
        ),
    )
    metrics = metrics.add_turn(first).add_turn(second)
    assert metrics.turns == 1
    assert metrics.llm_calls == 2
    assert metrics.total_cached_tokens == 120
    assert metrics.total_cached_tokens_known is True
    assert metrics.total_cached_tokens_source == "server_usage"

    unknown_turn = _make_turn(
        "s1",
        "turn-2",
        "req-3",
        cache=build_cache_state(
            session_id="s1",
            model_id="model-a",
            backend_kind="llama_server",
            is_cloud=False,
            prompt_tokens=50,
            process_generation=4,
        ),
    )
    metrics = metrics.add_turn(unknown_turn)
    assert metrics.turns == 2
    assert metrics.llm_calls == 3
    assert metrics.total_cached_tokens == 120
    assert metrics.total_cached_tokens_known is False
    assert metrics.total_cached_tokens_source == "partial"
    assert metrics.cache_hit_rate is None

    dsh_turn = _make_turn(
        "s1",
        "turn-3",
        "req-4",
        purpose="engineer",
        llm_calls=3,
        aggregation_scope="",
    )
    dsh_metrics = SessionMetrics(session_id="s1").add_turn(dsh_turn)
    assert dsh_metrics.turns == 1
    assert dsh_metrics.llm_calls == 3
    assert dsh_metrics.last_turn is not None
    assert dsh_metrics.last_turn.aggregation_scope == "dsh_prompt"

    loaded = SessionMetrics.from_dict(metrics.to_dict(), session_id="s1")
    assert loaded.turns == 2
    assert loaded.llm_calls == 3
    assert loaded.total_cached_tokens == 120
    assert loaded.total_cached_tokens_known is False
    assert loaded.total_cached_tokens_source == "partial"


def _context(
    session_id: str,
    turn_id: str,
    *,
    generation: int,
) -> ContextSnapshot:
    return ContextSnapshot(
        session_id=session_id,
        turn_id=turn_id,
        limit_tokens=8192,
        limit_source="mode_config",
        used_tokens=100,
        runtime_limit_tokens=8192,
        source="server_usage",
        model_id="model-a",
        backend_kind="llama_server",
        process_generation=generation,
        runtime_context_source="server_props",
    )


def _make_turn(
    session_id: str,
    turn_id: str,
    request_id: str,
    *,
    purpose: str = "dialog",
    llm_calls: int = 1,
    aggregation_scope: str = "llm_call",
    cache: CacheState | None = None,
    context: ContextSnapshot | None = None,
) -> TurnMetrics:
    now = time.time()
    return TurnMetrics(
        session_id=session_id,
        turn_id=turn_id,
        request_id=request_id,
        purpose=purpose,
        is_service=False,
        model_id="model-a",
        backend_kind="llama_server",
        started_at=now - 1,
        finished_at=now,
        ttft_ms=100.0,
        decode_ms=200.0,
        total_ms=300.0,
        tokens_per_second=100.0,
        prompt_tokens=100,
        completion_tokens=20,
        usage_source="server_usage",
        cache=cache,
        context=context,
        llm_calls=llm_calls,
        aggregation_scope=aggregation_scope,
        process_generation=4,
    )

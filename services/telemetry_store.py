"""
Runtime telemetry store for NeonRoute.

Owns the current session turn/session/context/cache snapshots and exposes
revisioned TelemetrySnapshot objects for the bottom status bar and popovers.
Hardware measurements are pushed from SystemMonitor; the UI never polls NVML.
"""

from __future__ import annotations

import logging
import threading
import time
import weakref
from dataclasses import replace
from typing import Any, Dict, Optional, Tuple

from PyQt6.QtCore import QObject, pyqtSignal

from services.service_state import ServiceStateStore
from services.telemetry import (
    CacheState,
    ContextSnapshot,
    HardwareSnapshot,
    SessionMetrics,
    TelemetrySnapshot,
    TurnMetrics,
    model_ids_match,
)

logger = logging.getLogger("NeonRoute.TelemetryStore")
_CONTEXT_STORES: "weakref.WeakSet[Any]" = weakref.WeakSet()
_CONTEXT_STORES_LOCK = threading.RLock()


class TelemetryStore(QObject):
    """Revisioned, thread-safe aggregate of UI telemetry."""

    snapshot_changed = pyqtSignal(object)
    revision_changed = pyqtSignal(int)

    def __init__(self, service_state_store: Optional[ServiceStateStore] = None, parent=None):
        super().__init__(parent)
        self._lock = threading.RLock()
        self._revision = 0
        self._session_id: Optional[str] = None
        self._active_session_model: str = ""
        self._hardware = HardwareSnapshot()
        self._session_metrics = SessionMetrics()
        self._last_turn: Optional[TurnMetrics] = None
        self._context: Optional[ContextSnapshot] = None
        self._context_cache: Dict[str, ContextSnapshot] = {}
        self._cache_by_key: Dict[Tuple[str, str, str], CacheState] = {}
        self._cache: Optional[CacheState] = None
        self._runtime_process_generation: Optional[int] = None
        self._service_store = service_state_store or ServiceStateStore(parent=self)
        self._services = self._service_store.snapshots()
        self._service_store.snapshot_changed.connect(self._on_service_snapshot_changed)
        with _CONTEXT_STORES_LOCK:
            _CONTEXT_STORES.add(self)

    @property
    def service_state_store(self) -> ServiceStateStore:
        return self._service_store

    def revision(self) -> int:
        with self._lock:
            return self._revision

    @staticmethod
    def _coerce_generation(value: Any) -> Optional[int]:
        if value is None or isinstance(value, bool):
            return None
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None

    @classmethod
    def _turn_generation(cls, turn: TurnMetrics) -> Optional[int]:
        generation = cls._coerce_generation(turn.process_generation)
        if generation is None and turn.context is not None:
            generation = cls._coerce_generation(turn.context.process_generation)
        if generation is None and turn.cache is not None:
            generation = cls._coerce_generation(turn.cache.process_generation)
        return generation

    def _context_generation_matches(self, context: ContextSnapshot) -> bool:
        current = self._runtime_process_generation
        context_generation = self._coerce_generation(context.process_generation)
        if current is None or context_generation is None:
            return True
        return int(context_generation) == int(current)

    def _drop_runtime_facts_for_generation_locked(
        self,
        generation: Optional[int],
    ) -> None:
        """Drop process-scoped runtime evidence when the generation changes."""
        next_generation = self._coerce_generation(generation)
        if next_generation is None:
            return
        current = self._runtime_process_generation
        if current is not None and int(current) == int(next_generation):
            return
        # Cache hit rates belong to one server process/generation.
        self._cache = None
        self._cache_by_key.clear()
        for sid, context in list(self._context_cache.items()):
            ctx_generation = self._coerce_generation(
                getattr(context, "process_generation", None)
            )
            if (
                ctx_generation is not None
                and int(ctx_generation) != int(next_generation)
            ):
                self._context_cache.pop(sid, None)
        if self._context is not None:
            ctx_generation = self._coerce_generation(
                getattr(self._context, "process_generation", None)
            )
            if (
                ctx_generation is not None
                and int(ctx_generation) != int(next_generation)
            ):
                self._context = None
        session_metrics = self._session_metrics
        session_updates: Dict[str, Any] = {}
        last_context = session_metrics.last_context
        last_context_generation = (
            self._coerce_generation(last_context.process_generation)
            if last_context is not None
            else None
        )
        if (
            last_context_generation is not None
            and int(last_context_generation) != int(next_generation)
        ):
            session_updates["last_context"] = None
        last_turn = session_metrics.last_turn
        if last_turn is not None:
            turn_updates: Dict[str, Any] = {}
            if last_turn.cache is not None:
                # Cache hit rates are process-scoped even when old metrics
                # predate process_generation provenance.
                turn_updates["cache"] = None
            if last_turn.context is not None:
                turn_context_generation = self._coerce_generation(
                    last_turn.context.process_generation
                )
                if (
                    turn_context_generation is not None
                    and int(turn_context_generation) != int(next_generation)
                ):
                    turn_updates["context"] = None
            if turn_updates:
                session_updates["last_turn"] = replace(last_turn, **turn_updates)
        if session_updates:
            self._session_metrics = replace(session_metrics, **session_updates)
            self._last_turn = self._session_metrics.last_turn
        self._runtime_process_generation = next_generation

    # ------------------------------------------------------------------
    # Hardware
    # ------------------------------------------------------------------
    def update_hardware(self, snapshot: HardwareSnapshot) -> None:
        if not isinstance(snapshot, HardwareSnapshot):
            return
        with self._lock:
            self._hardware = snapshot
        self._publish()

    def update_hardware_from_stats(self, stats: Dict[str, Any]) -> None:
        self.update_hardware(HardwareSnapshot.from_stats(stats))

    # ------------------------------------------------------------------
    # Session binding / persistence
    # ------------------------------------------------------------------
    @classmethod
    def forget_session(cls, session_id: str) -> None:
        """Drop per-session context/cache state from every live telemetry store."""
        sid = str(session_id or "").strip()
        if not sid:
            return
        with _CONTEXT_STORES_LOCK:
            stores = list(_CONTEXT_STORES)
        for store in stores:
            try:
                store._forget_session(sid)
            except Exception as exc:
                logger.debug("[TelemetryStore] forget_session failed: %s", exc)

    def _forget_session(self, session_id: str) -> None:
        with self._lock:
            self._context_cache.pop(session_id, None)
            for key in [k for k in self._cache_by_key if k[0] == session_id]:
                self._cache_by_key.pop(key, None)
            if self._session_id != session_id:
                return
            self._session_id = None
            self._active_session_model = ""
            self._session_metrics = SessionMetrics()
            self._last_turn = None
            self._context = None
            self._cache = None
            self._cache_by_key.clear()
        self._publish()

    def _stash_current_context_locked(self) -> None:
        """Keep the outgoing session's valid runtime context for switch-back."""
        sid = self._session_id
        if not sid:
            return
        if self._context is not None and not self._context.pending:
            self._context_cache[sid] = self._context
        else:
            self._context_cache.pop(sid, None)

    @staticmethod
    def _resolve_session_mode(session: Optional[Dict[str, Any]]) -> str:
        """Resolve the mode key used by ``resolve_session_model``."""
        if not isinstance(session, dict):
            return "assistant"
        raw_mode = str(session.get("mode") or "assistant").strip().lower()
        raw_type = str(session.get("type") or "").strip().lower()
        if raw_type == "engineering" or raw_mode in ("engineer", "engineering"):
            return "engineer"
        if raw_mode in ("rp", "roleplay"):
            return "roleplay"
        return "assistant"

    @classmethod
    def _effective_session_model(
        cls,
        session: Optional[Dict[str, Any]],
        *,
        mode: Optional[str] = None,
    ) -> str:
        """Return the model the session will actually use for the next turn.

        A per-chat custom override wins; otherwise the mode default from the
        live config is authoritative and the stored ``session["model_id"]`` is
        only a legacy display hint.  Falls back to that stored value when
        config resolution is unavailable.
        """
        if not isinstance(session, dict):
            return ""
        raw_model = str(session.get("model_id") or "").strip()
        try:
            from utils.config_manager import ConfigManager, resolve_session_model

            resolved = str(
                resolve_session_model(
                    session,
                    mode=mode or cls._resolve_session_mode(session),
                    cfg=ConfigManager.load_config() or {},
                    fallback_model=raw_model,
                )
                or ""
            ).strip()
            if resolved:
                return resolved
        except Exception:
            pass
        return raw_model

    @staticmethod
    def _context_matches_provenance(
        context: Optional[ContextSnapshot],
        session_id: Optional[str],
        metrics: SessionMetrics,
        *,
        session_model: str = "",
    ) -> bool:
        if not isinstance(context, ContextSnapshot):
            return False
        if context.pending:
            return False
        effective_sid = str(session_id or "").strip()
        if effective_sid and context.session_id and str(context.session_id) != effective_sid:
            return False
        if (
            effective_sid
            and metrics.session_id
            and str(metrics.session_id) != effective_sid
        ):
            return False
        if int(context.context_epoch or 0) != int(metrics.context_epoch or 0):
            return False

        last_turn = metrics.last_turn
        context_model = str(context.model_id or "").strip()
        if not context_model and last_turn is not None and last_turn.model_id:
            context_model = str(last_turn.model_id).strip()
        active_model = str(session_model or "").strip()
        if not active_model and last_turn is not None and last_turn.model_id:
            active_model = str(last_turn.model_id).strip()
        if active_model and context_model and not model_ids_match(active_model, context_model):
            requested_context_model = str(
                getattr(context, "requested_model_id", "") or ""
            ).strip()
            if not (
                requested_context_model
                and model_ids_match(active_model, requested_context_model)
            ):
                return False
        if (
            last_turn is not None
            and last_turn.model_id
            and context_model
            and not model_ids_match(last_turn.model_id, context_model)
        ):
            return False

        context_backend = str(context.backend_kind or "").strip().lower()
        last_backend = (
            str(last_turn.backend_kind or "").strip().lower()
            if last_turn is not None
            else ""
        )
        if (
            context_backend
            and context_backend != "unknown"
            and last_backend
            and last_backend != "unknown"
            and context_backend != last_backend
        ):
            return False
        if active_model and context_backend and context_backend != "unknown":
            try:
                from utils.config_manager import is_cloud_model_ref

                cloud_model = bool(is_cloud_model_ref(active_model))
            except Exception:
                cloud_model = False
            if cloud_model and context_backend != "cloud":
                return False
            if not cloud_model and context_backend == "cloud":
                return False
        return True

    def _resolve_context_for_session_locked(
        self,
        session: Dict[str, Any],
        metrics: SessionMetrics,
        session_id: str,
    ) -> Optional[ContextSnapshot]:
        session_model = self._effective_session_model(session)
        candidates = []
        cached = self._context_cache.get(session_id) if session_id else None
        if cached is not None:
            candidates.append(cached)
        if metrics.last_context is not None:
            candidates.append(metrics.last_context)
        valid = [
            candidate
            for candidate in candidates
            if self._context_matches_provenance(
                candidate,
                session_id,
                metrics,
                session_model=session_model,
            )
            and self._context_generation_matches(candidate)
        ]
        if not valid:
            if session_id:
                self._context_cache.pop(session_id, None)
            return None
        selected = max(valid, key=lambda item: float(item.captured_at or 0.0))
        if session_id:
            self._context_cache[session_id] = selected
        return selected

    def bind_session(self, session: Optional[Dict[str, Any]]) -> None:
        """Loads the persisted SessionMetrics block when the active chat changes."""
        if session is None or not isinstance(session, dict):
            with self._lock:
                self._stash_current_context_locked()
                self._session_id = None
                self._active_session_model = ""
                self._session_metrics = SessionMetrics()
                self._last_turn = None
                self._context = None
                self._cache = None
                self._cache_by_key.clear()
            self._publish()
            return

        session_id = str(session.get("id") or "")
        metrics = SessionMetrics.from_dict(session.get("metrics"), session_id=session_id)
        session_mode = self._resolve_session_mode(session)
        with self._lock:
            self._stash_current_context_locked()
            self._session_id = session_id or None
            self._active_session_model = self._effective_session_model(
                session,
                mode=session_mode,
            )
            self._last_turn = metrics.last_turn
            context = self._resolve_context_for_session_locked(
                session,
                metrics,
                session_id,
            )
            if (
                context is None
                and metrics.last_turn is not None
                and metrics.last_turn.context is not None
                and not self._context_generation_matches(metrics.last_turn.context)
            ):
                metrics = replace(
                    metrics,
                    last_turn=replace(metrics.last_turn, context=None),
                )
            if context is not metrics.last_context:
                metrics = replace(metrics, last_context=context)
            self._session_metrics = metrics
            self._context = context
            # KV-slot 0 is shared between chats; never show another chat's cache rate.
            self._cache = None
            self._cache_by_key.clear()
        self._publish()

    def record_turn_metrics(self, turn: Any) -> Optional[SessionMetrics]:
        """
        Persists a completed user turn and updates live state if it belongs to the active chat.
        Service calls (is_service=True / no session_id) never enter SessionMetrics.
        """
        if not isinstance(turn, TurnMetrics):
            logger.debug("[TelemetryStore] Ignored non-TurnMetrics payload: %r", type(turn))
            return None
        if turn.is_service or not turn.session_id:
            logger.debug(
                "[TelemetryStore] Ignored service turn (purpose=%s, is_service=%s)",
                turn.purpose,
                turn.is_service,
            )
            return None

        updated: Optional[SessionMetrics] = None
        try:
            from services.session_manager import SessionManager
            updated = SessionManager.record_turn_metrics(turn)
        except Exception as exc:
            logger.warning("[TelemetryStore] Не удалось сохранить SessionMetrics: %s", exc)

        with self._lock:
            active = self._session_id == turn.session_id
            if not active:
                # The user switched chats while a background task was finishing; persist only.
                return updated
            self._drop_runtime_facts_for_generation_locked(
                self._turn_generation(turn)
            )
            if updated is not None:
                metrics = updated
            else:
                metrics = self._session_metrics.add_turn(turn)
            session_model = self._active_session_model or str(turn.model_id or "").strip()
            context = metrics.last_context
            if context is not None:
                if (
                    context.pending
                    or not self._context_generation_matches(context)
                    or not self._context_matches_provenance(
                        context,
                        self._session_id,
                        metrics,
                        session_model=session_model,
                    )
                ):
                    context = None
            if context is None and metrics.last_turn is not None and metrics.last_turn.context is not None:
                metrics = replace(
                    metrics,
                    last_context=None,
                    last_turn=replace(metrics.last_turn, context=None),
                )
            elif context is not metrics.last_context:
                metrics = replace(metrics, last_context=context)
            self._session_metrics = metrics
            self._last_turn = metrics.last_turn
            self._context = context
            if self._session_id:
                if context is not None:
                    self._context_cache[self._session_id] = context
                else:
                    self._context_cache.pop(self._session_id, None)
            if (
                turn.cache is not None
                and not turn.cache.pending
                and turn.cache.session_id == self._session_id
            ):
                self._cache_by_key[turn.cache.key] = turn.cache
                self._cache = turn.cache
        self._publish()
        return updated

    def begin_request(
        self,
        session_id: Optional[str] = None,
        turn_id: str = "",
        request_id: str = "",
        configured_limit: int = 0,
        limit_source: str = "unknown",
        model_id: str = "",
        requested_model_id: str = "",
        backend_kind: str = "unknown",
        process_generation: Optional[int] = None,
        runtime_context_source: str = "none",
        runtime_limit_tokens: Optional[int] = None,
        reserved_output_tokens: int = 0,
    ) -> TelemetrySnapshot:
        """Publish a live pending snapshot while awaiting the backend response."""
        sid = str(session_id or self._session_id or "").strip() or None
        if self._session_id and sid and str(sid) != str(self._session_id):
            logger.warning(
                "[TelemetryStore] Ignored pending request for another session: active=%s request=%s",
                self._session_id,
                sid,
            )
            return self.snapshot()

        generation = self._coerce_generation(process_generation)
        if generation is None:
            generation = self._runtime_process_generation
        now = time.time()
        requested = str(requested_model_id or "")
        context = ContextSnapshot(
            session_id=sid,
            turn_id=str(turn_id or ""),
            request_id=str(request_id or ""),
            limit_tokens=max(0, int(configured_limit or 0)),
            limit_source=str(limit_source or "unknown"),
            runtime_limit_tokens=runtime_limit_tokens,
            used_tokens=0,
            reserved_output_tokens=max(0, int(reserved_output_tokens or 0)),
            source="pending",
            breakdown_source="pending",
            captured_at=now,
            model_id=str(model_id or ""),
            requested_model_id=requested,
            backend_kind=str(backend_kind or "unknown"),
            process_generation=generation,
            runtime_context_source=str(runtime_context_source or "none"),
            pending=True,
        )
        cache = CacheState(
            session_id=sid or "",
            model_id=str(model_id or ""),
            backend_kind=str(backend_kind or "unknown"),
            source="pending",
            reason="awaiting_response",
            updated_at=now,
            known=False,
            pending=True,
            requested_model_id=requested,
            process_generation=generation,
            runtime_context_source=str(runtime_context_source or "none"),
        )
        with self._lock:
            self._drop_runtime_facts_for_generation_locked(generation)
            if self._session_id is None and sid:
                self._session_id = sid
                if not self._session_metrics.session_id:
                    self._session_metrics = replace(
                        self._session_metrics,
                        session_id=sid,
                    )
                if not self._active_session_model and model_id:
                    self._active_session_model = str(model_id)
            self._context = context
            self._cache = cache
            if sid:
                self._context_cache.pop(sid, None)
        self._publish()
        return self.snapshot()

    def mark_request_pending(self, *args: Any, **kwargs: Any) -> TelemetrySnapshot:
        """Alias for begin_request()."""
        return self.begin_request(*args, **kwargs)

    def start_request(self, *args: Any, **kwargs: Any) -> TelemetrySnapshot:
        """Alias for begin_request()."""
        return self.begin_request(*args, **kwargs)

    def set_context(self, context: Optional[ContextSnapshot]) -> None:
        with self._lock:
            if context is not None:
                self._drop_runtime_facts_for_generation_locked(
                    context.process_generation
                )
            if (
                context is not None
                and self._session_id
                and context.session_id
                and str(context.session_id) != self._session_id
            ):
                logger.warning(
                    "[TelemetryStore] Ignored context for another session: active=%s context=%s",
                    self._session_id,
                    context.session_id,
                )
                return
            self._context = context
            if self._session_id:
                if context is not None:
                    if context.pending:
                        self._context_cache.pop(self._session_id, None)
                    elif (
                        not context.session_id
                        or str(context.session_id) == self._session_id
                    ):
                        self._context_cache[self._session_id] = context
                    else:
                        self._context_cache.pop(self._session_id, None)
                else:
                    self._context_cache.pop(self._session_id, None)
        self._publish()

    def invalidate_context(
        self,
        reason: str = "context_invalidated",
        session_id: Optional[str] = None,
    ) -> None:
        """Invalidate one session context in memory and in its persisted metrics."""
        invalidated_at = time.time()
        with self._lock:
            target_sid = str(
                session_id
                or self._session_id
                or (self._context.session_id if self._context is not None else "")
                or ""
            ).strip()
            if target_sid:
                self._context_cache.pop(target_sid, None)
            target_is_active = (
                not target_sid
                or self._session_id is None
                or target_sid == self._session_id
            )
            if target_is_active:
                self._context = None
                self._session_metrics = self._session_metrics.invalidate_context(
                    at=invalidated_at
                )
                self._last_turn = self._session_metrics.last_turn
                if self._session_id:
                    self._context_cache.pop(self._session_id, None)
        if target_sid:
            try:
                from services.session_manager import SessionManager

                SessionManager.invalidate_session_context(
                    target_sid,
                    reason=reason,
                    invalidated_at=invalidated_at,
                )
            except Exception as exc:
                logger.debug(
                    "[TelemetryStore] Persisted context invalidation failed: %s",
                    exc,
                )
        logger.debug("[TelemetryStore] Context invalidated (reason=%s)", reason)
        self._publish()

    def invalidate_cache(
        self,
        session_id: Optional[str] = None,
        model_id: Optional[str] = None,
        backend_kind: Optional[str] = None,
        reason: str = "model_or_slot_changed",
    ) -> None:
        """Explicitly drops cache metrics; UI displays an em dash, never 0%."""
        with self._lock:
            def matches(cache: CacheState) -> bool:
                return (
                    (session_id is None or cache.session_id == session_id)
                    and (model_id is None or cache.model_id == model_id)
                    and (backend_kind is None or cache.backend_kind == backend_kind)
                )

            keys = list(self._cache_by_key.keys())
            for key in keys:
                ks, km, kb = key
                if (
                    (session_id is None or ks == session_id)
                    and (model_id is None or km == model_id)
                    and (backend_kind is None or kb == backend_kind)
                ):
                    self._cache_by_key.pop(key, None)
            active = self._cache
            if active is not None and matches(active):
                self._cache = None
            # Keep the SessionMetrics mirror in sync with the live cache state:
            # after invalidation both must report "unknown" instead of a stale
            # hit rate.
            last_turn = self._session_metrics.last_turn
            if last_turn is not None and last_turn.cache is not None and matches(last_turn.cache):
                self._session_metrics = replace(
                    self._session_metrics,
                    last_turn=replace(last_turn, cache=None),
                )
            if self._last_turn is not None and self._last_turn.cache is not None and matches(self._last_turn.cache):
                self._last_turn = replace(self._last_turn, cache=None)
        logger.debug(
            "[TelemetryStore] Cache invalidated (session=%s, model=%s, backend=%s, reason=%s)",
            session_id,
            model_id,
            backend_kind,
            reason,
        )
        self._publish()

    # ------------------------------------------------------------------
    # Service notifications
    # ------------------------------------------------------------------
    def _on_service_snapshot_changed(self, _revision: int, snapshots: Dict[str, Any]) -> None:
        with self._lock:
            self._services = dict(snapshots)
        self._publish()

    # ------------------------------------------------------------------
    # Snapshot access
    # ------------------------------------------------------------------
    def snapshot(self) -> TelemetrySnapshot:
        with self._lock:
            services = dict(self._services)
            return TelemetrySnapshot(
                revision=self._revision,
                session_id=self._session_id,
                hardware=self._hardware,
                services=services,
                session=self._session_metrics,
                last_turn=self._last_turn,
                context=self._context,
                cache=self._cache,
            )

    def _publish(self) -> None:
        with self._lock:
            self._revision += 1
            revision = self._revision
        snapshot = self.snapshot()
        self.revision_changed.emit(revision)
        self.snapshot_changed.emit(snapshot)

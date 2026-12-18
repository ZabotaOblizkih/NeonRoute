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
)

logger = logging.getLogger("NeonRoute.TelemetryStore")


class TelemetryStore(QObject):
    """Revisioned, thread-safe aggregate of UI telemetry."""

    snapshot_changed = pyqtSignal(object)
    revision_changed = pyqtSignal(int)

    def __init__(self, service_state_store: Optional[ServiceStateStore] = None, parent=None):
        super().__init__(parent)
        self._lock = threading.RLock()
        self._revision = 0
        self._session_id: Optional[str] = None
        self._hardware = HardwareSnapshot()
        self._session_metrics = SessionMetrics()
        self._last_turn: Optional[TurnMetrics] = None
        self._context: Optional[ContextSnapshot] = None
        self._cache_by_key: Dict[Tuple[str, str, str], CacheState] = {}
        self._cache: Optional[CacheState] = None
        self._service_store = service_state_store or ServiceStateStore(parent=self)
        self._services = self._service_store.snapshots()
        self._service_store.snapshot_changed.connect(self._on_service_snapshot_changed)

    @property
    def service_state_store(self) -> ServiceStateStore:
        return self._service_store

    def revision(self) -> int:
        with self._lock:
            return self._revision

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
    def bind_session(self, session: Optional[Dict[str, Any]]) -> None:
        """Loads the persisted SessionMetrics block when the active chat changes."""
        if session is None or not isinstance(session, dict):
            with self._lock:
                self._session_id = None
                self._session_metrics = SessionMetrics()
                self._last_turn = None
                self._context = None
                self._cache = None
                self._cache_by_key.clear()
            self._publish()
            return

        session_id = str(session.get("id") or "")
        metrics = SessionMetrics.from_dict(session.get("metrics"), session_id=session_id)
        with self._lock:
            self._session_id = session_id or None
            self._session_metrics = metrics
            self._last_turn = metrics.last_turn
            self._context = metrics.last_context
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
            if updated is not None:
                self._session_metrics = updated
            else:
                self._session_metrics = self._session_metrics.add_turn(turn)
            self._last_turn = turn
            if turn.context is not None:
                self._context = turn.context
            if turn.cache is not None and turn.cache.session_id == self._session_id:
                self._cache_by_key[turn.cache.key] = turn.cache
                self._cache = turn.cache
        self._publish()
        return updated

    def set_context(self, context: Optional[ContextSnapshot]) -> None:
        with self._lock:
            self._context = context
        self._publish()

    def invalidate_context(self, reason: str = "context_invalidated") -> None:
        """Drop the current context snapshot and its persisted session mirror."""
        with self._lock:
            self._context = None
            last_turn = self._session_metrics.last_turn
            if last_turn is not None and last_turn.context is not None:
                self._session_metrics = replace(
                    self._session_metrics,
                    last_turn=replace(last_turn, context=None),
                )
            if self._session_metrics.last_context is not None:
                self._session_metrics = replace(self._session_metrics, last_context=None)
            if self._last_turn is not None and self._last_turn.context is not None:
                self._last_turn = replace(self._last_turn, context=None)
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

"""
Shared Voice & Session Coordinator for NeonRoute (PC Desktop + Headless Mobile Server).
Pure Python (no PyQt6) singleton managing:
- Per-session active client source ('pc' | 'mobile') & live source switching
- Per-session RLock guard around load_session -> mutate -> save_session (prevents last-writer-wins)
- Per-session generation_epoch & interrupt hooks for barge-in / device switch
- Bounded TTL registry for request_id idempotency across reconnects
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, Literal, Optional, Tuple

logger = logging.getLogger("NeonRoute.VoiceCoordinator")

ClientSource = Literal["pc", "mobile"]


@dataclass
class SessionVoiceState:
    session_id: str
    active_source: ClientSource = "pc"
    voice_mode: bool = False
    auto_tts: bool = False
    generation_epoch: int = 0
    lock: threading.RLock = field(default_factory=threading.RLock)


@dataclass
class RequestRecord:
    request_id: str
    session_id: str
    client_source: ClientSource
    status: Literal["in_flight", "completed", "failed"] = "in_flight"
    message_id: Optional[str] = None
    text: str = ""
    audio_url: Optional[str] = None
    cache_key: Optional[str] = None
    error: Optional[str] = None
    created_at: float = field(default_factory=time.monotonic)
    updated_at: float = field(default_factory=time.monotonic)


class VoiceSessionCoordinator:
    """
    Thread-safe singleton coordinating voice routing, per-session locks,
    source switching, and request_id idempotency between PC and Mobile clients.
    """

    _instance_lock = threading.Lock()
    _instance: Optional["VoiceSessionCoordinator"] = None

    def __init__(self, *, max_requests: int = 500, request_ttl_sec: float = 1800.0):
        self._state_lock = threading.RLock()
        self._sessions: Dict[str, SessionVoiceState] = {}
        self._requests: "OrderedDict[str, RequestRecord]" = OrderedDict()
        self._max_requests = max(16, int(max_requests))
        self._request_ttl_sec = max(1.0, float(request_ttl_sec))
        self._interrupt_hooks: Dict[str, Callable[[str, str], None]] = {}

    @classmethod
    def get_instance(cls) -> "VoiceSessionCoordinator":
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance_for_tests(cls) -> None:
        with cls._instance_lock:
            cls._instance = None

    def register_interrupt_hook(self, source: str, callback: Callable[[str, str], None]) -> None:
        """Registers a callback(session_id, reason) invoked when 'source' is preempted."""
        with self._state_lock:
            self._interrupt_hooks[source] = callback

    def unregister_interrupt_hook(self, source: str) -> None:
        with self._state_lock:
            self._interrupt_hooks.pop(source, None)

    def get_session_state(self, session_id: str) -> SessionVoiceState:
        sid = str(session_id or "default")
        with self._state_lock:
            st = self._sessions.get(sid)
            if st is None:
                st = SessionVoiceState(session_id=sid)
                self._sessions[sid] = st
            return st

    @contextmanager
    def session_guard(self, session_id: str) -> Iterator[SessionVoiceState]:
        """Per-session RLock protecting load_session -> mutate -> save_session."""
        st = self.get_session_state(session_id)
        with st.lock:
            yield st

    def switch_source(
        self,
        session_id: str,
        new_source: ClientSource,
        *,
        voice_mode: Optional[bool] = None,
    ) -> Tuple[bool, ClientSource, int]:
        """
        Updates the active source for session_id.
        If source changed on the fly, bumps generation_epoch and interrupts previous device.
        Returns (switched, previous_source, new_epoch).
        """
        st = self.get_session_state(session_id)
        hook_to_call: Optional[Callable[[str, str], None]] = None
        prev_source: ClientSource
        switched = False

        with st.lock:
            prev_source = st.active_source
            if voice_mode is not None:
                st.voice_mode = bool(voice_mode)
                st.auto_tts = bool(voice_mode)

            if new_source != prev_source:
                st.active_source = new_source
                st.generation_epoch += 1
                switched = True
                with self._state_lock:
                    hook_to_call = self._interrupt_hooks.get(prev_source)
            epoch = st.generation_epoch

        if switched:
            logger.info(
                f"[VoiceCoordinator] Session {session_id}: source switched {prev_source} -> {new_source} (epoch={epoch})"
            )
            try:
                from services.voice_worker import get_voice_worker
                get_voice_worker().bump_epoch()
            except Exception:
                pass
            if hook_to_call is not None:
                try:
                    hook_to_call(session_id, f"source_switched:{prev_source}->{new_source}")
                except Exception as exc:
                    logger.debug(f"[VoiceCoordinator] Interrupt hook error: {exc}")

        return switched, prev_source, epoch

    def interrupt_session(self, session_id: str, reason: str = "barge_in") -> int:
        """Increments session generation_epoch and interrupts active voice playback/synthesis."""
        st = self.get_session_state(session_id)
        with st.lock:
            st.generation_epoch += 1
            epoch = st.generation_epoch
            active_src = st.active_source

        try:
            from services.voice_worker import get_voice_worker
            get_voice_worker().bump_epoch()
        except Exception:
            pass

        with self._state_lock:
            hooks = list(self._interrupt_hooks.values())
        for cb in hooks:
            try:
                cb(session_id, f"{reason}:{active_src}")
            except Exception as exc:
                logger.debug(f"[VoiceCoordinator] Interrupt callback error: {exc}")
        return epoch

    def resolve_delivery_target(self, session_id: str, turn_source: Optional[ClientSource] = None) -> ClientSource:
        """Routes audio strictly to the turn initiator (or current active session source)."""
        if turn_source in ("pc", "mobile"):
            return turn_source
        return self.get_session_state(session_id).active_source

    # ------------------------------------------------------------------
    # Bounded TTL Idempotency Registry (request_id)
    # ------------------------------------------------------------------

    def _prune_expired_requests_locked(self, now: float) -> None:
        cutoff = now - self._request_ttl_sec
        expired_keys = [k for k, rec in self._requests.items() if rec.updated_at < cutoff]
        for k in expired_keys:
            self._requests.pop(k, None)
        while len(self._requests) > self._max_requests:
            self._requests.popitem(last=False)

    def register_request(
        self,
        request_id: Optional[str],
        session_id: str,
        client_source: ClientSource,
    ) -> Tuple[bool, Optional[RequestRecord]]:
        """
        Registers a request_id.
        Returns (True, existing_record) if duplicate, or (False, new_record) if fresh.
        If request_id is empty/None, returns (False, None).
        """
        rid = (request_id or "").strip()
        if not rid:
            return False, None

        now = time.monotonic()
        with self._state_lock:
            self._prune_expired_requests_locked(now)
            existing = self._requests.get(rid)
            if existing is not None:
                self._requests.move_to_end(rid)
                return True, existing

            rec = RequestRecord(
                request_id=rid,
                session_id=session_id,
                client_source=client_source,
                status="in_flight",
                created_at=now,
                updated_at=now,
            )
            self._requests[rid] = rec
            return False, rec

    def get_request(self, request_id: Optional[str]) -> Optional[RequestRecord]:
        rid = (request_id or "").strip()
        if not rid:
            return None
        now = time.monotonic()
        with self._state_lock:
            self._prune_expired_requests_locked(now)
            return self._requests.get(rid)

    def mark_request_completed(
        self,
        request_id: Optional[str],
        *,
        message_id: Optional[str] = None,
        text: Optional[str] = None,
        audio_url: Optional[str] = None,
        cache_key: Optional[str] = None,
    ) -> Optional[RequestRecord]:
        rid = (request_id or "").strip()
        if not rid:
            return None
        with self._state_lock:
            rec = self._requests.get(rid)
            if rec is None:
                return None
            rec.status = "completed"
            if message_id is not None:
                rec.message_id = message_id
            if text is not None:
                rec.text = text
            if audio_url is not None:
                rec.audio_url = audio_url
            if cache_key is not None:
                rec.cache_key = cache_key
            rec.updated_at = time.monotonic()
            self._requests.move_to_end(rid)
            return rec

    def mark_request_failed(self, request_id: Optional[str], error: str) -> Optional[RequestRecord]:
        rid = (request_id or "").strip()
        if not rid:
            return None
        with self._state_lock:
            rec = self._requests.get(rid)
            if rec is None:
                return None
            rec.status = "failed"
            rec.error = error
            rec.updated_at = time.monotonic()
            return rec

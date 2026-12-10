"""
Dependency injection and singletons for NeonRoute Mobile Server.
"""

import hmac
import logging
import os
import threading
from typing import Dict, Any, List, Optional

from fastapi import HTTPException, Request

from mobile_server.config import get_mobile_auth_token, settings

from utils.health_checker import HealthChecker
from utils.system_monitor import SystemMonitor
from services.session_manager import SessionManager
from services.lm_studio import LMStudioClient
from services.mode_coordinator import ModeCoordinator, AppMode
from services.forge_client import ForgeClient
from services.process_manager import get_or_create_process_manager
from services.task_queue import TaskQueueWorker, get_task_queue
from services.vram_arbiter import VRAMArbiter
from services.art_director.director import ArtDirector

logger = logging.getLogger("NeonRoute.MobileServer.Dependencies")


class HeadlessMainWindow:
    """Lightweight headless mock of MainWindow for ModeCoordinator without GUI components."""

    def __init__(self):
        self.current_mode = "assistant"
        self._engineering_mode_active = False
        self.current_session: Optional[Dict[str, Any]] = None
        self.chat_history: List[Dict[str, Any]] = []
        self._active_tasks: Dict[str, Any] = {}
        self.lm_client = None
        self._is_switching_session = False
        self.active_character = None
        self.lm_combo = None
        self._turn_bubble = None
        self._current_streaming_widget = None
        self._stream_token_buffer = ""

    def abort_generation(self):
        pass

    def _update_header_for_current_state(self):
        pass


class HeadlessModeCoordinator(ModeCoordinator):
    """
    Headless ModeCoordinator implementation.
    Safely switches active operating mode without GUI rebuild.
    """

    def __init__(self):
        self._headless_mw = HeadlessMainWindow()
        super().__init__(self._headless_mw)

    def _boot_target_mode(self, mode: AppMode, session_data: Optional[dict] = None):
        """Headless boot phase: switches mode state without GUI widget manipulation."""
        self.mw._engineering_mode_active = (mode == AppMode.ENGINEER)

    def _mount_session(self, target_mode: AppMode, session_data: dict, is_new: bool = False):
        """Headless mount phase: updates current_session without GUI sidebar/chat view manipulation."""
        self.mw.current_session = session_data
        self.mw.chat_history = list(session_data.get("chat_history", []))


# Lazy thread-safe holders (never spawn QThread at module import time)
_deps_lock = threading.RLock()
_health_checker: Optional[HealthChecker] = None
_system_monitor: Optional[SystemMonitor] = None
_mode_coordinator: Optional[HeadlessModeCoordinator] = None
_art_director: Optional[ArtDirector] = None
_fallback_lm_client: Optional[LMStudioClient] = None
_fallback_forge_client: Optional[ForgeClient] = None
_owned_task_queue: Optional[TaskQueueWorker] = None


def get_health_checker() -> HealthChecker:
    global _health_checker
    with _deps_lock:
        if _health_checker is None:
            _health_checker = HealthChecker()
        return _health_checker


def get_system_monitor() -> SystemMonitor:
    global _system_monitor
    with _deps_lock:
        if _system_monitor is None:
            _system_monitor = SystemMonitor()
        return _system_monitor


def get_session_manager() -> SessionManager:
    return SessionManager.get_instance()


def get_vram_arbiter() -> VRAMArbiter:
    return VRAMArbiter.get_instance()


def get_lm_studio_client() -> LMStudioClient:
    global _fallback_lm_client
    with _deps_lock:
        arbiter = VRAMArbiter.get_instance()
        client = arbiter.lm_client
        if client is None:
            if _fallback_lm_client is None:
                _fallback_lm_client = LMStudioClient()
            client = _fallback_lm_client
            arbiter.set_clients(client, arbiter.forge_client or get_forge_client())

        pm = get_or_create_process_manager()
        if getattr(client, "process_manager", None) is None:
            client.set_process_manager(pm)
        if getattr(pm, "lm_client", None) is None:
            pm.lm_client = client
        return client


def get_mode_coordinator() -> HeadlessModeCoordinator:
    global _mode_coordinator
    with _deps_lock:
        if _mode_coordinator is None:
            _mode_coordinator = HeadlessModeCoordinator()
        return _mode_coordinator


def get_forge_client() -> ForgeClient:
    global _fallback_forge_client
    with _deps_lock:
        arbiter = VRAMArbiter.get_instance()
        client = arbiter.forge_client
        if client is None:
            if _fallback_forge_client is None:
                _fallback_forge_client = ForgeClient.get_instance()
            client = _fallback_forge_client
            arbiter.set_clients(arbiter.lm_client, client)
        return client


def get_task_queue_worker(auto_start: bool = True) -> TaskQueueWorker:
    global _owned_task_queue
    with _deps_lock:
        tq = get_task_queue()
        if tq is None:
            tq = TaskQueueWorker()
            _owned_task_queue = tq
        if auto_start and not tq.isRunning():
            tq.start()
        return tq


def get_art_director() -> ArtDirector:
    global _art_director
    with _deps_lock:
        if _art_director is None:
            _art_director = ArtDirector()
        return _art_director


def initialize_mobile_runtime(start_queue: bool = True) -> None:
    """Initializes runtime singletons and optionally starts TaskQueueWorker (outside import time)."""
    get_forge_client()
    get_lm_studio_client()
    if start_queue:
        get_task_queue_worker(auto_start=True)


def shutdown_mobile_runtime() -> None:
    """Stops TaskQueueWorker only if it was created by Mobile Gateway (never stops MainWindow's queue)."""
    global _owned_task_queue
    with _deps_lock:
        tq = _owned_task_queue
        _owned_task_queue = None
    if tq is not None and get_task_queue() is tq:
        try:
            if tq.isRunning():
                tq.stop()
        except Exception as exc:
            logger.debug(f"[MobileDeps] Failed to stop owned TaskQueueWorker: {exc}")


def _extract_request_token(request: Request) -> Optional[str]:
    auth_header = (request.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    header_token = (request.headers.get("x-mobile-token") or "").strip()
    if header_token:
        return header_token
    query_token = (request.query_params.get("token") or "").strip()
    if query_token:
        return query_token
    return None


def _is_direct_localhost(request: Request) -> bool:
    if not settings.ALLOW_LOCALHOST_BYPASS:
        return False
    if request.headers.get("x-forwarded-for") or request.headers.get("forwarded"):
        return False
    client_host = (request.client.host if request.client else "") or ""
    return client_host in ("127.0.0.1", "::1", "localhost")


def verify_mobile_access(request: Request) -> None:
    """
    Unified FastAPI dependency enforcing Bearer/token auth on /api/* and /media/*
    while allowing /health, /api/system/health, and direct localhost requests.
    """
    if request.method == "OPTIONS":
        return
    if request.url.path in ("/health", "/api/system/health"):
        return

    expected_token = get_mobile_auth_token(auto_create=True)
    if not expected_token:
        return

    if _is_direct_localhost(request):
        return

    provided_token = _extract_request_token(request)
    if not provided_token or not hmac.compare_digest(provided_token, expected_token):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: invalid or missing mobile access token",
            headers={"WWW-Authenticate": "Bearer"},
        )

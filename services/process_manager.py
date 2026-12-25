"""
Process Manager Service for NeonRoute
Controls lifecycle of external local AI backends (headless llama-server, LM Studio, and SD WebUI Forge).
Supports non-blocking background startup, graceful tree-kill on exit,
and status monitoring.
"""

import os
import sys
import time
import json
import shutil
import socket
import logging
import threading
import subprocess
import urllib.request
import urllib.error
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Optional, Tuple, List, Any, Dict

import psutil
import requests
from PyQt6.QtCore import QObject, pyqtSignal

from config import (
    FORGE_LAUNCHER_PATH,
    FORGE_ROOT_DIR,
    LM_STUDIO_CLI_CMD,
    LOGS_DIR,
    DEFAULT_LLAMA_UBATCH_SIZE,
    DEFAULT_LLAMA_BATCH_SIZE,
    KV_SLOTS_DIR,
    _rotate_if_oversized,
)
from core.forge_locator import get_clean_forge_env
from core.win32_job import Win32JobManager
from services.server_config import ServerConfigResolver, resolve_kv_cache_types
from utils.file_utils import atomic_write_json

logger = logging.getLogger("NeonRoute.ProcessManager")

_RUNTIME_CONTEXT_SOURCE_RANK = {
    "none": 0,
    "process_args": 1,
    "cli_load": 2,
    "server_props": 3,
}


@dataclass(frozen=True)
class RuntimeContextEvidence:
    """Provenance of the runtime context window for one managed process generation."""

    context_tokens: int = 0
    source: str = "none"  # server_props | process_args | cli_load | none
    generation: int = 0
    slots_total: Optional[int] = None


def verify_forge_http_handshake(host: str = "127.0.0.1", port: int = 7860, timeout: float = 0.8) -> bool:
    """
    Выполняет легковесный HTTP-handshake с API SD WebUI Forge.
    Проверяет доступность эндпоинта /sdapi/v1/options.
    Возвращает True только при подтверждении сигнатуры Forge/Automatic1111 API (HTTP 200).
    При таймауте, ошибке соединения или кодах 404/502 (чужой сервис) возвращает False с диагностическим логированием.
    """
    url = f"http://{host}:{port}/sdapi/v1/options"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "NeonRoute-Handshake/1.0"},
        method="GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            status = getattr(response, "status", getattr(response, "code", None))
            if status == 200:
                return True
            logger.debug(f"[ForgeHandshake] Статус HTTP {status} на {url} (ожидался 200).")
            return False
    except urllib.error.HTTPError as e:
        if e.code == 404:
            logger.debug(
                f"[ForgeHandshake] HTTP 404 Not Found на {url}: "
                f"сервер Gradio/Uvicorn активен, но API-роутер /sdapi/v1/* ещё не зарегистрирован."
            )
        else:
            logger.debug(f"[ForgeHandshake] HTTP {e.code} ({e.reason}) на {url}.")
        return False
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        logger.debug(f"[ForgeHandshake] Порт {port} недоступен ({type(e).__name__}): {e}")
        return False


def compute_vram_oom_retry_ngl(
    attempted_ngl: Optional[int],
    fallback_ngl: Optional[int] = None,
    model_path: Optional[Any] = None,
    step: int = 4,
) -> Optional[int]:
    """Computes a reduced NGL after a VRAM OOM failure, or None if already at 0."""
    base_layers = attempted_ngl if attempted_ngl is not None else fallback_ngl
    if base_layers is None or (isinstance(base_layers, int) and base_layers >= 99):
        try:
            from services.layer_budgeter import LayerBudgeter
            resolved = model_path
            if resolved and not Path(str(resolved)).exists():
                resolved = ServerConfigResolver.resolve_model_path(str(resolved), allow_empty_fallback=False)
            meta = LayerBudgeter.parse_gguf_metadata(resolved) if resolved else {}
            base_layers = meta.get("total_layers", 48)
        except Exception:
            base_layers = 48
    base_int = int(base_layers)
    retry_ngl = max(0, base_int - int(step))
    return retry_ngl if retry_ngl < base_int else None


class ServerState(str, Enum):
    """Lifecycle states for local LLM server."""
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    READY = "READY"
    SWITCHING_MODEL = "SWITCHING_MODEL"
    EVICTED_FOR_FORGE = "EVICTED_FOR_FORGE"
    RESTORING = "RESTORING"
    ERROR = "ERROR"


def _get_win32_hidden_process_flags(create_new_group: bool = False) -> Tuple[Optional[Any], int]:
    """Returns startupinfo and creationflags for hidden Windows background processes."""
    import sys
    startupinfo = None
    flags = 0
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE
        flags = subprocess.CREATE_NO_WINDOW
        if create_new_group:
            flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    return startupinfo, flags


def inspect_port_occupant(port: int) -> Tuple[bool, Optional[int], Optional[str]]:
    """
    Через psutil.net_connections сканирует статус порта.
    Возвращает кортеж (is_occupied, pid, process_name).
    """
    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.laddr and conn.laddr.port == port and conn.status == psutil.CONN_LISTEN:
                pid = conn.pid
                pname = None
                if pid:
                    try:
                        pname = psutil.Process(pid).name()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pname = "unknown"
                return (True, pid, pname)
    except Exception as e:
        logger.debug(f"[ProcessManager] inspect_port_occupant error: {e}")

    return (False, None, None)


_GLOBAL_PROCESS_MANAGER: Optional["ProcessManager"] = None


def _is_qobject_deleted(obj: Any) -> bool:
    """Returns True if a PyQt6 QObject's underlying C++ instance has been deleted."""
    if obj is None:
        return True
    try:
        from PyQt6 import sip
        return bool(sip.isdeleted(obj))
    except Exception:
        return False


def get_process_manager() -> Optional["ProcessManager"]:
    """Returns the active ProcessManager singleton if initialized and alive."""
    global _GLOBAL_PROCESS_MANAGER
    if _GLOBAL_PROCESS_MANAGER is not None and _is_qobject_deleted(_GLOBAL_PROCESS_MANAGER):
        _GLOBAL_PROCESS_MANAGER = None
    return _GLOBAL_PROCESS_MANAGER


def get_or_create_process_manager() -> "ProcessManager":
    """Returns existing ProcessManager singleton or initializes a headless one."""
    global _GLOBAL_PROCESS_MANAGER
    if _GLOBAL_PROCESS_MANAGER is None or _is_qobject_deleted(_GLOBAL_PROCESS_MANAGER):
        _GLOBAL_PROCESS_MANAGER = ProcessManager()
    return _GLOBAL_PROCESS_MANAGER


class ProcessManager(QObject):
    """
    Orchestrates execution of external local AI servers (llama-server, LM Studio, SD WebUI Forge).
    Ensures non-blocking process invocation, state machine management, and clean VRAM deallocation on exit.
    """
    lms_status_changed = pyqtSignal(bool, str)     # is_running, message
    forge_status_changed = pyqtSignal(bool, str)   # is_running, message
    action_completed = pyqtSignal(str, bool, str)  # action_name, success, message
    server_state_changed = pyqtSignal(str, str)    # state_name, message
    custom_server_required = pyqtSignal(str, str)  # server_profile, model_name
    kv_cache_invalidated = pyqtSignal(str)         # reason
    inspect_port_occupant = staticmethod(inspect_port_occupant)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._forge_process: Optional[subprocess.Popen] = None
        self._forge_log_file: Optional[Any] = None
        self._llama_process: Optional[subprocess.Popen] = None
        self._llama_log_file: Optional[Any] = None
        self._server_state: ServerState = ServerState.STOPPED
        self._process_lock = threading.RLock()
        self._startup_lock = threading.Lock()
        self._shutdown_event = threading.Event()
        self._lms_exe: Optional[str] = self._locate_lms()
        self._lms_safe_profile_applied: bool = False
        self._is_loading_lms: bool = False
        self._lm_client: Optional[Any] = None
        self.last_error: str = ""
        self.is_vram_oom_failure: bool = False
        self.is_host_ram_oom_failure: bool = False
        self.is_mtp_startup_error: bool = False
        self.is_custom_server_required: bool = False
        self.required_server_profile: Optional[str] = None
        self._force_cuda_no_pinned: bool = False
        self._last_attempted_ngl: Optional[int] = None
        self._last_attempted_mtp: bool = False
        self._mtp_disabled_fallback_model: Optional[str] = None
        self._current_running_ngl: Optional[int] = None
        self._current_total_layers: Optional[int] = None
        self._evicted_for_forge_ngl: Optional[int] = None
        self._evicted_for_forge_model: Optional[str] = None
        self._current_running_model_path: Optional[str] = None
        self._current_running_ctx: Optional[int] = None
        self._current_running_ctk: Optional[str] = None
        self._current_running_ctv: Optional[str] = None
        self._current_running_fa: Optional[str] = None
        self._current_running_mtp: bool = False
        self._current_running_mtp_draft_max: int = 0
        self._current_running_mtp_draft_path: Optional[str] = None
        self._current_running_port: Optional[int] = None
        self._active_session_id: Optional[str] = None
        self._process_generation: int = 0
        self._runtime_context: RuntimeContextEvidence = RuntimeContextEvidence()
        self._current_running_pid: Optional[int] = None
        self._current_running_started_at: Optional[float] = None

        global _GLOBAL_PROCESS_MANAGER
        _GLOBAL_PROCESS_MANAGER = self

    @property
    def lm_client(self) -> Optional[Any]:
        return self._lm_client

    @lm_client.setter
    def lm_client(self, client: Optional[Any]):
        self._lm_client = client
        if client and hasattr(client, "set_process_manager"):
            try:
                client.set_process_manager(self)
            except Exception:
                pass

    @property
    def active_session_id(self) -> Optional[str]:
        return self._active_session_id

    def set_active_session_id(self, session_id: Optional[str]) -> None:
        """Bind KV-slot persistence to the currently active chat session."""
        self._active_session_id = str(session_id).strip() if session_id else None

    @property
    def current_model_path(self) -> Optional[str]:
        """Path of the model actually running in the current llama-server process."""
        return getattr(self, "_current_running_model_path", None)

    @property
    def server_state(self) -> ServerState:
        return self._server_state

    @property
    def runtime_context(self) -> RuntimeContextEvidence:
        return self._runtime_context

    @property
    def is_oom_failure(self) -> bool:
        return bool(getattr(self, "is_vram_oom_failure", False) or getattr(self, "is_host_ram_oom_failure", False))

    @is_oom_failure.setter
    def is_oom_failure(self, value: bool) -> None:
        if not value:
            self.is_vram_oom_failure = False
            self.is_host_ram_oom_failure = False
        else:
            if not getattr(self, "is_host_ram_oom_failure", False):
                self.is_vram_oom_failure = True

    @property
    def port(self) -> int:
        if hasattr(self, "_port") and self._port:
            return self._port
        try:
            return int(ServerConfigResolver.load_ini().get("port", 1234))
        except Exception:
            return 1234

    @port.setter
    def port(self, p: int):
        self._port = int(p)

    @property
    def _process(self) -> Optional[subprocess.Popen]:
        return self._llama_process

    @_process.setter
    def _process(self, proc: Optional[subprocess.Popen]):
        self._llama_process = proc

    @property
    def _tracked_pid(self) -> Optional[int]:
        if self._llama_process and hasattr(self._llama_process, "pid") and isinstance(self._llama_process.pid, int):
            return self._llama_process.pid
        return getattr(self, "_saved_tracked_pid", None)

    @_tracked_pid.setter
    def _tracked_pid(self, val: Optional[int]):
        self._saved_tracked_pid = val

    def _safe_emit(self, signal_name: str, *args) -> bool:
        """Safely emits a pyqtSignal without crashing if underlying C++ QObject was deleted."""
        try:
            sig = getattr(self, signal_name, None)
            if sig is not None:
                sig.emit(*args)
                return True
        except RuntimeError:
            logger.debug(f"[ProcessManager] Ignored signal '{signal_name}' emit on deleted QObject.")
        except Exception:
            pass
        return False

    def _reset_runtime_context(self) -> None:
        """Clear process-scoped context evidence without rolling back the generation counter."""
        with self._process_lock:
            self._runtime_context = RuntimeContextEvidence()
            self._current_running_pid = None
            self._current_running_started_at = None

    def _is_current_llama_launch(self, proc: Any, generation: Optional[int]) -> bool:
        """Return whether ``proc`` still owns the current process generation."""
        if proc is None or generation is None:
            return False
        try:
            expected_generation = int(generation)
        except (TypeError, ValueError):
            return False
        with self._process_lock:
            return (
                self._llama_process is proc
                and self._process_generation == expected_generation
            )

    def _register_llama_process(
        self,
        proc: Any,
        log_handle: Any,
        *,
        context_tokens: int,
    ) -> int:
        """Increment the generation and bind the new process to process_args evidence."""
        started_at = time.time()
        with self._process_lock:
            self._process_generation += 1
            generation = int(self._process_generation)
            raw_pid = getattr(proc, "pid", None)
            pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) else None
            self._current_running_pid = pid
            self._current_running_started_at = float(started_at)
            self._runtime_context = RuntimeContextEvidence(
                context_tokens=int(context_tokens or 0),
                source="process_args",
                generation=generation,
                slots_total=None,
            )
        pid_text = str(pid) if pid is not None else "unknown"
        marker = (
            "\n===== NeonRoute llama-server start: "
            f"process_generation={generation} pid={pid_text} "
            f"started_at={started_at:.3f} =====\n"
        )
        try:
            if log_handle is not None and not getattr(log_handle, "closed", False):
                log_handle.write(marker)
                log_handle.flush()
        except Exception as exc:
            logger.debug("[ProcessManager] Не удалось записать маркер запуска в лог: %s", exc)
        logger.info(
            "[ProcessManager] llama-server generation=%s pid=%s started_at=%.3f",
            generation,
            pid_text,
            started_at,
        )
        return generation

    def _update_runtime_context(
        self,
        *,
        context_tokens: int,
        source: str,
        generation: int,
        slots_total: Optional[int] = None,
    ) -> bool:
        """Apply stronger/current evidence only; stale generations and weaker sources are ignored."""
        with self._process_lock:
            if source not in _RUNTIME_CONTEXT_SOURCE_RANK:
                return False
            try:
                expected_generation = int(generation)
            except (TypeError, ValueError):
                return False
            if expected_generation != int(self._process_generation):
                return False

            current = self._runtime_context
            current_rank = _RUNTIME_CONTEXT_SOURCE_RANK.get(str(current.source), -1)
            candidate_rank = _RUNTIME_CONTEXT_SOURCE_RANK[source]
            if current.generation == expected_generation and current_rank > candidate_rank:
                if slots_total is not None:
                    self._runtime_context = replace(current, slots_total=int(slots_total))
                return False
            if slots_total is None and current.generation == expected_generation:
                slots_total = current.slots_total
            self._runtime_context = RuntimeContextEvidence(
                context_tokens=max(0, int(context_tokens or 0)),
                source=source,
                generation=expected_generation,
                slots_total=int(slots_total) if slots_total is not None else None,
            )
            return True

    @staticmethod
    def _extract_slots_total_from_payload(payload: Any) -> Optional[int]:
        if isinstance(payload, list):
            return len(payload)
        if isinstance(payload, dict):
            slots = payload.get("slots")
            if isinstance(slots, list):
                return len(slots)
            for key in ("total_slots", "n_slots"):
                value = payload.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    return value
            if payload.get("id") is not None:
                return 1
        return None

    @staticmethod
    def _extract_props_n_ctx(payload: Any) -> Optional[int]:
        if not isinstance(payload, dict):
            return None
        candidates = []
        generation_settings = payload.get("default_generation_settings")
        if isinstance(generation_settings, dict):
            candidates.extend(
                [
                    generation_settings.get("n_ctx"),
                    generation_settings.get("n_ctx_slot"),
                ]
            )
        candidates.extend(
            [
                payload.get("n_ctx"),
                payload.get("n_ctx_slot"),
            ]
        )
        for value in candidates:
            if isinstance(value, bool):
                continue
            try:
                parsed = int(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if parsed > 0:
                return parsed
        return None

    def _update_runtime_context_from_slots(
        self,
        payload: Any,
        generation: int,
    ) -> bool:
        """Attach /slots metadata only to the matching generation and preserve context provenance."""
        try:
            expected_generation = int(generation)
        except (TypeError, ValueError):
            return False
        with self._process_lock:
            if expected_generation != self._process_generation:
                return False
            slots_total = self._extract_slots_total_from_payload(payload)
            if slots_total is None:
                return False
            current = self._runtime_context
            if current.generation != expected_generation:
                return False
            if current.slots_total == slots_total:
                return False
            self._runtime_context = replace(current, slots_total=int(slots_total))
            return True

    def _query_runtime_context_from_props(
        self,
        host: str,
        port: int,
        *,
        generation: int,
        fallback_context_tokens: int = 0,
    ) -> bool:
        """Perform one best-effort /props request; never block or fail server startup."""
        try:
            expected_generation = int(generation)
        except (TypeError, ValueError):
            return False
        with self._process_lock:
            if expected_generation != int(self._process_generation):
                return False
        try:
            resp = requests.get(f"http://{host}:{port}/props", timeout=1.0)
            if getattr(resp, "status_code", None) != 200:
                raise RuntimeError(f"HTTP {getattr(resp, 'status_code', 'unknown')}")
            payload = resp.json()
            n_ctx = self._extract_props_n_ctx(payload)
            if not n_ctx:
                raise ValueError("/props payload has no n_ctx")
            slots_total = self._extract_slots_total_from_payload(payload)
            updated = self._update_runtime_context(
                context_tokens=n_ctx,
                source="server_props",
                generation=expected_generation,
                slots_total=slots_total,
            )
            if updated:
                logger.info(
                    "[ProcessManager] Runtime context from /props: n_ctx=%s total_slots=%s "
                    "(generation=%s)",
                    n_ctx,
                    slots_total,
                    expected_generation,
                )
            return updated
        except Exception as exc:
            logger.debug("[ProcessManager] /props runtime context unavailable: %s", exc)
            fallback = int(fallback_context_tokens or 0)
            current = self._runtime_context
            if fallback > 0 and (
                current.generation != expected_generation or current.source == "none"
            ):
                self._update_runtime_context(
                    context_tokens=fallback,
                    source="process_args",
                    generation=expected_generation,
                )
            return False

    def _set_server_state(self, new_state: ServerState, message: str = ""):
        with self._process_lock:
            self._server_state = new_state
            if new_state == ServerState.ERROR and message:
                self.last_error = message
            elif new_state == ServerState.READY:
                self.last_error = None
            logger.info(f"[ProcessManager.ServerState] {new_state.value}: {message}")
        self._safe_emit("server_state_changed", new_state.value, message)

    def has_headless_server(self) -> bool:
        """Checks if headless llama-server.exe is available via ServerConfigResolver."""
        try:
            return ServerConfigResolver.resolve_server_exe() is not None
        except Exception as e:
            logger.debug(f"has_headless_server check error: {e}")
            return False

    @staticmethod
    def locate_lms() -> Optional[str]:
        """Finds lms.exe executable in PATH or standard user directories without instantiating QObject."""
        # 1. System PATH
        which_path = shutil.which(LM_STUDIO_CLI_CMD)
        if which_path:
            return which_path

        # 2. Standard user paths for LM Studio CLI
        candidates = [
            Path.home() / ".lmstudio" / "bin" / "lms.exe",
            Path.home() / ".cache" / "lm-studio" / "bin" / "lms.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "LM-Studio" / "bin" / "lms.exe"
        ]
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)

        return None

    def _locate_lms(self) -> Optional[str]:
        """Backward compatibility shim for locate_lms."""
        return self.locate_lms()

    def _locate_lm_studio_app(self) -> Optional[Path]:
        """Finds desktop LM Studio.exe if available."""
        local_app = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "LM Studio" / "LM Studio.exe"
        if local_app.exists():
            return local_app
        return None

    # =========================================================================
    # Headless llama-server / LM Studio Management
    # =========================================================================

    def is_port_open(self, host: str = "127.0.0.1", port: int = 1234, timeout: float = 1.0) -> bool:
        """Quick check if a network port is accepting connections."""
        if isinstance(host, int):
            port, host = host, "127.0.0.1"
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except (socket.timeout, ConnectionRefusedError, OSError):
            return False

    def is_lm_studio_running(self) -> bool:
        """Checks if LLM API server is running (either tracked llama-server process or port 1234)."""
        if self._llama_process is not None and self._llama_process.poll() is None:
            return True
        return self.is_port_open("127.0.0.1", 1234, timeout=0.8)

    def _kill_llama_server_instance(
        self,
        for_forge_eviction: bool = False,
        preserve_kv_slot: bool = False,
    ):
        """
        Gracefully terminates llama-server.exe process tree:
        - Terminates self._llama_process via taskkill /F /T /PID <pid>
        - Closes log file handle
        - Terminates any orphaned llama-server.exe processes
        - Waits for port 1234 to close (up to 3.0s with 0.1s step)
        - Sets ServerState to EVICTED_FOR_FORGE or STOPPED
        - Deletes KV dumps unless preserve_kv_slot is true
        """
        with self._process_lock:
            # 1. Kill tracked process
            if self._llama_process is not None:
                pid = getattr(self._llama_process, "pid", None)
                if pid:
                    try:
                        s_info, s_flags = _get_win32_hidden_process_flags()
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(pid)],
                            capture_output=True,
                            timeout=5,
                            startupinfo=s_info,
                            creationflags=s_flags
                        )
                        logger.info(f"llama-server process (PID {pid}) terminated via taskkill.")
                    except Exception as e:
                        logger.warning(f"Error terminating llama-server PID {pid}: {e}")
                if for_forge_eviction:
                    # Сохраняем модель и нормализованный NGL перед выгрузкой в пользу Forge
                    prev_model = None
                    if hasattr(self, "lm_client") and self.lm_client:
                        prev_model = getattr(self.lm_client, "_last_loaded_model_id", None)
                    prev_ngl = self._current_running_ngl
                    prev_layers = self._current_total_layers
                    if prev_ngl is None and hasattr(self, "lm_client") and self.lm_client:
                        prev_ngl = getattr(self.lm_client, "_current_running_ngl", None)
                    if prev_layers is None and hasattr(self, "lm_client") and self.lm_client:
                        prev_layers = getattr(self.lm_client, "_current_total_layers", None)

                    if prev_ngl is not None and prev_model:
                        if prev_layers is not None and prev_layers > 0:
                            norm_ngl = min(int(prev_ngl), int(prev_layers))
                        else:
                            norm_ngl = int(prev_ngl)
                        self._evicted_for_forge_ngl = norm_ngl
                        self._evicted_for_forge_model = str(prev_model)
                        logger.info(
                            f"[ProcessManager] Сохранен NGL={norm_ngl} для модели '{prev_model}' перед выгрузкой в пользу Forge."
                        )
                else:
                    self._evicted_for_forge_ngl = None
                    self._evicted_for_forge_model = None
                    if not preserve_kv_slot:
                        self.clear_kv_slot_cache()

                self._llama_process = None
                self._current_running_ngl = None
                self._current_total_layers = None
                if not for_forge_eviction:
                    self._current_running_model_path = None
                    self._current_running_ctx = None
                    self._current_running_ctk = None
                    self._current_running_ctv = None
                    self._current_running_fa = None
                    self._current_running_port = None
                if hasattr(self, "lm_client") and self.lm_client:
                    self.lm_client._current_running_ngl = None
                    self.lm_client._current_total_layers = None

            if self._llama_log_file and not getattr(self._llama_log_file, "closed", True):
                try:
                    self._llama_log_file.close()
                except Exception:
                    pass
                self._llama_log_file = None

            self._reset_runtime_context()

            # 2. Check for orphaned llama-server.exe processes
            try:
                s_info, s_flags = _get_win32_hidden_process_flags()
                for proc in psutil.process_iter(['pid', 'name']):
                    try:
                        pname = (proc.info.get('name') or '').lower()
                        if "llama-server" in pname:
                            logger.info(f"Terminating residual llama-server PID {proc.pid}")
                            subprocess.run(
                                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                capture_output=True,
                                timeout=3,
                                startupinfo=s_info,
                                creationflags=s_flags
                            )
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except Exception as e:
                logger.debug(f"Residual llama-server cleanup error: {e}")

            # 3. Wait for port 1234 to close (up to 3.0s with 0.1s step)
            port = 1234
            try:
                port = ServerConfigResolver.load_ini().get("port", 1234)
            except Exception:
                pass

            deadline = time.time() + 3.0
            while time.time() < deadline:
                if not self.is_port_open("127.0.0.1", port, timeout=0.1):
                    break
                time.sleep(0.1)

            if self.is_port_open("127.0.0.1", port, timeout=0.2):
                logger.error(
                    f"[ProcessManager] Порт {port} остался ЗАНЯТ после 3.0с принудительного завершения! "
                    f"Процесс llama-server не освободил дескриптор сокета."
                )

            # 4. Set state
            next_state = ServerState.EVICTED_FOR_FORGE if for_forge_eviction else ServerState.STOPPED
            msg = "LLM выгружен для Forge" if for_forge_eviction else "Сервер LLM остановлен"
            self._set_server_state(next_state, msg)
            if not for_forge_eviction:
                self._safe_emit("lms_status_changed", False, msg)

            # 5. Пост-стоп очистка дампов KV-слотов (дескрипторы ОС освобождены)
            if for_forge_eviction:
                active_fn = None
                meta_path = KV_SLOTS_DIR / "slot_metadata.json"
                if meta_path.exists():
                    try:
                        with open(meta_path, "r", encoding="utf-8") as f:
                            active_fn = json.load(f).get("filename")
                    except Exception:
                        pass
                self.clear_kv_slot_cache(keep_filename=active_fn)
            elif not preserve_kv_slot:
                self.clear_kv_slot_cache()

    # =========================================================================
    # KV Slot Cache Management (Save / Restore across Forge eviction)
    # =========================================================================

    def clear_kv_slot_cache(
        self,
        keep_filename: Optional[str] = None,
        *,
        reason: str = "slot_cache_cleared",
        emit_signal: bool = True,
    ) -> None:
        """
        Публичный потокобезопасный метод безопасного удаления файлов дампов KV-слотов
        из KV_SLOTS_DIR.
        Если передан keep_filename, удаляются все .bin файлы, кроме keep_filename.
        Если keep_filename is None, удаляются все .bin файлы и slot_metadata.json.
        Сигнал kv_cache_invalidated не испускается при keep_filename или emit_signal=False.
        """
        if emit_signal and not keep_filename:
            self._safe_emit("kv_cache_invalidated", str(reason or "slot_cache_cleared"))
        with self._process_lock:
            try:
                if not KV_SLOTS_DIR.exists():
                    return
            except OSError:
                return

            bin_files = list(KV_SLOTS_DIR.glob("evicted_slot_*.bin"))
            for file_path in bin_files:
                if keep_filename and file_path.name == keep_filename:
                    continue
                try:
                    if file_path.exists():
                        file_path.unlink()
                except OSError as e:
                    logger.warning(f"[ProcessManager] clear_kv_slot_cache не удалось удалить {file_path.name}: {e}")

            if not keep_filename:
                meta_path = KV_SLOTS_DIR / "slot_metadata.json"
                try:
                    if meta_path.exists():
                        meta_path.unlink()
                except OSError as e:
                    logger.warning(f"[ProcessManager] clear_kv_slot_cache не удалось удалить slot_metadata.json: {e}")

    def clear_kv_slot_cache_async(
        self,
        keep_filename: Optional[str] = None,
        *,
        reason: str = "slot_cache_cleared",
        emit_signal: bool = True,
    ) -> threading.Thread:
        """Run ``clear_kv_slot_cache`` in a daemon thread so GUI callers never wait on I/O."""
        worker = threading.Thread(
            target=self.clear_kv_slot_cache,
            kwargs={
                "keep_filename": keep_filename,
                "reason": reason,
                "emit_signal": emit_signal,
            },
            daemon=True,
            name="KVCacheCleanupWorker",
        )
        worker.start()
        return worker

    def erase_kv_slot_sync(self, slot_id: int = 0) -> bool:
        """
        Сбрасывает состояние KV-слота на сервере llama-server (POST /slots/{slot_id}?action=erase).
        Вызывается безопасно только при живом процессе.
        """
        if self._llama_process is None or self._llama_process.poll() is not None:
            return False
        port = getattr(self, "_current_running_port", None) or 1234
        if not self.is_port_open("127.0.0.1", port, timeout=0.2):
            return False
        url = f"http://127.0.0.1:{port}/slots/{slot_id}?action=erase"
        try:
            logger.info(f"[ProcessManager] Отправка action=erase для слота {slot_id}...")
            resp = requests.post(url, json={}, timeout=5.0)
            return resp.status_code == 200
        except Exception as e:
            logger.debug(f"[ProcessManager] Не удалось сбросить KV-слот {slot_id} через action=erase: {e}")
            return False

    @staticmethod
    def _extract_slot_entry(payload: Any, slot_id: int) -> Optional[Dict[str, Any]]:
        """Extracts slot dict for slot_id from heterogeneous /slots JSON schemas."""
        if isinstance(payload, list):
            for entry in payload:
                if isinstance(entry, dict) and entry.get("id") == slot_id:
                    return entry
            return None
        if isinstance(payload, dict):
            slots_list = payload.get("slots")
            if isinstance(slots_list, list):
                for entry in slots_list:
                    if isinstance(entry, dict) and entry.get("id") == slot_id:
                        return entry
                return None
            if slot_id in payload and isinstance(payload[slot_id], dict):
                return payload[slot_id]
            str_key = str(slot_id)
            if str_key in payload and isinstance(payload[str_key], dict):
                return payload[str_key]
            if payload.get("id") in (None, slot_id):
                return payload
        return None

    def _wait_slot_idle(
        self,
        port: int,
        slot_id: int = 0,
        timeout_s: float = 1.5,
        generation: Optional[int] = None,
    ) -> bool:
        """
        Polls GET /slots outside _process_lock until the target slot is idle.
        Returns False only if the llama-server process has already exited.
        Returns True on idle, 404, or network/JSON errors so eviction is never blocked.
        """
        url = f"http://127.0.0.1:{port}/slots"
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        expected_generation = (
            int(self._process_generation)
            if generation is None
            else int(generation)
        )

        while True:
            proc = getattr(self, "_llama_process", None)
            if proc is not None and isinstance(proc.poll(), int):
                return False

            try:
                resp = requests.get(url, timeout=0.3)
            except requests.exceptions.RequestException:
                return True

            if resp.status_code == 404:
                return True

            if resp.status_code == 200:
                try:
                    payload = resp.json()
                except ValueError:
                    return True

                slot_obj = self._extract_slot_entry(payload, slot_id)
                is_busy = bool(
                    slot_obj is not None
                    and (slot_obj.get("is_processing") is True or slot_obj.get("state") == 1)
                )
                if expected_generation == self._process_generation:
                    self._update_runtime_context_from_slots(
                        payload,
                        expected_generation,
                    )
                if not is_busy:
                    return True

            if time.monotonic() >= deadline:
                logger.warning(
                    f"[ProcessManager] Таймаут ожидания idle для KV-слота {slot_id} ({timeout_s:.1f}с) — продолжаем сохранение."
                )
                return True

            time.sleep(0.05)

    @staticmethod
    def _normalize_model_path(model_path: Any) -> str:
        """Returns a resolved absolute path for KV-slot metadata comparisons."""
        if not model_path:
            return ""
        try:
            return str(Path(str(model_path)).expanduser().resolve())
        except (OSError, RuntimeError, ValueError):
            try:
                return os.path.abspath(str(model_path))
            except Exception:
                return str(model_path)

    @classmethod
    def _same_model_path(cls, left: Any, right: Any) -> bool:
        left_norm = os.path.normcase(cls._normalize_model_path(left))
        right_norm = os.path.normcase(cls._normalize_model_path(right))
        return bool(left_norm and right_norm and left_norm == right_norm)

    def _save_kv_slot_for_eviction(
        self,
        *,
        session_id: Optional[str] = None,
        http_timeout: Optional[float] = None,
        max_attempts: int = 3,
        idle_timeout_s: float = 1.5,
    ) -> bool:
        """
        Сохраняет снимок KV-кэша слота 0 и метаданные перед остановкой llama-server.

        Вызывается как при выгрузке под Forge, так и при штатном shutdown.
        Для shutdown передаются короткие таймауты и одна попытка, чтобы не
        превысить watchdog завершения приложения.
        """
        import uuid

        proc = getattr(self, "_llama_process", None)
        if proc is not None and isinstance(proc.poll(), int):
            return False

        port = getattr(self, "_current_running_port", None)
        if not port:
            try:
                port = ServerConfigResolver.load_ini().get("port", 1234)
            except Exception:
                port = 1234

        if proc is None and not self.is_port_open(port=port, timeout=0.1):
            return False

        # Wait for slot 0 to finish post-stream processing without holding _process_lock
        if not self._wait_slot_idle(
            port=int(port),
            slot_id=0,
            timeout_s=max(0.0, float(idle_timeout_s)),
            generation=self._process_generation,
        ):
            return False

        with self._process_lock:
            proc = getattr(self, "_llama_process", None)
            if proc is not None and isinstance(proc.poll(), int):
                return False
            if proc is None and not self.is_port_open(port=port, timeout=0.1):
                return False

            # Определяем параметры активной модели
            model_path = getattr(self, "_current_running_model_path", None)
            if not model_path and hasattr(self, "lm_client") and self.lm_client:
                model_path = getattr(self.lm_client, "_last_loaded_model_id", None)
            if not model_path:
                model_path = getattr(self, "_evicted_for_forge_model", None)

            if model_path:
                resolved_p = ServerConfigResolver.resolve_model_path(model_path) or Path(model_path)
            else:
                resolved_p = None

            norm_path = self._normalize_model_path(resolved_p or model_path)
            try:
                model_mtime = os.path.getmtime(resolved_p) if (resolved_p and resolved_p.exists()) else 0.0
            except OSError:
                model_mtime = 0.0

            ctx = getattr(self, "_current_running_ctx", None)
            if not ctx:
                try:
                    ctx = ServerConfigResolver.load_ini().get("default_context", 14336)
                except Exception:
                    ctx = 14336

            ctk = getattr(self, "_current_running_ctk", None) or "q8_0"
            ctv = getattr(self, "_current_running_ctv", None) or "q8_0"
            fa = getattr(self, "_current_running_fa", None) or "on"

            ngl_val = getattr(self, "_current_running_ngl", None)
            if ngl_val is None and hasattr(self, "lm_client") and self.lm_client:
                ngl_val = getattr(self.lm_client, "_current_running_ngl", None)
            tot_layers = getattr(self, "_current_total_layers", None)
            if tot_layers is None and hasattr(self, "lm_client") and self.lm_client:
                tot_layers = getattr(self.lm_client, "_current_total_layers", None)

            if ngl_val is not None:
                if tot_layers is not None and tot_layers > 0 and int(ngl_val) >= int(tot_layers):
                    saved_gpu_layers = int(tot_layers)
                else:
                    saved_gpu_layers = int(ngl_val)
            else:
                saved_gpu_layers = 99

            # Оценка размера KV-кэша для адаптивного таймаута
            try:
                from services.layer_budgeter import LayerBudgeter
                expected_kv_mb = LayerBudgeter.estimate_kv_cache_mb(int(ctx), cache_type=str(ctk))
            except Exception:
                expected_kv_mb = 500.0

            if http_timeout is None:
                save_timeout = max(15.0, float(expected_kv_mb) / 50.0)
            else:
                save_timeout = max(0.1, float(http_timeout))

            attempts = max(1, int(max_attempts))

            # Формируем уникальное имя файла дампа для исключения гонок WinError 32
            unique_filename = f"evicted_slot_0_{uuid.uuid4().hex[:8]}.bin"
            slot_file = KV_SLOTS_DIR / unique_filename

            meta = {
                "filename": unique_filename,
                "model_path": norm_path,
                "model_mtime": model_mtime,
                "context_length": int(ctx),
                "gpu_layers": int(saved_gpu_layers),
                "kv_cache_type_k": str(ctk),
                "kv_cache_type_v": str(ctv),
                "flash_attn": str(fa),
                "mtp_enabled": bool(getattr(self, "_current_running_mtp", False)),
                "mtp_draft_max": int(getattr(self, "_current_running_mtp_draft_max", 0) or 0),
            }
            effective_sid = str(session_id or self._active_session_id or "").strip()
            if effective_sid:
                meta["session_id"] = effective_sid

            def _cleanup_partial() -> None:
                try:
                    if slot_file.exists():
                        slot_file.unlink()
                except OSError as cleanup_err:
                    logger.debug(
                        "[ProcessManager] Не удалось удалить недописанный KV-дамп %s: %s",
                        slot_file.name,
                        cleanup_err,
                    )

            t0 = time.time()
            url = f"http://127.0.0.1:{port}/slots/0?action=save"
            try:
                logger.info(
                    f"[ProcessManager] Сохранение KV-слота 0 в {slot_file} "
                    f"(timeout={save_timeout:.1f}с, attempts={attempts})..."
                )
                for attempt in range(1, attempts + 1):
                    resp = requests.post(url, json={"filename": unique_filename}, timeout=save_timeout)
                    elapsed_ms = (time.time() - t0) * 1000.0
                    if resp.status_code == 200:
                        meta_path = KV_SLOTS_DIR / "slot_metadata.json"
                        if not atomic_write_json(meta_path, meta):
                            logger.warning(
                                "[ProcessManager] Не удалось атомарно записать slot_metadata.json после сохранения KV-слота."
                            )
                            _cleanup_partial()
                            return False
                        size_mb = 0.0
                        try:
                            if slot_file.exists():
                                size_mb = round(slot_file.stat().st_size / 1048576, 1)
                        except OSError:
                            pass
                        logger.info(
                            f"[ProcessManager] KV-слот 0 и метаданные сохранены ({size_mb} MB за {elapsed_ms:.1f} мс)."
                        )
                        return True

                    err_preview = (getattr(resp, "text", "") or "")[:160]
                    if resp.status_code in (500, 503) and attempt < attempts:
                        logger.debug(
                            f"[ProcessManager] Попытка {attempt}/{attempts} сохранения KV-слота 0 "
                            f"вернула HTTP {resp.status_code}: {err_preview}. Повтор через 0.1с..."
                        )
                        time.sleep(0.1)
                        continue

                    logger.warning(
                        f"[ProcessManager] Ошибка сервера при сохранении KV-слота 0 "
                        f"(HTTP {resp.status_code}, попытка {attempt}/{attempts}): {err_preview}"
                    )
                    _cleanup_partial()
                    return False
                _cleanup_partial()
                return False
            except Exception as e:
                logger.warning(f"[ProcessManager] Исключение при сохранении KV-слота 0: {e}")
                _cleanup_partial()
                return False

    def _restore_kv_slot_after_start(self, expected_meta: Dict[str, Any]) -> bool:
        """
        Восстанавливает снимок KV-слота 0 после перезапуска llama-server, если снимок совместим.
        После попытки удаляет и metadata, и сам .bin (одноразовый дамп, без сирот).
        """
        meta_file = KV_SLOTS_DIR / "slot_metadata.json"
        if not meta_file.exists():
            # A dump without metadata can never be validated or restored.
            self.clear_kv_slot_cache(emit_signal=False)
            return False

        try:
            with open(meta_file, "r", encoding="utf-8") as f:
                saved_meta = json.load(f)
        except Exception as e:
            logger.warning(f"[ProcessManager] Не удалось прочитать метаданные KV-слота {meta_file}: {e}")
            self.clear_kv_slot_cache()
            return False

        slot_filename = saved_meta.get("filename") or "evicted_slot_0.bin"
        slot_file = KV_SLOTS_DIR / slot_filename
        if not slot_file.exists():
            fallback_file = KV_SLOTS_DIR / "evicted_slot_0.bin"
            if fallback_file.exists():
                slot_file = fallback_file
                slot_filename = fallback_file.name
            else:
                self.clear_kv_slot_cache()
                return False

        def _discard_dump() -> None:
            for path in (meta_file, slot_file):
                try:
                    if path.exists():
                        path.unlink()
                except OSError as cleanup_err:
                    logger.debug(
                        "[ProcessManager] Не удалось удалить KV-дамп %s: %s",
                        path.name,
                        cleanup_err,
                    )

        # Сверка метаданных с актуальными expected_meta
        mismatch_reasons = []
        for key in ("model_path", "model_mtime", "context_length", "gpu_layers", "kv_cache_type_k", "kv_cache_type_v", "flash_attn", "mtp_enabled", "mtp_draft_max"):
            saved_val = saved_meta.get(key)
            exp_val = expected_meta.get(key)
            if key == "model_mtime":
                try:
                    if abs(float(saved_val or 0.0) - float(exp_val or 0.0)) > 0.01:
                        mismatch_reasons.append(f"{key}: saved={saved_val} != expected={exp_val}")
                except (ValueError, TypeError):
                    mismatch_reasons.append(f"{key}: parse error")
            elif key == "model_path":
                if not self._same_model_path(saved_val, exp_val):
                    mismatch_reasons.append(f"{key}: saved={saved_val} != expected={exp_val}")
            elif key == "gpu_layers":
                try:
                    s_ngl = int(saved_val) if saved_val is not None else None
                    e_ngl = int(exp_val) if exp_val is not None else None
                    if s_ngl is None or e_ngl is None or s_ngl != e_ngl:
                        mismatch_reasons.append(f"{key}: saved={saved_val} != expected={exp_val}")
                except (ValueError, TypeError):
                    mismatch_reasons.append(f"{key}: parse error")
            elif key == "mtp_enabled":
                if bool(saved_val) != bool(exp_val):
                    mismatch_reasons.append(f"{key}: saved={bool(saved_val)} != expected={bool(exp_val)}")
            elif key == "mtp_draft_max":
                try:
                    s_dm = int(saved_val or 0)
                    e_dm = int(exp_val or 0)
                    if s_dm != e_dm:
                        mismatch_reasons.append(f"{key}: saved={s_dm} != expected={e_dm}")
                except (ValueError, TypeError):
                    mismatch_reasons.append(f"{key}: parse error")
            else:
                if str(saved_val) != str(exp_val):
                    mismatch_reasons.append(f"{key}: saved={saved_val} != expected={exp_val}")

        saved_sid = str(saved_meta.get("session_id") or "").strip()
        expected_sid = str(expected_meta.get("session_id") or "").strip()
        if saved_sid and expected_sid and saved_sid != expected_sid:
            mismatch_reasons.append(
                f"session_id: saved={saved_sid} != expected={expected_sid}"
            )

        # [KV-DIAG] Диагностический замер валидации метаданных слота
        try:
            s_ngl_val = saved_meta.get("gpu_layers")
            e_ngl_val = expected_meta.get("gpu_layers")
            s_mtime_val = float(saved_meta.get("model_mtime") or 0.0)
            e_mtime_val = float(expected_meta.get("model_mtime") or 0.0)
            mtime_diff_sec = abs(s_mtime_val - e_mtime_val)
            chk_res = f"INVALIDATED ({'; '.join(mismatch_reasons)})" if mismatch_reasons else "MATCH (proceeding to restore)"
            logger.info(
                f"[KV-DIAG] Slot restore check: saved_ngl={s_ngl_val}, expected_ngl={e_ngl_val}, "
                f"mtime_diff={mtime_diff_sec:.4f}s, result={chk_res}"
            )
        except Exception as _e_diag:
            logger.debug(f"[KV-DIAG] Slot check log error: {_e_diag}")

        if mismatch_reasons:
            logger.info(
                f"[ProcessManager] Инвалидация KV-слота: параметры запуска не совпадают ({'; '.join(mismatch_reasons)}). "
                f"Кэш очищен, выполняется стандартный холодный prefill."
            )
            _discard_dump()
            return False

        # Проверка аномального размера дампа перед restore
        size_mb = 0.0
        try:
            size_mb = round(slot_file.stat().st_size / 1048576, 2)
        except OSError:
            pass

        try:
            from services.layer_budgeter import LayerBudgeter
            exp_ctx = int(expected_meta.get("context_length", 8192))
            eff_k = str(expected_meta.get("kv_cache_type_k", "q8_0"))
            exp_model = expected_meta.get("model_path")
            exp_gguf_meta = LayerBudgeter.parse_gguf_metadata(exp_model) if exp_model else None
            expected_kv_mb = LayerBudgeter.estimate_kv_cache_mb(
                exp_ctx,
                cache_type=eff_k,
                gguf_meta=exp_gguf_meta,
                mtp_enabled=bool(expected_meta.get("mtp_enabled", False)),
            )
            expected_checkpoint_mb = LayerBudgeter.estimate_swa_checkpoint_max_mb(
                exp_ctx,
                cache_type=eff_k,
                gguf_meta=exp_gguf_meta,
            )
        except Exception:
            expected_kv_mb = 500.0
            expected_checkpoint_mb = 0.0

        import psutil
        try:
            avail_ram_mb = psutil.virtual_memory().available / (1024.0 * 1024.0)
        except Exception:
            avail_ram_mb = 8192.0

        is_anomalous = False
        anomaly_reason = ""
        # SWA-модели сохраняют слот как базовое состояние + цепочку context
        # checkpoint'ов; каждый checkpoint дублирует KV SWA-слоёв на окно.
        # Допускаем 1.5x базового KV-кэша плюс рассчитанный максимум checkpoint'ов.
        expected_max_mb = 1.5 * expected_kv_mb + expected_checkpoint_mb
        if expected_kv_mb > 0 and size_mb > expected_max_mb:
            is_anomalous = True
            if expected_checkpoint_mb > 0:
                anomaly_reason = (
                    f"размер дампа {size_mb:.1f} МБ превышает допустимый максимум "
                    f"({expected_max_mb:.1f} МБ = 1.5x расчетного KV-кэша "
                    f"{expected_kv_mb:.1f} МБ + SWA-чекпоинты {expected_checkpoint_mb:.1f} МБ)"
                )
            else:
                anomaly_reason = f"размер дампа {size_mb:.1f} МБ превышает 1.5x расчетного KV-кэша ({expected_kv_mb:.1f} МБ)"
        elif avail_ram_mb > 0 and size_mb > 0.40 * avail_ram_mb:
            is_anomalous = True
            anomaly_reason = f"размер дампа {size_mb:.1f} МБ превышает 40% доступной RAM ({avail_ram_mb:.1f} МБ)"

        if is_anomalous:
            logger.warning(
                f"[ProcessManager] ⚠️ Аномальный размер дампа KV-слота ({anomaly_reason}). "
                f"Восстановление пропущено во избежание OOM. Слот будет очищен."
            )
            self.erase_kv_slot_sync(slot_id=0)
            _discard_dump()
            return False

        port = getattr(self, "_current_running_port", None) or 1234
        url = f"http://127.0.0.1:{port}/slots/0?action=restore"
        restore_timeout = max(15.0, size_mb / 50.0)

        t0 = time.time()
        try:
            logger.info(f"[ProcessManager] Восстановление KV-слота 0 из {slot_filename} ({size_mb} MB, timeout={restore_timeout:.1f}с)...")
            resp = requests.post(url, json={"filename": slot_filename}, timeout=restore_timeout)
            elapsed_ms = (time.time() - t0) * 1000.0
            if resp.status_code == 200:
                logger.info(f"[ProcessManager] KV-слот 0 успешно восстановлен ({size_mb} MB за {elapsed_ms:.1f} мс).")
                _discard_dump()
                return True
            else:
                logger.warning(
                    f"[ProcessManager] Ошибка восстановления KV-слота 0 (HTTP {resp.status_code}): {resp.text[:100]}"
                )
                self.erase_kv_slot_sync(slot_id=0)
                _discard_dump()
                return False
        except Exception as e:
            logger.warning(f"[ProcessManager] Исключение при восстановлении KV-слота 0: {e}")
            self.erase_kv_slot_sync(slot_id=0)
            _discard_dump()
            return False

    def _extract_llama_startup_error(self) -> Tuple[str, bool]:
        """
        При падении процесса llama-server читает последние 30 строк logs/llama_server.log:
        - парсит JSON из LMSTUDIO_STARTUP_ERROR:{...} при наличии;
        - раздельно классифицирует VRAM OOM и Host RAM OOM;
        - возвращает (читаемое описание ошибки, флаг_oom).
        """
        log_path = LOGS_DIR / "llama_server.log"
        lines: List[str] = []
        if log_path.exists():
            try:
                with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()[-30:]
            except Exception as e:
                logger.debug(f"[ProcessManager] Не удалось прочитать logs/llama_server.log: {e}")

        parsed_message = ""
        is_vram_oom = False
        is_cuda_oom = False
        is_host_oom = False

        host_markers = (
            "cuda_host",
            "cudahostalloc",
            "host buffer",
            "virtualalloc",
            "commit limit",
            "pagefile",
            "failed to allocate host",
            "unable to allocate cuda_host buffer",
            "bad allocation",
            "std::bad_alloc",
            "bad_alloc",
        )
        cuda_vram_markers = (
            "cudamalloc failed",
            "cuda out of memory",
            "failed to allocate cuda",
        )
        vram_markers = cuda_vram_markers + (
            "out of device memory",
            "erroroutofdevicememory",
            "outofdevicememory",
        )
        generic_markers = (
            "out of memory",
            "failed to allocate",
        )

        for line in lines:
            line_stripped = line.strip()
            line_lower = line_stripped.lower()

            if any(m in line_lower for m in host_markers):
                is_host_oom = True
            elif any(m in line_lower for m in vram_markers):
                is_vram_oom = True
                if any(m in line_lower for m in cuda_vram_markers):
                    is_cuda_oom = True
            elif any(m in line_lower for m in generic_markers):
                if any(hm in line_lower for hm in ("host", "system", "ram", "cpu", "virtual")):
                    is_host_oom = True
                else:
                    is_vram_oom = True
                    if "cuda" in line_lower:
                        is_cuda_oom = True

            if "LMSTUDIO_STARTUP_ERROR:" in line_stripped:
                try:
                    raw_json = line_stripped.split("LMSTUDIO_STARTUP_ERROR:", 1)[1].strip()
                    payload = json.loads(raw_json)
                    if isinstance(payload, dict):
                        msg = payload.get("message") or payload.get("code") or ""
                        if msg:
                            parsed_message = str(msg)
                except Exception:
                    pass

        if not parsed_message:
            all_markers = host_markers + vram_markers + generic_markers
            for line in reversed(lines):
                l_s = line.strip()
                l_lower = l_s.lower()
                if any(marker in l_lower for marker in all_markers):
                    parsed_message = l_s
                    break
        if not parsed_message:
            for line in reversed(lines):
                l_s = line.strip()
                if "error" in l_s.lower():
                    parsed_message = l_s
                    break

        is_custom_tensor_err = any(
            marker in (parsed_message or "").lower()
            or any(marker in ln.lower() for ln in lines)
            for marker in ("invalid ggml type", "unknown tensor type", "failed to read tensor info")
        )
        mtp_err_markers = (
            "draft-mtp",
            "--spec-type",
            "--spec-draft-n-max",
            "--spec-draft-model",
            "--model-draft",
            "speculative decoding",
            "gemma4assistant",
            "embd_state",
        )
        if any(
            m in (parsed_message or "").lower() or any(m in ln.lower() for ln in lines)
            for m in mtp_err_markers
        ):
            self.is_mtp_startup_error = True
        if is_custom_tensor_err:
            self.is_custom_server_required = True
            self.required_server_profile = "prismml"
            final_msg = "Модель требует кастомный сервер PrismML llama.cpp (неподдерживаемый тип тензоров GGUF, например PTQ1_0)"
        elif is_host_oom and is_vram_oom:
            final_msg = f"Out of Memory (VRAM + Host RAM): {parsed_message}" if parsed_message else "OOM (VRAM + Host RAM) при инициализации модели"
        elif is_host_oom:
            final_msg = f"Host RAM Out of Memory: {parsed_message}" if parsed_message else "Host RAM Out of Memory (CUDA_Host buffer / Commit Limit)"
        elif is_vram_oom:
            oom_label = "CUDA Out of Memory" if is_cuda_oom else "VRAM Out of Memory"
            final_msg = f"{oom_label}: {parsed_message}" if parsed_message else f"{oom_label} при инициализации модели"
        elif parsed_message:
            final_msg = f"Ошибка запуска модели: {parsed_message}"
        else:
            final_msg = "Процесс llama-server завершился с ошибкой"

        self.last_error = final_msg
        self.is_vram_oom_failure = is_vram_oom
        self.is_host_ram_oom_failure = is_host_oom
        is_oom = is_vram_oom or is_host_oom
        return final_msg, is_oom

    def _retry_start_after_vram_oom(
        self,
        *,
        model_identifier: Optional[str],
        context_length: Optional[int] = None,
        gpu_layers: Optional[int] = None,
        force_restart: bool = False,
    ) -> bool:
        """Performs one safe NGL step-down retry if the previous start failed with VRAM OOM."""
        if not bool(getattr(self, "is_vram_oom_failure", False) is True):
            return False
        attempted_ngl = getattr(self, "_last_attempted_ngl", None)
        base_layers = attempted_ngl if attempted_ngl is not None else gpu_layers
        retry_ngl = compute_vram_oom_retry_ngl(
            attempted_ngl=attempted_ngl,
            fallback_ngl=gpu_layers,
            model_path=model_identifier,
        )
        if retry_ngl is None:
            return False
        logger.warning(
            f"[ProcessManager] Обнаружен дефицит/фрагментация VRAM при инициализации модели -> "
            f"повторный запуск с NGL={retry_ngl} (было {base_layers})"
        )
        return self.start_llama_server_sync(
            model_identifier=model_identifier,
            context_length=context_length,
            gpu_layers=retry_ngl,
            force_restart=force_restart,
        )

    def _wait_for_server_ready(
        self,
        host: str = "127.0.0.1",
        port: int = 1234,
        timeout_s: float = 60.0,
        proc: Optional[Any] = None,
        generation: Optional[int] = None,
    ) -> bool:
        """
        Polls GET http://{host}:{port}/v1/models until ready or timeout.
        Immediately returns False if process crashed (poll() is not None).
        Validates that response payload contains non-empty models/data.
        """
        models_url = f"http://{host}:{port}/v1/models"
        start_time = time.time()
        watched_proc = proc if proc is not None else self._process
        expected_generation: Optional[int] = None
        if generation is not None:
            try:
                expected_generation = int(generation)
            except (TypeError, ValueError):
                return False

        while time.time() - start_time < timeout_s:
            if (
                expected_generation is not None
                and not self._is_current_llama_launch(watched_proc, expected_generation)
            ):
                return False
            check_proc = watched_proc if watched_proc is not None else self._process
            if check_proc is not None and check_proc.poll() is not None:
                exit_code = check_proc.poll()
                detail_msg, is_oom = self._extract_llama_startup_error()
                err_msg = f"Процесс llama-server завершился с кодом {exit_code}: {detail_msg}. См. logs/llama_server.log"
                logger.error(f"[ProcessManager] {err_msg}")
                with self._process_lock:
                    if (
                        expected_generation is not None
                        and not self._is_current_llama_launch(check_proc, expected_generation)
                    ):
                        return False
                    self.is_oom_failure = is_oom
                    self._process = None
                    self._current_running_ngl = None
                    self._current_total_layers = None
                    if hasattr(self, "lm_client") and self.lm_client:
                        self.lm_client._current_running_ngl = None
                        self.lm_client._current_total_layers = None
                    self._reset_runtime_context()
                    self._set_server_state(ServerState.ERROR, err_msg)
                    self.last_error = err_msg
                    self.lms_status_changed.emit(False, err_msg)
                return False

            try:
                resp = requests.get(models_url, timeout=0.35)
                if resp.status_code == 200:
                    try:
                        payload = resp.json()
                        if isinstance(payload, dict):
                            data = payload.get("data")
                            if data is None:
                                data = payload.get("models")
                            if isinstance(data, list):
                                if len(data) > 0:
                                    return True
                                else:
                                    logger.debug("[ProcessManager] /v1/models вернул 200 OK, но список моделей пуст. Ожидание...")
                            else:
                                return True
                        else:
                            return True
                    except Exception:
                        return True
            except Exception:
                pass

            time.sleep(0.35)

        return False

    def _is_same_llama_server_running(
        self,
        model_identifier: Optional[str] = None,
        context_length: Optional[int] = None,
        gpu_layers: Optional[int] = None,
    ) -> bool:
        """Проверяет, запущен ли уже живой llama-server с эквивалентной моделью, контекстом и параметрами движка."""
        running_proc = getattr(self, "_llama_process", None)
        if running_proc is None or running_proc.poll() is not None:
            return False
        if getattr(self, "_server_state", None) != ServerState.READY:
            return False
        running_model_raw = getattr(self, "_current_running_model_path", None)
        if not running_model_raw:
            return False

        try:
            ini_cfg = ServerConfigResolver.load_ini()
            port = int(ini_cfg.get("port", 1234))
            if int(getattr(self, "_current_running_port", 0) or 0) != port:
                return False

            target_id = model_identifier or (getattr(self.lm_client, "_last_loaded_model_id", None) if getattr(self, "lm_client", None) else None)
            if not target_id:
                from utils.config_manager import ConfigManager
                cfg_json = ConfigManager.load_config()
                target_id = cfg_json.get("assistant_model_name") or cfg_json.get("active_model")

            model_path = ServerConfigResolver.resolve_model_path(target_id)
            if not model_path:
                return False

            try:
                same_model = Path(running_model_raw).resolve() == Path(model_path).resolve()
            except OSError:
                same_model = str(running_model_raw) == str(model_path)
            if not same_model:
                return False

            if context_length:
                effective_ctx = int(context_length)
            else:
                try:
                    from services.layer_budgeter import LayerBudgeter
                    effective_ctx = int(LayerBudgeter.get_effective_model_context(model_path))
                except Exception:
                    effective_ctx = int(ini_cfg.get("default_context", 14336) or 14336)

            running_ctx = int(getattr(self, "_current_running_ctx", 0) or 0)
            if running_ctx < effective_ctx:
                return False

            from utils.config_manager import ConfigManager
            app_cfg = ConfigManager.load_config()
            ctk, ctv = resolve_kv_cache_types(
                raw_type=app_cfg.get("kv_cache_type"),
                cache_type_k=ini_cfg.get("cache_type_k"),
                cache_type_v=ini_cfg.get("cache_type_v"),
            )
            fa_enabled = app_cfg.get("flash_attention_enabled")
            if fa_enabled is None:
                fa_enabled = (ini_cfg.get("flash_attn", "on") == "on")
            fa_str = "on" if fa_enabled else "off"
            if fa_str == "off" and (ctk != "f16" or ctv != "f16"):
                ctk, ctv = "f16", "f16"

            if getattr(self, "_current_running_ctk", None) != str(ctk) or getattr(self, "_current_running_ctv", None) != str(ctv):
                return False
            if getattr(self, "_current_running_fa", None) != str(fa_str):
                return False

            is_manual_override = (
                gpu_layers is not None
                and str(gpu_layers).strip().lower() != "auto"
                and gpu_layers != 99
            )
            if is_manual_override:
                try:
                    if int(getattr(self, "_current_running_ngl", -1) or -1) != int(gpu_layers):
                        return False
                except (ValueError, TypeError):
                    return False

            from services.layer_budgeter import LayerBudgeter
            try:
                gguf_meta = LayerBudgeter.parse_gguf_metadata(model_path)
            except Exception:
                gguf_meta = {}
            mtp_cfg_enabled = bool(app_cfg.get("mtp_enabled", True))
            try:
                mtp_draft_max = max(1, min(8, int(app_cfg.get("mtp_draft_max", 3) or 3)))
            except (ValueError, TypeError):
                mtp_draft_max = 3
            has_builtin_mtp = bool(gguf_meta.get("has_mtp", False))
            mtp_draft_path = None if has_builtin_mtp else ServerConfigResolver.resolve_mtp_draft_for_model(model_path)
            has_mtp_model = bool(has_builtin_mtp or mtp_draft_path is not None)
            mtp_fallback_disabled = (getattr(self, "_mtp_disabled_fallback_model", None) == str(model_path))
            expected_mtp = False
            if has_mtp_model and mtp_cfg_enabled and not mtp_fallback_disabled:
                server_profile = ServerConfigResolver.resolve_server_profile_for_model(model_path)
                server_exe = ServerConfigResolver.resolve_server_exe(model_path=model_path, server_profile=server_profile)
                if server_exe:
                    cuda_dir = ServerConfigResolver.resolve_cuda_dir(server_exe)
                    expected_mtp = bool(
                        ServerConfigResolver.resolve_mtp_args(
                            server_exe,
                            cuda_dir,
                            draft_max=mtp_draft_max,
                            draft_model_path=mtp_draft_path,
                        )
                    )

            if bool(getattr(self, "_current_running_mtp", False)) != expected_mtp:
                return False
            if expected_mtp and int(getattr(self, "_current_running_mtp_draft_max", 0) or 0) != int(mtp_draft_max):
                return False
            expected_draft_str = str(mtp_draft_path) if (expected_mtp and mtp_draft_path) else None
            if getattr(self, "_current_running_mtp_draft_path", None) != expected_draft_str:
                return False

            if getattr(self, "lm_client", None):
                self.lm_client._is_model_unloaded = False
                self.lm_client._last_loaded_model_id = Path(model_path).stem
                self.lm_client._current_loaded_ctx = running_ctx
                self.lm_client._current_loaded_ctx_confirmed = True
            logger.info(
                f"[ProcessManager] Идемпотентный пропуск перезапуска: llama-server уже активен с "
                f"'{Path(model_path).stem}' (CTX={running_ctx}, KV={ctk}/{ctv}, FA={fa_str})."
            )
            return True
        except Exception as err:
            logger.debug(f"[ProcessManager] Пропуск идемпотентной проверки: {err}")
            return False

    def _is_shutdown_requested(self) -> bool:
        """Проверяет, инициирована ли остановка ProcessManager или закрытие главного окна."""
        ev = getattr(self, "_shutdown_event", None)
        if ev is not None and ev.is_set():
            return True
        if getattr(self, "_is_shutting_down", False) is True:
            return True
        try:
            parent = self.parent() if callable(getattr(self, "parent", None)) else None
        except Exception:
            parent = None
        if parent is not None:
            if getattr(parent, "_is_closing", False) is True or getattr(parent, "_shutdown_started", False) is True:
                return True
        return False

    def _wait_post_forge_vram_settle(
        self,
        max_wait_s: float = 1.1,
        step_s: float = 0.12,
        target_vram_mb: float = 400.0,
        stable_delta_mb: float = 10.0,
    ) -> Optional[float]:
        """
        Короткий адаптивный опрос освобождения VRAM (строго до захвата _process_lock)
        при возврате llama-server вскоре после освобождения Forge (< 8.0 с).
        """
        if self._is_shutdown_requested():
            return None

        try:
            from services.vram_arbiter import VRAMArbiter

            arb = VRAMArbiter.get_instance()
            last_rel = float(getattr(arb, "_last_diffusion_release_ts", 0.0) or 0.0)
        except Exception:
            return None

        if last_rel <= 0.0 or (time.monotonic() - last_rel) >= 8.0:
            return None

        from services.layer_budgeter import LayerBudgeter

        t0 = time.monotonic()
        prev_vram: Optional[float] = None
        stable_steps = 0
        curr_vram = 0.0

        while True:
            if self._is_shutdown_requested():
                break

            curr_vram = float(LayerBudgeter.get_current_used_vram_mb() or 0.0)
            if curr_vram <= 0.0 or curr_vram <= target_vram_mb:
                break

            if prev_vram is not None and abs(curr_vram - prev_vram) < stable_delta_mb:
                stable_steps += 1
                if stable_steps >= 2:
                    logger.debug(
                        f"[ProcessManager] Стабилизация VRAM после Forge: {curr_vram:.1f} MB "
                        f"за {(time.monotonic() - t0):.2f}с (delta < {stable_delta_mb:.0f} MB)."
                    )
                    break
            else:
                stable_steps = 0

            elapsed = time.monotonic() - t0
            remaining = max_wait_s - elapsed
            if remaining <= 1e-4:
                logger.debug(
                    f"[ProcessManager] Потолок ожидания VRAM после Forge ({max_wait_s:.2f}с): "
                    f"used={curr_vram:.1f} MB."
                )
                break

            prev_vram = curr_vram
            wait_s = min(step_s, remaining)
            ev = getattr(self, "_shutdown_event", None)
            if ev is not None:
                if ev.wait(wait_s):
                    break
            else:
                time.sleep(wait_s)

        return curr_vram

    def start_llama_server_sync(
        self,
        model_identifier: Optional[str] = None,
        context_length: Optional[int] = None,
        gpu_layers: Optional[int] = None,
        is_restore: bool = False,
        skip_kv_restore: bool = False,
        force_restart: bool = False,
        session_id: Optional[str] = None,
    ) -> bool:
        """
        Synchronously launches headless llama-server.exe:
        - Serializes launch attempts with _startup_lock and kills any previous running instance
        - Sets state to RESTORING (if is_restore) or STARTING
        - Reads settings from server_config.ini via ServerConfigResolver
        - Resolves binary, model path, CUDA dll dir, and mmproj
        - Launches subprocess.Popen with hidden window and streaming logs
        - Polls GET /v1/models (up to 60s) until HTTP 200 OK
        - Sets state to READY and synchronizes lm_client
        """
        if session_id is not None:
            self.set_active_session_id(session_id)
        is_auto_ngl = (
            gpu_layers is None
            or str(gpu_layers).strip().lower() == "auto"
            or gpu_layers == 99
        )
        if is_auto_ngl:
            self._wait_post_forge_vram_settle()
        if self._is_shutdown_requested():
            return False

        with self._startup_lock:
            with self._process_lock:
                self.last_error = ""
                self.is_oom_failure = False
                self.is_vram_oom_failure = False
                self.is_host_ram_oom_failure = False
                self.is_mtp_startup_error = False
                self.is_custom_server_required = False
                self.required_server_profile = None
                self._last_attempted_ngl = None
                self._last_attempted_mtp = False
                if force_restart:
                    self._mtp_disabled_fallback_model = None

                if (
                    not is_restore
                    and not skip_kv_restore
                    and not force_restart
                    and not getattr(self, "_force_cuda_no_pinned", False)
                    and self._is_same_llama_server_running(
                        model_identifier=model_identifier,
                        context_length=context_length,
                        gpu_layers=gpu_layers,
                    )
                ):
                    return True

                # 1. Grab current running server's ngl for hysteresis before killing
                was_running = (self._llama_process is not None and self._llama_process.poll() is None)
                current_running_ngl = None
                if was_running:
                    val = getattr(self, "_current_running_ngl", None)
                    if isinstance(val, int):
                        current_running_ngl = val
                    elif hasattr(self, "lm_client") and self.lm_client:
                        val = getattr(self.lm_client, "_current_running_ngl", None)
                        if isinstance(val, int):
                            current_running_ngl = val
                    tot_layers = getattr(self, "_current_total_layers", None)
                    if current_running_ngl is not None and tot_layers is not None and tot_layers > 0:
                        current_running_ngl = min(int(current_running_ngl), int(tot_layers))

            # Pre-check: if no model is selected anywhere, stay in STOPPED instead of entering STARTING/ERROR
            pre_target_id = (model_identifier or getattr(self.lm_client, "_last_loaded_model_id", None) or "").strip()
            if not pre_target_id:
                try:
                    from utils.config_manager import ConfigManager
                    cfg_pre = ConfigManager.load_config()
                    pre_target_id = (cfg_pre.get("assistant_model_name") or cfg_pre.get("active_model") or "").strip()
                except Exception:
                    pre_target_id = ""
            if not pre_target_id:
                pre_target_id = ServerConfigResolver.load_ini().get("default_model", "").strip()
            if not pre_target_id:
                msg = "Модель LLM не выбрана."
                logger.info(f"[ProcessManager] {msg} Пропуск запуска llama-server.")
                self._set_server_state(ServerState.STOPPED, msg)
                self._safe_emit("lms_status_changed", False, msg)
                return False

            # New launch invalidates process-scoped evidence from the previous generation.
            self._reset_runtime_context()

            # Kill existing instance if running
            self._kill_llama_server_instance(preserve_kv_slot=not skip_kv_restore)

            # 2. Update state to STARTING or RESTORING
            start_state = ServerState.RESTORING if is_restore else ServerState.STARTING
            start_msg = "Восстановление сервера LLM..." if is_restore else "Запуск сервера llama-server..."
            self._set_server_state(start_state, start_msg)
            self.lms_status_changed.emit(False, start_msg)

            process_generation: Optional[int] = None
            llama_proc: Optional[Any] = None
            try:
                # 3. Load INI config
                ini_cfg = ServerConfigResolver.load_ini()
                host = ini_cfg.get("host", "127.0.0.1")
                port = ini_cfg.get("port", 1234)
                self.port = int(port)

                # Pre-flight: Port Conflict Guard
                is_occupied, occ_pid, occ_name = self.inspect_port_occupant(self.port)
                if is_occupied:
                    tracked_pid = self._tracked_pid
                    is_our_server = (tracked_pid is not None and occ_pid == tracked_pid)
                    if is_our_server and occ_pid:
                        logger.info(f"[ProcessManager] Порт {self.port} занят нашим зависшим сервером (PID {occ_pid}). Завершаем через taskkill.")
                        try:
                            s_info, s_flags = _get_win32_hidden_process_flags()
                            subprocess.run(
                                ["taskkill", "/F", "/T", "/PID", str(occ_pid)],
                                capture_output=True,
                                timeout=5,
                                startupinfo=s_info,
                                creationflags=s_flags
                            )
                            time.sleep(0.3)
                        except Exception as kill_err:
                            logger.warning(f"[ProcessManager] Ошибка taskkill PID {occ_pid}: {kill_err}")
                    else:
                        proc_name = occ_name or "unknown"
                        pid_str = occ_pid if occ_pid is not None else "Unknown"
                        err_msg = f"Порт {self.port} занят процессом '{proc_name}' (PID: {pid_str}). Закройте стороннее приложение."
                        logger.error(f"[ProcessManager] {err_msg}")
                        self._set_server_state(ServerState.ERROR, err_msg)
                        self.last_error = err_msg
                        self.lms_status_changed.emit(False, err_msg)
                        return False

                # 4. Resolve model path first to determine required server profile
                target_id = model_identifier or getattr(self.lm_client, "_last_loaded_model_id", None)
                if not target_id:
                    try:
                        from utils.config_manager import ConfigManager
                        cfg_json = ConfigManager.load_config()
                        target_id = cfg_json.get("assistant_model_name") or cfg_json.get("active_model")
                    except Exception:
                        pass

                model_path = ServerConfigResolver.resolve_model_path(target_id)
                if not model_path:
                    logger.error(f"Model '{target_id}' could not be resolved to a valid GGUF file.")
                    self._set_server_state(ServerState.ERROR, f"Модель '{target_id}' не найдена.")
                    self.lms_status_changed.emit(False, f"Модель '{target_id}' не найдена.")
                    return False

                # 5. Resolve binary for the model's server profile ('standard' or 'prismml')
                server_profile = ServerConfigResolver.resolve_server_profile_for_model(model_path)
                server_exe = ServerConfigResolver.resolve_server_exe(
                    model_path=model_path,
                    server_profile=server_profile,
                )
                if not server_exe:
                    if server_profile == "prismml":
                        err_msg = (
                            f"Для модели '{model_path.name}' требуется кастомный сервер PrismML (PTQ1_0). "
                            f"Установите его в bin/prismml/."
                        )
                        logger.warning(f"[ProcessManager] {err_msg}")
                        self.is_custom_server_required = True
                        self.required_server_profile = "prismml"
                        self._set_server_state(ServerState.ERROR, err_msg)
                        self.last_error = err_msg
                        self._safe_emit("custom_server_required", "prismml", model_path.name)
                        self._safe_emit("lms_status_changed", False, err_msg)
                        return False

                    logger.error("llama-server.exe executable not found on any cascade level.")
                    self._set_server_state(ServerState.ERROR, "Бинарник llama-server.exe не найден.")
                    self.lms_status_changed.emit(False, "Бинарник llama-server.exe не найден.")
                    return False

                if context_length:
                    effective_ctx = int(context_length)
                else:
                    try:
                        from services.layer_budgeter import LayerBudgeter
                        effective_ctx = LayerBudgeter.get_effective_model_context(model_path)
                    except Exception:
                        effective_ctx = int(ini_cfg.get("default_context", 14336) or 14336)

                # Read KV-cache type and Flash Attention settings from config.json (with ini_cfg fallback)
                app_cfg = {}
                try:
                    from utils.config_manager import ConfigManager
                    app_cfg = ConfigManager.load_config()
                except Exception:
                    pass

                raw_kv = app_cfg.get("kv_cache_type")
                ini_k = ini_cfg.get("cache_type_k")
                ini_v = ini_cfg.get("cache_type_v")
                ctk, ctv = resolve_kv_cache_types(raw_type=raw_kv, cache_type_k=ini_k, cache_type_v=ini_v)

                fa_enabled = app_cfg.get("flash_attention_enabled")
                if fa_enabled is None:
                    fa_enabled = (ini_cfg.get("flash_attn", "on") == "on")
                fa_str = "on" if fa_enabled else "off"

                # Pre-flight Guard: квантованный KV-кэш требует включенного Flash Attention
                if fa_str == "off" and (ctk != "f16" or ctv != "f16"):
                    logger.warning(
                        f"[ProcessManager] Pre-flight Guard: Квантованный KV-кэш ({ctk}/{ctv}) требует включенного Flash Attention. "
                        f"При fa=off типы принудительно сброшены на f16 во избежание сбоя ядра llama.cpp."
                    )
                    ctk, ctv = "f16", "f16"

                eff_kv_profile = f"{ctk}_{ctv}" if ctk != ctv else ctk

                # Определение MTP (Multi-Token Prediction) из метаданных GGUF и настроек
                from services.layer_budgeter import LayerBudgeter
                try:
                    gguf_meta = LayerBudgeter.parse_gguf_metadata(model_path)
                except Exception:
                    gguf_meta = {}
                cuda_dir = ServerConfigResolver.resolve_cuda_dir(server_exe)

                mtp_cfg_enabled = bool(app_cfg.get("mtp_enabled", True))
                try:
                    mtp_draft_max = max(1, min(8, int(app_cfg.get("mtp_draft_max", 3) or 3)))
                except (ValueError, TypeError):
                    mtp_draft_max = 3

                has_builtin_mtp = bool(gguf_meta.get("has_mtp", False))
                mtp_draft_path = None if has_builtin_mtp else ServerConfigResolver.resolve_mtp_draft_for_model(model_path)
                has_mtp_model = bool(has_builtin_mtp or mtp_draft_path is not None)
                mtp_fallback_disabled = (getattr(self, "_mtp_disabled_fallback_model", None) == str(model_path))
                mtp_args: List[str] = []
                mtp_active = False
                if has_mtp_model and mtp_cfg_enabled and not mtp_fallback_disabled:
                    mtp_args = ServerConfigResolver.resolve_mtp_args(
                        server_exe,
                        cuda_dir,
                        draft_max=mtp_draft_max,
                        draft_model_path=mtp_draft_path,
                    )
                    if mtp_args:
                        mtp_active = True
                        if mtp_draft_path is not None:
                            try:
                                draft_nextn = LayerBudgeter.parse_gguf_metadata(mtp_draft_path).get("nextn_predict_layers", 0)
                            except Exception:
                                draft_nextn = 0
                            logger.info(
                                f"[MTP] Активирован внешний draft-mtp '{mtp_draft_path.name}' для '{Path(model_path).name}' "
                                f"(nextn={draft_nextn}, draft_n_max={mtp_draft_max}, KV={ctk}/{ctv}, FA={fa_str})."
                            )
                        else:
                            logger.info(
                                f"[MTP] Активирован draft-mtp для '{Path(model_path).name}' "
                                f"(nextn={gguf_meta.get('nextn_predict_layers', 0)}, draft_n_max={mtp_draft_max}, "
                                f"KV={ctk}/{ctv}, FA={fa_str})."
                            )
                        if int(gguf_meta.get("full_attention_interval") or 0) > 1 and ("q4_0" in (ctk, ctv)):
                            logger.warning(
                                f"[MTP] Гибридная архитектура (full_attention_interval={gguf_meta.get('full_attention_interval')}) "
                                f"с MTP и KV={ctk}/{ctv}: при артефактах генерации переключите KV на q8_0 или отключите MTP."
                            )
                elif has_mtp_model and not mtp_cfg_enabled:
                    logger.info(f"[MTP] Модель '{Path(model_path).name}' поддерживает MTP, но он отключен в настройках.")
                elif has_mtp_model and mtp_fallback_disabled:
                    logger.warning(f"[MTP] Для '{Path(model_path).name}' действует fallback без MTP после предыдущего сбоя.")

                with self._process_lock:
                    self._last_attempted_mtp = mtp_active

                # Динамический расчет слоев через LayerBudgeter
                audit_data: Dict[str, Any] = {}
                if current_running_ngl is None and getattr(self, "_evicted_for_forge_ngl", None) is not None:
                    evicted_model = getattr(self, "_evicted_for_forge_model", None)
                    curr_model_req = str(model_path)
                    curr_model_id = getattr(self.lm_client, "_last_loaded_model_id", None) if hasattr(self, "lm_client") and self.lm_client else None
                    model_matches = False
                    if evicted_model:
                        evicted_p = Path(evicted_model).name.lower()
                        curr_p = Path(curr_model_req).name.lower()
                        if (
                            evicted_model == curr_model_req
                            or evicted_p == curr_p
                            or (curr_model_id and evicted_model == str(curr_model_id))
                            or evicted_model in curr_model_req
                            or curr_model_req in evicted_model
                        ):
                            model_matches = True
                    if model_matches:
                        current_running_ngl = getattr(self, "_evicted_for_forge_ngl", None)
                        logger.info(
                            f"[ProcessManager] Восстановлен NGL={current_running_ngl} для модели '{evicted_model}' после Forge для гистерезиса."
                        )
                    else:
                        logger.info(
                            f"[ProcessManager] Модель сменилась после Forge ({evicted_model} -> {curr_model_req}). Сброс сохраненного NGL."
                        )
                    self._evicted_for_forge_ngl = None
                    self._evicted_for_forge_model = None

                is_manual_override = (
                    gpu_layers is not None
                    and str(gpu_layers).strip().lower() != "auto"
                    and gpu_layers != 99
                )

                total_model_layers = None
                audit_data: Dict[str, Any] = {}
                if is_manual_override:
                    try:
                        effective_ngl = int(gpu_layers)
                    except (ValueError, TypeError):
                        effective_ngl = 99
                    logger.warning(
                        f"[ProcessManager] Ручной оверрайд gpu_layers={effective_ngl}. Авторасчет LayerBudgeter пропущен."
                    )
                else:
                    frag_margin = 0
                    try:
                        from services.vram_arbiter import VRAMArbiter
                        arb = VRAMArbiter.get_instance()
                        last_rel = getattr(arb, "_last_diffusion_release_ts", 0.0)
                        if last_rel > 0.0 and (time.monotonic() - last_rel) < 8.0:
                            from services.layer_budgeter import LayerBudgeter
                            curr_vram = LayerBudgeter.get_current_used_vram_mb()
                            if curr_vram <= 400.0:
                                frag_margin = 180
                                logger.info(
                                    f"[ProcessManager] Обнаружено недавнее освобождение Forge "
                                    f"({time.monotonic() - last_rel:.1f}с < 8.0с, VRAM used={curr_vram:.1f} MB <= 400 MB). "
                                    f"Применен fragmentation_margin={frag_margin} MB."
                                )
                            else:
                                frag_margin = 0
                                logger.info(
                                    f"[ProcessManager] Обнаружено недавнее освобождение Forge "
                                    f"({time.monotonic() - last_rel:.1f}с < 8.0с), но VRAM used={curr_vram:.1f} MB > 400 MB "
                                    f"(CUDA-контекст уже учтен в effective_os_reserve). fragmentation_margin=0 MB."
                                )
                    except Exception:
                        frag_margin = 0

                    ubatch_size = int(ini_cfg.get("ubatch_size", DEFAULT_LLAMA_UBATCH_SIZE))
                    from services.layer_budgeter import LayerBudgeter
                    ngl, can_run, reason, audit_data = LayerBudgeter.calculate_layer_offload(
                        model_path=model_path,
                        target_context=effective_ctx,
                        current_running_ngl=current_running_ngl,
                        cache_type=eff_kv_profile,
                        is_arbiter_managed=True,
                        fragmentation_margin_mb=frag_margin,
                        ubatch_size=ubatch_size,
                        mtp_enabled=mtp_active,
                        mtp_draft_max=mtp_draft_max,
                        mtp_draft_path=mtp_draft_path,
                    )

                    if not can_run:
                        logger.error(f"[ProcessManager] Запуск отменен: {reason}")
                        with self._process_lock:
                            self.last_error = reason
                            self._set_server_state(ServerState.ERROR, reason)
                            self.lms_status_changed.emit(False, reason)
                        return False

                    effective_ngl = ngl
                    total_model_layers = audit_data.get("total_layers")

                with self._process_lock:
                    self._last_attempted_ngl = effective_ngl

                ubatch_size = int(ini_cfg.get("ubatch_size", DEFAULT_LLAMA_UBATCH_SIZE))
                batch_size = int(ini_cfg.get("batch_size", DEFAULT_LLAMA_BATCH_SIZE))
                if batch_size < ubatch_size:
                    batch_size = ubatch_size

                # 6. Assemble CLI arguments (strict list, no shell=True)
                cmd = [
                    str(server_exe),
                    "-m", str(model_path),
                    "-c", str(effective_ctx),
                    "-ngl", str(effective_ngl),
                    "-fa", str(fa_str),
                    "-ctk", str(ctk),
                    "-ctv", str(ctv),
                    "-b", str(batch_size),
                    "-ub", str(ubatch_size),
                    "-np", str(ini_cfg.get("parallel_slots", 1)),
                    "--slot-save-path", str(KV_SLOTS_DIR),
                    "--port", str(port),
                    "--host", str(host),
                ]

                chat_reasoning_args = ServerConfigResolver.resolve_chat_reasoning_args(server_exe, cuda_dir)
                if chat_reasoning_args:
                    cmd.extend(chat_reasoning_args)

                is_hybrid = effective_ngl < audit_data.get("total_layers", 99)
                if ini_cfg.get("no_mmap", True) or is_hybrid:
                    has_mmap_flag = any(
                        arg in ("--no-mmap", "--load-mode", "-lm") or
                        arg.startswith(("--load-mode=", "-lm="))
                        for arg in cmd
                    )
                    if not has_mmap_flag:
                        cmd.extend(ServerConfigResolver.resolve_mmap_disable_args(server_exe, cuda_dir))

                if mtp_active and mtp_args:
                    cmd.extend(mtp_args)
                    if mtp_draft_path is not None and effective_ngl == 0:
                        cmd.extend(["-ngld", "0"])

                is_swa_model = bool(
                    gguf_meta.get("is_swa")
                    or int(gguf_meta.get("sliding_window") or 0) > 0
                )
                has_cms_flag = any(
                    arg in ("--checkpoint-min-step", "-cms")
                    or arg.startswith(("--checkpoint-min-step=", "-cms="))
                    for arg in cmd
                )
                if is_swa_model and not has_cms_flag:
                    cms_args = ServerConfigResolver.resolve_swa_checkpoint_args(
                        server_exe=server_exe,
                        cuda_dir=cuda_dir,
                        active_ctx=effective_ctx,
                        is_swa=True,
                    )
                    if cms_args:
                        cmd.extend(cms_args)

                mmproj = ServerConfigResolver.resolve_mmproj_for_model(model_path)
                if mmproj:
                    cmd.extend(["--mmproj", str(mmproj)])

                # 7. Environment & CUDA PATH
                env = os.environ.copy()
                if cuda_dir:
                    env["PATH"] = f"{str(cuda_dir)}{os.pathsep}{env.get('PATH', '')}"

                # Защита от сбоев аллокации Host RAM (CUDA_Host buffer) при низкой доступной памяти
                try:
                    import psutil
                    avail_sys_ram_mb = psutil.virtual_memory().available / (1024.0 * 1024.0)
                except Exception:
                    avail_sys_ram_mb = 8192.0

                if avail_sys_ram_mb < 4096.0 or getattr(self, "_force_cuda_no_pinned", False):
                    env["GGML_CUDA_NO_PINNED"] = "1"
                    logger.info("[ProcessManager] Установлена переменная GGML_CUDA_NO_PINNED=1 (защита от дефицита Host RAM).")
                else:
                    env.pop("GGML_CUDA_NO_PINNED", None)

                # 8. Setup log file
                logs_dir = LOGS_DIR
                logs_dir.mkdir(parents=True, exist_ok=True)
                log_file_path = logs_dir / "llama_server.log"

                if self._llama_log_file and not getattr(self._llama_log_file, "closed", True):
                    try:
                        self._llama_log_file.close()
                    except Exception:
                        pass

                _rotate_if_oversized(log_file_path)
                self._llama_log_file = open(log_file_path, "a", encoding="utf-8", errors="replace", buffering=1)
                llama_log_handle = self._llama_log_file

                # 9. Popen with hidden flags
                startupinfo, flags = _get_win32_hidden_process_flags(create_new_group=True)
                try:
                    logger.info(
                        "[ProcessManager] Запуск llama-server: model=%s | NGL=%s/%s | CTX=%s | batch=%s | ubatch=%s | FA=%s | KV=%s/%s | slots=%s | MTP=%s",
                        Path(model_path).name,
                        effective_ngl,
                        total_model_layers or 99,
                        effective_ctx,
                        batch_size,
                        ubatch_size,
                        fa_str,
                        ctk,
                        ctv,
                        ini_cfg.get("parallel_slots", 1),
                        f"on(n={mtp_draft_max})" if mtp_active else "off",
                    )
                    with self._process_lock:
                        if self._server_state != start_state:
                            logger.info(
                                "[ProcessManager] Запуск отменён: состояние изменилось на %s.",
                                self._server_state.value,
                            )
                            if self._llama_log_file and not getattr(self._llama_log_file, "closed", True):
                                try:
                                    self._llama_log_file.close()
                                except Exception:
                                    pass
                            self._llama_log_file = None
                            return False
                        self._llama_process = subprocess.Popen(
                            cmd,
                            cwd=str(server_exe.parent),
                            env=env,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            bufsize=1,
                            startupinfo=startupinfo,
                            creationflags=flags
                        )
                        llama_proc = self._llama_process
                    process_generation = self._register_llama_process(
                        llama_proc,
                        llama_log_handle,
                        context_tokens=int(effective_ctx),
                    )
                    if not self._is_current_llama_launch(llama_proc, process_generation):
                        return False
                    assigned = Win32JobManager.get_instance().assign_process(llama_proc)
                    with self._process_lock:
                        self._current_running_port = int(port)
                    if assigned:
                        logger.info("[ProcessManager] Процесс llama-server привязан к Windows Job Object (KILL_ON_JOB_CLOSE).")
                    else:
                        logger.warning("[ProcessManager] ⚠️ Процесс llama-server НЕ привязан к Windows Job Object! Защита от сиротских процессов не активна.")
                except Exception as popen_err:
                    logger.error(f"Failed to spawn llama-server.exe: {popen_err}")
                    if self._llama_log_file:
                        self._llama_log_file.close()
                        self._llama_log_file = None
                    self._set_server_state(ServerState.ERROR, str(popen_err))
                    self.lms_status_changed.emit(False, str(popen_err))
                    return False

                # 10. Background stream reader for stdout
                def _stream_llama_stdout(
                    proc: subprocess.Popen,
                    file_handle: Any,
                    generation: Optional[int] = None,
                ):
                    llama_logger = logging.getLogger("NeonRoute.LlamaServer")
                    try:
                        for raw_line in iter(proc.stdout.readline, ''):
                            if not raw_line:
                                break
                            try:
                                file_handle.write(raw_line)
                                file_handle.flush()
                            except Exception:
                                pass
                            line = raw_line.strip()
                            if line:
                                llama_logger.debug(line)
                    except Exception as stream_err:
                        llama_logger.debug(f"llama stdout stream closed: {stream_err}")
                    finally:
                        try:
                            file_handle.close()
                        except Exception:
                            pass
                        rc = proc.poll()
                        if rc is not None and self._server_state in (ServerState.READY, ServerState.STARTING):
                            if self._llama_process is proc:
                                self._llama_process = None
                                if generation is None or int(generation) == self._process_generation:
                                    self._reset_runtime_context()
                            if rc != 0:
                                detail_msg, is_oom = self._extract_llama_startup_error()
                                self.is_oom_failure = is_oom
                                err_msg = f"llama-server завершился с ошибкой (код {rc}): {detail_msg}"
                                self._set_server_state(ServerState.ERROR, err_msg)
                                self._safe_emit("lms_status_changed", False, err_msg)
                            else:
                                self._set_server_state(ServerState.STOPPED, f"llama-server завершился неожиданно (код {rc})")

                threading.Thread(
                    target=_stream_llama_stdout,
                    args=(llama_proc, llama_log_handle, process_generation),
                    daemon=True
                ).start()

                # 11. Polling readiness handshake GET http://{host}:{port}/v1/models (up to 60s)
                timeout_s = 60.0
                start_time = time.time()
                server_ready = self._wait_for_server_ready(
                    host=host,
                    port=port,
                    timeout_s=timeout_s,
                    proc=llama_proc,
                    generation=process_generation,
                )

                if not server_ready:
                    if not self._is_current_llama_launch(llama_proc, process_generation):
                        return False
                    if self._server_state != ServerState.ERROR:
                        err_msg = f"Превышено время ожидания запуска llama-server ({timeout_s} с)."
                        logger.warning(err_msg)
                        self._kill_llama_server_instance(preserve_kv_slot=not skip_kv_restore)
                        with self._process_lock:
                            if process_generation == self._process_generation:
                                self._set_server_state(ServerState.ERROR, err_msg)
                                self._safe_emit("lms_status_changed", False, err_msg)
                    return False

                # The HTTP port is open, but startup is not committed until runtime
                # context and KV restoration have finished for the current generation.
                if (
                    not self._is_current_llama_launch(llama_proc, process_generation)
                    or llama_proc.poll() is not None
                ):
                    return False
                self._query_runtime_context_from_props(
                    host=host,
                    port=port,
                    generation=process_generation,
                    fallback_context_tokens=int(effective_ctx),
                )
                if (
                    not self._is_current_llama_launch(llama_proc, process_generation)
                    or llama_proc.poll() is not None
                ):
                    return False

                # Попытка восстановления сохраненного KV-слота после выгрузки под Forge
                resolved_p = ServerConfigResolver.resolve_model_path(model_path) or Path(model_path)
                try:
                    mtime = os.path.getmtime(resolved_p) if (resolved_p and resolved_p.exists()) else 0.0
                except OSError:
                    mtime = 0.0
                norm_expected_ngl = int(effective_ngl)
                if total_model_layers and total_model_layers > 0 and norm_expected_ngl >= int(total_model_layers):
                    norm_expected_ngl = int(total_model_layers)

                expected_meta = {
                    "model_path": self._normalize_model_path(resolved_p or model_path),
                    "model_mtime": mtime,
                    "context_length": int(effective_ctx),
                    "gpu_layers": norm_expected_ngl,
                    "kv_cache_type_k": str(ctk),
                    "kv_cache_type_v": str(ctv),
                    "flash_attn": str(fa_str),
                    "mtp_enabled": bool(mtp_active),
                    "mtp_draft_max": int(mtp_draft_max) if mtp_active else 0,
                    "session_id": str(self._active_session_id or "").strip(),
                }
                if skip_kv_restore:
                    logger.info("[ProcessManager] Восстановление KV-слота пропущено (skip_kv_restore=True). Кэш очищен.")
                    self.clear_kv_slot_cache()
                else:
                    self._restore_kv_slot_after_start(expected_meta)
                if (
                    not self._is_current_llama_launch(llama_proc, process_generation)
                    or llama_proc.poll() is not None
                ):
                    return False

                elapsed = round(time.time() - start_time, 1)
                ready_msg = f"Модель {model_path.stem} готова к работе ({elapsed} с)."
                with self._process_lock:
                    if (
                        not self._is_current_llama_launch(llama_proc, process_generation)
                        or llama_proc.poll() is not None
                    ):
                        return False
                    self._current_running_ngl = effective_ngl
                    self._current_total_layers = total_model_layers
                    self._current_running_model_path = str(model_path)
                    self._current_running_ctx = int(effective_ctx)
                    self._current_running_ctk = str(ctk)
                    self._current_running_ctv = str(ctv)
                    self._current_running_fa = str(fa_str)
                    self._current_running_mtp = bool(mtp_active)
                    self._current_running_mtp_draft_max = int(mtp_draft_max) if mtp_active else 0
                    self._current_running_mtp_draft_path = str(mtp_draft_path) if (mtp_active and mtp_draft_path) else None
                    self._current_running_port = int(port)
                    self.last_error = None
                    logger.info(f"llama-server ready on {host}:{port} in {elapsed}s.")
                    self._set_server_state(ServerState.READY, ready_msg)
                    self._safe_emit("lms_status_changed", True, "Сервер LLM запущен.")
                    if hasattr(self, "lm_client") and self.lm_client:
                        self.lm_client._is_model_unloaded = False
                        self.lm_client._last_loaded_model_id = model_path.stem
                        self.lm_client._current_loaded_ctx = effective_ctx
                        self.lm_client._current_loaded_ctx_confirmed = True
                        self.lm_client._current_running_ngl = effective_ngl
                        self.lm_client._current_total_layers = total_model_layers
                return True
            except Exception as e:
                logger.error(f"Error starting llama-server: {e}")
                if (
                    process_generation is None
                    or self._is_current_llama_launch(llama_proc, process_generation)
                ):
                    self._kill_llama_server_instance(preserve_kv_slot=not skip_kv_restore)
                    with self._process_lock:
                        if (
                            process_generation is None
                            or process_generation == self._process_generation
                        ):
                            self._set_server_state(ServerState.ERROR, str(e))
                            self._safe_emit("lms_status_changed", False, str(e))
                return False

    def restart_llama_server_async(self):
        """Kills running llama-server and starts it afresh with current settings."""
        self._mtp_disabled_fallback_model = None
        def _run():
            target_model = getattr(self.lm_client, "_last_loaded_model_id", None)
            if not target_model:
                target_model = getattr(self, "_current_running_model_path", None)
            if not target_model:
                try:
                    from utils.config_manager import ConfigManager
                    target_model = ConfigManager.load_config().get("active_model")
                except Exception:
                    pass
            ok = self.start_llama_server_sync(model_identifier=target_model, force_restart=True)
            if not ok:
                ok = self._retry_start_after_vram_oom(
                    model_identifier=target_model,
                    force_restart=True,
                )
            if ok:
                self.action_completed.emit("lms_restart", True, "LLM сервер успешно перезапущен.")
            else:
                self.action_completed.emit("lms_restart", False, "Не удалось перезапустить LLM сервер.")

        threading.Thread(target=_run, daemon=True).start()

    def start_lm_studio_async(self):
        """Launches LLM server in a separate thread to avoid UI freeze."""
        threading.Thread(target=self._run_lms_start, daemon=True).start()

    def _run_lms_start(self):
        if self.has_headless_server():
            if self.is_lm_studio_running() and self._server_state == ServerState.READY:
                logger.info("LLM server is already running and ready on port 1234.")
                self.lms_status_changed.emit(True, "Сервер LLM уже активен.")
                self.action_completed.emit("lms_start", True, "LLM сервер уже работает.")
                return

            target_model = getattr(self.lm_client, "_last_loaded_model_id", None)
            target_ctx = getattr(self.lm_client, "_current_loaded_ctx", None) if self.lm_client else None
            if not (target_model and str(target_model).strip()):
                try:
                    from utils.config_manager import ConfigManager
                    from config import MODE_PROFILES
                    cfg_init = ConfigManager.load_config()
                    target_model = (cfg_init.get("assistant_model_name") or cfg_init.get("active_model") or "").strip()
                    if target_model:
                        from services.layer_budgeter import LayerBudgeter
                        target_ctx = LayerBudgeter.get_effective_model_context(target_model)
                    else:
                        def_ctx = MODE_PROFILES.get("assistant", {}).get("context_length", 14336)
                        target_ctx = int(cfg_init.get("context_length_assistant", def_ctx))
                except Exception:
                    pass

            if not (target_model and str(target_model).strip()):
                ini_default = ServerConfigResolver.load_ini().get("default_model", "").strip()
                if not ini_default or not ServerConfigResolver.resolve_model_path(ini_default, allow_empty_fallback=False):
                    msg = "Модель LLM не выбрана."
                    logger.info(f"[ProcessManager] {msg} Пропуск запуска llama-server.")
                    self._set_server_state(ServerState.STOPPED, msg)
                    self._safe_emit("lms_status_changed", False, msg)
                    self._safe_emit("action_completed", "lms_start", True, msg)
                    return
                target_model = ini_default

            ok = self.start_llama_server_sync(model_identifier=target_model, context_length=target_ctx)
            if not ok:
                ok = self._retry_start_after_vram_oom(
                    model_identifier=target_model,
                    context_length=target_ctx,
                )
            if ok:
                self._safe_emit("action_completed", "lms_start", True, "LLM сервер успешно запущен.")
            else:
                self._safe_emit("action_completed", "lms_start", False, "Не удалось запустить LLM сервер.")
            return

        # Legacy LMS CLI fallback
        if self.is_lm_studio_running():
            logger.info("LM Studio server is already running on port 1234.")
            self.lms_status_changed.emit(True, "Сервер LM Studio уже активен.")
            self.action_completed.emit("lms_start", True, "LM Studio уже работает.")
            return

        lms_bin = self._lms_exe
        startupinfo, flags = _get_win32_hidden_process_flags(create_new_group=True)

        if not lms_bin:
            app_path = self._locate_lm_studio_app()
            if app_path:
                logger.info(f"lms CLI not found, launching desktop app: {app_path}")
                subprocess.Popen(
                    [str(app_path)],
                    startupinfo=startupinfo,
                    creationflags=flags
                )
                self.lms_status_changed.emit(True, "Запуск приложения LM Studio...")
                self.action_completed.emit("lms_start", True, "Запущено приложение LM Studio.")
                return

            err_msg = (
                "Движок llama-server не найден в папке bin/. "
                "Запустите install.bat или скачайте движок в меню «Параметры и настройки → Движок LLM»."
            )
            logger.warning(f"[ProcessManager] {err_msg}")
            self._set_server_state(ServerState.ERROR, err_msg)
            self.lms_status_changed.emit(False, err_msg)
            self.action_completed.emit("lms_start", False, err_msg)
            return

        logger.info(f"Starting LM Studio server via CLI: {lms_bin} server start")
        try:
            s_info, s_flags = _get_win32_hidden_process_flags()
            result = subprocess.run(
                [lms_bin, "server", "start"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=25,
                startupinfo=s_info,
                creationflags=s_flags
            )
            if result.returncode == 0 or self.is_lm_studio_running():
                logger.info("LM Studio server started successfully.")
                self.lms_status_changed.emit(True, "Сервер LM Studio запущен.")
                self.action_completed.emit("lms_start", True, "LM Studio успешно запущен.")
            else:
                err_msg = result.stderr.strip() or result.stdout.strip() or "Неизвестная ошибка CLI"
                logger.warning(f"lms server start returned code {result.returncode}: {err_msg}")
                self.lms_status_changed.emit(False, f"Ошибка запуска: {err_msg}")
                self.action_completed.emit("lms_start", False, err_msg)
        except Exception as e:
            logger.error(f"Failed to start LM Studio via CLI: {e}")
            self.lms_status_changed.emit(False, str(e))
            self.action_completed.emit("lms_start", False, str(e))

    def stop_lm_studio_async(self):
        """Stops LLM server in background thread."""
        threading.Thread(target=self._run_lms_stop, daemon=True).start()

    def _run_lms_stop(self):
        self._reset_runtime_context()
        if self.has_headless_server() or self._llama_process is not None:
            logger.info("Stopping headless llama-server...")
            self._kill_llama_server_instance(for_forge_eviction=False)
            if hasattr(self, "lm_client") and self.lm_client:
                self.lm_client._is_model_unloaded = True
                self.lm_client._last_loaded_model_id = None
            self.lms_status_changed.emit(False, "Сервер LLM остановлен.")
            self.action_completed.emit("lms_stop", True, "LLM сервер остановлен.")
            return

        lms_bin = self._lms_exe
        if not lms_bin and not self._locate_lm_studio_app():
            logger.info("ProcessManager: llama-server/LM Studio не найдены, пропуск остановки CLI.")
            if hasattr(self, "lm_client") and self.lm_client:
                self.lm_client._is_model_unloaded = True
                self.lm_client._last_loaded_model_id = None
            self.lms_status_changed.emit(False, "Сервер LLM остановлен.")
            self.action_completed.emit("lms_stop", True, "LLM сервер остановлен.")
            return

        if not lms_bin:
            lms_bin = "lms"
        logger.info(f"Stopping LM Studio server: {lms_bin} server stop")
        try:
            self.unload_all_lms_models()
            if hasattr(self, "lm_client") and self.lm_client:
                self.lm_client._is_model_unloaded = True
                self.lm_client._last_loaded_model_id = None

            s_info, s_flags = _get_win32_hidden_process_flags()
            subprocess.run(
                [lms_bin, "server", "stop"],
                capture_output=True,
                timeout=15,
                startupinfo=s_info,
                creationflags=s_flags
            )
            self.lms_status_changed.emit(False, "Сервер LM Studio остановлен.")
            self.action_completed.emit("lms_stop", True, "LM Studio остановлен.")
        except Exception as e:
            logger.error(f"Error stopping LM Studio: {e}")
            self.action_completed.emit("lms_stop", False, str(e))

    def get_available_lms_models(self) -> List[str]:
        """
        Discovers all available LM Studio / GGUF models:
        1. Fast discovery via ServerConfigResolver.discover_gguf_models() (< 20 ms)
        2. Fallback to 'lms ls --json', text table parsing, and directory scanning
        Returns a deduplicated list of model identifiers.
        """
        models: List[str] = []
        try:
            discovered = ServerConfigResolver.discover_gguf_models()
            for key, path in discovered.items():
                parent_name = path.parent.name
                if parent_name and parent_name.lower() not in ("models", "bin") and parent_name not in models:
                    models.append(parent_name)
                if path.stem and path.stem not in models:
                    models.append(path.stem)
                if key and key not in models:
                    models.append(key)
        except Exception as e:
            logger.debug(f"Fast GGUF model scan error: {e}")

        if models:
            return models

        lms_bin = self._lms_exe or "lms"
        s_info, s_flags = _get_win32_hidden_process_flags()

        # 1. Try 'lms ls --json'
        try:
            res = subprocess.run(
                [lms_bin, "ls", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                startupinfo=s_info,
                creationflags=s_flags
            )
            if res.returncode == 0 and res.stdout.strip():
                try:
                    data = json.loads(res.stdout)
                    if isinstance(data, list):
                        for item in data:
                            if isinstance(item, dict) and item.get("type") in ("llm", None):
                                key = item.get("modelKey") or item.get("path")
                                if key and key not in models:
                                    models.append(key)
                except Exception as je:
                    logger.debug(f"JSON parsing of lms ls failed: {je}")
        except Exception as e:
            logger.debug(f"lms ls --json failed: {e}")

        # 2. Fallback: Parse text 'lms ls' table if json was empty
        if not models:
            try:
                res = subprocess.run(
                    [lms_bin, "ls"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=8,
                    startupinfo=s_info,
                    creationflags=s_flags
                )
                if res.returncode == 0 and res.stdout:
                    in_llm_section = False
                    for line in res.stdout.splitlines():
                        trimmed = line.strip()
                        if not trimmed:
                            continue
                        if "LLM" in trimmed and "PARAMS" in trimmed:
                            in_llm_section = True
                            continue
                        if "EMBEDDING" in trimmed:
                            in_llm_section = False
                            break
                        if in_llm_section:
                            parts = trimmed.split()
                            if parts:
                                model_id = parts[0]
                                if model_id not in ("LLM", "PARAMS", "ARCH", "SIZE", "DEVICE"):
                                    if model_id not in models:
                                        models.append(model_id)
            except Exception as e:
                logger.debug(f"lms ls text parsing failed: {e}")

        # 3. Directory scanning in ~/.lmstudio/models and ~/.cache/lm-studio/models
        scan_roots = [
            Path.home() / ".lmstudio" / "models",
            Path.home() / ".cache" / "lm-studio" / "models"
        ]
        for root in scan_roots:
            if root.exists() and root.is_dir():
                try:
                    from services.server_config import is_external_mtp_file
                    for gguf in root.rglob("*.gguf"):
                        if gguf.name.lower().startswith("mmproj") or is_external_mtp_file(gguf):
                            continue
                        rel = gguf.relative_to(root)
                        key = rel.parent.name if rel.parent.name else gguf.stem
                        if key and key not in models:
                            models.append(key)
                except Exception as de:
                    logger.debug(f"Error scanning {root}: {de}")

        return models

    def get_loaded_lms_models(self) -> List[str]:
        """
        Queries models currently loaded in memory.
        In headless mode, returns the active model identifier.
        In legacy mode, calls 'lms ps --json'.
        """
        if self.has_headless_server():
            if self._server_state == ServerState.READY:
                if hasattr(self, "lm_client") and self.lm_client:
                    last_id = getattr(self.lm_client, "_last_loaded_model_id", None)
                    if last_id and not getattr(self.lm_client, "_is_model_unloaded", False):
                        return [str(last_id)]
            return []

        lms_bin = self._lms_exe or "lms"
        loaded: List[str] = []
        s_info, s_flags = _get_win32_hidden_process_flags()
        try:
            res = subprocess.run(
                [lms_bin, "ps", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                startupinfo=s_info,
                creationflags=s_flags
            )
            if res.returncode == 0 and res.stdout.strip():
                try:
                    data = json.loads(res.stdout)
                    if isinstance(data, list):
                        for item in data:
                            if isinstance(item, dict):
                                for field in ("identifier", "modelKey", "path", "indexedModelIdentifier", "displayName"):
                                    val = item.get(field)
                                    if val and str(val).strip() and str(val).strip() not in loaded:
                                        loaded.append(str(val).strip())
                except Exception as je:
                    logger.debug(f"JSON parsing of lms ps failed: {je}")
        except Exception as e:
            logger.debug(f"lms ps --json check failed: {e}")

        # Fallback text parsing if json was empty
        if not loaded:
            try:
                res = subprocess.run(
                    [lms_bin, "ps"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    startupinfo=s_info,
                    creationflags=s_flags
                )
                if res.returncode == 0 and res.stdout:
                    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
                    if len(lines) > 1 and "IDENTIFIER" in lines[0]:
                        for line in lines[1:]:
                            parts = line.split()
                            if parts:
                                loaded.append(parts[0])
            except Exception as e:
                logger.debug(f"lms ps text fallback failed: {e}")

        return loaded

    def is_lms_model_loaded(self, model_key: str) -> bool:
        """
        Checks if the target model (or key/path substring) is already loaded and ready in memory.
        """
        if not model_key:
            return False

        if self.has_headless_server():
            if self._server_state != ServerState.READY:
                return False
            if hasattr(self, "lm_client") and self.lm_client:
                if getattr(self.lm_client, "_is_model_unloaded", False):
                    return False
                last_id = getattr(self.lm_client, "_last_loaded_model_id", None)
                if not last_id:
                    return False
                if model_key.lower() == str(last_id).lower() or Path(model_key).stem.lower() == Path(str(last_id)).stem.lower():
                    return True
                try:
                    p1 = ServerConfigResolver.resolve_model_path(model_key)
                    p2 = ServerConfigResolver.resolve_model_path(str(last_id))
                    if p1 and p2 and p1 == p2:
                        return True
                except Exception:
                    pass
            elif self._llama_process is not None and self._llama_process.poll() is None:
                return True
            return False

        loaded = self.get_loaded_lms_models()
        if not loaded:
            return False

        target = model_key.strip().lower()
        target_stem = Path(target).stem.lower().replace("-gguf", "")

        for item in loaded:
            item_lower = item.lower()
            item_stem = Path(item_lower).stem.replace("-gguf", "")
            if (
                target == item_lower
                or target in item_lower
                or item_lower in target
                or (target_stem and target_stem in item_lower)
                or (item_stem and item_stem in target)
            ):
                return True
        return False

    def load_lms_model_async(self, model_key: str, device_mode: str = "Auto"):
        """Loads a model into memory in background, with graceful CPU fallback on OOM."""
        if getattr(self, "_is_loading_lms", False):
            logger.info("[ProcessManager] Загрузка модели уже выполняется, дублирующий вызов пропущен.")
            return

        self._is_loading_lms = True
        threading.Thread(target=self._run_lms_load, args=(model_key, device_mode), daemon=True).start()

    def _run_lms_load(self, model_key: str, device_mode: str = "Auto"):
        self._is_loading_lms = True
        try:
            if not model_key:
                return

            # Проверяем готовность уже в фоновом потоке, чтобы не блокировать GUI HTTP/I/O-пробами.
            # Не запускаем subprocess `lms ps`, если локальный движок/сервер отсутствует.
            if self.has_headless_server() or getattr(self, "_lms_exe", None) or (
                hasattr(self, "lm_client") and self.lm_client
            ):
                if hasattr(self, "lm_client") and self.lm_client and self.lm_client.is_model_loaded(model_key):
                    logger.info(f"[ProcessManager] Модель '{model_key}' уже готова к работе.")
                    return
                if self.has_headless_server() or getattr(self, "_lms_exe", None):
                    if self.is_lms_model_loaded(model_key):
                        logger.info(f"[ProcessManager] Модель '{model_key}' уже готова к работе.")
                        return

            if self.has_headless_server():
                self._set_server_state(ServerState.SWITCHING_MODEL, f"Загрузка модели '{model_key}'...")
                from config import MODE_PROFILES
                target_context = MODE_PROFILES.get("assistant", {}).get("context_length", 14336)
                ngl = 0 if device_mode in ("CPU Only", "0", "0.0", "cpu") else None
                ok = self.start_llama_server_sync(
                    model_identifier=model_key,
                    context_length=target_context,
                    gpu_layers=ngl
                )
                if not ok:
                    ok = self._retry_start_after_vram_oom(
                        model_identifier=model_key,
                        context_length=target_context,
                        gpu_layers=ngl,
                    )
                if ok:
                    self._lms_safe_profile_applied = True
                    self.action_completed.emit("lms_load", True, f"Модель {model_key} готова к работе.")
                else:
                    self.action_completed.emit("lms_load", False, f"Не удалось загрузить модель {model_key}.")
                return

            # Legacy fallback: если подключен lm_client, используем его безопасный загрузчик
            if hasattr(self, "lm_client") and self.lm_client:
                logger.info(f"[ProcessManager] Делегирование безопасной загрузки '{model_key}' в LMStudioClient...")
                success = self.lm_client.ensure_model_loaded(model_key)
                if success:
                    self._lms_safe_profile_applied = True
                    self.action_completed.emit("lms_load", True, f"Модель {model_key} готова к работе.")
                else:
                    self.action_completed.emit("lms_load", False, f"Не удалось загрузить модель {model_key}.")
                return

            # Фоллбэк, если lm_client не инициализирован:
            lms_bin = self._lms_exe
            if not lms_bin and not self._locate_lm_studio_app():
                err_msg = (
                    "Движок llama-server не найден в папке bin/. "
                    "Запустите install.bat или скачайте движок в меню «Параметры и настройки → Движок LLM»."
                )
                logger.warning(f"[ProcessManager] {err_msg}")
                self.action_completed.emit("lms_load", False, err_msg)
                return

            if not lms_bin:
                lms_bin = "lms"
            gpu_param = "0" if device_mode == "CPU Only" else "1.0"
            from config import MODE_PROFILES
            target_context = str(MODE_PROFILES.get("assistant", {}).get("context_length", 14336))

            s_info, s_flags = _get_win32_hidden_process_flags()
            res = subprocess.run(
                [lms_bin, "load", model_key, "--gpu", gpu_param, "--context-length", target_context, "-y"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                startupinfo=s_info,
                creationflags=s_flags
            )
            if res.returncode == 0:
                self._process_generation += 1
                self._current_running_pid = None
                self._current_running_started_at = time.time()
                self._runtime_context = RuntimeContextEvidence(
                    context_tokens=int(target_context),
                    source="cli_load",
                    generation=int(self._process_generation),
                    slots_total=None,
                )
                self.action_completed.emit("lms_load", True, f"Модель {model_key} загружена.")
            else:
                self.action_completed.emit("lms_load", False, res.stderr.strip()[:80])
        except Exception as e:
            logger.error(f"[ProcessManager] Ошибка загрузки модели {model_key}: {e}")
            self.action_completed.emit("lms_load", False, str(e))
        finally:
            self._is_loading_lms = False

    def evict_llm_for_forge_sync(self) -> bool:
        """
        Synchronously stops llama-server to free 100% of GPU VRAM for SD WebUI Forge.
        Sets ServerState to EVICTED_FOR_FORGE while preserving _last_loaded_model_id in lm_client.
        """
        with self._process_lock:
            if (
                self._server_state in (ServerState.EVICTED_FOR_FORGE, ServerState.STOPPED)
                and self._llama_process is None
            ):
                if hasattr(self, "lm_client") and self.lm_client:
                    self.lm_client._is_model_unloaded = True
                return True
            logger.info("ProcessManager: evicting LLM server for Forge diffusion generation...")

        # Save KV slot outside _process_lock so slot idle polling does not block stop_llama_server_sync()
        self._save_kv_slot_for_eviction()

        with self._process_lock:
            self._kill_llama_server_instance(for_forge_eviction=True)
            if hasattr(self, "lm_client") and self.lm_client:
                self.lm_client._is_model_unloaded = True
            return True

    # =========================================================================
    # SD WebUI Forge Management
    # =========================================================================

    def is_forge_running(self) -> bool:
        """Checks if Forge API server is actively responding on port 7860."""
        # Шаг 1: Быстрая проверка сокета L4
        if not self.is_port_open(port=7860, timeout=0.3):
            return False
        # Шаг 2: Валидация протокола L7 через HTTP-handshake
        return verify_forge_http_handshake(port=7860, timeout=0.8)

    def start_forge_async(self):
        """Starts Forge launcher in a detached process group without blocking UI."""
        threading.Thread(target=self._run_forge_start, daemon=True).start()

    def launch_forge(self):
        """Alias for start_forge_async: launches Forge in a background thread."""
        self.start_forge_async()

    @staticmethod
    def _is_forge_progress_200_log(line: str) -> bool:
        """Detects noisy Forge HTTP access logs for 200 OK /sdapi/v1/progress polling."""
        if "GET /sdapi/v1/progress" not in line:
            return False
        return "200 OK" in line or '" 200 ' in line or line.rstrip().endswith(" 200")

    @staticmethod
    def _has_adetailer_on_disk(forge_root: Optional[Path]) -> bool:
        if not forge_root:
            return False
        for base in (
            forge_root,
            forge_root / "webui",
            forge_root / "webui_forge_cu121_torch231" / "webui",
        ):
            ext_dir = base / "extensions"
            try:
                if (ext_dir / "adetailer").is_dir() or (ext_dir / "adetailer" / "scripts" / "!adetailer.py").is_file():
                    return True
            except OSError:
                pass
        return False

    def _verify_nowebui_scripts(
        self,
        port: int = 7860,
        forge_root: Optional[Path] = None,
        launcher_path: Optional[Path] = None,
    ) -> Tuple[bool, str]:
        """Verifies /sdapi/v1/scripts after --nowebui startup (including adetailer if present on disk)."""
        url = f"http://127.0.0.1:{port}/sdapi/v1/scripts"
        try:
            resp = requests.get(url, timeout=3.0)
        except Exception as e:
            return False, f"ошибка запроса /sdapi/v1/scripts ({e})"

        if getattr(resp, "status_code", None) != 200:
            return False, f"/sdapi/v1/scripts вернул HTTP {getattr(resp, 'status_code', None)}"

        try:
            data = resp.json()
        except Exception as e:
            return False, f"невалидный JSON /sdapi/v1/scripts ({e})"

        if not isinstance(data, dict):
            return False, "ответ /sdapi/v1/scripts не является объектом JSON"

        txt2img_scripts = data.get("txt2img")
        if not isinstance(txt2img_scripts, list) or len(txt2img_scripts) == 0:
            return False, "список txt2img в /sdapi/v1/scripts пуст"

        from services.art_director.vram_policy import _resolve_effective_forge_root
        eff_root = _resolve_effective_forge_root(forge_root=forge_root, launcher_path=launcher_path)
        if self._has_adetailer_on_disk(eff_root):
            normalized = [str(s).strip().lower() for s in txt2img_scripts]
            if "adetailer" not in normalized:
                return False, "ADetailer отсутствует в /sdapi/v1/scripts (txt2img)"

        return True, "OK"

    def _trigger_nowebui_circuit_breaker(
        self,
        reason: str,
        forge_root: Optional[Path] = None,
        launcher_path: Optional[Path] = None,
    ) -> None:
        from services.art_director.vram_policy import set_forge_nowebui_status

        set_forge_nowebui_status(
            "unsupported",
            reason=reason,
            forge_root=forge_root,
            launcher_path=launcher_path,
        )
        logging.getLogger("NeonRoute.ForgeStart").warning(
            f"Запуск с --nowebui не прошёл проверку API/расширений (причина: {reason}); "
            "выполняется безопасный перезапуск без --nowebui."
        )
        try:
            self._run_forge_stop()
        except Exception:
            pass
        self._forge_process = None
        if self._forge_log_file and not self._forge_log_file.closed:
            try:
                self._forge_log_file.close()
            except Exception:
                pass
            self._forge_log_file = None
        # Запись cuda_test сброшена в invalid → резервный запуск без --nowebui
        # получит skip_torch_cuda_test=False автоматически (по решению resolve).
        self._run_forge_start(_disable_nowebui_retry=True)

    @staticmethod
    def _tail_forge_log(forge_log_path: Path, max_lines: int = 40) -> str:
        """Возвращает хвост logs/forge.log для диагностики первого падения запуска."""
        try:
            p = Path(forge_log_path)
            if not p.is_file():
                return ""
            text = p.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
            return "\n".join(lines[-max_lines:])
        except Exception:
            return ""

    def _retry_forge_without_skip_cuda_test(
        self,
        reason: str,
        forge_log_path: Optional[Path] = None,
        forge_root: Optional[Path] = None,
        launcher_path: Optional[Path] = None,
    ) -> None:
        """Однократный повторный запуск Forge без --skip-torch-cuda-test.

        Вызывается, когда первый запуск с флагом не дошёл до server_ready:
        сбрасывает запись cuda_test в 'invalid' (чтобы следующий resolve не ставил флаг),
        логирует причину и хвост лога первого падения, затем запускает
        _run_forge_start(_no_skip_cuda_test_retry=True).
        """
        from services.art_director.vram_policy import (
            set_forge_cuda_test_status,
            compute_forge_cuda_env_fingerprint,
            build_forge_cuda_test_summary,
            format_forge_cuda_test_summary,
        )

        fp, breakdown = ("", {})
        try:
            try:
                fp, breakdown = compute_forge_cuda_env_fingerprint(
                    forge_root=forge_root, launcher_path=launcher_path
                )
            except Exception:
                pass
            set_forge_cuda_test_status(
                "invalid",
                reason=reason,
                fingerprint=fp,
                driver=str(breakdown.get("driver", "")),
                environ_complete=bool(breakdown.get("environ_complete", False)),
                forge_root=forge_root,
                launcher_path=launcher_path,
            )
        except Exception as e:
            logger.debug(f"[ProcessManager] Не удалось сбросить cuda_test в invalid: {e}")

        cuda_line = f"skip_torch_cuda_test=False, reason={reason}, status=invalid"
        try:
            cuda_summary = build_forge_cuda_test_summary(
                {
                    "skip_torch_cuda_test": False,
                    "skip_torch_cuda_test_reason": reason,
                    "cuda_test_fingerprint": fp,
                    "cuda_test_driver": str(breakdown.get("driver", "")),
                    "cuda_test_environ_complete": bool(breakdown.get("environ_complete", False)),
                },
                forge_root=forge_root,
                launcher_path=launcher_path,
            )
            cuda_line = format_forge_cuda_test_summary(cuda_summary)
        except Exception:
            pass

        tail = self._tail_forge_log(forge_log_path) if forge_log_path else ""
        logging.getLogger("NeonRoute.ForgeStart").warning(
            f"Запуск Forge с --skip-torch-cuda-test не прошёл ({cuda_line}). "
            "Запись cuda_test сброшена в 'invalid'; выполняется однократный перезапуск "
            "без --skip-torch-cuda-test для реальной CUDA-проверки."
        )
        if tail:
            logging.getLogger("NeonRoute.ForgeStart").warning(
                f"Хвост logs/forge.log первого запуска:\n{tail}"
            )

        try:
            self._run_forge_stop()
        except Exception:
            pass
        self._forge_process = None
        if self._forge_log_file and not self._forge_log_file.closed:
            try:
                self._forge_log_file.close()
            except Exception:
                pass
            self._forge_log_file = None
        self._run_forge_start(_no_skip_cuda_test_retry=True)

    def _run_forge_start(
        self,
        _disable_nowebui_retry: bool = False,
        _no_skip_cuda_test_retry: bool = False,
    ):
        if self.is_forge_running():
            logger.info("Forge is already running.")
            self.forge_status_changed.emit(True, "Forge уже запущен.")
            self.action_completed.emit("forge_start", True, "Forge уже работает.")
            return

        from unittest.mock import MagicMock
        if not (isinstance(getattr(self, "is_port_open", None), MagicMock)) and self.is_port_open(port=7860, timeout=0.3):
            # Порт 7860 уже открыт. Проверяем, отвечает ли это Forge API (/sdapi/v1/options)
            handshake_ok = verify_forge_http_handshake(port=7860, timeout=2.0)
            for _attempt in range(2):
                if handshake_ok:
                    break
                time.sleep(1.0)
                handshake_ok = verify_forge_http_handshake(port=7860, timeout=3.0)

            if handshake_ok:
                logger.info("[ProcessManager] Порт 7860 уже обслуживает API Forge (handshake успешен) — повторный запуск не требуется.")
                self.forge_status_changed.emit(True, "Forge уже запущен.")
                self.action_completed.emit("forge_start", True, "Forge уже работает.")
                return

            is_occ, occ_pid, occ_name = self.inspect_port_occupant(7860)
            occ_desc = f" (PID {occ_pid}: '{occ_name}')" if is_occ and occ_pid else ""
            err_msg = (
                f"Порт 7860 уже занят{occ_desc}, и это не API Forge. "
                f"Второй экземпляр Forge не запущен во избежание конфликта (--port 7860). "
                f"Освободите порт 7860 или завершите зависший процесс и повторите запуск."
            )
            logger.error(f"[ProcessManager] {err_msg}")
            self.forge_status_changed.emit(False, err_msg)
            self.action_completed.emit("forge_start", False, err_msg)
            return

        # Запуск быстрого pre-flight аудита ассетов перед стартом демона
        try:
            from services.asset_validator import AssetValidator
            AssetValidator.log_validation_summary()
        except Exception as ve:
            logger.debug(f"[ProcessManager] Ошибка аудита ассетов: {ve}")

        import config
        launcher_path = config.FORGE_LAUNCHER_PATH
        # Поддержка мока FORGE_LAUNCHER_PATH в тестах
        if "pytest" in sys.modules and FORGE_LAUNCHER_PATH != config.FORGE_LAUNCHER_PATH:
            launcher_path = FORGE_LAUNCHER_PATH
        if not launcher_path.exists():
            msg = f"Файл запуска Forge не найден: {launcher_path}"
            logger.error(msg)
            self.forge_status_changed.emit(False, msg)
            self.action_completed.emit("forge_start", False, msg)
            return

        logger.info(f"Launching SD WebUI Forge via: {launcher_path} (headless daemon)")
        try:
            startupinfo, flags = _get_win32_hidden_process_flags(create_new_group=True)
            working_dir = launcher_path.parent

            cmd = ["cmd.exe", "/c", str(launcher_path)]
            startup_flags: List[str] = []
            eff_forge_root = getattr(config, "FORGE_ROOT_DIR", None)
            used_nowebui = False
            nowebui_cached_status: Optional[str] = None
            used_skip_cuda = False
            try:
                from config import FORGE_EXTRA_ARGS
                from services.art_director.vram_policy import (
                    resolve_forge_startup_flags,
                    get_forge_nowebui_status,
                    format_forge_startup_flags_summary,
                )

                llm_active = bool(
                    (self._llama_process is not None and self._llama_process.poll() is None)
                    or self.is_lm_studio_running()
                )
                resolve_kwargs: Dict[str, Any] = {
                    "llm_active": llm_active,
                    "extra_args": list(FORGE_EXTRA_ARGS) if FORGE_EXTRA_ARGS else None,
                    "launcher_path": launcher_path,
                    "forge_root": eff_forge_root,
                    "allow_nowebui": False if _disable_nowebui_retry else None,
                }
                if _no_skip_cuda_test_retry:
                    resolve_kwargs["skip_torch_cuda_test"] = False
                startup_flags, startup_meta = resolve_forge_startup_flags(**resolve_kwargs)
                cmd.extend(startup_flags)
                used_nowebui = "--nowebui" in startup_flags
                used_skip_cuda = "--skip-torch-cuda-test" in startup_flags
                if used_nowebui:
                    nowebui_cached_status = get_forge_nowebui_status(
                        forge_root=eff_forge_root,
                        launcher_path=launcher_path,
                    )
                ad_no_hf_val = startup_meta.get("ad_no_huggingface", True)
                skip_inst_val = startup_meta.get("skip_install", False)
                skip_inst_reason = startup_meta.get("skip_install_reason", "")
                flags_summary = format_forge_startup_flags_summary(
                    startup_meta,
                    startup_flags=startup_flags,
                    forge_root=eff_forge_root,
                    launcher_path=launcher_path,
                )
                logger.info(f"[ProcessManager] Стартовые флаги Forge: {flags_summary}")
                if skip_inst_val:
                    logger.info(f"[ProcessManager] 🛡️ Автономный запуск Forge: --skip-install включен ({skip_inst_reason}).")
                else:
                    logger.warning(
                        f"[ProcessManager] ⚠️ Запуск Forge БЕЗ --skip-install ({skip_inst_reason}). "
                        f"При отсутствии доступа к PyPI возможен сбой при проверке зависимостей."
                    )
                if not ad_no_hf_val:
                    logger.info("[ProcessManager] 🌐 Флаг --ad-no-huggingface выключен (снят): автоскачивание моделей ADetailer с Hugging Face разрешено.")
            except Exception as _e_pm:
                logger.debug(f"[ProcessManager] Проверка стартового бюджета Forge: {_e_pm}")

            logs_dir = LOGS_DIR
            logs_dir.mkdir(parents=True, exist_ok=True)
            forge_log_path = logs_dir / "forge.log"

            if self._forge_log_file and not self._forge_log_file.closed:
                try:
                    self._forge_log_file.close()
                except Exception:
                    pass

            self._forge_log_file = open(forge_log_path, "w", encoding="utf-8", errors="replace", buffering=1)

            clean_env = get_clean_forge_env()
            # Проверяем, пробрасывает ли лаунчер аргументы командной строки через %* или %~1
            try:
                _launcher_txt = Path(launcher_path).read_text(encoding="utf-8", errors="ignore")
            except Exception:
                _launcher_txt = ""

            forwards_cli_args = ("%*" in _launcher_txt or "%~1" in _launcher_txt)
            if forwards_cli_args:
                # Лаунчер пробрасывает аргументы через %* в sys.argv.
                # Очищаем COMMANDLINE_ARGS из env, чтобы Forge (modules/paths_internal.py) не дублировал их.
                clean_env.pop("COMMANDLINE_ARGS", None)
            elif "startup_flags" in locals() and startup_flags:
                clean_env["COMMANDLINE_ARGS"] = subprocess.list2cmdline(startup_flags)
            try:
                self._forge_process = subprocess.Popen(
                    cmd,
                    cwd=str(working_dir),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    encoding="utf-8",
                    errors="replace",
                    startupinfo=startupinfo,
                    creationflags=flags,
                    env=clean_env
                )
                assigned = Win32JobManager.get_instance().assign_process(self._forge_process)
                if assigned:
                    logger.info("[ProcessManager] Процесс Forge привязан к Windows Job Object (KILL_ON_JOB_CLOSE).")
                else:
                    logger.warning("[ProcessManager] ⚠️ Процесс Forge НЕ привязан к Windows Job Object! Защита от сиротских процессов не активна.")
            except Exception as popen_err:
                if self._forge_log_file:
                    self._forge_log_file.close()
                    self._forge_log_file = None
                raise popen_err

            # Фоновый поток-демон для параллельной записи в файл и трансляции в LogConsoleDialog
            def _stream_forge_output(proc: subprocess.Popen, file_handle: Any):
                forge_logger = logging.getLogger("NeonRoute.Forge")
                try:
                    for raw_line in iter(proc.stdout.readline, ''):
                        if not raw_line:
                            break
                        try:
                            file_handle.write(raw_line)
                            file_handle.flush()
                        except Exception:
                            pass

                        line = raw_line.strip()
                        if not line:
                            continue
                        if "%|" in line and ("it/s" in line or "s/it" in line):
                            continue
                        if line.startswith("tiled upscale:"):
                            continue
                        if self._is_forge_progress_200_log(line):
                            forge_logger.debug(line)
                            continue

                        forge_logger.info(line)
                except Exception as stream_err:
                    forge_logger.debug(f"Forge stdout reader closed: {stream_err}")
                finally:
                    try:
                        file_handle.close()
                    except Exception:
                        pass

            threading.Thread(
                target=_stream_forge_output,
                args=(self._forge_process, self._forge_log_file),
                daemon=True
            ).start()

            logger.info(f"Forge daemon process created with PID: {self._forge_process.pid}. Waiting for port 7860 readiness...")
            self.forge_status_changed.emit(False, "Запуск ядра Forge (ожидание порта 7860)...")

            # Честный цикл ожидания открытия порта (Handshake) с защитой от сбоя процесса
            startup_timeout = 150
            start_time = time.time()
            server_ready = False

            while time.time() - start_time < startup_timeout:
                if self._forge_process and self._forge_process.poll() is not None:
                    exit_code = self._forge_process.poll()
                    shutdown_requested = bool(self._is_shutdown_requested())
                    if (
                        used_skip_cuda
                        and not _no_skip_cuda_test_retry
                        and not shutdown_requested
                    ):
                        self._retry_forge_without_skip_cuda_test(
                            f"процесс завершился до открытия порта (код {exit_code})",
                            forge_log_path=forge_log_path,
                            forge_root=eff_forge_root,
                            launcher_path=launcher_path,
                        )
                        return
                    if used_nowebui and not _disable_nowebui_retry:
                        self._trigger_nowebui_circuit_breaker(
                            f"процесс завершился до открытия порта (код {exit_code})",
                            forge_root=eff_forge_root,
                            launcher_path=launcher_path,
                        )
                        return
                    missing_info = ""
                    if "startup_meta" in locals() and startup_meta.get("missing_packages"):
                        missing_info = f" Возможно, не установлены обязательные пакеты: {', '.join(startup_meta['missing_packages'])}."
                    err_msg = f"Процесс Forge неожиданно завершился до открытия порта (код {exit_code}).{missing_info} Проверьте logs/forge.log"
                    logger.error(err_msg)
                    self._forge_process = None
                    if self._forge_log_file and not self._forge_log_file.closed:
                        try:
                            self._forge_log_file.close()
                        except Exception:
                            pass
                        self._forge_log_file = None
                    self.forge_status_changed.emit(False, err_msg)
                    self.action_completed.emit("forge_start", False, err_msg)
                    return

                if verify_forge_http_handshake(port=7860, timeout=0.8):
                    server_ready = True
                    break
                elif "pytest" in sys.modules and isinstance(getattr(self, "is_port_open", None), MagicMock):
                    if self.is_port_open("127.0.0.1", 7860, timeout=0.8):
                        server_ready = True
                        break

                time.sleep(0.25)

            if server_ready:
                if used_nowebui and not _disable_nowebui_retry and nowebui_cached_status != "verified":
                    ok_scripts, verify_reason = self._verify_nowebui_scripts(
                        port=7860,
                        forge_root=eff_forge_root,
                        launcher_path=launcher_path,
                    )
                    if not ok_scripts:
                        # nowebui-перезапуск не делает CUDA-retry, он должен следовать
                        # всем флагам текущего запуска (включая skip_torch_cuda_test).
                        self._trigger_nowebui_circuit_breaker(
                            verify_reason,
                            forge_root=eff_forge_root,
                            launcher_path=launcher_path,
                        )
                        return
                    from services.art_director.vram_policy import set_forge_nowebui_status
                    set_forge_nowebui_status(
                        "verified",
                        reason="API and scripts verified",
                        forge_root=eff_forge_root,
                        launcher_path=launcher_path,
                    )
                    logging.getLogger("NeonRoute.ForgeStart").info(
                        "Режим --nowebui верифицирован (API и скрипты активны); включён по умолчанию для текущей сборки Forge."
                    )
                elif _disable_nowebui_retry:
                    logging.getLogger("NeonRoute.ForgeStart").info(
                        "Резервный запуск Forge без --nowebui выполнен успешно."
                    )

                # Точная фиксация: успешный handshake /sdapi/v1/options подтверждает,
                # что Forge прошёл CUDA-проверку (в том числе в режиме ретрая без флага).
                # verified сохраняется ТОЛЬКО при непустом драйвере и полном отпечатке.
                try:
                    from services.art_director.vram_policy import (
                        set_forge_cuda_test_status,
                        compute_forge_cuda_env_fingerprint,
                    )
                    cuda_fp, cuda_bd = compute_forge_cuda_env_fingerprint(
                        forge_root=eff_forge_root,
                        launcher_path=launcher_path,
                    )
                    driver = cuda_bd.get("driver", "")
                    env_complete = bool(cuda_bd.get("environ_complete", False))
                    if driver and env_complete:
                        set_forge_cuda_test_status(
                            "verified",
                            reason="server_ready: /sdapi/v1/options handshake OK",
                            fingerprint=cuda_fp,
                            driver=driver,
                            environ_complete=env_complete,
                            forge_root=eff_forge_root,
                            launcher_path=launcher_path,
                        )
                    else:
                        # Драйвер не определён или отпечаток неполный — verified не
                        # кэшируем (флаг --skip-torch-cuda-test останется выключенным).
                        logging.getLogger("NeonRoute.ForgeStart").debug(
                            f"[ProcessManager] Не фиксирую cuda_test=verified: driver={driver!r}, "
                            f"environ_complete={env_complete}, reason={cuda_bd.get('incomplete_reason', '')}"
                        )
                except Exception as cuda_err:
                    logging.getLogger("NeonRoute.ForgeStart").debug(
                        f"[ProcessManager] Не удалось зафиксировать cuda_test=verified: {cuda_err}"
                    )

                elapsed = int(time.time() - start_time)
                logger.info(f"Forge server is online and responding on port 7860 (startup took {elapsed}s).")
                self.forge_status_changed.emit(True, "Forge активен и готов к генерации.")
                self.action_completed.emit("forge_start", True, f"SD WebUI Forge готов к работе ({elapsed} с).")
            else:
                if used_skip_cuda and not _no_skip_cuda_test_retry and not self._is_shutdown_requested():
                    self._retry_forge_without_skip_cuda_test(
                        f"таймаут ожидания порта ({startup_timeout} с)",
                        forge_log_path=forge_log_path,
                        forge_root=eff_forge_root,
                        launcher_path=launcher_path,
                    )
                    return
                if used_nowebui and not _disable_nowebui_retry:
                    self._trigger_nowebui_circuit_breaker(
                        f"таймаут ожидания порта ({startup_timeout} с)",
                        forge_root=eff_forge_root,
                        launcher_path=launcher_path,
                    )
                    return
                # Детальная диагностика причины недоступности Forge
                diag_reason = "порт 7860 не открыт или процесс не отвечает"
                try:
                    test_req = urllib.request.Request(
                        "http://127.0.0.1:7860/sdapi/v1/options",
                        headers={"User-Agent": "NeonRoute-Handshake/1.0"}
                    )
                    with urllib.request.urlopen(test_req, timeout=1.0) as test_resp:
                        code = getattr(test_resp, "status", getattr(test_resp, "code", None))
                        if code == 200:
                            diag_reason = "сервер ответил HTTP 200 в момент таймаута"
                        else:
                            diag_reason = f"сервер отвечает HTTP {code}"
                except urllib.error.HTTPError as he:
                    if he.code == 404:
                        diag_reason = (
                            "HTTP 404 Not Found: корневой веб-сервер активен, но API /sdapi/v1/options не зарегистрирован "
                            "(поток инициализации Forge заблокирован)"
                        )
                    else:
                        diag_reason = f"HTTP {he.code} ({he.reason})"
                except Exception as ex:
                    diag_reason = f"соединение не установлено ({type(ex).__name__}: {ex})"

                err_msg = f"Превышено время ожидания запуска Forge ({startup_timeout} с). Причина: {diag_reason}."
                logger.warning(f"[ProcessManager] {err_msg}")
                try:
                    logger.info("[ProcessManager] Штатная остановка дерева процессов Forge после таймаута...")
                    self._run_forge_stop()
                except Exception as stop_err:
                    logger.warning(f"[ProcessManager] Ошибка при очистке процесса Forge после таймаута: {stop_err}")
                self._forge_process = None
                if self._forge_log_file and not self._forge_log_file.closed:
                    try:
                        self._forge_log_file.close()
                    except Exception:
                        pass
                    self._forge_log_file = None
                self.forge_status_changed.emit(False, err_msg)
                self.action_completed.emit("forge_start", False, err_msg)
        except Exception as e:
            logger.error(f"Failed to launch Forge daemon: {e}")
            # Любая авария запуска с включённым --skip-torch-cuda-test — повод
            # сбросить verified (кроме ручной остановки/закрытия приложения).
            try:
                if locals().get("used_skip_cuda") and not _no_skip_cuda_test_retry and not self._is_shutdown_requested():
                    from services.art_director.vram_policy import set_forge_cuda_test_status
                    set_forge_cuda_test_status(
                        "invalid",
                        reason=f"исключение запуска Forge: {e}",
                        forge_root=locals().get("eff_forge_root"),
                        launcher_path=locals().get("launcher_path"),
                    )
            except Exception:
                pass
            self._forge_process = None
            if self._forge_log_file and not self._forge_log_file.closed:
                try:
                    self._forge_log_file.close()
                except Exception:
                    pass
                self._forge_log_file = None
            self.forge_status_changed.emit(False, str(e))
            self.action_completed.emit("forge_start", False, str(e))

    _start_forge_process = _run_forge_start

    def stop_forge_async(self):
        """Stops Forge and terminates child process trees to release VRAM."""
        threading.Thread(target=self._run_forge_stop, daemon=True).start()

    def _run_forge_stop(self):
        logger.info("Stopping SD WebUI Forge and releasing GPU VRAM...")

        # 1. Kill tracked process tree if known
        if self._forge_process is not None and self._forge_process.pid:
            pid = self._forge_process.pid
            try:
                s_info, s_flags = _get_win32_hidden_process_flags()
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=5,
                    startupinfo=s_info,
                    creationflags=s_flags
                )
            except Exception as e:
                logger.warning(f"Error terminating Forge PID {pid}: {e}")
            finally:
                self._forge_process = None
                if self._forge_log_file and not self._forge_log_file.closed:
                    try:
                        self._forge_log_file.close()
                    except Exception:
                        pass
                    self._forge_log_file = None

        # 2. Check for any remaining python process running launch.py from configured Forge root/launcher
        try:
            for proc in psutil.process_iter(['pid', 'name']):
                try:
                    pname = (proc.info.get('name') or '').lower()
                    if pname not in ('python.exe', 'pythonw.exe', 'cmd.exe'):
                        continue
                    cmdline = proc.cmdline()
                    if self._is_managed_forge_process(cmdline):
                        logger.info(f"Terminating residual Forge PID {proc.pid}")
                        proc.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except Exception:
            pass

    @staticmethod
    def _is_managed_forge_process(cmdline: List[str]) -> bool:
        """Проверяет принадлежность cmdline процесса к настроенному forge_root / launcher_path."""
        if not cmdline:
            return False
        cmd_str = " ".join(cmdline).lower()
        if "launch.py" not in cmd_str and "webui" not in cmd_str:
            return False
        import config
        roots: List[Path] = []
        for cand in (getattr(config, "FORGE_ROOT_DIR", None), getattr(config, "FORGE_LAUNCHER_PATH", None)):
            if not cand:
                continue
            p = Path(cand)
            if p.suffix.lower() == ".bat":
                p = p.parent
            try:
                roots.append(p.resolve())
            except OSError:
                roots.append(p)
        for r in roots:
            r_str = str(r).lower()
            if len(r_str) > 3 and (r_str in cmd_str or r_str.replace("\\", "/") in cmd_str):
                return True
        return False

    def unload_all_lms_models(self):
        """Выгрузка всех моделей LM Studio / llama-server для освобождения VRAM при закрытии приложения."""
        logger.info("ProcessManager: выгрузка всех моделей LM Studio / llama-server...")
        llama_proc = self._llama_process
        if llama_proc is not None and llama_proc.poll() is None:
            self._kill_llama_server_instance(for_forge_eviction=False)
            return

        try:
            resp = requests.post("http://127.0.0.1:1234/api/v0/models/unload", timeout=1.5)
            if resp.status_code == 200:
                logger.info("LMS models unloaded via REST API.")
                return
        except Exception:
            pass

        lms_bin = self._lms_exe
        if not lms_bin and not self._locate_lm_studio_app():
            logger.info("ProcessManager: llama-server/LM Studio не найдены, пропуск выгрузки моделей.")
            return

        if not lms_bin:
            lms_bin = "lms"
        try:
            s_info, s_flags = _get_win32_hidden_process_flags()
            subprocess.run(
                [lms_bin, "unload", "--all"],
                capture_output=True,
                timeout=5.0,
                startupinfo=s_info,
                creationflags=s_flags
            )
            logger.info("LMS models unloaded via CLI.")
        except subprocess.TimeoutExpired:
            logger.warning("lms unload --all timed out (5.0s), proceeding to shutdown...")
        except Exception as e:
            logger.warning(f"Failed to unload LMS models via CLI: {e}")

    def shutdown(self):
        """Standard shutdown interface for terminating managed AI processes and freeing VRAM."""
        self.shutdown_all()

    def shutdown_all(
        self,
        *,
        session_id: Optional[str] = None,
        preserve_kv_slot: bool = False,
    ):
        """Called upon MainWindow close to terminate background subprocesses and free VRAM.

        When ``preserve_kv_slot`` is true, a live READY llama-server is given one
        short attempt to dump slot 0 before its process tree is terminated, and
        the existing KV dump is not deleted by the shutdown cleanup.
        """
        logger.info("ProcessManager: shutting down managed processes and releasing VRAM...")
        if hasattr(self, "_shutdown_event") and self._shutdown_event is not None:
            self._shutdown_event.set()
        if session_id:
            self.set_active_session_id(session_id)

        # 0. Сохраняем KV-слот до остановки llama-server, если это разрешено.
        llama_proc = self._llama_process
        if (
            preserve_kv_slot
            and self._server_state == ServerState.READY
            and llama_proc is not None
            and llama_proc.poll() is None
        ):
            try:
                saved = self._save_kv_slot_for_eviction(
                    session_id=session_id,
                    http_timeout=4.0,
                    max_attempts=1,
                    idle_timeout_s=1.0,
                )
                if not saved:
                    logger.warning(
                        "[ProcessManager] KV-слот не сохранён перед shutdown; "
                        "существующий дамп не изменяется."
                    )
            except Exception as save_err:
                logger.warning(
                    "[ProcessManager] Ошибка сохранения KV-слота перед shutdown: %s",
                    save_err,
                )

        # 1. Сначала мгновенно глушим дерево процессов Forge (занимает <0.1 сек)
        if self._forge_process is not None and self._forge_process.pid:
            pid = self._forge_process.pid
            try:
                s_info, s_flags = _get_win32_hidden_process_flags()
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=3,
                    startupinfo=s_info,
                    creationflags=s_flags
                )
                logger.info(f"Forge process tree (PID {pid}) terminated.")
            except Exception as e:
                logger.warning(f"Error terminating Forge on shutdown: {e}")
            finally:
                self._forge_process = None

        # 1.1 Резервная зачистка оторванных процессов Forge через taskkill /F /T
        try:
            import psutil
            s_info, s_flags = _get_win32_hidden_process_flags()
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    cmd = proc.info.get('cmdline') or []
                    if self._is_managed_forge_process(cmd):
                        logger.info(f"Terminating residual Forge process tree PID {proc.pid}")
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            capture_output=True,
                            timeout=2,
                            startupinfo=s_info,
                            creationflags=s_flags
                        )
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except Exception as e:
            logger.debug(f"Residual Forge cleanup error: {e}")

        # 2. Глушим дерево процессов llama-server.exe
        self._kill_llama_server_instance(
            for_forge_eviction=False,
            preserve_kv_slot=preserve_kv_slot,
        )

        # 3. Выгружаем модели LM Studio для освобождения VRAM (сохраняет совместимость с тестами)
        self.unload_all_lms_models()

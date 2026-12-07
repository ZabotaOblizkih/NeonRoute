"""Adaptive concurrency limits tuned for mixed CPU/GPU workloads (LLM + Forge + UI)."""

import os
from typing import Any, Dict, Optional

_TRANSITIONAL_SERVER_STATES = frozenset({"STARTING", "SWITCHING_MODEL", "RESTORING"})
LOW_VRAM_WARMUP_THRESHOLD_MB = 1200


def get_io_workers() -> int:
    """Return bounded worker count for lightweight I/O and image preparation pools."""
    cpu = os.cpu_count() or 4
    return max(2, min(6, cpu // 2))


def get_embed_threads() -> int:
    """Return bounded CPU thread count for FastEmbed / ONNX Runtime."""
    cpu = os.cpu_count() or 4
    return max(1, min(4, cpu // 2))


def get_voice_cpu_threads(override: Optional[int] = None) -> int:
    """
    Return bounded CPU thread count for Silero TTS v5 and GigaAM/Whisper ASR.
    Leaves headroom for llama-server, SD Forge, Qt UI, and mobile_server.
    Supports explicit override or NEONROUTE_VOICE_THREADS env var for advanced users.
    """
    cpu = os.cpu_count() or 4
    if override is not None:
        try:
            val = int(override)
            if val > 0:
                return max(1, min(cpu, val))
        except (TypeError, ValueError):
            pass

    env_val = os.environ.get("NEONROUTE_VOICE_THREADS", "").strip()
    if env_val:
        try:
            val = int(env_val)
            if val > 0:
                return max(1, min(cpu, val))
        except ValueError:
            pass

    return max(1, min(4, cpu // 2))


def get_anyio_thread_limit() -> int:
    """Return bounded AnyIO default thread limiter tokens for the mobile gateway."""
    cpu = os.cpu_count() or 4
    return max(4, min(8, cpu))


def get_ready_free_vram_mb(system_monitor: Optional[Any] = None) -> Optional[float]:
    """
    Non-blocking read of free VRAM (MB) strictly from already-ready telemetry.
    Uses `_last_emitted_stats` or direct NVML only when `nvml_initialized` is True.
    Never spawns `nvidia-smi`, never calls `_poll_hardware()`, and never sleeps.
    """
    if system_monitor is None:
        return None

    try:
        stats = getattr(system_monitor, "_last_emitted_stats", None)
        if isinstance(stats, dict):
            total_raw = stats.get("vram_total_mb")
            used_raw = stats.get("vram_used_mb", 0)
            total_mb = float(total_raw)
            used_mb = float(used_raw if used_raw is not None else 0.0)
            if total_mb > 0.0:
                return max(0.0, total_mb - max(0.0, used_mb))
    except (TypeError, ValueError, AttributeError, RuntimeError):
        pass

    try:
        if getattr(system_monitor, "nvml_initialized", False) is True:
            gpu_handle = getattr(system_monitor, "gpu_handle", None)
            if gpu_handle is not None:
                import pynvml

                mem_info = pynvml.nvmlDeviceGetMemoryInfo(gpu_handle)
                free_bytes = float(getattr(mem_info, "free"))
                return max(0.0, free_bytes / (1024.0 * 1024.0))
    except Exception:
        pass

    return None


def _has_configured_llm_model(
    process_manager: Optional[Any] = None,
    main_window: Optional[Any] = None,
    config: Optional[Dict[str, Any]] = None,
) -> bool:
    """Safely checks whether a local LLM model is configured for cold startup."""
    for holder in (process_manager, main_window):
        if holder is None:
            continue
        try:
            lm_client = getattr(holder, "lm_client", None)
            last_id = getattr(lm_client, "_last_loaded_model_id", None) if lm_client is not None else None
            if isinstance(last_id, str) and last_id.strip() and not last_id.strip().startswith("default"):
                return True
        except Exception:
            pass

    cfg = config
    if not isinstance(cfg, dict) and main_window is not None:
        try:
            mw_cfg = getattr(main_window, "app_config", None)
            if isinstance(mw_cfg, dict):
                cfg = mw_cfg
        except Exception:
            pass

    if not isinstance(cfg, dict):
        try:
            from utils.config_manager import ConfigManager

            loaded = ConfigManager.load_config()
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            cfg = None

    if isinstance(cfg, dict):
        for key in ("assistant_model_name", "active_model"):
            try:
                val = cfg.get(key)
                if isinstance(val, str) and val.strip() and not val.strip().startswith("default"):
                    return True
            except Exception:
                pass

    return False


def is_backend_starting_or_scheduled(
    process_manager: Optional[Any] = None,
    main_window: Optional[Any] = None,
    arbiter: Optional[Any] = None,
    config: Optional[Dict[str, Any]] = None,
    llm_was_running: Optional[bool] = None,
) -> bool:
    """
    Returns True if LLM/Forge is currently starting/switching or a cold LLM start is scheduled.
    Fully non-blocking and resilient to partially initialized objects or mocks.
    """
    if main_window is not None:
        try:
            if getattr(main_window, "_forge_launching", False) is True:
                return True
        except Exception:
            pass
        if process_manager is None:
            try:
                process_manager = getattr(main_window, "process_manager", None)
            except Exception:
                process_manager = None

    if arbiter is None:
        try:
            from services.vram_arbiter import VRAMArbiter

            arbiter = VRAMArbiter.get_instance()
        except Exception:
            arbiter = None

    if arbiter is not None:
        try:
            owner = getattr(arbiter, "current_owner", None)
            owner_val = getattr(owner, "value", owner)
            if isinstance(owner_val, str) and owner_val.strip().lower() == "diffusion":
                return True
        except Exception:
            pass

    state_str = ""
    if process_manager is not None:
        try:
            state = getattr(process_manager, "_server_state", None)
            state_val = getattr(state, "value", state)
            if isinstance(state_val, str):
                state_str = state_val.strip().upper()
        except Exception:
            state_str = ""

    if state_str in _TRANSITIONAL_SERVER_STATES:
        return True

    if llm_was_running is False and state_str not in ("READY", "ERROR"):
        if _has_configured_llm_model(process_manager=process_manager, main_window=main_window, config=config):
            return True

    return False


def get_background_warmup_delay(
    main_window: Optional[Any] = None,
    *,
    process_manager: Optional[Any] = None,
    system_monitor: Optional[Any] = None,
    arbiter: Optional[Any] = None,
    config: Optional[Dict[str, Any]] = None,
    llm_was_running: Optional[bool] = None,
    base_delay: float = 0.2,
    low_cpu_delay: float = 3.5,
    low_vram_delay: float = 5.0,
    backend_busy_delay: float = 6.5,
    low_vram_threshold_mb: int = LOW_VRAM_WARMUP_THRESHOLD_MB,
) -> float:
    """
    Computes adaptive non-blocking startup warmup delay (in seconds) considering:
    - active or scheduled LLM/Forge startup (`backend_busy_delay`, 6.0-8.0s),
    - ready free VRAM telemetry (`low_vram_delay`, 4.0-6.0s when < 1200 MB),
    - CPU core count fallback (`low_cpu_delay` when <= 8 cores and LLM is cold).
    """
    delay = float(base_delay)

    if system_monitor is None and main_window is not None:
        try:
            system_monitor = getattr(main_window, "system_monitor", None)
        except Exception:
            system_monitor = None

    try:
        is_low_mid_cpu = (os.cpu_count() or 4) <= 8
    except Exception:
        is_low_mid_cpu = True

    if llm_was_running is False and is_low_mid_cpu:
        delay = max(delay, float(low_cpu_delay))

    if is_backend_starting_or_scheduled(
        process_manager=process_manager,
        main_window=main_window,
        arbiter=arbiter,
        config=config,
        llm_was_running=llm_was_running,
    ):
        delay = max(delay, float(backend_busy_delay))

    free_vram_mb = get_ready_free_vram_mb(system_monitor)
    if free_vram_mb is not None and free_vram_mb < float(low_vram_threshold_mb):
        delay = max(delay, float(low_vram_delay))

    return delay

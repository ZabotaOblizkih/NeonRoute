"""
LM Studio Client for NeonRoute
Communicates with local OpenAI-compatible endpoint (http://127.0.0.1:1234/v1).
Auto-detects active model ID from GET /v1/models, constructs valid JSON payload,
emits streaming and final signals, supports cancellation, Keep-Alive connection pooling,
and Structured Outputs (response_format).
"""

import re
import json
try:
    import orjson as _orjson
except ImportError:
    _orjson = None
import inspect
import queue
import logging
import threading
import time
import requests
from requests.adapters import HTTPAdapter
from pathlib import Path
from dataclasses import dataclass, field, replace
from typing import List, Dict, Optional, Tuple, Any, Iterator, Union, Callable

from PyQt6.QtCore import QObject, pyqtSignal

from services.telemetry import (
    CacheState,
    ContextSnapshot,
    TelemetryContext,
    TurnMetrics,
    build_cache_state,
    extract_cached_tokens,
    model_ids_match,
)
from services.context_resolver import CONTEXT_SAFETY_TOKENS, MIN_RESPONSE_RESERVE_TOKENS

logger = logging.getLogger("NeonRoute.LMStudio")

_LMS_SOCKET_LOCK = threading.RLock()


def _loads_sse_json(payload: Union[bytes, bytearray, str]) -> Any:
    if _orjson is not None:
        return _orjson.loads(payload)
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", errors="replace")
    return json.loads(payload)


def _is_default_model_placeholder(model_name: Optional[str]) -> bool:
    if not model_name:
        return True
    s = str(model_name).strip().lower()
    if s.endswith((".gguf", ".bin", ".safetensors")) or "/" in s or "\\" in s:
        return False
    return s.startswith("default") or s == "auto"


# Модели, чей chat_template сам поддерживает enable_thinking и канальный формат
# размышлений. Используется только как fallback, если метаданные GGUF недоступны.
_NATIVE_CHANNEL_THINKING_FAMILY_FALLBACK = ("gemma-4", "gemma4")


def _chat_template_handles_thinking_natively(template: Any) -> bool:
    """True, если шаблон сам управляет размышлениями через enable_thinking."""
    if not isinstance(template, str) or not template.strip():
        return False
    low = template.lower()
    return "enable_thinking" in low and (
        "<|channel>thought" in low or "<|channel>analysis" in low
    )


def _read_gguf_chat_template(model_path: Optional[str]) -> Optional[str]:
    """Читает tokenizer.chat_template из локального GGUF (без загрузки весов)."""
    if not model_path:
        return None
    try:
        p = Path(str(model_path))
        if not p.is_file():
            return None
        from services.layer_budgeter import LayerBudgeter

        with open(p, "rb") as f:
            meta = LayerBudgeter._parse_gguf_header(f)
        template = meta.get("tokenizer.chat_template")
        return template if isinstance(template, str) and template.strip() else None
    except Exception:
        logger.debug("[LMStudio] Не удалось прочитать tokenizer.chat_template из GGUF", exc_info=True)
        return None


def _new_sse_usage_state() -> Dict[str, Any]:
    """Mutable accumulator for OpenAI-compatible usage/timings across SSE chunks."""
    return {
        "prompt_tokens": None,
        "completion_tokens": None,
        "cache_n": None,
        "prompt_n": None,
        "cached_tokens": None,
        "draft_n": 0,
        "draft_n_accepted": 0,
        "finish_reason": "unknown",
        "server_model_id": None,
    }


def _optional_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _apply_sse_usage_and_timings(chunk: Any, state: Dict[str, Any]) -> None:
    """Extract usage/timings from one SSE chunk or non-stream response payload.

    Missing fields stay ``None`` in ``state`` so callers can distinguish
    "the backend did not report it" from a real zero.
    """
    if not isinstance(chunk, dict) or not isinstance(state, dict):
        return

    raw_model = chunk.get("model")
    if isinstance(raw_model, str) and raw_model.strip():
        state["server_model_id"] = raw_model.strip()

    usage_obj = chunk.get("usage")
    if isinstance(usage_obj, dict):
        if "prompt_tokens" in usage_obj:
            value = _optional_int(usage_obj.get("prompt_tokens"))
            if value is not None:
                state["prompt_tokens"] = value
        if "completion_tokens" in usage_obj:
            value = _optional_int(usage_obj.get("completion_tokens"))
            if value is not None:
                state["completion_tokens"] = value
        found_cached = extract_cached_tokens(usage_obj)
        if found_cached is not None:
            state["cached_tokens"] = found_cached

    timings_obj = chunk.get("timings")
    if isinstance(timings_obj, dict):
        for key in ("cache_n", "prompt_n", "draft_n", "draft_n_accepted"):
            if key in timings_obj:
                value = _optional_int(timings_obj.get(key))
                if value is not None:
                    state[key] = value

    choices = chunk.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict) and first.get("finish_reason"):
            state["finish_reason"] = str(first["finish_reason"])


@dataclass
class ToolCallDTO:
    """Normalized function-call block returned by the chat-completions transport."""

    id: str = ""
    name: str = ""
    arguments: str = ""
    index: Optional[int] = None


@dataclass
class ChatCompletionResult:
    """Opt-in normalized result for callers that need tool-call metadata."""

    content: str
    tool_calls: List[ToolCallDTO] = field(default_factory=list)
    finish_reason: str = "unknown"
    degraded_no_tools: bool = False
    fallback_reason: str = ""


def _merge_tool_name(existing: str, incoming: str) -> str:
    if not incoming:
        return existing
    if not existing:
        return incoming
    if existing.endswith(incoming):
        return existing
    return existing + incoming


def _coerce_tool_arguments(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        return str(value)


def _merge_tool_call_items(accumulator: Dict[int, Dict[str, Any]], items: Any) -> None:
    """Merges streaming deltas and complete non-streaming tool_calls into one shape."""
    if not isinstance(items, list):
        return
    for position, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        raw_index = item.get("index", position)
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            index = position
        entry = accumulator.setdefault(
            index,
            {"id": "", "name": "", "arguments": "", "index": index},
        )
        if item.get("id"):
            entry["id"] = str(item["id"])
        function_obj = item.get("function")
        if isinstance(function_obj, dict):
            name_part = function_obj.get("name")
            if name_part:
                entry["name"] = _merge_tool_name(entry["name"], str(name_part))
            if "arguments" in function_obj:
                entry["arguments"] += _coerce_tool_arguments(function_obj.get("arguments"))


def _build_tool_call_dtos(accumulator: Dict[int, Dict[str, Any]]) -> List[ToolCallDTO]:
    results: List[ToolCallDTO] = []
    for index in sorted(accumulator):
        entry = accumulator[index]
        if not (entry.get("id") or entry.get("name") or entry.get("arguments")):
            continue
        results.append(
            ToolCallDTO(
                id=str(entry.get("id") or ""),
                name=str(entry.get("name") or ""),
                arguments=str(entry.get("arguments") or ""),
                index=index,
            )
        )
    return results


def _tools_fallback_reason(status_code: int, body_text: str) -> str:
    """Returns a non-empty reason when a tools request should be retried without tools."""
    if status_code <= 0:
        return ""
    lower = str(body_text or "").lower()
    tool_marker = any(
        marker in lower
        for marker in (
            "tool",
            "tool_choice",
            "tool_calls",
            "function_call",
            "function calling",
            "parallel_tool_calls",
        )
    )
    unsupported_marker = any(
        marker in lower
        for marker in (
            "not supported",
            "unsupported",
            "does not support",
            "doesn't support",
            "unknown field",
            "unrecognized",
            "unexpected",
            "invalid",
            "not allowed",
            "unknown parameter",
            "unexpected parameter",
            "unknown argument",
            "unexpected argument",
        )
    )
    if tool_marker and unsupported_marker:
        return f"HTTP {status_code}: tools/parameters are not supported by server"
    if status_code == 400 and any(
        marker in lower
        for marker in (
            "jinja exception",
            "unable to generate parser for this template",
            "conversation roles must alternate",
            "roles must alternate",
        )
    ):
        return f"HTTP {status_code}: chat template rejected tool messages"
    return ""


def _fallback_body_tail(body_text: str, limit: int = 300) -> str:
    """Returns a short sanitized tail of the server error body for diagnostics."""
    try:
        from services.tool_audit import redact_tool_text

        safe = redact_tool_text(str(body_text or ""), limit=8192)
    except Exception:
        try:
            from services.bug_report_service import sanitize_text

            safe = sanitize_text(str(body_text or ""))
        except Exception:
            safe = str(body_text or "")
    safe = " ".join(safe.split())
    try:
        max_chars = max(0, int(limit))
    except (TypeError, ValueError):
        max_chars = 300
    return safe[-max_chars:] if max_chars else ""


class ModelNotFoundError(RuntimeError):
    """Выбрасывается, когда запрашиваемая модель отсутствует в локальном хранилище LM Studio."""
    def __init__(self, model_name: str):
        self.model_name = model_name
        super().__init__(f"Модель '{model_name}' не найдена в хранилище LM Studio.")


class LlamaServerStartupError(RuntimeError):
    """Выбрасывается при аппаратном сбое, OOM или ошибке инициализации процесса llama-server."""
    pass


class CloudAPIError(RuntimeError):
    """Выбрасывается при ошибке конфигурации, авторизации или ответа облачного OpenAI-compatible API."""
    pass


class PromptBudgetExceededError(RuntimeError):
    """Промпт не помещается в доступное контекстное окно вместе с минимальным ответом."""

    def __init__(self, prompt_tokens: int, context_limit: int, reserve_tokens: int):
        self.prompt_tokens = int(prompt_tokens)
        self.context_limit = int(context_limit)
        self.reserve_tokens = int(reserve_tokens)
        super().__init__(
            f"Промпт не помещается в контекст: prompt={self.prompt_tokens} ток., "
            f"context_limit={self.context_limit}, минимальный резерв ответа={self.reserve_tokens}."
        )


def _get_vram_telemetry_str() -> str:
    """Возвращает строку с текущим состоянием VRAM через NVML или пустую строку при ошибке."""
    try:
        import pynvml
        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
        free_mb = int(mem.free / 1024 / 1024)
        used_mb = int(mem.used / 1024 / 1024)
        return f"[VRAM: Free={free_mb}MB, Used={used_mb}MB]"
    except Exception:
        return "[VRAM: N/A]"


def _is_rtx_gpu_available() -> bool:
    """Проверяет наличие видеокарты NVIDIA RTX (Compute Capability >= 7.5)."""
    try:
        import pynvml
        pynvml.nvmlInit()
        h = pynvml.nvmlDeviceGetHandleByIndex(0)
        name = pynvml.nvmlDeviceGetName(h)
        if isinstance(name, bytes):
            name = name.decode("utf-8", errors="ignore")
        return "rtx" in str(name).lower()
    except Exception:
        return False


class _SingletonQObjectMeta(type(QObject)):
    """
    Метакласс-синглтон для QObject-клиентов. Кэширует экземпляр в cls._instance
    и переиспользует его, не обходя sip-конструктор __new__: обход __new__ через
    super().__new__(cls) в новых PyQt6/sip приводит к бесконечной рекурсии C++
    (stack overflow) при последующем вызове super().__init__(parent).
    """

    def __call__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._singleton_lock:
                if cls._instance is None:
                    cls._instance = super().__call__(*args, **kwargs)
        return cls._instance


class LMStudioClient(QObject, metaclass=_SingletonQObjectMeta):
    """
    Client for LM Studio local REST API.
    Implemented as a thread-safe Singleton to enforce a Single Source of Truth
    for model lifecycle and VRAM allocation across all threads.
    """
    response_received = pyqtSignal(str)
    token_streamed = pyqtSignal(str)
    error_occurred = pyqtSignal(str)
    # Завершённый TurnMetrics для сервисного агрегатора; UI не разбирает SSE.
    generation_telemetry = pyqtSignal(object)

    _instance = None
    _singleton_lock = threading.Lock()

    def __init__(self, base_url: str = "http://127.0.0.1:1234/v1", parent=None):
        super().__init__(parent)
        self.base_url = base_url.rstrip("/")
        self._init_session()
        self._current_session: Optional[requests.Session] = None
        self._active_response: Optional[requests.Response] = None
        self._is_aborted = False
        self._is_model_unloaded = False
        self._current_ctx: int = 0
        self._current_loaded_ctx: int = 8192
        self._current_loaded_ctx_confirmed: bool = False
        self._current_loaded_gpu: str = "1.0"
        self._last_loaded_model_id: Optional[str] = None
        self.process_manager: Optional[Any] = None
        self.system_monitor: Optional[Any] = None
        self._reload_lock = threading.Lock()
        self._native_thinking_cache: Dict[Tuple[str, str], bool] = {}
        self._native_thinking_cache_lock = threading.Lock()

    def set_process_manager(self, pm: Any) -> None:
        """Injects ProcessManager dependency for headless server coordination."""
        self.process_manager = pm

    def _model_uses_native_thinking_control(self, model_name: Optional[str]) -> bool:
        """Определяет, нужно ли полагаться на enable_thinking шаблона вместо prefill."""
        name = str(model_name or "").strip()
        if not name:
            return False

        pm_path = None
        if self.process_manager is not None:
            try:
                pm_path = getattr(self.process_manager, "current_model_path", None)
            except Exception:
                pm_path = None
        cache_key = (name, str(pm_path or ""))
        with self._native_thinking_cache_lock:
            cached = self._native_thinking_cache.get(cache_key)
        if cached is not None:
            return cached

        template = _read_gguf_chat_template(pm_path)
        if template is not None:
            native = _chat_template_handles_thinking_natively(template)
        else:
            low = name.lower()
            native = any(k in low for k in _NATIVE_CHANNEL_THINKING_FAMILY_FALLBACK)

        with self._native_thinking_cache_lock:
            self._native_thinking_cache[cache_key] = native
        if native:
            logger.info(
                "[LMStudio] Chat template модели '%s' нативно управляет размышлениями; "
                "legacy prefill <think> не добавляется.",
                name,
            )
        return native

    def confirmed_loaded_context(self) -> Optional[int]:
        """Return the loaded context only when it was confirmed by a real load/process start."""
        if not bool(getattr(self, "_current_loaded_ctx_confirmed", False)):
            return None
        try:
            ctx = int(getattr(self, "_current_loaded_ctx", 0) or 0)
        except (TypeError, ValueError):
            return None
        return ctx if ctx > 0 else None

    def _runtime_context_evidence(
        self,
        is_cloud: bool,
    ) -> Tuple[Optional[int], str]:
        """Read process generation and the current runtime-context provenance."""
        if is_cloud:
            return None, "none"
        pm = getattr(self, "process_manager", None)
        if pm is None:
            return None, "none"
        generation = None
        for raw_generation in (
            getattr(pm, "_process_generation", None),
            getattr(pm, "process_generation", None),
        ):
            if isinstance(raw_generation, int) and not isinstance(raw_generation, bool):
                generation = int(raw_generation)
                break
            if isinstance(raw_generation, str) and raw_generation.strip().isdigit():
                generation = int(raw_generation.strip())
                break
        evidence = getattr(pm, "_runtime_context", None)
        if evidence is None:
            try:
                evidence = getattr(pm, "runtime_context", None)
            except Exception:
                evidence = None
        source = getattr(evidence, "source", "none") if evidence is not None else "none"
        source = str(source or "none").strip()
        if source == "none":
            direct_source = getattr(pm, "runtime_context_source", None)
            if isinstance(direct_source, str):
                source = direct_source.strip() or "none"
        if source not in ("server_props", "process_args", "cli_load", "none"):
            source = "none"
        return generation, source

    def _telemetry_vram_str(self) -> str:
        """Форматирует VRAM из последнего snapshot SystemMonitor, не вызывая NVML."""
        monitor = getattr(self, "system_monitor", None)
        stats = getattr(monitor, "_last_emitted_stats", None) if monitor is not None else None
        if not isinstance(stats, dict) or not stats.get("vram_total_mb"):
            return "[VRAM: N/A]"
        free_mb = max(
            0,
            int(stats.get("vram_total_mb", 0) or 0)
            - int(stats.get("vram_used_mb", 0) or 0),
        )
        used_mb = int(stats.get("vram_used_mb", 0) or 0)
        return f"[VRAM: Free={free_mb}MB, Used={used_mb}MB]"

    def _init_session(self):
        self._persistent_session = requests.Session()
        adapter = HTTPAdapter(pool_connections=5, pool_maxsize=10, max_retries=1)
        self._persistent_session.mount("http://", adapter)
        self._persistent_session.mount("https://", adapter)

    def _resolve_cloud_target(
        self,
        requested_model: Optional[str],
        app_cfg: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Определяет облачную конфигурацию запроса при включённом cloud_api.enabled
        или явной ссылке вида 'cloud::<model_id>'.
        При cloud_api.enabled == True и неполной конфигурации выбрасывает CloudAPIError,
        не допуская тихого отката к локальному .gguf.
        """
        from utils.config_manager import (
            CLOUD_PRESET_BASE_URLS,
            ConfigManager,
            dpapi_decrypt,
            get_active_cloud_config,
            get_cloud_key_for_preset,
            is_cloud_api_enabled,
            is_cloud_model_ref,
            parse_cloud_model_ref,
            resolve_cloud_config_for_ref,
        )

        cfg = app_cfg if isinstance(app_cfg, dict) else ConfigManager.load_config()
        cloud_enabled = is_cloud_api_enabled(cfg)
        explicit_cloud = is_cloud_model_ref(requested_model)
        if not cloud_enabled and not explicit_cloud:
            return None

        raw_cloud = cfg.get("cloud_api") if isinstance(cfg, dict) else {}
        if not isinstance(raw_cloud, dict):
            raw_cloud = {}

        if cloud_enabled:
            active_cfg = get_active_cloud_config(cfg)
            if active_cfg is not None:
                return active_cfg

        if explicit_cloud and requested_model:
            resolved_ref = resolve_cloud_config_for_ref(requested_model, cfg)
            if resolved_ref is not None:
                return resolved_ref
            parsed = parse_cloud_model_ref(requested_model)
            override_preset, override_model = parsed if parsed else ("", "")
        else:
            override_preset, override_model = "", ""

        active_cfg = get_active_cloud_config(cfg)
        if active_cfg is not None:
            if override_model:
                active_cfg = dict(active_cfg)
                active_cfg["model_id"] = override_model
                if override_preset and CLOUD_PRESET_BASE_URLS.get(override_preset):
                    active_cfg["preset"] = override_preset
                    active_cfg["base_url"] = CLOUD_PRESET_BASE_URLS[override_preset]
            return active_cfg

        eff_preset = override_preset or str(raw_cloud.get("preset") or "openrouter").strip().lower() or "openrouter"
        base_url = str(
            (CLOUD_PRESET_BASE_URLS.get(override_preset) if override_preset else "")
            or raw_cloud.get("base_url")
            or CLOUD_PRESET_BASE_URLS.get(eff_preset)
            or ""
        ).strip().rstrip("/")
        api_key = dpapi_decrypt(str(raw_cloud.get("api_key") or ""))
        model_id = override_model or str(raw_cloud.get("model_id") or "").strip()

        missing = []
        if not base_url:
            missing.append("Base URL")
        if not api_key:
            missing.append("API Key")
        if not model_id:
            missing.append("Model ID")
        if missing:
            raise CloudAPIError(
                f"Режим облачного API включён, но не заполнены параметры: {', '.join(missing)}. "
                f"Откройте «Параметры и настройки → Настройка облачных моделей»."
            )

        try:
            ctx_len = max(4096, int(raw_cloud.get("context_length") or 65536))
        except (ValueError, TypeError):
            ctx_len = 65536

        return {
            "enabled": cloud_enabled,
            "preset": eff_preset,
            "base_url": base_url,
            "api_key": api_key,
            "model_id": model_id,
            "context_length": ctx_len,
        }

    def is_model_loaded(self, model_name: Optional[str] = None) -> bool:
        """Проверяет готовность целевой модели в VRAM по состоянию жизненного цикла клиента."""
        from utils.config_manager import is_cloud_api_enabled, is_cloud_model_ref
        if is_cloud_api_enabled() or is_cloud_model_ref(model_name):
            return True

        if getattr(self, "_is_model_unloaded", False):
            return False

        if self.process_manager is not None and not self.process_manager.is_lm_studio_running():
            self._last_loaded_model_id = None
            return False

        target = model_name or getattr(self, "_last_loaded_model_id", None)
        last_id = getattr(self, "_last_loaded_model_id", None)

        # Если локальный last_id пуст (новый инстанс), опрашиваем живой сервер /models
        if not last_id:
            try:
                active = self.get_models()
                if active:
                    last_id = active[0]
                    self._last_loaded_model_id = last_id
                    if not getattr(self, "_current_loaded_ctx", 0):
                        self._current_loaded_ctx = 14336
                        self._current_loaded_ctx_confirmed = False
            except Exception:
                pass

        if not target or not last_id:
            return False

        t_clean = str(target).lower().strip()
        l_clean = str(last_id).lower().strip()
        if t_clean == l_clean:
            return True

        if Path(t_clean).stem.lower() == Path(l_clean).stem.lower():
            return True

        def _clean_stem(s: str) -> str:
            name = s.replace(chr(92), "/").rsplit("/", 1)[-1]
            for ext in (".gguf", "-gguf", "_gguf"):
                if name.endswith(ext):
                    name = name[:-len(ext)]
            return name

        c1 = _clean_stem(t_clean)
        c2 = _clean_stem(l_clean)
        if c1 == c2 or c1 in c2 or c2 in c1:
            return True

        return False

    def check_health(self) -> Tuple[bool, str]:
        """Быстрая неблокирующая проверка доступности сервера (Keep-Alive, таймаут 1.2 сек)."""
        from utils.config_manager import get_active_cloud_config, is_cloud_api_enabled
        if is_cloud_api_enabled():
            cloud_cfg = get_active_cloud_config()
            if cloud_cfg is not None:
                return True, f"Cloud API ({cloud_cfg.get('preset', 'api')})"
            return False, "Cloud API: не настроен"

        try:
            resp = self._persistent_session.get(f"{self.base_url}/models", timeout=1.2)
            if resp.status_code == 200:
                return True, "LM Studio Online"
            return False, f"HTTP {resp.status_code}"
        except requests.exceptions.ConnectionError:
            return False, "LM Studio Offline (Connection Refused)"
        except Exception as e:
            return False, f"Offline ({str(e)})"

    def get_models(self) -> List[str]:
        """Возвращает список активных моделей через пул соединений."""
        from utils.config_manager import ConfigManager, get_active_cloud_config, is_cloud_api_enabled
        cfg = ConfigManager.load_config()
        if is_cloud_api_enabled(cfg):
            cloud_cfg = get_active_cloud_config(cfg)
            models: List[str] = []
            if cloud_cfg and cloud_cfg.get("model_id"):
                models.append(cloud_cfg["model_id"])
            cached = (cfg.get("cloud_api") or {}).get("cached_models") or []
            for m in cached:
                ms = str(m or "").strip()
                if ms and ms not in models:
                    models.append(ms)
            return models

        try:
            resp = self._persistent_session.get(f"{self.base_url}/models", timeout=2.0)
            if resp.status_code == 200:
                data = resp.json().get("data", [])
                return [m.get("id") for m in data if m.get("id")]
            return []
        except Exception as e:
            logger.warning(f"Failed to fetch models from LM Studio: {e}")
            return []

    def get_active_model_id(self, preferred_model: Optional[str] = None) -> str:
        """Определяет ID активной модели из GET /v1/models."""
        endpoint = f"{self.base_url}/models"
        try:
            resp = self._persistent_session.get(endpoint, timeout=2.5)
        except requests.exceptions.ConnectionError:
            raise ConnectionError(
                f"Не удалось подключиться к LM Studio на {self.base_url}. Убедитесь, что сервер включен в LM Studio."
            )
        except Exception as e:
            raise RuntimeError(f"Ошибка запроса списка моделей к {endpoint}: {e}")

        if resp.status_code != 200:
            raise RuntimeError(f"LM Studio /models вернул HTTP {resp.status_code}: {resp.text}")

        data = resp.json().get("data", [])
        if not data:
            raise RuntimeError(
                "В LM Studio не загружена ни одна модель! Загрузите модель в Local Server LM Studio."
            )

        available_ids = [m.get("id") for m in data if m.get("id")]
        if not available_ids:
            raise RuntimeError("LM Studio вернул пустой список идентификаторов моделей.")

        if preferred_model and not _is_default_model_placeholder(preferred_model):
            return preferred_model

        chosen_id = available_ids[0]
        logger.info(f"Auto-selected active LM Studio model: '{chosen_id}'")
        return chosen_id

    def abort(self):
        """Немедленно прерывает активный HTTP-запрос."""
        self._is_aborted = True
        active_resp = getattr(self, "_active_response", None)
        if active_resp:
            try:
                active_resp.close()
            except Exception:
                pass

    def _is_call_aborted(self, abort_event: Optional[threading.Event] = None) -> bool:
        """Проверяет локальный флаг отмены клиента или переданный внешний abort_event."""
        return bool(self._is_aborted or (abort_event is not None and abort_event.is_set()))

    @staticmethod
    def _resolve_abort_reason(abort_reason: Optional[Union[str, Callable[[], Optional[str]]]] = None) -> str:
        """Безопасно извлекает строковую причину прерывания."""
        if callable(abort_reason):
            try:
                val = abort_reason()
                return str(val).strip() if val else "cancelled"
            except Exception:
                return "cancelled"
        if abort_reason is not None and str(abort_reason).strip():
            return str(abort_reason).strip()
        return "cancelled"

    def _raise_if_aborted(
        self,
        purpose: Optional[str],
        abort_event: Optional[threading.Event],
        abort_reason: Optional[Union[str, Callable[[], Optional[str]]]],
        stage: str,
        t_start: float,
    ) -> None:
        """Логирует прерывание сервисного/пользовательского вызова и выбрасывает InterruptedError."""
        if not self._is_call_aborted(abort_event):
            return
        reason = self._resolve_abort_reason(abort_reason)
        if purpose is not None:
            logger.info(
                f"[LMS-SERVICE] ABORTED purpose='{purpose}' | reason='{reason}' | "
                f"stage='{stage}' | elapsed={time.time() - t_start:.2f}s"
            )
            raise InterruptedError(f"LLM call aborted ({purpose}): {reason}")
        raise InterruptedError("Запрос к LM Studio был прерван пользователем.")

    def unload_models_cli(self) -> bool:
        """Полная выгрузка моделей из VRAM с обновлением флага состояния."""
        logger.info("Unloading LM Studio / LLM models to free VRAM...")

        unload_ok = False
        if self.process_manager and hasattr(self.process_manager, "has_headless_server") and self.process_manager.has_headless_server():
            try:
                evict_res = self.process_manager.evict_llm_for_forge_sync()
                unload_ok = (evict_res is not False)
            except Exception as e:
                logger.warning(f"Failed to evict LLM via process_manager: {e}")
        else:
            try:
                clean_root = self.base_url.strip().rstrip("/")
                if clean_root.endswith("/v1"):
                    clean_root = clean_root[:-3].rstrip("/")
                for ep in (f"{clean_root}/api/v0/model/unload", f"{clean_root}/api/v0/models/unload"):
                    try:
                        r = requests.post(ep, json={}, timeout=0.8)
                        if r.status_code in (200, 204):
                            unload_ok = True
                            break
                    except Exception:
                        continue
            except Exception:
                pass
            try:
                import subprocess
                import sys
                startupinfo = None
                creationflags = 0
                if sys.platform == "win32":
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    startupinfo.wShowWindow = 0
                    creationflags = subprocess.CREATE_NO_WINDOW

                res_unl = subprocess.run(
                    ["lms", "unload", "--all"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15.0,
                    startupinfo=startupinfo,
                    creationflags=creationflags
                )
                if res_unl.returncode == 0:
                    unload_ok = True
                logger.info(f"CLI unload completed (code {res_unl.returncode}): {res_unl.stdout.strip() or res_unl.stderr.strip()} {self._telemetry_vram_str()}")
            except Exception as e:
                logger.warning(f"Failed to unload LMS models via CLI: {e}")

        if not unload_ok:
            self._is_model_unloaded = False
            return False

        self._is_model_unloaded = True
        self._current_ctx = 0
        self._current_loaded_ctx = 0
        self._current_loaded_ctx_confirmed = False
        self._current_loaded_gpu = ""
        # СТРОГО СОХРАНЯЕМ self._last_loaded_model_id для автоматического возврата LLM после генерации в Forge
        return True

    def safe_unload_models(self) -> bool:
        """Безопасная выгрузка моделей (REST + CLI fallback)."""
        return self.unload_models_cli()

    def unload_models(self) -> bool:
        """Безопасная выгрузка моделей (REST + CLI fallback)."""
        return self.unload_models_cli()

    def unload_model(self) -> bool:
        """Выгрузка текущей модели из VRAM (обратная совместимость)."""
        return self.unload_models_cli()

    def _fallback_model_id(self, requested_model: str) -> str:
        """Return the actually started model id when it differs from the request."""
        label = str(requested_model or "").strip()
        pm = self.process_manager
        if pm is None:
            return ""
        raw_path = None
        try:
            candidate = getattr(pm, "current_model_path", None)
            if isinstance(candidate, (str, Path)) and str(candidate).strip():
                raw_path = candidate
            if raw_path is None:
                fallback = getattr(pm, "_current_running_model_path", None)
                if isinstance(fallback, (str, Path)) and str(fallback).strip():
                    raw_path = fallback
        except Exception:
            raw_path = None
        if raw_path is None:
            return ""
        try:
            actual = Path(str(raw_path)).name
        except Exception:
            actual = str(raw_path)
        actual = str(actual or "").strip()
        if not actual:
            return ""
        from services.telemetry import model_ids_match

        if model_ids_match(actual, label):
            return ""
        return actual

    def _format_active_model_label(self, requested_model: str) -> str:
        """Возвращает имя фактически запущенной модели (без I/O) с пометкой fallback при расхождении."""
        label = str(requested_model or "")
        fallback_model = self._fallback_model_id(label)
        if fallback_model:
            return f"{fallback_model} (fallback для '{label}')"
        return label

    @staticmethod
    def _resolve_target_context(
        model_name: Optional[str],
        context_length: Optional[int],
        m_key: str,
        app_cfg: Dict[str, Any],
        def_ctx: int,
        has_pm_headless: bool,
        current_ctx: int = 0,
        use_current_when_no_pm: bool = False,
    ) -> int:
        """Единый резолвер целевого контекста: явный параметр -> SSOT LayerBudgeter (headless) -> конфиг режима."""
        if context_length:
            return int(context_length)
        if not has_pm_headless and use_current_when_no_pm and current_ctx > 0:
            return int(current_ctx)
        if has_pm_headless and model_name:
            try:
                from services.layer_budgeter import LayerBudgeter
                resolved_p = LayerBudgeter._resolve_model_path_safe(model_name)
                has_manual = LayerBudgeter._get_manual_context_override(model_name, resolved_path=resolved_p) is not None
                if has_manual or (resolved_p is not None and resolved_p.is_file()):
                    return int(LayerBudgeter.get_effective_model_context(model_name))
            except Exception:
                pass
        return int(app_cfg.get(f"context_length_{m_key}", def_ctx))

    def ensure_model_loaded(self, preferred_model: Optional[str] = None, context_length: Optional[int] = None, gpu_ratio: Optional[str] = None, **kwargs) -> bool:
        """
        Гарантирует загрузку строго одной модели в VRAM с заданными параметрами контекста и GPU ratio.
        """
        from utils.config_manager import is_cloud_api_enabled, is_cloud_model_ref
        if is_cloud_api_enabled() or is_cloud_model_ref(preferred_model):
            logger.debug("[LMStudio] Пропуск ensure_model_loaded: активен режим облачного API.")
            return True

        with self._reload_lock:
            target_model = preferred_model or getattr(self, "_last_loaded_model_id", None)
            if _is_default_model_placeholder(target_model):
                if self.process_manager and hasattr(self.process_manager, "has_headless_server") and self.process_manager.has_headless_server():
                    try:
                        from utils.config_manager import ConfigManager
                        app_cfg = ConfigManager.load_config()
                        target_model = app_cfg.get("active_model")
                    except Exception:
                        pass
                if _is_default_model_placeholder(target_model):
                    catalog = self.get_models()
                    target_model = catalog[0] if catalog else None

            if not target_model:
                logger.warning("[LMStudio] Нет доступных моделей для загрузки.")
                raise ModelNotFoundError("активная модель")

            model_name = target_model

            from utils.config_manager import ConfigManager
            from config import HARDWARE_MAX_CONTEXT_LENGTH, MASTER_MAX_RESPONSE_TOKENS, MODE_PROFILES
            app_cfg = ConfigManager.load_config()

            m_key = "engineer" if kwargs.get("is_engineer") else ("roleplay" if kwargs.get("is_roleplay") else "assistant")
            def_ctx = MODE_PROFILES.get(m_key, {}).get("context_length", 14336)

            has_pm_headless = bool(self.process_manager and hasattr(self.process_manager, "has_headless_server") and self.process_manager.has_headless_server())
            target_ctx = self._resolve_target_context(
                model_name=model_name,
                context_length=context_length,
                m_key=m_key,
                app_cfg=app_cfg,
                def_ctx=def_ctx,
                has_pm_headless=has_pm_headless,
            )
            target_ctx = min(target_ctx, HARDWARE_MAX_CONTEXT_LENGTH)
            target_gpu = str(gpu_ratio) if gpu_ratio is not None else "1.0"

            current_ctx = getattr(self, "_current_loaded_ctx", 0)
            current_gpu = getattr(self, "_current_loaded_gpu", "1.0")

            # Защита от частых перезагрузок (Reload Loop):
            # Если модель уже выгружена (_is_model_unloaded=True) или сервер прямо сейчас стартует,
            # не тратим 1.2-2.4с на ConnectTimeout к закрытому порту 1234.
            pm_state = getattr(self.process_manager, "server_state", None) if self.process_manager else None
            pm_starting = str(getattr(pm_state, "value", pm_state)).lower() in ("starting", "restoring")
            is_healthy = False if (getattr(self, "_is_model_unloaded", False) or pm_starting) else self.check_health()[0]
            if is_healthy and self.is_model_loaded(model_name):
                # Проверяем достаточность загруженного контекста как для headless, так и для standalone LM Studio
                raw_loaded_ctx = getattr(self, "_current_loaded_ctx", 0)
                if raw_loaded_ctx >= target_ctx or (raw_loaded_ctx == 0 and not context_length):
                    current_ctx = raw_loaded_ctx or target_ctx
                    self._is_model_unloaded = False
                    self._last_loaded_model_id = model_name
                    self._current_loaded_ctx = current_ctx
                    self._current_loaded_gpu = target_gpu
                    return True

            # Headless server путь через ProcessManager
            if self.process_manager and hasattr(self.process_manager, "has_headless_server") and self.process_manager.has_headless_server():
                logger.info(f"[LMStudio] Шлюз: запуск/перезапуск headless сервера для '{model_name}' (CTX={target_ctx}, GPU={target_gpu})...")

                # Проверяем реальное наличие файла модели на диске
                from services.server_config import ServerConfigResolver
                m_path = ServerConfigResolver.resolve_model_path(model_name)
                if not m_path or not m_path.is_file():
                    logger.warning(f"[LMStudio] GGUF файл для модели '{model_name}' не найден на диске.")
                    raise ModelNotFoundError(str(model_name))

                ngl = 0 if target_gpu in ("0", "0.0", "cpu", "CPU Only") else None
                if ngl is None:
                    try:
                        ngl = ServerConfigResolver.load_ini().get("gpu_layers", 99)
                    except Exception:
                        ngl = 99

                ok = self.process_manager.start_llama_server_sync(
                    model_identifier=model_name,
                    context_length=target_ctx,
                    gpu_layers=ngl
                )

                # Приоритетный MTP fallback без снижения NGL
                is_mtp_err = bool(getattr(self.process_manager, "is_mtp_startup_error", False) is True)
                if not ok and is_mtp_err:
                    setattr(self.process_manager, "_mtp_disabled_fallback_model", str(m_path))
                    logger.warning(
                        f"[LMStudio] [MTP] Ошибка старта '{model_name}' с draft-mtp -> "
                        f"повторный запуск без MTP (NGL={ngl})"
                    )
                    ok = self.process_manager.start_llama_server_sync(
                        model_identifier=model_name,
                        context_length=target_ctx,
                        gpu_layers=ngl
                    )

                # Безопасный OOM step-down снаружи _process_lock
                is_vram_oom = bool(getattr(self.process_manager, "is_vram_oom_failure", False) is True)
                is_host_oom = bool(getattr(self.process_manager, "is_host_ram_oom_failure", False) is True)
                if not is_vram_oom and not is_host_oom and (getattr(self.process_manager, "is_oom_failure", False) is True):
                    is_vram_oom = True

                if not ok and is_vram_oom:
                    attempted_ngl = getattr(self.process_manager, "_last_attempted_ngl", None)
                    if attempted_ngl is None:
                        attempted_ngl = ngl
                    base_layers = attempted_ngl
                    if base_layers is None or (isinstance(base_layers, int) and base_layers >= 99):
                        try:
                            from services.layer_budgeter import LayerBudgeter
                            meta = LayerBudgeter.parse_gguf_metadata(m_path)
                            base_layers = meta.get("total_layers", 48)
                        except Exception:
                            base_layers = 48

                    retry_ngl = max(0, int(base_layers) - 4)
                    if retry_ngl < base_layers:
                        logger.warning(
                            f"[LMStudio] Обнаружен дефицит/фрагментация VRAM при инициализации compute-графа -> "
                            f"повторный запуск с NGL={retry_ngl} (было {base_layers})"
                        )
                        ok = self.process_manager.start_llama_server_sync(
                            model_identifier=model_name,
                            context_length=target_ctx,
                            gpu_layers=retry_ngl
                        )
                elif not ok and is_host_oom:
                    logger.warning(
                        f"[LMStudio] Обнаружен дефицит Host RAM / CUDA_Host buffer -> "
                        f"повторный запуск с GGML_CUDA_NO_PINNED=1 и пропуском восстановления KV-слота (без снижения NGL)"
                    )
                    setattr(self.process_manager, "_force_cuda_no_pinned", True)
                    try:
                        ok = self.process_manager.start_llama_server_sync(
                            model_identifier=model_name,
                            context_length=target_ctx,
                            gpu_layers=ngl,
                            skip_kv_restore=True
                        )
                    finally:
                        setattr(self.process_manager, "_force_cuda_no_pinned", False)

                    if not ok:
                        last_err = getattr(self.process_manager, "last_error", "")
                        err_msg = (
                            f"Недостаточно системной памяти хоста (RAM/Commit Limit) для запуска модели '{model_name}'. "
                            f"Повторный запуск с GGML_CUDA_NO_PINNED=1 не увенчался успехом: {last_err or 'Host RAM OOM'}"
                        )
                        logger.error(f"[LMStudio] 🛑 {err_msg}")
                        raise LlamaServerStartupError(err_msg)

                if not ok:
                    err_msg = getattr(self.process_manager, "last_error", "") or f"Headless сервер не смог запустить модель '{model_name}'"
                    logger.warning(f"[LMStudio] {err_msg}")
                    raise LlamaServerStartupError(err_msg)

                self._is_model_unloaded = False
                self._last_loaded_model_id = model_name
                self._current_loaded_ctx = target_ctx
                self._current_loaded_ctx_confirmed = True
                self._current_loaded_gpu = target_gpu

                actual_ngl = getattr(self, "_current_running_ngl", None)
                if actual_ngl is None and self.process_manager:
                    actual_ngl = getattr(self.process_manager, "_current_running_ngl", None)
                if actual_ngl is None:
                    actual_ngl = ngl

                total_layers = getattr(self, "_current_total_layers", None)
                if total_layers is None and self.process_manager:
                    total_layers = getattr(self.process_manager, "_current_total_layers", None)
                if total_layers is None:
                    try:
                        from services.server_config import ServerConfigResolver
                        from services.layer_budgeter import LayerBudgeter
                        m_path = ServerConfigResolver.resolve_model_path(model_name)
                        if m_path:
                            meta = LayerBudgeter.parse_gguf_metadata(m_path)
                            total_layers = meta.get("total_layers")
                    except Exception:
                        total_layers = None

                self._current_running_ngl = actual_ngl
                self._current_total_layers = total_layers

                if actual_ngl == 99:
                    layers_str = f"99 (all {total_layers} layers)" if total_layers else "99 (all layers)"
                elif total_layers and isinstance(actual_ngl, int):
                    layers_str = f"{actual_ngl}/{total_layers}"
                else:
                    layers_str = str(actual_ngl)

                actual_model_label = self._format_active_model_label(model_name)
                logger.info(f"[LMStudio] Headless модель '{actual_model_label}' готова к работе ({target_ctx // 1024}K, GPU layers: {layers_str}).")
                return True

            # Legacy путь через subprocess lms load
            logger.info(f"[LMStudio] Подготовка VRAM перед загрузкой '{model_name}' (сброс старых слотов)...")
            self.unload_models_cli()

            # Аппаратная пауза: стабилизация VRAM после выгрузки
            try:
                import pynvml
                pynvml.nvmlInit()
                h = pynvml.nvmlDeviceGetHandleByIndex(0)
                prev_free = 0
                for _ in range(6):
                    m_info = pynvml.nvmlDeviceGetMemoryInfo(h)
                    free_mb = m_info.free / 1024 / 1024
                    if free_mb >= 3800 or (prev_free > 0 and (free_mb - prev_free) > 500):
                        break
                    prev_free = free_mb
                    time.sleep(0.15)
            except Exception:
                time.sleep(0.2)

            try:
                import subprocess
                import sys

                startupinfo = None
                creationflags = 0
                if sys.platform == "win32":
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    startupinfo.wShowWindow = 0
                    creationflags = subprocess.CREATE_NO_WINDOW

                logger.info(f"[LMStudio] Шлюз: чистая загрузка '{model_name}' ({target_ctx // 1024}K, GPU: {target_gpu})...")

                lms_bin = "lms"
                try:
                    from services.process_manager import ProcessManager
                    resolved = ProcessManager.locate_lms()
                    if resolved:
                        lms_bin = resolved
                except Exception:
                    pass

                cmd = [
                    lms_bin, "load", model_name,
                    "--gpu", target_gpu,
                    "--context-length", str(target_ctx),
                    "-y"
                ]
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=90,
                    startupinfo=startupinfo,
                    creationflags=creationflags
                )
                out = res.stdout or ""
                err = res.stderr or ""

                if "Model not found" in out or "No model found" in out or "not found" in err.lower() or "not found" in out.lower():
                    logger.warning(f"[LMStudio] Модель '{model_name}' не найдена на диске.")
                    raise ModelNotFoundError(model_name)

                if res.returncode == 0:
                    self._is_model_unloaded = False
                    self._last_loaded_model_id = model_name
                    self._current_loaded_ctx = target_ctx
                    self._current_loaded_ctx_confirmed = True
                    self._current_loaded_gpu = target_gpu
                    logger.info(f"[LMStudio] Модель '{model_name}' готова к работе ({target_ctx // 1024}K, GPU: {target_gpu}).")
                    return True
                else:
                    logger.warning(f"[LMStudio] CLI warning: {err.strip()[:160]}")
                    raise ModelNotFoundError(model_name)
            except ModelNotFoundError:
                raise
            except Exception as e:
                logger.error(f"[LMStudio] Ошибка CLI загрузки: {e}")
                raise ModelNotFoundError(model_name)

    def chat_completion(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        context_length: Optional[int] = None,
        gpu_ratio: Optional[str] = None,
        emit_signal: bool = True,
        stream: bool = True,
        stop: Optional[List[str]] = None,
        is_roleplay: Optional[bool] = None,
        enable_thinking: Optional[bool] = None,
        respect_master_cap: bool = True,
        purpose: Optional[str] = None,
        abort_event: Optional[threading.Event] = None,
        abort_reason: Optional[Union[str, Callable[[], Optional[str]]]] = None,
        telemetry_context: Optional[TelemetryContext] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[Any] = None,
        assistant_tools_enabled: Optional[bool] = None,
        return_tool_dto: bool = False,
        **kwargs
    ) -> Union[str, ChatCompletionResult]:
        """
        Sends chat completion request to LM Studio with optional tool transport.

        Supports Structured Outputs (response_format) for strict JSON validation.
        Tool payloads are sent only when both ``tools`` and the opt-in feature flag
        are enabled. ``return_tool_dto=True`` returns normalized tool-call metadata
        instead of a plain string.
        """
        is_eng = kwargs.pop("is_engineer", False)
        chunk_callback = kwargs.pop("chunk_callback", None)
        if enable_thinking is None and "enable_thinking" in kwargs:
            enable_thinking = kwargs.pop("enable_thinking")
        if "respect_master_cap" in kwargs:
            respect_master_cap = kwargs.pop("respect_master_cap")

        from utils.config_manager import ConfigManager
        from config import (
            ASSISTANT_TOOLS_ENABLED,
            HARDWARE_MAX_CONTEXT_LENGTH,
            MASTER_MAX_RESPONSE_TOKENS,
            MODE_PROFILES,
        )
        app_cfg = ConfigManager.load_config()
        cloud_cfg = self._resolve_cloud_target(model, app_cfg)
        is_cloud = cloud_cfg is not None
        if assistant_tools_enabled is None:
            assistant_tools_enabled = bool(
                app_cfg.get("assistant_tools_enabled", ASSISTANT_TOOLS_ENABLED)
            )
        structured_output_requested = kwargs.get("response_format") is not None
        tools_requested = bool(tools) and bool(assistant_tools_enabled)
        tools_suppressed_for_structured_output = (
            tools_requested and structured_output_requested
        )
        if tools_suppressed_for_structured_output:
            logger.warning(
                "[LMStudio] Both tools and response_format were requested; "
                "tools will not be sent because structured output and tool calling "
                "cannot be combined in one request."
            )
            tools_requested = False
        degraded_no_tools = tools_suppressed_for_structured_output
        degraded_reason = (
            "tools suppressed: response_format active"
            if tools_suppressed_for_structured_output
            else ""
        )
        request_started_mono = time.perf_counter()

        if is_cloud:
            target_m = cloud_cfg["model_id"]
            has_pm_headless = False
            target_ctx = int(context_length or cloud_cfg.get("context_length") or 65536)
            self._is_aborted = False
            self._current_session = self._persistent_session
            active_model_id = target_m
            logged_model_label = f"cloud:{active_model_id}"
            t_start = time.time()
            t_start_mono = request_started_mono
            first_token_time = None
            first_token_mono = None
            tokens_count = 0
            logger.info(
                f"Sending cloud chat completion to '{cloud_cfg['base_url']}' for '{logged_model_label}' (stream={stream})..."
            )
        else:
            with _LMS_SOCKET_LOCK:
                target_m = model or getattr(self, "_last_loaded_model_id", None)
                if _is_default_model_placeholder(target_m):
                    target_m = self.get_active_model_id(None)

                current_ctx = getattr(self, "_current_loaded_ctx", 8192)
                current_gpu = getattr(self, "_current_loaded_gpu", "1.0")

                m_key = "engineer" if is_eng else ("roleplay" if is_roleplay else "assistant")
                def_ctx = MODE_PROFILES.get(m_key, {}).get("context_length", 14336)

                has_pm_headless = bool(self.process_manager and hasattr(self.process_manager, "has_headless_server") and self.process_manager.has_headless_server())
                target_ctx = self._resolve_target_context(
                    model_name=target_m,
                    context_length=context_length,
                    m_key=m_key,
                    app_cfg=app_cfg,
                    def_ctx=def_ctx,
                    has_pm_headless=has_pm_headless,
                    current_ctx=current_ctx,
                    use_current_when_no_pm=True,
                )
                target_ctx = min(target_ctx, HARDWARE_MAX_CONTEXT_LENGTH)
                target_gpu = str(gpu_ratio) if gpu_ratio is not None else "1.0"

                # Модель перезагружается только при смене модели, сбросе VRAM или нехватке контекста
                needs_reload = (
                    getattr(self, "_is_model_unloaded", False)
                    or not self.is_model_loaded(target_m)
                    or current_ctx < target_ctx
                    or current_gpu != target_gpu
                )
                if needs_reload:
                    self.ensure_model_loaded(target_m, context_length=target_ctx, gpu_ratio=target_gpu)

                self._is_aborted = False
            self._current_session = self._persistent_session

            active_model_id = target_m
            self._last_loaded_model_id = active_model_id
            logged_model_label = self._format_active_model_label(active_model_id)
            t_start = time.time()
            t_start_mono = request_started_mono
            first_token_time = None
            first_token_mono = None
            tokens_count = 0
            logger.info(f"Sending chat completion to LM Studio for '{logged_model_label}' (stream={stream}) {self._telemetry_vram_str()}...")

        requested_model_id = str(active_model_id or "")
        recorded_model_id = requested_model_id
        if not is_cloud:
            fallback_model_id = self._fallback_model_id(requested_model_id)
            if fallback_model_id:
                recorded_model_id = fallback_model_id
        process_generation, runtime_context_source = self._runtime_context_evidence(is_cloud)

        from services.session_manager import SessionManager
        from services.context_window_builder import ContextWindowBuilder
        from services.token_budget_manager import TokenBudgetManager

        req_messages = list(messages or [])
        req_messages = ContextWindowBuilder.sanitize_messages_for_strict_template(
            req_messages,
            prepend_scene_start_for_assistant=(is_roleplay is not False),
        )
        req_messages = list(req_messages)

        est_tokens = sum(SessionManager._estimate_message_tokens(m) for m in req_messages if isinstance(m, dict))
        tools_tokens = (
            TokenBudgetManager.estimate_tools_tokens(tools)
            if tools_requested
            else 0
        )
        est_tokens += tools_tokens

        if is_cloud:
            context_limit = int(target_ctx or 0)
            confirmed_runtime_ctx = None
        else:
            confirmed_runtime_ctx = self.confirmed_loaded_context()
            context_limit = max(
                int(target_ctx or 0),
                int(confirmed_runtime_ctx or 0),
            )
        raw_req = int(max_tokens or 1536)
        requested = min(raw_req, MASTER_MAX_RESPONSE_TOKENS) if respect_master_cap else raw_req
        effective_max_tokens = max(1, int(requested or 0))
        available_tokens = context_limit - est_tokens - CONTEXT_SAFETY_TOKENS
        if context_limit <= 0 or est_tokens + MIN_RESPONSE_RESERVE_TOKENS > context_limit:
            logger.error(
                "[LMS-BUDGET] Prompt overflow: prompt=%s, context_limit=%s, "
                "available=%s, min_reserve=%s",
                est_tokens,
                context_limit,
                available_tokens,
                MIN_RESPONSE_RESERVE_TOKENS,
            )
            raise PromptBudgetExceededError(
                est_tokens,
                context_limit,
                MIN_RESPONSE_RESERVE_TOKENS,
            )
        if est_tokens + effective_max_tokens <= context_limit:
            safe_max_tokens = effective_max_tokens
        else:
            safe_max_tokens = min(effective_max_tokens, available_tokens)
        safe_max_tokens = max(MIN_RESPONSE_RESERVE_TOKENS, int(safe_max_tokens))
        safe_max_tokens = min(
            safe_max_tokens,
            max(1, context_limit - est_tokens),
        )

        payload: Dict[str, Any] = {
            "model": active_model_id,
            "messages": req_messages,
            "temperature": float(temperature),
            "stream": stream,
        }

        if is_cloud:
            if stream:
                payload["stream_options"] = {"include_usage": True}
            if stop:
                payload["stop"] = stop
            if safe_max_tokens > 0:
                payload["max_tokens"] = safe_max_tokens
            for extra_k in ("presence_penalty", "frequency_penalty", "top_p", "response_format"):
                if extra_k in kwargs and kwargs[extra_k] is not None:
                    payload[extra_k] = kwargs[extra_k]

            logger.info(
                f"[CLOUD-PARAMS] model='{logged_model_label}', temp={payload.get('temperature')}, "
                f"top_p={payload.get('top_p')}, max_tokens={payload.get('max_tokens')} (context_limit={context_limit})"
            )
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {cloud_cfg['api_key']}",
            }
            endpoint = f"{cloud_cfg['base_url'].rstrip('/')}/chat/completions"
        else:
            payload["cache_prompt"] = bool(kwargs.get("cache_prompt", True))

            # Принудительная привязка к слоту 0 для встроенного llama-server
            if "id_slot" in kwargs:
                if kwargs["id_slot"] is not None:
                    payload["id_slot"] = int(kwargs["id_slot"])
            elif has_pm_headless:
                payload["id_slot"] = 0

            # [KV-DIAG] Диагностический замер вызова chat_completion
            try:
                caller_fn = inspect.stack()[1].function
            except Exception:
                caller_fn = "unknown"
            logger.info(
                f"[KV-DIAG] chat_completion: id_slot={payload.get('id_slot')}, caller={caller_fn}, messages_count={len(req_messages)}"
            )

            if stream:
                payload["stream_options"] = {"include_usage": True}

            if enable_thinking is not None:
                payload["chat_template_kwargs"] = {
                    "enable_thinking": bool(enable_thinking),
                    "thinking": bool(enable_thinking),
                }
                if enable_thinking is False and not kwargs.get("response_format"):
                    from config import THINKING_MODEL_KEYWORDS
                    _target_lower = str(active_model_id or "").lower()
                    if any(k in _target_lower for k in THINKING_MODEL_KEYWORDS):
                        has_last_assistant = bool(req_messages and req_messages[-1].get("role") == "assistant")
                        if (
                            not has_last_assistant
                            and not self._model_uses_native_thinking_control(active_model_id)
                        ):
                            req_messages.append({"role": "assistant", "content": "<think>\n\n</think>\n\n"})
                            payload["messages"] = req_messages
            if stop:
                payload["stop"] = stop
            if safe_max_tokens > 0:
                payload["max_tokens"] = safe_max_tokens
                payload["max_completion_tokens"] = safe_max_tokens

            # Поддержка синтаксиса LM Studio / llama.cpp REST
            rep_val = kwargs.get("repetition_penalty") or kwargs.get("repeat_penalty")
            if rep_val is not None:
                payload["repetition_penalty"] = float(rep_val)
                payload["repeat_penalty"] = float(rep_val)

            if "min_p" in kwargs and kwargs["min_p"] is not None:
                payload["min_p"] = float(kwargs["min_p"])

            for extra_k in ("presence_penalty", "frequency_penalty", "top_p", "top_k", "response_format"):
                if extra_k in kwargs and kwargs[extra_k] is not None:
                    payload[extra_k] = kwargs[extra_k]

            # Нативный сэмплер повторов DRY (Don't Repeat Yourself) для llama-server
            if "dry_multiplier" in kwargs and kwargs["dry_multiplier"] is not None:
                payload["dry_multiplier"] = float(kwargs["dry_multiplier"])
            if "dry_base" in kwargs and kwargs["dry_base"] is not None:
                payload["dry_base"] = float(kwargs["dry_base"])
            if "dry_allowed_length" in kwargs and kwargs["dry_allowed_length"] is not None:
                payload["dry_allowed_length"] = int(kwargs["dry_allowed_length"])
            if "dry_penalty_last_n" in kwargs and kwargs["dry_penalty_last_n"] is not None:
                payload["dry_penalty_last_n"] = int(kwargs["dry_penalty_last_n"])

            # Нативный сэмплер XTC (Exclude Top Choices) для llama-server
            if "xtc_probability" in kwargs and kwargs["xtc_probability"] is not None:
                payload["xtc_probability"] = float(kwargs["xtc_probability"])
            if "xtc_threshold" in kwargs and kwargs["xtc_threshold"] is not None:
                payload["xtc_threshold"] = float(kwargs["xtc_threshold"])

            logger.info(
                f"[LMS-PARAMS] model='{logged_model_label}', temp={payload.get('temperature')}, "
                f"top_p={payload.get('top_p')}, min_p={payload.get('min_p')}, "
                f"rep_pen={payload.get('repetition_penalty')}, dry_mult={payload.get('dry_multiplier')}, "
                f"xtc_p={payload.get('xtc_probability')}, xtc_t={payload.get('xtc_threshold')}, "
                f"cache_prompt={payload.get('cache_prompt')}, "
                f"max_tokens={payload.get('max_tokens')} (context_limit={context_limit})"
            )

            headers = {
                "Content-Type": "application/json"
            }
            endpoint = f"{self.base_url}/chat/completions"

        tools_sent = False
        if tools_requested:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
            tools_sent = True

        try:
            self._raise_if_aborted(purpose, abort_event, abort_reason, "pre_request", t_start)
            if purpose is not None:
                logger.info(
                    f"[LMS-SERVICE] START purpose='{purpose}' | id_slot={payload.get('id_slot')} | "
                    f"thinking={enable_thinking} | stream={stream} | messages={len(req_messages)}"
                )

            if is_cloud:
                req_timeout = (10.0, 60.0) if purpose is not None else (10.0, 180.0)
            else:
                req_timeout = (3.0, 45.0) if purpose is not None else 180.0
            resp = self._current_session.post(
                endpoint,
                json=payload,
                headers=headers,
                stream=stream,
                timeout=req_timeout
            )
            if tools_sent and resp.status_code != 200:
                fallback_reason = _tools_fallback_reason(resp.status_code, getattr(resp, "text", ""))
                if fallback_reason:
                    payload_tools = payload.get("tools")
                    tools_count = len(payload_tools) if isinstance(payload_tools, list) else 0
                    response_format_present = payload.get("response_format") is not None
                    tool_choice_present = payload.get("tool_choice") is not None
                    body_tail = _fallback_body_tail(getattr(resp, "text", ""))
                    logger.warning(
                        "[LMStudio] Tools request failed (%s) for model '%s'; "
                        "status=%s, tools_count=%s, response_format=%s, "
                        "tool_choice=%s, body_tail=%r; "
                        "retrying once without tools on the same endpoint.",
                        fallback_reason,
                        active_model_id,
                        resp.status_code,
                        tools_count,
                        response_format_present,
                        tool_choice_present,
                        body_tail,
                    )
                    degraded_no_tools = True
                    degraded_reason = fallback_reason
                    try:
                        resp.close()
                    except Exception:
                        pass
                    payload.pop("tools", None)
                    payload.pop("tool_choice", None)
                    tools_sent = False
                    self._raise_if_aborted(purpose, abort_event, abort_reason, "tools_fallback", t_start)
                    resp = self._current_session.post(
                        endpoint,
                        json=payload,
                        headers=headers,
                        stream=stream,
                        timeout=req_timeout
                    )
            self._active_response = resp
            resp.encoding = "utf-8"

            local_done_event: Optional[threading.Event] = None
            if abort_event is not None and stream:
                local_done_event = threading.Event()

                def _local_abort_watcher(local_resp=resp, done_evt=local_done_event, ab_evt=abort_event):
                    while not done_evt.is_set():
                        if ab_evt.wait(timeout=0.05):
                            try:
                                local_resp.close()
                            except Exception:
                                pass
                            break

                threading.Thread(
                    target=_local_abort_watcher,
                    daemon=True,
                    name="LMSLocalAbortWatcher",
                ).start()

            self._raise_if_aborted(purpose, abort_event, abort_reason, "headers", t_start)

            if resp.status_code != 200:
                if is_cloud:
                    if resp.status_code in (401, 403):
                        err_text = (
                            f"Ошибка авторизации облачного API (HTTP {resp.status_code}): "
                            "проверьте API-ключ и права доступа."
                        )
                    elif resp.status_code == 429:
                        err_text = "Превышен лимит запросов облачного API (HTTP 429 Rate Limit). Повторите попытку позже."
                    elif resp.status_code == 404:
                        detail = ""
                        try:
                            err_json = resp.json()
                            if isinstance(err_json, list) and err_json:
                                err_json = err_json[0]
                            if isinstance(err_json, dict):
                                inner = err_json.get("error")
                                if isinstance(inner, dict):
                                    detail = str(inner.get("message") or "").strip()
                                else:
                                    detail = str(err_json.get("message") or "").strip()
                        except Exception:
                            detail = ""
                        if not detail:
                            detail = (resp.text or "").strip()[:240]
                        if detail:
                            try:
                                from services.bug_report_service import sanitize_text
                                detail = sanitize_text(detail)
                            except Exception:
                                pass
                            detail = detail.replace("\n", " ")[:240]
                            err_text = (
                                f"Модель '{active_model_id}' или эндпоинт не найдены у облачного провайдера "
                                f"(HTTP 404): {detail}"
                            )
                        else:
                            err_text = (
                                f"Модель '{active_model_id}' или эндпоинт не найдены у облачного провайдера (HTTP 404)."
                            )
                    else:
                        raw_err = (resp.text or "")[:300]
                        try:
                            from services.bug_report_service import sanitize_text
                            raw_err = sanitize_text(raw_err)
                        except Exception:
                            pass
                        err_text = f"Ошибка облачного API [HTTP {resp.status_code}]: {raw_err}"
                    logger.error(err_text)
                    self.error_occurred.emit(err_text)
                    raise CloudAPIError(err_text)

                resp_text = resp.text
                resp_lower = resp_text.lower()
                has_image = any(isinstance(m.get("content"), list) for m in payload.get("messages", []))
                if has_image and (
                    resp.status_code == 400
                    or "vision" in resp_lower
                    or "image" in resp_lower
                    or "support" in resp_lower
                    or "multimodal" in resp_lower
                ):
                    err_text = (
                        "⚠️ Текущая модель не поддерживает распознавание изображений. "
                        "Выберите Vision-модель (например, Qwen2.5-VL)."
                    )
                    logger.warning(err_text)
                    self.error_occurred.emit(err_text)
                if "No models loaded" in resp_text or "not found" in resp_lower or "model not loaded" in resp_lower:
                    logger.warning(f"[LMStudio] Модель '{active_model_id}' не найдена или не загружена: {resp_text}")
                    raise ModelNotFoundError(model or active_model_id or "активная модель")

                if resp.status_code == 400 and (
                    "jinja exception" in resp_lower
                    or "conversation roles must alternate" in resp_lower
                    or "roles must alternate" in resp_lower
                    or "unable to generate parser for this template" in resp_lower
                ):
                    friendly_switch_msg = "Вы сменили модель, начните новый диалог, чтобы продолжить"
                    raw_detail = resp_text.strip().replace("\n", " ")[:300]
                    logger.warning(
                        f"[LMStudio] Ошибка шаблона чата ('{active_model_id}'): {raw_detail} | "
                        f"Сообщение пользователю: {friendly_switch_msg}"
                    )
                    raise RuntimeError(friendly_switch_msg)

                err_text = f"Ошибка LM Studio [HTTP {resp.status_code}]: {resp.text}"
                logger.error(err_text)
                self.error_occurred.emit(err_text)
                raise RuntimeError(err_text)

            content = ""
            tool_calls_acc: Dict[int, Dict[str, Any]] = {}
            usage_state = _new_sse_usage_state()

            if stream:
                accumulated = []
                first_token_time = None
                tokens_count = 0
                in_reasoning_stream = False
                rc_line_buf = ""
                rc_recent_lines: List[str] = []
                rc_loop_broken = False

                try:
                    for line_bytes in resp.iter_lines(decode_unicode=False):
                        self._raise_if_aborted(purpose, abort_event, abort_reason, "stream_iter", t_start)
                        if not line_bytes:
                            continue

                        data_payload: Optional[Union[bytes, str]] = None
                        if isinstance(line_bytes, (bytes, bytearray)):
                            line_b = line_bytes.strip()
                            if line_b.startswith(b"data: "):
                                data_payload = line_b[6:].strip()
                                if data_payload == b"[DONE]":
                                    break
                        else:
                            line = line_bytes.strip()
                            if line.startswith("data: "):
                                data_payload = line[6:].strip()
                                if data_payload == "[DONE]":
                                    break

                        if data_payload is not None:
                            try:
                                chunk = _loads_sse_json(data_payload)
                            except Exception as exc:
                                logger.debug(
                                    "[LMStudio] SSE JSON decode error: %s",
                                    type(exc).__name__,
                                )
                                continue

                            # Перехват SSE chunk с полем "error" от сервера
                            if isinstance(chunk, dict) and chunk.get("error"):
                                err_payload = chunk["error"]
                                if isinstance(err_payload, dict):
                                    err_msg = err_payload.get("message") or err_payload.get("code") or "Unknown SSE error"
                                else:
                                    err_msg = str(err_payload)
                                logger.error(f"[LMStudio] Сервер вернул ошибку в SSE-потоке: {err_msg}")
                                raise RuntimeError(f"LLM stream error: {err_msg}")

                            delta: Any = None
                            try:
                                # Извлекаем usage и timings до проверки choices (в финальном служебном чанке choices=[])
                                _apply_sse_usage_and_timings(chunk, usage_state)

                                choices = chunk.get("choices", [])
                                if not choices:
                                    continue
                                delta = choices[0].get("delta", {})
                                rc_piece = delta.get("reasoning_content") or delta.get("reasoning") or ""
                                content_piece = delta.get("content") or ""
                                _merge_tool_call_items(tool_calls_acc, delta.get("tool_calls"))

                                if not rc_piece and not content_piece:
                                    continue

                                pieces_to_emit = []
                                if rc_piece:
                                    clean_rc = re.sub(r"</?think>", "", rc_piece, flags=re.IGNORECASE)
                                    if not in_reasoning_stream:
                                        in_reasoning_stream = True
                                        pieces_to_emit.append("<think>")
                                    if clean_rc:
                                        pieces_to_emit.append(clean_rc)
                                elif content_piece:
                                    if in_reasoning_stream:
                                        in_reasoning_stream = False
                                        pieces_to_emit.append("</think>")
                                    pieces_to_emit.append(content_piece)

                                for piece in pieces_to_emit:
                                    if first_token_time is None:
                                        first_token_time = time.time()
                                        first_token_mono = time.perf_counter()
                                        ttft = first_token_time - t_start
                                        logger.info(f"[LMS-TELEMETRY] Time to First Token (TTFT): {ttft:.2f} сек {self._telemetry_vram_str()}")
                                    tokens_count += 1
                                    accumulated.append(piece)

                                    if chunk_callback and callable(chunk_callback):
                                        try:
                                            chunk_callback(piece)
                                        except Exception as _cb_err:
                                            logger.debug(f"Error in chunk_callback: {_cb_err}")

                                    if emit_signal:
                                        self.token_streamed.emit(piece)

                                if rc_piece:
                                    rc_line_buf += rc_piece
                                    while "\n" in rc_line_buf:
                                        full_line, rc_line_buf = rc_line_buf.split("\n", 1)
                                        norm_line = full_line.strip()
                                        if norm_line and (len(norm_line) >= 8 or "<|channel>" in norm_line):
                                            rc_recent_lines.append(norm_line)
                                            if len(rc_recent_lines) > 16:
                                                rc_recent_lines.pop(0)
                                            if len(rc_recent_lines) >= 12 and len(set(rc_recent_lines[-12:])) == 1:
                                                logger.warning("[LMStudio] Reasoning Anti-Loop: прервано зацикливание в reasoning_content.")
                                                if in_reasoning_stream:
                                                    in_reasoning_stream = False
                                                    accumulated.append("</think>")
                                                    if chunk_callback and callable(chunk_callback):
                                                        try:
                                                            chunk_callback("</think>")
                                                        except Exception:
                                                            pass
                                                    if emit_signal:
                                                        self.token_streamed.emit("</think>")
                                                try:
                                                    resp.close()
                                                except Exception:
                                                    pass
                                                rc_loop_broken = True
                                                break
                                    if rc_loop_broken:
                                        break

                            except Exception as exc:
                                has_tc = bool(delta.get("tool_calls")) if isinstance(delta, dict) else False
                                logger.debug(
                                    "[LMStudio] SSE chunk parse error: %s (has_tool_calls=%s)",
                                    type(exc).__name__,
                                    has_tc,
                                )
                                continue
                        if rc_loop_broken:
                            break
                    if in_reasoning_stream:
                        in_reasoning_stream = False
                        accumulated.append("</think>")
                        if chunk_callback and callable(chunk_callback):
                            try:
                                chunk_callback("</think>")
                            except Exception:
                                pass
                        if emit_signal:
                            self.token_streamed.emit("</think>")

                    self._raise_if_aborted(purpose, abort_event, abort_reason, "stream_iter", t_start)
                except Exception as stream_err:
                    self._raise_if_aborted(purpose, abort_event, abort_reason, "stream_iter", t_start)
                    raise stream_err
                finally:
                    try:
                        resp.close()
                    except Exception:
                        pass

                content = "".join(accumulated)
                self._raise_if_aborted(purpose, abort_event, abort_reason, "stream_iter", t_start)
                if not content and not tool_calls_acc and not self._is_call_aborted(abort_event):
                    raise RuntimeError("LLM stream closed with 0 tokens (server disconnected/crashed)")

            if not content:
                try:
                    raw_text = resp.content.decode("utf-8", errors="replace")
                    data = json.loads(raw_text)
                    choices = data.get("choices", [])
                    if choices:
                        msg = choices[0].get("message", {})
                        content = msg.get("content", "") or ""
                        reasoning = msg.get("reasoning_content", "") or msg.get("reasoning", "") or ""
                        if reasoning and "<think>" not in content:
                            content = f"<think>\n{reasoning}\n</think>\n{content}"
                        _merge_tool_call_items(tool_calls_acc, msg.get("tool_calls"))
                    _apply_sse_usage_and_timings(data, usage_state)
                except Exception:
                    pass

            prompt_tokens = usage_state["prompt_tokens"] or 0
            completion_tokens = usage_state["completion_tokens"] or 0
            server_model_id = str(usage_state.get("server_model_id") or "").strip()
            model_mismatch = bool(
                server_model_id
                and requested_model_id
                and not model_ids_match(server_model_id, requested_model_id)
            )
            if model_mismatch:
                logger.warning(
                    "[LMStudio] Server model mismatch: requested=%r server=%r",
                    requested_model_id,
                    server_model_id,
                )
            cache_n = usage_state["cache_n"] or 0
            prompt_n = usage_state["prompt_n"] or 0
            cache_n_known = usage_state["cache_n"] is not None
            prompt_n_known = usage_state["prompt_n"] is not None
            cached_tokens_usage = usage_state["cached_tokens"]
            cached_tokens_known = cached_tokens_usage is not None
            draft_n = int(usage_state["draft_n"] or 0)
            draft_n_accepted = int(usage_state["draft_n_accepted"] or 0)
            finish_reason = str(usage_state["finish_reason"] or "unknown")
            tool_call_dtos = _build_tool_call_dtos(tool_calls_acc)
            if tool_call_dtos and finish_reason in ("unknown", "", "None"):
                finish_reason = "tool_calls"
            elif tools_sent and not tool_call_dtos:
                content_str = str(content or "")
                marker_hits = sum(
                    1
                    for m in ("<tool_call", "<|tool_call", "<<TOOL:", '"tool_calls"', '"function_call"')
                    if m in content_str
                )
                if marker_hits:
                    logger.debug(
                        "[LMStudio] tools_sent=True but tool_calls empty; textual_tool_markers=%d",
                        marker_hits,
                    )

            if tokens_count == 0 and completion_tokens > 0:
                tokens_count = completion_tokens
            if prompt_n == 0 and prompt_tokens > 0 and cache_n == 0:
                prompt_n = prompt_tokens

            content = str(content)
            t_total = time.time() - t_start
            ttft_val = (first_token_time - t_start) if first_token_time else 0.0
            gen_duration = max(0.05, t_total - ttft_val)
            tok_per_sec = (tokens_count / gen_duration) if tokens_count > 0 else (len(content) / 3.5 / gen_duration)
            
            mtp_telemetry_str = ""
            if draft_n > 0:
                mtp_pct = round(draft_n_accepted * 100 / draft_n)
                mtp_telemetry_str = f"MTP: {draft_n_accepted}/{draft_n} ({mtp_pct}%) "

            logger.info(
                f"[LMS-TELEMETRY] Готово: {len(content)} симв, ~{tokens_count} токенов за {t_total:.2f} с "
                f"(TTFT: {ttft_val:.2f} с, Генерация: {gen_duration:.2f} с | Скорость: {tok_per_sec:.1f} tok/s) "
                f"finish_reason={finish_reason}, prompt_tokens={prompt_tokens} "
                f"(KV hit: {cache_n} tok, eval: {prompt_n} tok) "
                f"{mtp_telemetry_str}{self._telemetry_vram_str()}"
            )
            if purpose is not None:
                logger.info(
                    f"[LMS-SERVICE] DONE purpose='{purpose}' | tokens={tokens_count} | "
                    f"time={t_total:.2f}s | KV hit={cache_n} tok, eval={prompt_n} tok"
                )

            # Typed telemetry is emitted only for correlated (user) requests. Auxiliary
            # memory/art calls do not create a TelemetryContext and therefore never
            # pollute SessionMetrics.
            if telemetry_context is not None:
                resolved_completion = completion_tokens if completion_tokens > 0 else (
                    tokens_count if tokens_count > 0 else None
                )
                resolved_prompt = prompt_tokens if prompt_tokens > 0 else None
                total_ms = max(0.0, (time.perf_counter() - t_start_mono) * 1000.0)
                ttft_ms = (
                    max(0.0, (first_token_mono - t_start_mono) * 1000.0)
                    if first_token_mono is not None
                    else None
                )
                decode_ms = (
                    max(0.0, total_ms - ttft_ms)
                    if ttft_ms is not None
                    else total_ms
                )
                measured_tps = (
                    float(resolved_completion) / (decode_ms / 1000.0)
                    if resolved_completion and decode_ms > 0
                    else None
                )
                queue_wait_ms = None
                if telemetry_context.enqueued_at_mono is not None:
                    queue_wait_ms = max(
                        0.0,
                        (t_start_mono - float(telemetry_context.enqueued_at_mono)) * 1000.0,
                    )
                backend_kind = (
                    "cloud"
                    if is_cloud
                    else ("llama_server" if has_pm_headless else "lm_studio")
                )
                cache_state = build_cache_state(
                    session_id=telemetry_context.session_id,
                    model_id=recorded_model_id,
                    backend_kind=backend_kind,
                    is_cloud=is_cloud,
                    cache_n=cache_n,
                    prompt_n=prompt_n,
                    cache_n_known=cache_n_known,
                    prompt_n_known=prompt_n_known,
                    prompt_tokens=prompt_tokens,
                    cached_tokens=cached_tokens_usage,
                    updated_at=time.time(),
                    requested_model_id=requested_model_id,
                    server_model_id=server_model_id,
                    model_mismatch=model_mismatch,
                    process_generation=process_generation,
                    runtime_context_source=runtime_context_source,
                )

                system_est = 0
                try:
                    system_est = sum(
                        SessionManager._estimate_message_tokens(m)
                        for m in req_messages
                        if isinstance(m, dict) and m.get("role") == "system"
                    )
                except Exception:
                    system_est = 0
                est_total = max(0, int(est_tokens or 0))
                history_est = max(0, est_total - system_est - int(tools_tokens or 0))
                context_snapshot = ContextSnapshot(
                    session_id=telemetry_context.session_id,
                    turn_id=telemetry_context.turn_id,
                    # Configured target wins for the UI; the runtime may serve
                    # additional headroom from an already-loaded larger context.
                    limit_tokens=int(target_ctx or 0),
                    limit_source=str(
                        getattr(telemetry_context, "context_limit_source", "unknown") or "unknown"
                    ),
                    runtime_limit_tokens=confirmed_runtime_ctx,
                    used_tokens=int(prompt_tokens if prompt_tokens > 0 else est_total),
                    reserved_output_tokens=int(safe_max_tokens or 0),
                    source="server_usage" if prompt_tokens > 0 else "estimate",
                    system_tokens=system_est if system_est > 0 else None,
                    tools_rag_tokens=int(tools_tokens) if tools_tokens else None,
                    history_tokens=history_est,
                    other_tokens=None,
                    breakdown_source="estimate",
                    captured_at=time.time(),
                    model_id=str(recorded_model_id or ""),
                    requested_model_id=(
                        requested_model_id
                        if recorded_model_id != requested_model_id
                        else ""
                    ),
                    request_id=telemetry_context.request_id,
                    server_model_id=server_model_id,
                    model_mismatch=model_mismatch,
                    backend_kind=backend_kind,
                    process_generation=process_generation,
                    runtime_context_source=runtime_context_source,
                )
                turn_metrics = TurnMetrics(
                    session_id=telemetry_context.session_id,
                    turn_id=telemetry_context.turn_id,
                    request_id=telemetry_context.request_id,
                    purpose=telemetry_context.purpose,
                    is_service=bool(telemetry_context.is_service),
                    model_id=str(recorded_model_id or ""),
                    backend_kind=backend_kind,
                    started_at=max(0.0, time.time() - (total_ms / 1000.0)),
                    finished_at=time.time(),
                    queue_wait_ms=queue_wait_ms,
                    ttft_ms=ttft_ms,
                    decode_ms=decode_ms,
                    total_ms=total_ms,
                    tokens_per_second=measured_tps,
                    prompt_tokens=resolved_prompt,
                    completion_tokens=resolved_completion,
                    usage_source=(
                        "server_usage"
                        if completion_tokens > 0
                        else ("chunk_count" if tokens_count > 0 else "none")
                    ),
                    cache=cache_state,
                    context=context_snapshot,
                    tool_calls=None,
                    tool_duration_ms=None,
                    # The LM client does not know tool/model step counts; those
                    # must come from an explicit producer.  Never fabricate "1".
                    steps=None,
                    requested_model_id=requested_model_id,
                    server_model_id=server_model_id,
                    model_mismatch=model_mismatch,
                    process_generation=process_generation,
                    runtime_context_source=runtime_context_source,
                    llm_calls=1,
                    aggregation_scope="llm_call",
                )
                self.generation_telemetry.emit(turn_metrics)

            if emit_signal and not (return_tool_dto and tool_call_dtos):
                self.response_received.emit(content)
            if return_tool_dto:
                return ChatCompletionResult(
                    content=content,
                    tool_calls=tool_call_dtos,
                    finish_reason=finish_reason,
                    degraded_no_tools=degraded_no_tools,
                    fallback_reason=degraded_reason,
                )
            return content

        except InterruptedError:
            raise
        except CloudAPIError:
            raise
        except ModelNotFoundError:
            raise
        except (requests.RequestException, OSError, ValueError, AttributeError, RuntimeError) as err:
            self._raise_if_aborted(purpose, abort_event, abort_reason, "stream_iter", t_start)
            if is_cloud:
                if isinstance(err, requests.exceptions.ConnectionError):
                    err_msg = (
                        f"Не удалось подключиться к облачному API ({cloud_cfg['base_url']}). "
                        f"Проверьте интернет-соединение и Base URL."
                    )
                    logger.error(err_msg)
                    self.error_occurred.emit(err_msg)
                    raise ConnectionError(err_msg)
                if isinstance(err, requests.exceptions.Timeout):
                    err_msg = f"Превышено время ожидания ответа от облачного API ({cloud_cfg['base_url']})."
                    logger.error(err_msg)
                    self.error_occurred.emit(err_msg)
                    raise CloudAPIError(err_msg)
                if not self._is_call_aborted(abort_event):
                    self.error_occurred.emit(str(err))
                raise

            if isinstance(err, requests.exceptions.HTTPError):
                resp_text = getattr(err.response, "text", "")
                if "No models loaded" in resp_text or "not found" in resp_text.lower():
                    raise ModelNotFoundError(model or "активная модель")
                raise RuntimeError(f"Ошибка LM Studio [HTTP {err.response.status_code}]: {resp_text}")
            if isinstance(err, requests.exceptions.ConnectionError):
                self._is_model_unloaded = True
                self._last_loaded_model_id = None

                if self.process_manager is not None:
                    try:
                        self.process_manager.is_lm_studio_running()
                    except Exception:
                        pass

                is_headless = (
                    self.process_manager is not None
                    and hasattr(self.process_manager, "has_headless_server")
                    and (self.process_manager.has_headless_server() is True)
                )

                is_evicted = False
                if self.process_manager is not None:
                    state = getattr(self.process_manager, "_server_state", None)
                    state_val = getattr(state, "value", state)
                    if state_val in ("EVICTED_FOR_FORGE",):
                        is_evicted = True

                if is_headless and not is_evicted:
                    proc = getattr(self.process_manager, "_llama_process", None)
                    proc_poll = proc.poll() if (proc is not None and callable(getattr(proc, "poll", None))) else None
                    if isinstance(proc_poll, int):
                        rc = proc_poll
                        detail_msg = ""
                        if hasattr(self.process_manager, "_extract_llama_startup_error"):
                            try:
                                detail_msg, _ = self.process_manager._extract_llama_startup_error()
                            except Exception:
                                pass
                        last_err = getattr(self.process_manager, "last_error", "") or ""
                        err_desc = detail_msg or last_err or f"код завершения {rc}"
                        err_msg = f"Локальный процесс llama-server аварийно завершился (код {rc}): {err_desc}"
                        logger.error(f"[LMStudio] {err_msg}")
                        self.error_occurred.emit(err_msg)
                        raise ConnectionError(err_msg)

                err_msg = (
                    f"Не удалось подключиться к LM Studio / серверу LLM на {self.base_url}.\n"
                    f"Убедитесь, что сервер запущен в LM Studio на порту 1234."
                )
                logger.error(err_msg)
                self.error_occurred.emit(err_msg)
                raise ConnectionError(err_msg)
            err_str = str(err).lower()
            if isinstance(err, RuntimeError) and any(m in err_str for m in ("0 tokens", "bad allocation", "out of memory", "cudamalloc failed")):
                logger.warning(f"[LMStudio] Обнаружен срыв потока/OOM ('{err}'). Сброс состояния модели для перезапуска.")
                self._is_model_unloaded = True
                self._last_loaded_model_id = None
                if self.process_manager is not None:
                    try:
                        if any(m in err_str for m in ("bad allocation", "out of memory", "cudamalloc failed")):
                            self.process_manager.is_oom_failure = True
                            self.process_manager.last_error = str(err)
                        self.process_manager.is_lm_studio_running()
                    except Exception:
                        pass
            if not self._is_call_aborted(abort_event):
                self.error_occurred.emit(str(err))
            raise
        except Exception as e:
            self._raise_if_aborted(purpose, abort_event, abort_reason, "stream_iter", t_start)
            if not self._is_call_aborted(abort_event):
                self.error_occurred.emit(str(e))
            raise
        finally:
            if "local_done_event" in locals() and local_done_event is not None:
                local_done_event.set()
            self._current_session = None
            self._active_response = None

    def stream_agent_completion(
        self,
        messages: List[Dict[str, Any]],
        *,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[Any] = None,
        model: Optional[str] = None,
        context_length: Optional[int] = None,
        gpu_ratio: str = "1.0",
        mode: str = "engineer",
        enable_thinking: Optional[bool] = None,
        sampling_params: Optional[Dict[str, Any]] = None,
        extra_payload: Optional[Dict[str, Any]] = None,
        abort_event: Optional[threading.Event] = None,
        purpose: Optional[str] = "dsh-agent",
        on_call_metrics: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Iterator[Dict[str, Any]]:
        """
        Низкоуровневый OpenAI-compatible streaming для агентного рантайма DSH.

        Использует существующую оркестрацию NeonRoute (ensure_model_loaded,
        выбор контекста/GPU, слот 0, параметры сэмплинга, model/cloud-маршрут),
        но передаёт messages/tools/tool_choice без переписывания и возвращает
        исходные SSE-чанки, включая delta.tool_calls.
        """
        from config import HARDWARE_MAX_CONTEXT_LENGTH, MASTER_MAX_RESPONSE_TOKENS, MODE_PROFILES
        from services.assistant_flow import resolve_effective_thinking
        from services.session_manager import SessionManager, get_effective_sampling_params
        from utils.config_manager import ConfigManager, resolve_session_model

        if abort_event is not None and abort_event.is_set():
            raise InterruptedError(f"LLM call aborted ({purpose})")

        app_cfg = ConfigManager.load_config()
        requested_model = str(model or "").strip()
        if not requested_model or _is_default_model_placeholder(requested_model):
            requested_model = resolve_session_model(None, mode=mode, cfg=app_cfg)
        if not requested_model:
            raise ModelNotFoundError("engineer")

        cloud_cfg = self._resolve_cloud_target(requested_model, app_cfg)
        is_cloud = cloud_cfg is not None
        if is_cloud:
            active_model_id = cloud_cfg["model_id"]
            target_ctx = int(context_length or cloud_cfg.get("context_length") or 65536)
            has_pm_headless = False
            endpoint = f"{cloud_cfg['base_url'].rstrip('/')}/chat/completions"
            headers = {
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "Authorization": f"Bearer {cloud_cfg['api_key']}",
            }
            target_gpu = str(gpu_ratio)
            req_timeout = (10.0, 180.0)
        else:
            has_pm_headless = bool(
                self.process_manager
                and hasattr(self.process_manager, "has_headless_server")
                and self.process_manager.has_headless_server()
            )
            def_ctx = MODE_PROFILES.get(mode, {}).get("context_length", 14336)
            target_ctx = self._resolve_target_context(
                model_name=requested_model,
                context_length=context_length,
                m_key=mode,
                app_cfg=app_cfg,
                def_ctx=def_ctx,
                has_pm_headless=has_pm_headless,
            )
            target_ctx = min(target_ctx, HARDWARE_MAX_CONTEXT_LENGTH)
            target_gpu = str(gpu_ratio) if gpu_ratio is not None else "1.0"

            if abort_event is not None and abort_event.is_set():
                raise InterruptedError(f"LLM call aborted ({purpose})")

            self.ensure_model_loaded(
                preferred_model=requested_model,
                context_length=target_ctx,
                gpu_ratio=target_gpu,
                is_engineer=str(mode).lower().startswith("eng"),
            )
            self._last_loaded_model_id = requested_model
            active_model_id = requested_model
            endpoint = f"{self.base_url}/chat/completions"
            headers = {
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            }
            req_timeout = 180.0

        if sampling_params is not None:
            sampling = dict(sampling_params)
        else:
            sampling = get_effective_sampling_params(
                mode=mode,
                model_name=requested_model,
                app_config=app_cfg,
            )

        if enable_thinking is None:
            enable_thinking = resolve_effective_thinking(mode, requested_model)

        payload: Dict[str, Any] = dict(extra_payload or {})
        payload.update({
            "model": active_model_id,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        })

        def _copy_number(key: str, cast: Callable[[Any], Any]) -> None:
            value = sampling.get(key)
            if value is not None:
                payload[key] = cast(value)

        _copy_number("temperature", float)
        _copy_number("top_p", float)
        _copy_number("top_k", int)
        _copy_number("min_p", float)
        _copy_number("presence_penalty", float)
        _copy_number("frequency_penalty", float)
        _copy_number("repeat_penalty", float)
        _copy_number("repetition_penalty", float)
        _copy_number("dry_multiplier", float)
        _copy_number("dry_base", float)
        _copy_number("dry_allowed_length", int)
        _copy_number("dry_penalty_last_n", int)
        _copy_number("xtc_probability", float)
        _copy_number("xtc_threshold", float)

        if "repetition_penalty" not in payload and "repeat_penalty" in sampling:
            payload["repetition_penalty"] = float(sampling["repeat_penalty"])
        if "repeat_penalty" not in payload and "repetition_penalty" in sampling:
            payload["repeat_penalty"] = float(sampling["repetition_penalty"])

        raw_max_tokens = sampling.get("max_tokens")
        if raw_max_tokens is not None:
            max_tokens = max(1, min(int(raw_max_tokens), MASTER_MAX_RESPONSE_TOKENS))
            payload["max_tokens"] = max_tokens
            if not is_cloud:
                payload["max_completion_tokens"] = max_tokens

        if not is_cloud:
            payload["cache_prompt"] = True
            if has_pm_headless:
                payload["id_slot"] = 0
            if enable_thinking is not None:
                payload["chat_template_kwargs"] = {
                    "enable_thinking": bool(enable_thinking),
                    "thinking": bool(enable_thinking),
                }

        if tools is not None:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice

        estimated_prompt_tokens: Optional[int] = None
        system_est = 0
        try:
            est_total = sum(
                SessionManager._estimate_message_tokens(m)
                for m in (messages or [])
                if isinstance(m, dict)
            )
            estimated_prompt_tokens = max(0, int(est_total))
            system_est = sum(
                SessionManager._estimate_message_tokens(m)
                for m in (messages or [])
                if isinstance(m, dict) and m.get("role") == "system"
            )
        except Exception:
            estimated_prompt_tokens = None
            system_est = 0
        history_est = (
            max(0, int(estimated_prompt_tokens or 0) - int(system_est or 0))
            if estimated_prompt_tokens is not None
            else None
        )

        logger.info(
            f"[DSH-MODEL] START purpose='{purpose}' | model='{active_model_id}' | "
            f"ctx={target_ctx} | tools={len(tools) if tools is not None else 0} | "
            f"tool_choice={tool_choice!r} | stream=True"
        )

        if abort_event is not None and abort_event.is_set():
            raise InterruptedError(f"LLM call aborted ({purpose})")

        call_started_mono = time.perf_counter()
        call_started_at = time.time()
        usage_state = _new_sse_usage_state()
        process_generation, runtime_context_source = self._runtime_context_evidence(is_cloud)
        first_token_mono: Optional[float] = None
        response_ok = False
        try:
            resp = self._persistent_session.post(
                endpoint,
                json=payload,
                headers=headers,
                stream=True,
                timeout=req_timeout,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Ошибка запроса к модели: {exc}") from exc

        watcher_done = threading.Event()
        watcher: Optional[threading.Thread] = None
        try:
            if resp.status_code != 200:
                raw_err = (resp.text or "").strip().replace("\n", " ")[:500]
                raise RuntimeError(f"HTTP {resp.status_code} от сервера модели: {raw_err}")
            response_ok = True

            if abort_event is not None:
                def _abort_watcher(local_resp: requests.Response = resp) -> None:
                    while not watcher_done.is_set():
                        if abort_event.wait(0.05):
                            try:
                                local_resp.close()
                            except Exception:
                                pass
                            return

                watcher = threading.Thread(
                    target=_abort_watcher,
                    daemon=True,
                    name="LMSAgentAbortWatcher",
                )
                watcher.start()

            for raw_line in resp.iter_lines(decode_unicode=False):
                if abort_event is not None and abort_event.is_set():
                    raise InterruptedError(f"LLM call aborted ({purpose})")
                if not raw_line:
                    continue
                if isinstance(raw_line, (bytes, bytearray)):
                    line_b = raw_line.strip()
                    if not line_b or line_b.startswith(b":") or not line_b.startswith(b"data:"):
                        continue
                    data_payload = line_b[5:].strip()
                    if not data_payload:
                        continue
                    if data_payload == b"[DONE]":
                        break
                else:
                    line = raw_line.strip()
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    data_payload = line[5:].strip()
                    if not data_payload:
                        continue
                    if data_payload == "[DONE]":
                        break
                try:
                    chunk = _loads_sse_json(data_payload)
                except Exception as exc:
                    err_preview = (
                        data_payload.decode("utf-8", errors="replace")[:200]
                        if isinstance(data_payload, (bytes, bytearray))
                        else data_payload[:200]
                    )
                    raise RuntimeError(f"Некорректный SSE-чанк модели: {err_preview}") from exc
                if isinstance(chunk, dict) and chunk.get("error"):
                    err_payload = chunk["error"]
                    if isinstance(err_payload, dict):
                        err_msg = err_payload.get("message") or err_payload.get("code") or "Unknown SSE error"
                    else:
                        err_msg = str(err_payload)
                    raise RuntimeError(f"LLM stream error: {err_msg}")
                if isinstance(chunk, dict):
                    _apply_sse_usage_and_timings(chunk, usage_state)
                    if first_token_mono is None:
                        choices = chunk.get("choices")
                        if isinstance(choices, list) and choices:
                            choice = choices[0]
                            delta = choice.get("delta") if isinstance(choice, dict) else None
                            if isinstance(delta, dict) and any(
                                delta.get(key)
                                for key in (
                                    "content",
                                    "reasoning_content",
                                    "reasoning",
                                    "tool_calls",
                                    "function_call",
                                )
                            ):
                                first_token_mono = time.perf_counter()
                yield chunk

            if abort_event is not None and abort_event.is_set():
                raise InterruptedError(f"LLM call aborted ({purpose})")
        except InterruptedError:
            raise
        except Exception as exc:
            if abort_event is not None and abort_event.is_set():
                raise InterruptedError(f"LLM call aborted ({purpose})") from exc
            raise
        finally:
            watcher_done.set()
            try:
                resp.close()
            except Exception:
                pass
            if watcher is not None:
                watcher.join(timeout=0.2)
            if on_call_metrics is not None and response_ok:
                try:
                    total_ms = max(
                        0.0,
                        (time.perf_counter() - call_started_mono) * 1000.0,
                    )
                    ttft_ms = (
                        max(0.0, (first_token_mono - call_started_mono) * 1000.0)
                        if first_token_mono is not None
                        else None
                    )
                    decode_ms = (
                        max(0.0, total_ms - ttft_ms)
                        if ttft_ms is not None
                        else total_ms
                    )
                    prompt_tokens = usage_state.get("prompt_tokens")
                    completion_tokens = usage_state.get("completion_tokens")
                    usage_source = (
                        "server_usage"
                        if prompt_tokens is not None or completion_tokens is not None
                        else "none"
                    )
                    measured_tps = (
                        float(completion_tokens) / (decode_ms / 1000.0)
                        if completion_tokens is not None
                        and completion_tokens > 0
                        and decode_ms > 0
                        else None
                    )
                    cache_n = usage_state.get("cache_n")
                    prompt_n = usage_state.get("prompt_n")
                    requested_model_id = str(active_model_id or "")
                    server_model_id = str(
                        usage_state.get("server_model_id") or ""
                    ).strip()
                    model_mismatch = bool(
                        server_model_id
                        and requested_model_id
                        and not model_ids_match(
                            server_model_id,
                            requested_model_id,
                        )
                    )
                    if model_mismatch:
                        logger.warning(
                            "[DSH-MODEL] Server model mismatch: requested=%r server=%r",
                            requested_model_id,
                            server_model_id,
                        )
                    backend_kind = (
                        "cloud"
                        if is_cloud
                        else ("llama_server" if has_pm_headless else "lm_studio")
                    )
                    cache_state = build_cache_state(
                        # The session identity is owned by the caller/aggregator.
                        # A non-empty placeholder lets build_cache_state compute
                        # the hit rate; the unbound session is cleared below.
                        session_id="__dsh_agent_call__",
                        model_id=requested_model_id,
                        backend_kind=backend_kind,
                        is_cloud=is_cloud,
                        cache_n=int(cache_n or 0),
                        prompt_n=int(prompt_n or 0),
                        cache_n_known=cache_n is not None,
                        prompt_n_known=prompt_n is not None,
                        prompt_tokens=int(prompt_tokens or 0),
                        cached_tokens=usage_state.get("cached_tokens"),
                        updated_at=time.time(),
                        requested_model_id=requested_model_id,
                        server_model_id=server_model_id,
                        model_mismatch=model_mismatch,
                        process_generation=process_generation,
                        runtime_context_source=runtime_context_source,
                    )
                    cache_state = replace(cache_state, session_id="")
                    runtime_limit_tokens = None
                    if not is_cloud:
                        try:
                            runtime_limit_tokens = self.confirmed_loaded_context()
                        except Exception:
                            runtime_limit_tokens = None
                    on_call_metrics({
                        "model_id": requested_model_id,
                        "requested_model_id": requested_model_id,
                        "server_model_id": server_model_id,
                        "model_mismatch": model_mismatch,
                        "backend_kind": backend_kind,
                        "usage_source": usage_source,
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "cache_n": cache_n,
                        "prompt_n": prompt_n,
                        "cached_tokens": usage_state.get("cached_tokens"),
                        "cache_state": cache_state,
                        "ttft_ms": ttft_ms,
                        "decode_ms": decode_ms,
                        "total_ms": total_ms,
                        "tokens_per_second": measured_tps,
                        "is_cloud": bool(is_cloud),
                        "context_limit": int(target_ctx or 0),
                        "context_limit_source": str(
                            (sampling or {}).get("context_source") or "unknown"
                        ),
                        "runtime_limit_tokens": runtime_limit_tokens,
                        "reserved_output_tokens": int(payload.get("max_tokens") or 0),
                        "estimated_prompt_tokens": estimated_prompt_tokens,
                        "system_tokens": system_est if system_est > 0 else None,
                        "history_tokens": history_est,
                        "process_generation": process_generation,
                        "runtime_context_source": runtime_context_source,
                        "aggregation_scope": "dsh_prompt",
                        "llm_calls": 1,
                        "started_at": call_started_at,
                        "finished_at": time.time(),
                    })
                except Exception:
                    logger.exception(
                        "[DSH-MODEL] Не удалось передать метрики LLM-вызова"
                    )

    def stream_chat_completion(
        self,
        messages: List[Dict[str, Any]],
        **kwargs
    ) -> Iterator[str]:
        """
        Streams completion token chunks by invoking chat_completion with chunk_callback
        in a background thread and yielding chunks synchronously.
        """
        q: queue.Queue = queue.Queue()
        sentinel = object()

        def _worker():
            try:
                call_kwargs = dict(kwargs)
                call_kwargs.pop("stream", None)
                call_kwargs.pop("emit_signal", None)
                call_kwargs.pop("chunk_callback", None)
                self.chat_completion(
                    messages=messages,
                    chunk_callback=lambda tok: q.put(tok),
                    stream=True,
                    emit_signal=False,
                    **call_kwargs
                )
            except Exception as exc:
                q.put(exc)
            finally:
                q.put(sentinel)

        threading.Thread(target=_worker, daemon=True).start()

        while True:
            item = q.get()
            if item is sentinel:
                break
            if isinstance(item, Exception):
                raise item
            yield item

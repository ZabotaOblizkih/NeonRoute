"""
NeonRoute telemetry contracts.

Pure service-layer DTOs shared by the LLM client, session ledger and desktop UI.
The UI must only format these values; it must not parse provider payloads or
aggregate session statistics.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("NeonRoute.Telemetry")

SESSION_METRICS_SCHEMA_VERSION = 4
TELEMETRY_SCHEMA_VERSION = 1


def _safe_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


@dataclass(frozen=True)
class HardwareSnapshot:
    """Последний снимок железа, полученный из SystemMonitor (без собственных опросов UI)."""

    vram_used_mb: int = 0
    vram_total_mb: int = 0
    vram_percent: float = 0.0
    gpu_name: str = "Unknown GPU"
    ram_used_gb: float = 0.0
    ram_total_gb: float = 0.0
    ram_percent: float = 0.0
    gpu_temp_c: Optional[int] = None
    captured_at: float = field(default_factory=time.time)

    @property
    def free_vram_mb(self) -> int:
        return max(0, self.vram_total_mb - self.vram_used_mb)

    @property
    def severity(self) -> str:
        """Семантическая тяжесть для UI: ok / warning / critical."""
        try:
            from config import EMERGENCY_VRAM_THRESHOLD_MB
            threshold = int(EMERGENCY_VRAM_THRESHOLD_MB)
        except Exception:
            threshold = 150
        if not self.vram_total_mb:
            return "ok"
        if self.free_vram_mb < threshold:
            return "critical"
        if self.free_vram_mb < 1200:
            return "warning"
        return "ok"

    @classmethod
    def from_stats(cls, stats: Optional[Dict[str, Any]]) -> "HardwareSnapshot":
        if not isinstance(stats, dict):
            return cls()
        return cls(
            vram_used_mb=_safe_int(stats.get("vram_used_mb"), 0) or 0,
            vram_total_mb=_safe_int(stats.get("vram_total_mb"), 0) or 0,
            vram_percent=_safe_float(stats.get("vram_percent"), 0.0) or 0.0,
            gpu_name=str(stats.get("gpu_name") or "Unknown GPU"),
            ram_used_gb=_safe_float(stats.get("ram_used_gb"), 0.0) or 0.0,
            ram_total_gb=_safe_float(stats.get("ram_total_gb"), 0.0) or 0.0,
            ram_percent=_safe_float(stats.get("ram_percent"), 0.0) or 0.0,
            gpu_temp_c=_safe_int(stats.get("gpu_temp_c")),
            captured_at=time.time(),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ServiceStateSnapshot:
    """Готовность одного сервиса. Единственный источник истины — ServiceStateStore."""

    service_id: str
    name: str
    port: Optional[int] = None
    online: bool = False
    message: str = ""
    display_name: Optional[str] = None
    is_cloud: bool = False
    updated_at: float = field(default_factory=time.time)

    @property
    def label_text(self) -> str:
        title = self.display_name or self.name
        if self.port and not self.is_cloud and self.display_name is None:
            return f"{title} ({self.port})"
        return title

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CacheState:
    """
    Состояние KV/prefix-cache для одного ключа (session_id, model_id, backend_kind).

    hit_rate намеренно Optional: отсутствие данных у провайдера не означает 0%.
    """

    session_id: str
    model_id: str
    backend_kind: str
    cached_tokens: Optional[int] = None
    prompt_tokens: Optional[int] = None
    hit_rate: Optional[float] = None
    source: str = "none"  # pending | server_usage | none
    reason: str = ""
    updated_at: float = field(default_factory=time.time)
    known: bool = False
    pending: bool = False
    cache_n: Optional[int] = None
    prompt_n: Optional[int] = None
    requested_model_id: str = ""
    server_model_id: str = ""
    model_mismatch: bool = False
    process_generation: Optional[int] = None
    runtime_context_source: str = "none"

    @property
    def key(self) -> Tuple[str, str, str]:
        return (self.session_id, self.model_id, self.backend_kind)

    @property
    def is_valid(self) -> bool:
        return (
            self.source == "server_usage"
            and self.known
            and not self.pending
            and self.hit_rate is not None
        )

    @property
    def provenance(self) -> str:
        return self.source

    @property
    def is_pending(self) -> bool:
        return bool(self.pending or self.source == "pending")

    def invalidated(self, reason: str = "model_or_slot_changed") -> "CacheState":
        return replace(
            self,
            cached_tokens=None,
            prompt_tokens=None,
            hit_rate=None,
            source="none",
            reason=reason,
            known=False,
            pending=False,
            cache_n=None,
            prompt_n=None,
            updated_at=time.time(),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def unknown(
        cls,
        session_id: str,
        model_id: str,
        backend_kind: str,
        reason: str = "cache_usage_not_reported",
        *,
        requested_model_id: str = "",
        server_model_id: str = "",
        model_mismatch: bool = False,
        process_generation: Optional[int] = None,
        runtime_context_source: str = "none",
    ) -> "CacheState":
        return cls(
            session_id=session_id,
            model_id=model_id,
            backend_kind=backend_kind,
            source="none",
            reason=reason,
            known=False,
            pending=False,
            requested_model_id=str(requested_model_id or ""),
            server_model_id=str(server_model_id or ""),
            model_mismatch=bool(model_mismatch),
            process_generation=process_generation,
            runtime_context_source=str(runtime_context_source or "none"),
        )


def extract_cached_tokens(usage: Optional[Dict[str, Any]]) -> Optional[int]:
    """Нормализует cached tokens из OpenAI/OpenRouter/Anthropic/DeepSeek-подобных usage."""
    if not isinstance(usage, dict):
        return None

    candidates = []
    for details_key in ("prompt_tokens_details", "input_tokens_details"):
        details = usage.get(details_key)
        if isinstance(details, dict):
            candidates.append(details.get("cached_tokens"))
    for key in (
        "cached_tokens",
        "cache_read_input_tokens",
        "prompt_cache_hit_tokens",
    ):
        candidates.append(usage.get(key))

    for value in candidates:
        parsed = _safe_int(value)
        if parsed is not None and parsed >= 0:
            return parsed
    return None


def build_cache_state(
    *,
    session_id: Optional[str],
    model_id: Optional[str],
    backend_kind: str,
    is_cloud: bool,
    cache_n: int = 0,
    prompt_n: int = 0,
    cache_n_known: bool = False,
    prompt_n_known: bool = False,
    prompt_tokens: int = 0,
    cached_tokens: Optional[int] = None,
    updated_at: Optional[float] = None,
    pending: bool = False,
    requested_model_id: Optional[str] = None,
    server_model_id: Optional[str] = None,
    model_mismatch: Optional[bool] = None,
    process_generation: Optional[int] = None,
    runtime_context_source: Optional[str] = None,
) -> CacheState:
    """Строит CacheState по единым правилам для локальных и облачных бэкендов."""
    sid = str(session_id or "")
    mid = str(model_id or "")
    ts = time.time() if updated_at is None else float(updated_at)
    requested = str(
        requested_model_id
        if requested_model_id is not None
        else (model_id or "")
    )
    server = str(server_model_id or "")
    mismatch = (
        bool(model_mismatch)
        if model_mismatch is not None
        else bool(
            requested
            and server
            and not model_ids_match(server, requested)
        )
    )
    runtime_source = str(runtime_context_source or "none")
    generation = _safe_int(process_generation)
    raw_cache_n = int(cache_n) if cache_n_known else None
    raw_prompt_n = int(prompt_n) if prompt_n_known else None

    if pending:
        return CacheState(
            session_id=sid,
            model_id=mid,
            backend_kind=backend_kind,
            source="pending",
            reason="awaiting_response",
            updated_at=ts,
            known=False,
            pending=True,
            requested_model_id=requested,
            server_model_id=server,
            model_mismatch=mismatch,
            process_generation=generation,
            runtime_context_source=runtime_source,
        )

    if not sid or not mid:
        return CacheState.unknown(
            sid,
            mid,
            backend_kind,
            reason="missing_cache_key",
            requested_model_id=requested,
            server_model_id=server,
            model_mismatch=mismatch,
            process_generation=generation,
            runtime_context_source=runtime_source,
        )

    if is_cloud:
        if cached_tokens is not None and cached_tokens >= 0 and prompt_tokens > 0:
            hit = min(1.0, float(cached_tokens) / float(prompt_tokens))
            return CacheState(
                session_id=sid,
                model_id=mid,
                backend_kind=backend_kind,
                cached_tokens=int(cached_tokens),
                prompt_tokens=int(prompt_tokens),
                hit_rate=hit,
                source="server_usage",
                updated_at=ts,
                known=True,
                pending=False,
                cache_n=raw_cache_n,
                prompt_n=raw_prompt_n,
                requested_model_id=requested,
                server_model_id=server,
                model_mismatch=mismatch,
                process_generation=generation,
                runtime_context_source=runtime_source,
            )
        return CacheState.unknown(
            sid,
            mid,
            backend_kind,
            reason="provider_cache_usage_not_reported",
            requested_model_id=requested,
            server_model_id=server,
            model_mismatch=mismatch,
            process_generation=generation,
            runtime_context_source=runtime_source,
        )

    # Локальный llama-server timings: cache_n — попадание, prompt_n — оценка новых токенов.
    if cache_n_known and cache_n >= 0:
        denominator = 0
        if prompt_n_known and (cache_n + prompt_n) > 0:
            denominator = cache_n + prompt_n
        elif prompt_tokens > 0:
            denominator = prompt_tokens
        if denominator > 0:
            hit = min(1.0, float(cache_n) / float(denominator))
            return CacheState(
                session_id=sid,
                model_id=mid,
                backend_kind=backend_kind,
                cached_tokens=int(cache_n),
                prompt_tokens=int(denominator),
                hit_rate=hit,
                source="server_usage",
                updated_at=ts,
                known=True,
                pending=False,
                cache_n=raw_cache_n,
                prompt_n=raw_prompt_n,
                requested_model_id=requested,
                server_model_id=server,
                model_mismatch=mismatch,
                process_generation=generation,
                runtime_context_source=runtime_source,
            )

    # LM Studio / other local OpenAI-compatible servers may expose prompt-cache
    # accounting through usage.prompt_tokens_details.cached_tokens instead of
    # llama.cpp timings.  It is still server-reported data, never an estimate.
    if (
        not cache_n_known
        and cached_tokens is not None
        and cached_tokens >= 0
        and prompt_tokens > 0
    ):
        hit = min(1.0, float(cached_tokens) / float(prompt_tokens))
        return CacheState(
            session_id=sid,
            model_id=mid,
            backend_kind=backend_kind,
            cached_tokens=int(cached_tokens),
            prompt_tokens=int(prompt_tokens),
            hit_rate=hit,
            source="server_usage",
            updated_at=ts,
            known=True,
            pending=False,
            cache_n=raw_cache_n,
            prompt_n=raw_prompt_n,
            requested_model_id=requested,
            server_model_id=server,
            model_mismatch=mismatch,
            process_generation=generation,
            runtime_context_source=runtime_source,
        )
    return CacheState.unknown(
        sid,
        mid,
        backend_kind,
        reason="server_timings_not_reported",
        requested_model_id=requested,
        server_model_id=server,
        model_mismatch=mismatch,
        process_generation=generation,
        runtime_context_source=runtime_source,
    )


@dataclass(frozen=True)
class ContextSnapshot:
    """Снимок контекста конкретного запроса. Total может быть точным, разбивка — оценкой."""

    session_id: Optional[str] = None
    turn_id: str = ""
    limit_tokens: int = 0
    used_tokens: int = 0
    reserved_output_tokens: int = 0
    source: str = "estimate"  # server_usage | estimate | pending
    system_tokens: Optional[int] = None
    tools_rag_tokens: Optional[int] = None
    history_tokens: Optional[int] = None
    other_tokens: Optional[int] = None
    breakdown_source: str = "estimate"
    captured_at: float = field(default_factory=time.time)
    # The configured limit and the context actually used by the loaded model can
    # differ (llama-server runs at max(target_ctx, loaded_ctx)).  Keep both so the
    # card can show the mismatch instead of silently presenting a stale target.
    limit_source: str = "unknown"
    runtime_limit_tokens: Optional[int] = None
    # Provenance for per-session cache validation; empty/unknown keeps old
    # snapshots loadable until they are rebuilt with current metadata.
    model_id: str = ""
    backend_kind: str = "unknown"
    context_epoch: int = 0
    # Requested model when the server had to start a fallback file instead.
    requested_model_id: str = ""
    request_id: str = ""
    server_model_id: str = ""
    model_mismatch: bool = False
    process_generation: Optional[int] = None
    runtime_context_source: str = "none"
    pending: bool = False

    @property
    def percent_used(self) -> Optional[float]:
        if self.limit_tokens <= 0:
            return None
        return (self.used_tokens / float(self.limit_tokens)) * 100.0

    @property
    def free_tokens(self) -> int:
        """Available prompt headroom after actual usage and output reserve."""
        return max(
            0,
            max(0, int(self.limit_tokens))
            - max(0, int(self.used_tokens))
            - max(0, int(self.reserved_output_tokens)),
        )

    @property
    def has_limit_mismatch(self) -> bool:
        runtime = self.runtime_limit_tokens
        if runtime is None or runtime <= 0:
            return False
        return self.limit_tokens > 0 and int(runtime) != int(self.limit_tokens)

    @property
    def configured_limit(self) -> int:
        return int(self.limit_tokens)

    @property
    def is_pending(self) -> bool:
        return bool(self.pending or self.source == "pending")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["ContextSnapshot"]:
        if not isinstance(raw, dict):
            return None
        # Context provenance was introduced together with runtime separation.
        # Snapshots written before that point are stale and cannot prove which
        # limit/source they belong to; reset them explicitly instead of showing
        # raw "unknown"/"—" forever.
        if "limit_source" not in raw or "runtime_limit_tokens" not in raw:
            logger.debug("[Telemetry] Legacy ContextSnapshot without provenance reset")
            return None
        try:
            source = str(raw.get("source") or "estimate")
            pending = bool(raw.get("pending", False)) or source == "pending"
            if pending:
                # Pending state belongs to an in-flight request and must not
                # survive a reload as if it were a completed context snapshot.
                return None
            requested_model_id = str(raw.get("requested_model_id") or "")
            server_model_id = str(raw.get("server_model_id") or "")
            raw_mismatch = raw.get("model_mismatch")
            model_mismatch = (
                bool(raw_mismatch)
                if raw_mismatch is not None
                else bool(
                    requested_model_id
                    and server_model_id
                    and not model_ids_match(server_model_id, requested_model_id)
                )
            )
            return cls(
                session_id=str(raw["session_id"]) if raw.get("session_id") else None,
                turn_id=str(raw.get("turn_id") or ""),
                limit_tokens=_safe_int(raw.get("limit_tokens"), 0) or 0,
                used_tokens=_safe_int(raw.get("used_tokens"), 0) or 0,
                reserved_output_tokens=_safe_int(raw.get("reserved_output_tokens"), 0) or 0,
                source=source,
                system_tokens=_safe_int(raw.get("system_tokens")),
                tools_rag_tokens=_safe_int(raw.get("tools_rag_tokens")),
                history_tokens=_safe_int(raw.get("history_tokens")),
                other_tokens=_safe_int(raw.get("other_tokens")),
                breakdown_source=str(raw.get("breakdown_source") or "estimate"),
                captured_at=_safe_float(raw.get("captured_at"), time.time()) or time.time(),
                limit_source=str(raw.get("limit_source") or "unknown"),
                runtime_limit_tokens=_safe_int(raw.get("runtime_limit_tokens")),
                model_id=str(raw.get("model_id") or ""),
                backend_kind=str(raw.get("backend_kind") or "unknown"),
                context_epoch=max(0, _safe_int(raw.get("context_epoch"), 0) or 0),
                requested_model_id=requested_model_id,
                request_id=str(raw.get("request_id") or ""),
                server_model_id=server_model_id,
                model_mismatch=model_mismatch,
                process_generation=_safe_int(raw.get("process_generation")),
                runtime_context_source=str(
                    raw.get("runtime_context_source") or "none"
                ),
                pending=False,
            )
        except Exception:
            return None


def context_usage_segments(context: Optional[ContextSnapshot]) -> Optional[Dict[str, Any]]:
    """Normalize a context snapshot into a 100% usage-bar breakdown.

    The server-reported ``used_tokens`` is authoritative, while system/history
    values are estimates.  Split the occupied part proportionally instead of
    drawing raw estimates that can exceed the actual total.  ``reserve`` is a
    neutral segment and ``free`` closes the bar to exactly 100%.
    """
    if context is None:
        return None
    limit = max(0, int(context.limit_tokens))
    if limit <= 0:
        return None

    used = max(0, int(context.used_tokens))
    reserve = max(0, int(context.reserved_output_tokens))
    system = max(0, int(context.system_tokens or 0))
    history = max(0, int(context.history_tokens or 0))

    used_clamped = min(used, limit)
    reserve_clamped = min(reserve, limit - used_clamped)
    free = max(0, limit - used - reserve)

    if system + history > 0:
        system_part = used_clamped * (system / float(system + history))
        history_part = used_clamped - system_part
    else:
        # No layer estimate: keep the occupied remainder in the neutral
        # history bucket so the segment ratios still sum to 1.0.
        system_part = 0.0
        history_part = float(used_clamped)

    segments = [
        ("system", system_part / float(limit)),
        ("history", history_part / float(limit)),
        ("reserve", reserve_clamped / float(limit)),
        ("free", free / float(limit)),
    ]
    return {
        "segments": segments,
        "overflow": bool(used > limit or used + reserve > limit),
    }


def canonical_model_id(value: Any) -> str:
    """Canonical model identity used to compare telemetry provenance.

    Local models can be stored as full relative paths (``dir/model.gguf``) while
    legacy session fields contain only the short name (``model``).  Cloud
    models additionally carry a ``cloud::<preset>::`` prefix in session fields
    but only the provider model id in telemetry.  Both forms describe the same
    model, so the comparison is done on the case-folded basename without the
    ``.gguf`` suffix.
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        from utils.config_manager import is_cloud_model_ref, parse_cloud_model_ref

        if is_cloud_model_ref(raw):
            parsed = parse_cloud_model_ref(raw)
            if parsed and parsed[1]:
                raw = str(parsed[1])
    except Exception:
        pass
    raw = raw.replace("\\", "/").rstrip("/")
    base = raw.rsplit("/", 1)[-1].strip().lower()
    if base.endswith(".gguf"):
        base = base[:-len(".gguf")]
    return base


def model_ids_match(left: Any, right: Any) -> bool:
    """Return True when two model identifiers refer to the same known model.

    An empty identifier is treated as unknown provenance and never blocks a
    match; callers that need presence checks test the raw values separately.
    """
    left_norm = canonical_model_id(left)
    right_norm = canonical_model_id(right)
    if not left_norm or not right_norm:
        return True
    return left_norm == right_norm


@dataclass(frozen=True)
class TurnMetrics:
    """Метрики одного завершённого пользовательского LLM-запроса."""

    session_id: Optional[str]
    turn_id: str
    request_id: str
    purpose: str = "dialog"
    is_service: bool = False
    model_id: str = ""
    backend_kind: str = "unknown"
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    queue_wait_ms: Optional[float] = None
    ttft_ms: Optional[float] = None
    decode_ms: Optional[float] = None
    total_ms: Optional[float] = None
    tokens_per_second: Optional[float] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    usage_source: str = "none"
    cache: Optional[CacheState] = None
    context: Optional[ContextSnapshot] = None
    tool_calls: Optional[int] = None
    tool_duration_ms: Optional[float] = None
    steps: Optional[int] = None
    requested_model_id: str = ""
    server_model_id: str = ""
    model_mismatch: bool = False
    process_generation: Optional[int] = None
    runtime_context_source: str = "none"
    llm_calls: int = 1
    aggregation_scope: str = ""

    @property
    def scope(self) -> str:
        return self.aggregation_scope

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["TurnMetrics"]:
        if not isinstance(raw, dict):
            return None
        try:
            cache_raw = raw.get("cache")
            cache_state = None
            if isinstance(cache_raw, dict):
                cache_source = str(cache_raw.get("source") or "none")
                cache_hit_rate = _safe_float(cache_raw.get("hit_rate"))
                raw_known = cache_raw.get("known")
                cache_known = (
                    bool(raw_known)
                    if raw_known is not None
                    else (
                        cache_source == "server_usage"
                        and cache_hit_rate is not None
                    )
                )
                cache_pending = (
                    bool(cache_raw.get("pending", False))
                    or cache_source == "pending"
                )
                cache_state = CacheState(
                    session_id=str(cache_raw.get("session_id") or ""),
                    model_id=str(cache_raw.get("model_id") or ""),
                    backend_kind=str(cache_raw.get("backend_kind") or "unknown"),
                    cached_tokens=_safe_int(cache_raw.get("cached_tokens")),
                    prompt_tokens=_safe_int(cache_raw.get("prompt_tokens")),
                    hit_rate=cache_hit_rate,
                    source=cache_source,
                    reason=str(cache_raw.get("reason") or ""),
                    updated_at=_safe_float(cache_raw.get("updated_at"), time.time()) or time.time(),
                    known=cache_known,
                    pending=cache_pending,
                    cache_n=_safe_int(cache_raw.get("cache_n")),
                    prompt_n=_safe_int(cache_raw.get("prompt_n")),
                    requested_model_id=str(
                        cache_raw.get("requested_model_id") or ""
                    ),
                    server_model_id=str(cache_raw.get("server_model_id") or ""),
                    model_mismatch=bool(cache_raw.get("model_mismatch", False)),
                    process_generation=_safe_int(cache_raw.get("process_generation")),
                    runtime_context_source=str(
                        cache_raw.get("runtime_context_source") or "none"
                    ),
                )
            context = ContextSnapshot.from_dict(raw.get("context"))
            requested_model_id = str(raw.get("requested_model_id") or "")
            if not requested_model_id and cache_state is not None:
                requested_model_id = str(cache_state.requested_model_id or "")
            server_model_id = str(raw.get("server_model_id") or "")
            if not server_model_id and cache_state is not None:
                server_model_id = str(cache_state.server_model_id or "")
            raw_mismatch = raw.get("model_mismatch")
            if raw_mismatch is None and cache_state is not None:
                raw_mismatch = cache_state.model_mismatch
            model_mismatch = (
                bool(raw_mismatch)
                if raw_mismatch is not None
                else bool(
                    requested_model_id
                    and server_model_id
                    and not model_ids_match(server_model_id, requested_model_id)
                )
            )
            process_generation = _safe_int(raw.get("process_generation"))
            if process_generation is None and cache_state is not None:
                process_generation = cache_state.process_generation
            if process_generation is None and context is not None:
                process_generation = context.process_generation
            runtime_context_source = str(
                raw.get("runtime_context_source") or ""
            )
            if not runtime_context_source and cache_state is not None:
                runtime_context_source = str(
                    cache_state.runtime_context_source or ""
                )
            if (
                not runtime_context_source or runtime_context_source == "none"
            ) and context is not None:
                runtime_context_source = str(
                    context.runtime_context_source or ""
                )
            if not runtime_context_source:
                runtime_context_source = "none"
            return cls(
                session_id=str(raw["session_id"]) if raw.get("session_id") else None,
                turn_id=str(raw.get("turn_id") or ""),
                request_id=str(raw.get("request_id") or ""),
                purpose=str(raw.get("purpose") or "dialog"),
                is_service=bool(raw.get("is_service", False)),
                model_id=str(raw.get("model_id") or ""),
                backend_kind=str(raw.get("backend_kind") or "unknown"),
                started_at=_safe_float(raw.get("started_at")),
                finished_at=_safe_float(raw.get("finished_at")),
                queue_wait_ms=_safe_float(raw.get("queue_wait_ms")),
                ttft_ms=_safe_float(raw.get("ttft_ms")),
                decode_ms=_safe_float(raw.get("decode_ms")),
                total_ms=_safe_float(raw.get("total_ms")),
                tokens_per_second=_safe_float(raw.get("tokens_per_second")),
                prompt_tokens=_safe_int(raw.get("prompt_tokens")),
                completion_tokens=_safe_int(raw.get("completion_tokens")),
                usage_source=str(raw.get("usage_source") or "none"),
                cache=cache_state,
                context=context,
                tool_calls=_safe_int(raw.get("tool_calls")),
                tool_duration_ms=_safe_float(raw.get("tool_duration_ms")),
                steps=_safe_int(raw.get("steps")),
                requested_model_id=requested_model_id,
                server_model_id=server_model_id,
                model_mismatch=model_mismatch,
                process_generation=process_generation,
                runtime_context_source=runtime_context_source,
                llm_calls=max(
                    1,
                    _safe_int(raw.get("llm_calls"), 1) or 1,
                ),
                aggregation_scope=str(raw.get("aggregation_scope") or ""),
            )
        except Exception:
            return None


@dataclass(frozen=True)
class SessionMetrics:
    """Компактный персистентный агрегат сессии (без сообщений)."""

    schema_version: int = SESSION_METRICS_SCHEMA_VERSION
    session_id: str = ""
    turns: int = 0
    total_steps: int = 0
    total_tool_ms: float = 0.0
    total_ttft_ms: float = 0.0
    ttft_samples: int = 0
    total_decode_ms: float = 0.0
    total_queue_wait_ms: float = 0.0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_cached_tokens: int = 0
    last_updated_at: Optional[float] = None
    context_epoch: int = 0
    context_invalidated_at: Optional[float] = None
    last_turn: Optional[TurnMetrics] = None
    last_context: Optional[ContextSnapshot] = None
    total_cached_tokens_known: bool = False
    total_cached_tokens_source: str = "none"
    llm_calls: int = 0
    process_generation: Optional[int] = None

    @property
    def average_ttft_ms(self) -> Optional[float]:
        if self.ttft_samples > 0:
            return self.total_ttft_ms / float(self.ttft_samples)
        if self.last_turn is not None:
            return self.last_turn.ttft_ms
        return None

    @property
    def average_tokens_per_second(self) -> Optional[float]:
        decode_s = self.total_decode_ms / 1000.0
        if decode_s > 0 and self.total_completion_tokens > 0:
            return self.total_completion_tokens / decode_s
        if self.last_turn is not None:
            return self.last_turn.tokens_per_second
        return None

    @property
    def total_tokens(self) -> int:
        return self.total_prompt_tokens + self.total_completion_tokens

    @property
    def cache_hit_rate(self) -> Optional[float]:
        """Mirror of the live cache state; cache is runtime-only and cleared on load."""
        cache = self.last_turn.cache if self.last_turn is not None else None
        if (
            cache is not None
            and cache.source == "server_usage"
            and cache.hit_rate is not None
            and not cache.pending
        ):
            return cache.hit_rate
        return None

    def add_turn(self, turn: TurnMetrics) -> "SessionMetrics":
        if turn.is_service or not turn.session_id:
            return self
        if self.session_id and turn.session_id != self.session_id:
            return self

        turn_generation = _safe_int(getattr(turn, "process_generation", None))
        if turn_generation is None and turn.context is not None:
            turn_generation = _safe_int(turn.context.process_generation)
        if turn_generation is None and turn.cache is not None:
            turn_generation = _safe_int(turn.cache.process_generation)

        cached_tokens = 0
        cache_known = bool(
            turn.cache is not None
            and turn.cache.source == "server_usage"
            and not turn.cache.pending
            and turn.cache.hit_rate is not None
        )
        if cache_known:
            cached_tokens = int(turn.cache.cached_tokens or 0)

        previous_calls = int(self.llm_calls or 0)
        if previous_calls == 0:
            total_cached_known = cache_known
        else:
            total_cached_known = bool(
                self.total_cached_tokens_known and cache_known
            )
        if total_cached_known:
            total_cached_source = "server_usage"
        elif previous_calls == 0 and turn.cache is None:
            total_cached_source = "none"
        elif (
            previous_calls == 0
            and turn.cache is not None
            and not cache_known
        ):
            total_cached_source = "unknown"
        elif self.total_cached_tokens_known or cache_known:
            total_cached_source = "partial"
        else:
            total_cached_source = self.total_cached_tokens_source or "unknown"

        raw_llm_calls = _safe_int(getattr(turn, "llm_calls", 1), 1)
        turn_llm_calls = max(1, int(raw_llm_calls or 1))
        scope = str(getattr(turn, "aggregation_scope", "") or "").strip().lower()
        if not scope:
            purpose = str(turn.purpose or "").strip().lower()
            scope = (
                "dsh_prompt"
                if purpose in ("engineer", "engineering", "dsh", "dsh-agent")
                else "llm_call"
            )

        turn_requested = str(getattr(turn, "requested_model_id", "") or "")
        turn_server = str(getattr(turn, "server_model_id", "") or "")
        turn_mismatch = bool(getattr(turn, "model_mismatch", False))
        if turn.cache is not None:
            if not turn_requested:
                turn_requested = str(turn.cache.requested_model_id or "")
            if not turn_server:
                turn_server = str(turn.cache.server_model_id or "")
            if not turn_mismatch:
                turn_mismatch = bool(turn.cache.model_mismatch)
        if not turn_mismatch and turn_requested and turn_server:
            turn_mismatch = bool(
                not model_ids_match(turn_server, turn_requested)
            )

        turn_runtime_source = str(
            getattr(turn, "runtime_context_source", "") or ""
        )
        if (not turn_runtime_source or turn_runtime_source == "none") and turn.cache is not None:
            turn_runtime_source = str(
                turn.cache.runtime_context_source or ""
            )
        if (not turn_runtime_source or turn_runtime_source == "none") and turn.context is not None:
            turn_runtime_source = str(
                turn.context.runtime_context_source or ""
            )
        if not turn_runtime_source:
            turn_runtime_source = "none"

        previous_turn_generation = None
        if self.last_turn is not None:
            previous_turn_generation = _safe_int(
                self.last_turn.process_generation
            )
        if previous_turn_generation is None:
            previous_turn_generation = _safe_int(self.process_generation)
        same_turn = bool(
            turn.turn_id
            and self.last_turn is not None
            and self.last_turn.turn_id == turn.turn_id
            and (
                turn_generation is None
                or previous_turn_generation is None
                or turn_generation == previous_turn_generation
            )
        )

        context = turn.context
        if context is not None:
            if context.pending:
                context = None
        if context is not None:
            model_id = str(context.model_id or turn.model_id or "")
            backend_kind = str(context.backend_kind or "")
            if not backend_kind or backend_kind == "unknown":
                backend_kind = str(turn.backend_kind or "unknown")
            updates: Dict[str, Any] = {}
            if context.model_id != model_id:
                updates["model_id"] = model_id
            if context.backend_kind != backend_kind:
                updates["backend_kind"] = backend_kind
            if context.process_generation is None and turn_generation is not None:
                updates["process_generation"] = turn_generation
            if (
                (not context.runtime_context_source or context.runtime_context_source == "none")
                and turn_runtime_source
                and turn_runtime_source != "none"
            ):
                updates["runtime_context_source"] = turn_runtime_source
            if not context.requested_model_id and turn_requested:
                updates["requested_model_id"] = turn_requested
            if not context.server_model_id and turn_server:
                updates["server_model_id"] = turn_server
            if not context.model_mismatch and turn_mismatch:
                updates["model_mismatch"] = True
            if updates:
                context = replace(context, **updates)
            if int(context.context_epoch or 0) != int(self.context_epoch or 0):
                context = replace(context, context_epoch=self.context_epoch)
        last_context = context or self.last_context
        effective_generation = (
            turn_generation
            if turn_generation is not None
            else self.process_generation
        )
        if (
            last_context is not None
            and int(last_context.context_epoch or 0) != int(self.context_epoch or 0)
        ):
            last_context = None
        if last_context is not None and last_context.pending:
            last_context = None
        if (
            last_context is not None
            and effective_generation is not None
            and _safe_int(last_context.process_generation) is not None
            and int(last_context.process_generation) != int(effective_generation)
        ):
            last_context = None

        turn_updates: Dict[str, Any] = {}
        if turn.context is not context:
            turn_updates["context"] = context
        if turn_llm_calls != int(turn.llm_calls or 1):
            turn_updates["llm_calls"] = turn_llm_calls
        if scope != str(turn.aggregation_scope or ""):
            turn_updates["aggregation_scope"] = scope
        if turn.requested_model_id != turn_requested:
            turn_updates["requested_model_id"] = turn_requested
        if turn.server_model_id != turn_server:
            turn_updates["server_model_id"] = turn_server
        if bool(turn.model_mismatch) != turn_mismatch:
            turn_updates["model_mismatch"] = turn_mismatch
        if turn.process_generation is None and effective_generation is not None:
            turn_updates["process_generation"] = effective_generation
        if (
            (not turn.runtime_context_source or turn.runtime_context_source == "none")
            and turn_runtime_source
        ):
            turn_updates["runtime_context_source"] = turn_runtime_source
        stored_turn = replace(turn, **turn_updates) if turn_updates else turn
        return replace(
            self,
            session_id=turn.session_id or self.session_id,
            schema_version=SESSION_METRICS_SCHEMA_VERSION,
            turns=self.turns + (0 if same_turn else 1),
            llm_calls=self.llm_calls + turn_llm_calls,
            total_steps=self.total_steps + int(turn.steps or 0),
            total_tool_ms=self.total_tool_ms + float(turn.tool_duration_ms or 0.0),
            total_ttft_ms=self.total_ttft_ms + float(turn.ttft_ms or 0.0),
            ttft_samples=self.ttft_samples + (1 if turn.ttft_ms is not None else 0),
            total_decode_ms=self.total_decode_ms + float(turn.decode_ms or 0.0),
            total_queue_wait_ms=self.total_queue_wait_ms + float(turn.queue_wait_ms or 0.0),
            total_prompt_tokens=self.total_prompt_tokens + int(turn.prompt_tokens or 0),
            total_completion_tokens=self.total_completion_tokens + int(turn.completion_tokens or 0),
            total_cached_tokens=self.total_cached_tokens + cached_tokens,
            total_cached_tokens_known=total_cached_known,
            total_cached_tokens_source=total_cached_source,
            last_updated_at=time.time(),
            last_turn=stored_turn,
            last_context=last_context,
            process_generation=effective_generation,
        )

    def invalidate_context(self, at: Optional[float] = None) -> "SessionMetrics":
        """Return metrics with the persisted context provenance explicitly invalidated."""
        invalidated_at = time.time() if at is None else float(at)
        if self.context_invalidated_at is not None:
            invalidated_at = max(invalidated_at, float(self.context_invalidated_at))
        last_turn = self.last_turn
        if last_turn is not None and last_turn.context is not None:
            last_turn = replace(last_turn, context=None)
        return replace(
            self,
            last_context=None,
            last_turn=last_turn,
            context_epoch=int(self.context_epoch or 0) + 1,
            context_invalidated_at=invalidated_at,
        )

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["schema_version"] = SESSION_METRICS_SCHEMA_VERSION
        return data

    @classmethod
    def from_dict(cls, raw: Any, session_id: Optional[str] = None) -> "SessionMetrics":
        sid = str(session_id or "")
        if raw is None:
            return cls(session_id=sid)
        if not isinstance(raw, dict):
            logger.warning("[Telemetry] SessionMetrics: ожидался dict, получен %s — fallback empty", type(raw).__name__)
            return cls(session_id=sid)
        try:
            version = _safe_int(raw.get("schema_version"), 0)
            if version not in (1, 2, 3, SESSION_METRICS_SCHEMA_VERSION):
                logger.warning(
                    "[Telemetry] SessionMetrics: неподдерживаемая версия схемы %r — fallback empty",
                    raw.get("schema_version"),
                )
                return cls(session_id=sid)
            raw_session_id = str(raw.get("session_id") or "")
            if sid and raw_session_id and raw_session_id != sid:
                logger.warning(
                    "[Telemetry] SessionMetrics session mismatch: expected %s, got %s — fallback empty",
                    sid,
                    raw_session_id,
                )
                return cls(session_id=sid)
            last_turn = TurnMetrics.from_dict(raw.get("last_turn"))
            # KV/prefix-cache state belongs to the live server process and must
            # not survive a restart/session reload.  The aggregate token counters
            # remain persisted, but the last-turn cache rate is invalidated.
            if last_turn is not None and last_turn.cache is not None:
                last_turn = replace(last_turn, cache=None)
            invalidated_at = _safe_float(raw.get("context_invalidated_at"))
            context_epoch = max(0, _safe_int(raw.get("context_epoch"), 0) or 0)
            process_generation = _safe_int(raw.get("process_generation"))
            last_context = ContextSnapshot.from_dict(raw.get("last_context"))
            effective_sid = sid or raw_session_id
            if last_context is not None:
                if (
                    effective_sid
                    and last_context.session_id
                    and str(last_context.session_id) != effective_sid
                ):
                    last_context = None
                elif int(last_context.context_epoch or 0) != context_epoch:
                    last_context = None
                elif (
                    process_generation is not None
                    and _safe_int(last_context.process_generation) is not None
                    and int(last_context.process_generation) != int(process_generation)
                ):
                    last_context = None
            if (
                last_context is None
                and last_turn is not None
                and last_turn.context is not None
                and (
                    (
                        effective_sid
                        and last_turn.context.session_id
                        and str(last_turn.context.session_id) != effective_sid
                    )
                    or int(last_turn.context.context_epoch or 0) != context_epoch
                    or (
                        process_generation is not None
                        and _safe_int(last_turn.context.process_generation) is not None
                        and int(last_turn.context.process_generation)
                        != int(process_generation)
                    )
                )
            ):
                last_turn = replace(last_turn, context=None)
            turns_value = max(0, _safe_int(raw.get("turns"), 0) or 0)
            raw_llm_calls = _safe_int(raw.get("llm_calls"))
            llm_calls = (
                max(0, int(raw_llm_calls))
                if raw_llm_calls is not None
                else turns_value
            )
            raw_cached_known = raw.get("total_cached_tokens_known")
            total_cached_known = (
                bool(raw_cached_known)
                if raw_cached_known is not None
                else False
            )
            total_cached_source = str(
                raw.get("total_cached_tokens_source")
                or ("server_usage" if total_cached_known else "none")
            )
            return cls(
                schema_version=SESSION_METRICS_SCHEMA_VERSION,
                session_id=str(raw.get("session_id") or sid),
                turns=turns_value,
                llm_calls=llm_calls,
                total_steps=max(0, _safe_int(raw.get("total_steps"), 0) or 0),
                total_tool_ms=max(0.0, _safe_float(raw.get("total_tool_ms"), 0.0) or 0.0),
                total_ttft_ms=max(0.0, _safe_float(raw.get("total_ttft_ms"), 0.0) or 0.0),
                ttft_samples=max(0, _safe_int(raw.get("ttft_samples"), 0) or 0),
                total_decode_ms=max(0.0, _safe_float(raw.get("total_decode_ms"), 0.0) or 0.0),
                total_queue_wait_ms=max(0.0, _safe_float(raw.get("total_queue_wait_ms"), 0.0) or 0.0),
                total_prompt_tokens=max(0, _safe_int(raw.get("total_prompt_tokens"), 0) or 0),
                total_completion_tokens=max(0, _safe_int(raw.get("total_completion_tokens"), 0) or 0),
                total_cached_tokens=max(0, _safe_int(raw.get("total_cached_tokens"), 0) or 0),
                last_updated_at=_safe_float(raw.get("last_updated_at")),
                context_epoch=context_epoch,
                context_invalidated_at=invalidated_at,
                last_turn=last_turn,
                last_context=last_context,
                total_cached_tokens_known=total_cached_known,
                total_cached_tokens_source=total_cached_source,
                process_generation=process_generation,
            )
        except Exception as exc:
            logger.warning("[Telemetry] SessionMetrics повреждены (%s) — fallback empty", exc)
            return cls(session_id=sid)


@dataclass(frozen=True)
class TelemetryContext:
    """Корреляция одного LLM-вызова с пользовательским ходом и сессией."""

    session_id: Optional[str]
    turn_id: str
    request_id: str
    purpose: str = "dialog"
    is_service: bool = False
    enqueued_at_mono: Optional[float] = None
    context_limit_source: str = "unknown"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ContextLimit:
    limit_tokens: int
    source: str  # chat_override | cloud_api | model_override | mode_config | model_default
    mode_target_tokens: int = 0
    model_effective_tokens: Optional[int] = None
    cloud_active: bool = False
    trim_threshold_tokens: int = 0

    @property
    def configured_limit(self) -> int:
        return int(self.limit_tokens)

    @property
    def trim_threshold(self) -> int:
        return int(self.trim_threshold_tokens)


def resolve_context_limit(
    mode: str = "assistant",
    model_name: Optional[str] = None,
    session: Optional[Dict[str, Any]] = None,
    app_config: Optional[Dict[str, Any]] = None,
) -> ContextLimit:
    """
    Public telemetry wrapper around the single context resolver.

    The actual policy lives in services.context_resolver and is also used by
    get_mode_profile(), TokenBudgetManager, ContextWindowBuilder and the LM
    client.  Local values are capped by HARDWARE_MAX_CONTEXT_LENGTH; cloud
    values keep the provider context and are reported with source="cloud_api".
    """
    from services.context_resolver import resolve_context_window

    resolved = resolve_context_window(
        mode=mode,
        model_name=model_name,
        session=session,
        app_config=app_config,
    )
    return ContextLimit(
        limit_tokens=resolved.limit_tokens,
        source=resolved.source,
        mode_target_tokens=resolved.mode_target_tokens,
        model_effective_tokens=resolved.model_effective_tokens,
        cloud_active=resolved.cloud_active,
        trim_threshold_tokens=resolved.trim_threshold_tokens,
    )


@dataclass(frozen=True)
class TelemetrySnapshot:
    revision: int
    session_id: Optional[str]
    hardware: HardwareSnapshot
    services: Dict[str, ServiceStateSnapshot]
    session: SessionMetrics
    last_turn: Optional[TurnMetrics]
    context: Optional[ContextSnapshot]
    cache: Optional[CacheState]
    updated_at: float = field(default_factory=time.time)

    @property
    def has_turn_data(self) -> bool:
        return self.last_turn is not None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "revision": self.revision,
            "session_id": self.session_id,
            "hardware": self.hardware.to_dict(),
            "services": {k: v.to_dict() for k, v in self.services.items()},
            "session": self.session.to_dict(),
            "last_turn": self.last_turn.to_dict() if self.last_turn else None,
            "context": self.context.to_dict() if self.context else None,
            "cache": self.cache.to_dict() if self.cache else None,
            "updated_at": self.updated_at,
        }

"""
Single source of truth for context-window resolution.

All callers (mode profiles, telemetry, controllers, budgets, prompt assembly
and the LM client) must resolve context limits through this module.  The
resolver combines:

  1. per-chat override (session sampling_params.context_length / context_length)
  2. cloud API / cloud model reference context
  3. local mode configuration (context_length_{mode})
  4. model-specific effective context (model_context_overrides / LayerBudgeter)
  5. fallback mode default when no explicit mode key exists

Local values are clamped by the hardware ceiling; cloud values are not tied
to the local VRAM ceiling.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional


MIN_CONTEXT_TOKENS = 4096
CONTEXT_SAFETY_TOKENS = 64
MIN_RESPONSE_RESERVE_TOKENS = 128
TRIM_THRESHOLD_RATIO = 0.9


@dataclass(frozen=True)
class ModelContextCeiling:
    """Effective context limit for a manual model override and its cap provenance."""

    context_tokens: int
    native_ctx_known: bool
    clamped_by_native: bool
    hardware_max: int


def compute_trim_threshold(limit_tokens: Any) -> int:
    """Target ceiling for the assembled history + system prompt (90% of limit)."""
    parsed = _coerce_int(limit_tokens)
    if parsed is None or parsed <= 0:
        return 0
    return int(parsed * TRIM_THRESHOLD_RATIO)


@dataclass(frozen=True)
class ContextBudget:
    """Unified context budget passed through controllers and prompt builders."""

    configured_limit: int
    trim_threshold: int
    response_reserve_tokens: int = 0
    source: str = "unknown"
    model_name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "configured_limit": int(self.configured_limit),
            "trim_threshold": int(self.trim_threshold),
            "response_reserve_tokens": int(self.response_reserve_tokens),
            "source": self.source,
        }


def build_context_budget(
    configured_limit: int,
    *,
    response_reserve_tokens: int = 0,
    source: str = "unknown",
    model_name: str = "",
) -> ContextBudget:
    """Build the single budget contract used by all three modes."""
    try:
        limit = max(0, int(configured_limit))
    except (TypeError, ValueError):
        limit = 0
    try:
        reserve = max(0, int(response_reserve_tokens or 0))
    except (TypeError, ValueError):
        reserve = 0
    return ContextBudget(
        configured_limit=limit,
        trim_threshold=compute_trim_threshold(limit),
        response_reserve_tokens=reserve,
        source=str(source or "unknown"),
        model_name=str(model_name or ""),
    )


@dataclass(frozen=True)
class ContextResolution:
    """Resolved context target together with its provenance."""

    limit_tokens: int
    source: str  # chat_override | cloud_api | model_override | mode_config | model_default
    mode_target_tokens: int = 0
    model_effective_tokens: Optional[int] = None
    cloud_active: bool = False
    mode_config_explicit: bool = False
    model_name: str = ""
    trim_threshold_tokens: int = 0
    native_ctx_known: bool = False
    clamped_by_native: bool = False

    @property
    def configured_limit(self) -> int:
        return int(self.limit_tokens)

    @property
    def trim_threshold(self) -> int:
        return int(self.trim_threshold_tokens)


def _coerce_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def normalize_context_length(
    value: Any,
    *,
    maximum: Optional[int] = None,
    fallback: int = MIN_CONTEXT_TOKENS,
) -> int:
    """Normalize a context length through the shared clamp rules."""
    parsed = _coerce_int(value)
    if parsed is None or parsed <= 0:
        parsed = int(fallback)
    parsed = max(MIN_CONTEXT_TOKENS, parsed)
    if maximum is not None:
        parsed = min(parsed, int(maximum))
    return int(parsed)


def resolve_manual_context_ceiling(
    manual_ctx: Any,
    native_ctx: Any = None,
    *,
    hardware_max: Optional[int] = None,
) -> ModelContextCeiling:
    """Clamp a manual model-context override to hardware and native GGUF limits.

    ``native_ctx_known`` distinguishes an unknown GGUF context length from a
    known one.  ``clamped_by_native`` marks that the known native ceiling was
    applied to the override calculation.
    """
    manual = _coerce_int(manual_ctx)
    if manual is None or manual <= 0:
        raise ValueError("manual context override must be a positive integer")

    maximum = _coerce_int(hardware_max)
    if maximum is None or maximum <= 0:
        from config import HARDWARE_MAX_CONTEXT_LENGTH

        maximum = int(HARDWARE_MAX_CONTEXT_LENGTH)
    if maximum <= 0:
        maximum = manual

    limit = min(manual, maximum)
    native = _coerce_int(native_ctx)
    native_known = native is not None and native > 0
    clamped_by_native = native_known
    if native_known:
        limit = min(limit, native)
    return ModelContextCeiling(
        context_tokens=int(limit),
        native_ctx_known=native_known,
        clamped_by_native=clamped_by_native,
        hardware_max=int(maximum),
    )


def _session_chat_override(session: Optional[Dict[str, Any]]) -> Optional[int]:
    if not isinstance(session, dict):
        return None
    sampling = session.get("sampling_params")
    if bool(session.get("is_custom_sampling", False)) and isinstance(sampling, dict):
        value = _coerce_int(sampling.get("context_length"))
        if value is not None and value > 0:
            return value
    value = _coerce_int(session.get("context_length"))
    if value is not None and value > 0:
        return value
    return None


def _resolve_cloud_context(
    model_name: Optional[str],
    cfg: Dict[str, Any],
) -> tuple[bool, Optional[int]]:
    try:
        from utils.config_manager import (
            get_active_cloud_config,
            is_cloud_api_enabled,
            is_cloud_model_ref,
            resolve_cloud_config_for_ref,
        )
    except Exception:
        return False, None

    is_ref = bool(is_cloud_model_ref(model_name))
    active = bool(is_cloud_api_enabled(cfg)) or is_ref
    if not active:
        return False, None

    cloud_cfg = None
    try:
        if is_ref:
            cloud_cfg = resolve_cloud_config_for_ref(model_name, cfg)
        else:
            cloud_cfg = get_active_cloud_config(cfg)
    except Exception:
        cloud_cfg = None

    raw_ctx = None
    if isinstance(cloud_cfg, dict):
        raw_ctx = cloud_cfg.get("context_length")
    if raw_ctx in (None, "", 0):
        cloud_cfg_raw = cfg.get("cloud_api") if isinstance(cfg, dict) else {}
        if isinstance(cloud_cfg_raw, dict):
            raw_ctx = cloud_cfg_raw.get("context_length")
    if raw_ctx in (None, "", 0):
        raw_ctx = 65536
    return True, normalize_context_length(raw_ctx, maximum=None, fallback=65536)


def _resolve_model_effective_context_details(
    model_name: Optional[str],
    *,
    local_max: int,
    cfg: Optional[Dict[str, Any]] = None,
) -> tuple[Optional[int], Optional[str], Optional[ModelContextCeiling]]:
    name = str(model_name or "").strip()
    if not name or name.lower().startswith("default"):
        return None, None, None

    # Prefer the explicitly supplied config (important for isolated callers
    # and tests that pass app_config without touching ConfigManager).
    try:
        from pathlib import Path
        overrides = (
            cfg.get("model_context_overrides")
            if isinstance(cfg, dict)
            else None
        )
        if isinstance(overrides, dict) and overrides:
            path_obj = Path(name)
            candidates = [name, path_obj.name, path_obj.stem]
            lower_map = {
                str(k).strip().lower(): v
                for k, v in overrides.items()
                if v is not None
            }
            for candidate in candidates:
                value = overrides.get(candidate)
                if value is None:
                    value = lower_map.get(str(candidate).strip().lower())
                parsed = _coerce_int(value)
                if parsed is not None and parsed > 0:
                    ceiling = None
                    try:
                        from services.layer_budgeter import LayerBudgeter

                        resolver = getattr(
                            LayerBudgeter,
                            "get_manual_context_ceiling",
                            None,
                        )
                        if callable(resolver):
                            candidate = resolver(name, parsed)
                            if isinstance(candidate, ModelContextCeiling):
                                ceiling = candidate
                    except Exception:
                        ceiling = None
                    if ceiling is None:
                        ceiling = resolve_manual_context_ceiling(
                            parsed,
                            None,
                            hardware_max=local_max,
                        )
                    return (
                        ceiling.context_tokens,
                        "model_override",
                        ceiling,
                    )
    except Exception:
        pass

    try:
        from services.layer_budgeter import LayerBudgeter

        # Real LayerBudgeter exposes the model-path / manual-override helpers.
        # Use them when available so unknown/missing models do not silently
        # fall back to a generic 14336 recommendation; test doubles often only
        # implement get_effective_model_context(), which remains supported.
        has_manual_override = False
        if hasattr(LayerBudgeter, "_resolve_model_path_safe") and hasattr(
            LayerBudgeter, "_get_manual_context_override"
        ):
            try:
                resolved_p = LayerBudgeter._resolve_model_path_safe(name)
                has_manual_override = (
                    LayerBudgeter._get_manual_context_override(
                        name, resolved_path=resolved_p
                    )
                    is not None
                )
            except Exception:
                resolved_p = None
                has_manual_override = False
            path_matches = False
            if resolved_p is not None and resolved_p.is_file():
                from pathlib import Path

                requested_path = Path(name)

                def _norm_stem(value: str) -> str:
                    return "".join(ch for ch in str(value).lower() if ch.isalnum())

                requested_norm = _norm_stem(requested_path.stem)
                resolved_norms = (
                    _norm_stem(resolved_p.stem),
                    _norm_stem(resolved_p.parent.name),
                )
                path_matches = bool(requested_norm) and any(
                    requested_norm == candidate
                    or requested_norm in candidate
                    for candidate in resolved_norms
                )
            if not (has_manual_override or path_matches):
                return None, None, None

        value = _coerce_int(LayerBudgeter.get_effective_model_context(name))
        if value is None or value <= 0:
            return None, None, None
        source = "model_override" if has_manual_override else "model_default"
        if source == "model_override":
            ceiling = None
            try:
                resolver = getattr(
                    LayerBudgeter,
                    "get_manual_context_ceiling",
                    None,
                )
                if callable(resolver):
                    candidate = resolver(name, value)
                    if isinstance(candidate, ModelContextCeiling):
                        ceiling = candidate
            except Exception:
                ceiling = None
            if ceiling is None:
                ceiling = resolve_manual_context_ceiling(
                    value,
                    None,
                    hardware_max=local_max,
                )
            return ceiling.context_tokens, source, ceiling
        return (
            normalize_context_length(value, maximum=local_max, fallback=value),
            source,
            None,
        )
    except Exception:
        return None, None, None


def _resolve_model_effective_context(
    model_name: Optional[str],
    *,
    local_max: int,
    cfg: Optional[Dict[str, Any]] = None,
) -> tuple[Optional[int], Optional[str]]:
    value, source, _ = _resolve_model_effective_context_details(
        model_name,
        local_max=local_max,
        cfg=cfg,
    )
    return value, source


def resolve_context_window(
    mode: str = "assistant",
    model_name: Optional[str] = None,
    session: Optional[Dict[str, Any]] = None,
    app_config: Optional[Dict[str, Any]] = None,
) -> ContextResolution:
    """Resolve the effective context target using the single project policy."""
    from config import HARDWARE_MAX_CONTEXT_LENGTH, MODE_PROFILES

    if not isinstance(app_config, dict):
        try:
            from utils.config_manager import ConfigManager
            cfg = ConfigManager.load_config() or {}
        except Exception:
            cfg = {}
    else:
        cfg = app_config

    norm = (mode or "assistant").lower().strip()
    key = "engineer" if norm.startswith("eng") else ("roleplay" if norm == "roleplay" else "assistant")
    local_max = max(MIN_CONTEXT_TOKENS, int(HARDWARE_MAX_CONTEXT_LENGTH))
    fallback_mode = int(MODE_PROFILES.get(key, {}).get("context_length", 14336) or 14336)

    cloud_active, cloud_ctx = _resolve_cloud_context(model_name, cfg)
    raw_mode = cfg.get(f"context_length_{key}")
    if raw_mode is None and key == "roleplay":
        raw_mode = cfg.get("context_length")
    explicit_mode = _coerce_int(raw_mode)
    mode_config_explicit = explicit_mode is not None and explicit_mode > 0

    model_effective: Optional[int] = None
    model_effective_source: Optional[str] = None
    model_ceiling: Optional[ModelContextCeiling] = None
    if cloud_active:
        mode_target = int(cloud_ctx or 0)
    else:
        mode_target = normalize_context_length(
            explicit_mode if mode_config_explicit else fallback_mode,
            maximum=local_max,
            fallback=fallback_mode,
        )
        (
            model_effective,
            model_effective_source,
            model_ceiling,
        ) = _resolve_model_effective_context_details(
            model_name,
            local_max=local_max,
            cfg=cfg,
        )

    chat_override = _session_chat_override(session)
    if chat_override is not None:
        limit = normalize_context_length(
            chat_override,
            maximum=None if cloud_active else local_max,
            fallback=chat_override,
        )
        source = "chat_override"
    elif cloud_active:
        limit = int(mode_target)
        source = "cloud_api"
    elif model_effective is not None and model_effective_source == "model_override":
        limit = int(model_effective)
        source = "model_override"
    elif mode_config_explicit:
        limit = int(mode_target)
        source = "mode_config"
    elif model_effective is not None:
        limit = int(model_effective)
        source = "model_default"
    else:
        limit = int(mode_target)
        source = "mode_config"

    native_ctx_known = bool(
        source == "model_override"
        and model_ceiling is not None
        and model_ceiling.native_ctx_known
    )
    clamped_by_native = bool(
        source == "model_override"
        and model_ceiling is not None
        and model_ceiling.clamped_by_native
    )
    return ContextResolution(
        limit_tokens=int(limit),
        source=source,
        mode_target_tokens=int(mode_target),
        model_effective_tokens=model_effective,
        cloud_active=bool(cloud_active),
        mode_config_explicit=bool(mode_config_explicit),
        model_name=str(model_name or ""),
        trim_threshold_tokens=compute_trim_threshold(int(limit)),
        native_ctx_known=native_ctx_known,
        clamped_by_native=clamped_by_native,
    )


__all__ = [
    "CONTEXT_SAFETY_TOKENS",
    "MIN_CONTEXT_TOKENS",
    "MIN_RESPONSE_RESERVE_TOKENS",
    "ContextResolution",
    "ContextBudget",
    "ModelContextCeiling",
    "build_context_budget",
    "compute_trim_threshold",
    "normalize_context_length",
    "resolve_manual_context_ceiling",
    "resolve_context_window",
]

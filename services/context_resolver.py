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


@dataclass(frozen=True)
class ContextResolution:
    """Resolved context target together with its provenance."""

    limit_tokens: int
    source: str  # chat_override | cloud_api | mode_config | model_default
    mode_target_tokens: int = 0
    model_effective_tokens: Optional[int] = None
    cloud_active: bool = False
    mode_config_explicit: bool = False
    model_name: str = ""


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


def _resolve_model_effective_context(
    model_name: Optional[str],
    *,
    local_max: int,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[int]:
    name = str(model_name or "").strip()
    if not name or name.lower().startswith("default"):
        return None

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
                    return normalize_context_length(
                        parsed,
                        maximum=local_max,
                        fallback=parsed,
                    )
    except Exception:
        pass

    try:
        from services.layer_budgeter import LayerBudgeter

        # Real LayerBudgeter exposes the model-path / manual-override helpers.
        # Use them when available so unknown/missing models do not silently
        # fall back to a generic 14336 recommendation; test doubles often only
        # implement get_effective_model_context(), which remains supported.
        if hasattr(LayerBudgeter, "_resolve_model_path_safe") and hasattr(
            LayerBudgeter, "_get_manual_context_override"
        ):
            try:
                resolved_p = LayerBudgeter._resolve_model_path_safe(name)
                has_override = (
                    LayerBudgeter._get_manual_context_override(
                        name, resolved_path=resolved_p
                    )
                    is not None
                )
            except Exception:
                resolved_p = None
                has_override = False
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
            if not (has_override or path_matches):
                return None

        value = _coerce_int(LayerBudgeter.get_effective_model_context(name))
        if value is None or value <= 0:
            return None
        return normalize_context_length(value, maximum=local_max, fallback=value)
    except Exception:
        return None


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

    if cloud_active:
        mode_target = int(cloud_ctx or 0)
        model_effective = None
    else:
        mode_target = normalize_context_length(
            explicit_mode if mode_config_explicit else fallback_mode,
            maximum=local_max,
            fallback=fallback_mode,
        )
        model_effective = _resolve_model_effective_context(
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
    elif not mode_config_explicit and model_effective is not None:
        limit = int(model_effective)
        source = "model_default"
    elif model_effective is not None and model_effective < mode_target:
        limit = int(model_effective)
        source = "model_default"
    else:
        limit = int(mode_target)
        source = "mode_config"

    return ContextResolution(
        limit_tokens=int(limit),
        source=source,
        mode_target_tokens=int(mode_target),
        model_effective_tokens=model_effective,
        cloud_active=bool(cloud_active),
        mode_config_explicit=bool(mode_config_explicit),
        model_name=str(model_name or ""),
    )


__all__ = [
    "CONTEXT_SAFETY_TOKENS",
    "MIN_CONTEXT_TOKENS",
    "MIN_RESPONSE_RESERVE_TOKENS",
    "ContextResolution",
    "normalize_context_length",
    "resolve_context_window",
]

"""Centralized, redacted logging helpers for Assistant tool calls."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Dict, Optional

from services.bug_report_service import sanitize_text


_WIN_ABS_PATH_RE = re.compile(r"(?i)\b[a-z]:[\\/][^\s\"'<>|]+")
_UNC_PATH_RE = re.compile(r"\\\\[^\s\"'<>|]+")
_URL_QUERY_RE = re.compile(r"(https?://[^\s?#]+)\?[^\s\"']+")


def _stable_value(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def redact_tool_text(text: Any, limit: int = 300) -> str:
    """Masks user paths, URL queries and known secrets before logging."""
    cleaned = "" if text is None else str(text)
    cleaned = _WIN_ABS_PATH_RE.sub("<PATH>", cleaned)
    cleaned = _UNC_PATH_RE.sub("<UNC_PATH>", cleaned)
    cleaned = sanitize_text(cleaned)
    cleaned = _URL_QUERY_RE.sub(r"\1?<REDACTED_QUERY>", cleaned)
    return cleaned[: max(0, int(limit))]


def tool_params_fingerprint(params: Any) -> str:
    """Returns a short non-reversible fingerprint of tool parameters."""
    canonical = _stable_value(params if isinstance(params, dict) else {})
    return hashlib.sha256(canonical.encode("utf-8", errors="replace")).hexdigest()[:16]


def log_tool_event(
    tool_name: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    status: str = "unknown",
    result: Any = None,
    duration_ms: Optional[float] = None,
    truncated: Optional[bool] = None,
    error: Optional[str] = None,
    preview: Optional[str] = None,
    logger: Optional[logging.Logger] = None,
    level: int = logging.INFO,
) -> None:
    """Logs tool metadata without raw paths, queries, parameters or secrets."""
    log = logger or logging.getLogger("NeonRoute.ToolAudit")
    params_dict = params if isinstance(params, dict) else {}
    result_text = "" if result is None else str(result)
    error_text = redact_tool_text(error, 200) if error else ""
    preview_text = redact_tool_text(preview, 240) if preview else ""
    try:
        log.log(
            level,
            "[ToolAudit] tool=%s status=%s params_keys=%s params_hash=%s "
            "duration_ms=%s result_chars=%s result_hash=%s truncated=%s "
            "error=%s preview=%s",
            tool_name,
            status,
            ",".join(sorted(params_dict.keys())),
            tool_params_fingerprint(params_dict),
            round(float(duration_ms), 1) if duration_ms is not None else "n/a",
            len(result_text),
            hashlib.sha256(result_text.encode("utf-8", errors="replace")).hexdigest()[:16],
            "n/a" if truncated is None else bool(truncated),
            error_text,
            preview_text,
        )
    except Exception:
        # Logging must never break a tool call.
        log.debug("[ToolAudit] failed to format tool log record", exc_info=True)


__all__ = [
    "redact_tool_text",
    "tool_params_fingerprint",
    "log_tool_event",
]

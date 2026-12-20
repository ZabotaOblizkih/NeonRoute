"""Read-only, scope-limited Assistant PC inspection."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

from services.sandbox_manager import SandboxManager


MAX_INSPECT_FILES = 50
MAX_INSPECT_DEPTH = 3
MAX_INSPECT_FILE_BYTES = 128 * 1024
MAX_INSPECT_SNIPPET_CHARS = 4000
INSPECT_TIMEOUT_SECONDS = 3.0

_SENSITIVE_NAMES = {".env", ".git", ".ssh"}


def _aborted(abort_event: Optional[Any]) -> bool:
    if abort_event is None:
        return False
    try:
        return bool(abort_event.is_set())
    except Exception:
        return False


def _decode_text(raw: bytes) -> str:
    if b"\x00" in raw:
        return ""
    for encoding in ("utf-8", "utf-8-sig", "cp1251"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def inspect_pc(
    scope: str,
    path: str = "",
    *,
    abort_event: Optional[Any] = None,
    max_files: int = MAX_INSPECT_FILES,
    max_depth: int = MAX_INSPECT_DEPTH,
    max_file_bytes: int = MAX_INSPECT_FILE_BYTES,
    max_snippet_chars: int = MAX_INSPECT_SNIPPET_CHARS,
    timeout_seconds: float = INSPECT_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Inspects a file or directory under one of the fixed scope aliases."""
    try:
        root, target = SandboxManager.validate_assistant_scope_path(scope, path)
    except PermissionError as exc:
        message = str(exc)
        error_code = "INVALID_SCOPE" if message.startswith("Unknown inspect_pc scope") else "INVALID_PATH"
        return {
            "status": "error",
            "error": error_code,
            "message": message,
            "truncated": False,
        }
    except FileNotFoundError:
        return {
            "status": "error",
            "error": "NOT_FOUND",
            "message": "Requested path does not exist in the selected scope.",
            "truncated": False,
        }
    except Exception as exc:
        return {
            "status": "error",
            "error": "INSPECT_FAILED",
            "message": str(exc)[:200],
            "truncated": False,
        }

    relative_path = target.relative_to(root).as_posix()
    if target.is_file():
        if _aborted(abort_event):
            return {"status": "aborted", "truncated": True, "message": "inspection aborted"}
        try:
            size = target.stat().st_size
            with open(target, "rb") as handle:
                raw = handle.read(max(0, int(max_file_bytes)))
            text = _decode_text(raw)
            truncated = bool(size > max_file_bytes or len(text) > max_snippet_chars)
            content = text[:max_snippet_chars]
        except OSError as exc:
            return {
                "status": "error",
                "error": "READ_FAILED",
                "message": str(exc)[:200],
                "truncated": False,
            }
        return {
            "status": "ok",
            "scope": str(scope).strip().lower(),
            "path": relative_path,
            "kind": "file",
            "size": size,
            "content": content,
            "truncated": truncated,
        }

    if not target.is_dir():
        return {
            "status": "error",
            "error": "INVALID_PATH",
            "message": "Requested path is neither a readable file nor directory.",
            "truncated": False,
        }

    if _aborted(abort_event):
        return {"status": "aborted", "truncated": True, "message": "inspection aborted"}

    files = []
    truncated = False
    deadline = time.monotonic() + max(0.1, float(timeout_seconds))
    for current_root, dirs, names in os.walk(str(target), followlinks=False):
        if _aborted(abort_event):
            return {"status": "aborted", "truncated": True, "message": "inspection aborted"}
        if time.monotonic() > deadline:
            truncated = True
            break
        current_path = Path(current_root)
        try:
            rel_depth = len(current_path.relative_to(target).parts)
        except ValueError:
            rel_depth = 0
        if rel_depth >= max_depth:
            if dirs:
                truncated = True
            dirs.clear()
        dirs[:] = sorted(
            d for d in dirs
            if not SandboxManager.is_ignored_directory(d)
            and d.strip().lower() not in _SENSITIVE_NAMES
            and not (current_path / d).is_symlink()
        )
        for name in sorted(names):
            if _aborted(abort_event):
                return {"status": "aborted", "truncated": True, "message": "inspection aborted"}
            if time.monotonic() > deadline:
                truncated = True
                break
            if name.lower() in _SENSITIVE_NAMES or name.startswith("~$"):
                continue
            candidate = (current_path / name).resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                # Symlink or junction escape to outside the selected scope.
                continue
            if not candidate.is_file():
                continue
            try:
                size = candidate.stat().st_size
            except OSError:
                continue
            files.append(
                {
                    "path": candidate.relative_to(root).as_posix(),
                    "size": size,
                }
            )
            if len(files) >= max_files:
                truncated = True
                break
        if truncated:
            break

    return {
        "status": "ok",
        "scope": str(scope).strip().lower(),
        "path": relative_path,
        "kind": "directory",
        "files": files,
        "file_count": len(files),
        "truncated": truncated,
        "limits": {
            "max_files": max_files,
            "max_depth": max_depth,
            "max_file_bytes": max_file_bytes,
            "max_snippet_chars": max_snippet_chars,
            "timeout_seconds": timeout_seconds,
        },
    }


__all__ = [
    "inspect_pc",
    "MAX_INSPECT_FILES",
    "MAX_INSPECT_DEPTH",
    "MAX_INSPECT_FILE_BYTES",
    "MAX_INSPECT_SNIPPET_CHARS",
    "INSPECT_TIMEOUT_SECONDS",
]

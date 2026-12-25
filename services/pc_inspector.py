"""Read-only, scope-limited Assistant PC inspection."""

from __future__ import annotations

import fnmatch
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from services.sandbox_manager import SandboxManager


MAX_INSPECT_FILES = 50
MAX_INSPECT_DEPTH = 3
MAX_INSPECT_FILE_BYTES = 128 * 1024
MAX_INSPECT_SNIPPET_CHARS = 4000
INSPECT_TIMEOUT_SECONDS = 3.0

_SENSITIVE_NAMES = {".env", ".git", ".ssh"}
_IGNORED_FILE_NAMES = {"desktop.ini", "thumbs.db"}
_IGNORED_FILE_EXTENSIONS = {
    ".dll",
    ".exe",
    ".so",
    ".pyd",
    ".msi",
    ".bin",
    ".dat",
    ".db",
    ".sqlite",
    ".qm",
    ".lnk",
    ".url",
    ".acf",
    ".tmp",
    ".bak",
    ".part",
    ".crdownload",
    ".cache",
}


def _should_ignore_file(filename: str) -> bool:
    """Returns True for sensitive, temp, OS-metadata, executable, library, or cache files."""
    lower = filename.lower()
    if lower in _SENSITIVE_NAMES or lower in _IGNORED_FILE_NAMES or filename.startswith("~$"):
        return True
    return Path(filename).suffix.lower() in _IGNORED_FILE_EXTENSIONS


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
            if _should_ignore_file(name):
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


MAX_SEARCH_FILES = 200
MAX_SEARCH_DEPTH = 4
MAX_SEARCH_MATCH_SNIPPET = 200
MAX_SEARCH_OUTPUT_CHARS = 4000
MAX_SEARCH_RESULTS = 20


def search_in_files(
    query: str,
    scope: str = "workspace",
    path: str = "",
    glob: str = "",
    max_results: int = 10,
    *,
    abort_event: Optional[Any] = None,
    max_files: int = MAX_SEARCH_FILES,
    max_depth: int = MAX_SEARCH_DEPTH,
    max_file_bytes: int = MAX_INSPECT_FILE_BYTES,
    max_snippet_chars: int = MAX_SEARCH_MATCH_SNIPPET,
    max_output_chars: int = MAX_SEARCH_OUTPUT_CHARS,
    timeout_seconds: float = INSPECT_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Case-insensitive substring search inside files within a fixed scope alias."""
    query_clean = str(query or "").strip()
    if not query_clean:
        return {
            "status": "error",
            "error": "INVALID_QUERY",
            "message": "Search query must be a non-empty string.",
            "matches": [],
            "scanned_files": 0,
            "truncated": False,
        }
    if len(query_clean) > 200:
        return {
            "status": "error",
            "error": "INVALID_QUERY",
            "message": "Search query is too long.",
            "matches": [],
            "scanned_files": 0,
            "truncated": False,
        }

    scope_norm = str(scope or "workspace").strip().lower()
    glob_norm = str(glob or "").strip().lower()
    try:
        limit = max(1, min(MAX_SEARCH_RESULTS, int(max_results)))
    except (TypeError, ValueError):
        limit = 10

    try:
        root, target = SandboxManager.validate_assistant_scope_path(scope_norm, path)
    except PermissionError as exc:
        message = str(exc)
        error_code = "INVALID_SCOPE" if message.startswith("Unknown inspect_pc scope") else "INVALID_PATH"
        return {
            "status": "error",
            "error": error_code,
            "message": "Requested scope or path is not allowed.",
            "matches": [],
            "scanned_files": 0,
            "truncated": False,
        }
    except FileNotFoundError:
        return {
            "status": "error",
            "error": "NOT_FOUND",
            "message": "Requested path does not exist in the selected scope.",
            "matches": [],
            "scanned_files": 0,
            "truncated": False,
        }
    except Exception:
        return {
            "status": "error",
            "error": "SEARCH_FAILED",
            "message": "Failed to resolve search path.",
            "matches": [],
            "scanned_files": 0,
            "truncated": False,
        }

    if _aborted(abort_event):
        return {
            "status": "aborted",
            "error": "ABORTED",
            "message": "search aborted",
            "matches": [],
            "scanned_files": 0,
            "truncated": True,
        }

    needle = query_clean.lower()
    filename_matches: List[Dict[str, Any]] = []
    content_matches: List[Dict[str, Any]] = []
    scanned_files = 0
    truncated = False
    filename_output_chars = 0
    content_output_chars = 0
    deadline = time.monotonic() + max(0.1, float(timeout_seconds))

    def _matches_glob(rel_posix: str, filename: str) -> bool:
        if not glob_norm:
            return True
        if "/" in glob_norm:
            return fnmatch.fnmatch(rel_posix.lower(), glob_norm)
        return fnmatch.fnmatch(filename.lower(), glob_norm)

    def _check_filename_match(rel_posix: str) -> None:
        nonlocal filename_output_chars, truncated
        if needle not in rel_posix.lower():
            return
        if len(filename_matches) >= limit:
            truncated = True
            return
        entry = {
            "path": rel_posix,
            "line": 0,
            "snippet": "[filename match; use inspect_pc with this scope and path to read]",
        }
        entry_cost = len(rel_posix) + len(entry["snippet"]) + 24
        if filename_output_chars + entry_cost > max_output_chars and filename_matches:
            truncated = True
            return
        filename_matches.append(entry)
        filename_output_chars += entry_cost

    def _scan_file(candidate: Path, rel_posix: str) -> None:
        nonlocal scanned_files, truncated, content_output_chars
        _check_filename_match(rel_posix)
        if len(content_matches) >= limit:
            return
        try:
            size = candidate.stat().st_size
            if size > max_file_bytes:
                return
            with open(candidate, "rb") as handle:
                raw = handle.read(max_file_bytes)
        except OSError:
            return
        text = _decode_text(raw)
        if not text:
            return
        scanned_files += 1
        for line_no, line in enumerate(text.splitlines(), start=1):
            if needle not in line.lower():
                continue
            snippet = " ".join(line.split())[:max_snippet_chars]
            entry = {"path": rel_posix, "line": line_no, "snippet": snippet}
            entry_cost = len(rel_posix) + len(snippet) + 24
            if content_output_chars + entry_cost > max_output_chars and content_matches:
                truncated = True
                return
            content_matches.append(entry)
            content_output_chars += entry_cost
            if len(content_matches) >= limit:
                truncated = True
                return

    if target.is_file():
        if target.name.lower() not in _SENSITIVE_NAMES and not target.name.startswith("~$"):
            rel_posix = target.relative_to(root).as_posix()
            if _matches_glob(rel_posix, target.name):
                _scan_file(target, rel_posix)
    elif target.is_dir():
        for current_root, dirs, names in os.walk(str(target), followlinks=False):
            if _aborted(abort_event):
                return {
                    "status": "aborted",
                    "error": "ABORTED",
                    "message": "search aborted",
                    "matches": filename_matches + content_matches,
                    "scanned_files": scanned_files,
                    "truncated": True,
                }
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
                    return {
                        "status": "aborted",
                        "error": "ABORTED",
                        "message": "search aborted",
                        "matches": filename_matches + content_matches,
                        "scanned_files": scanned_files,
                        "truncated": True,
                    }
                if time.monotonic() > deadline:
                    truncated = True
                    break
                if _should_ignore_file(name):
                    continue
                if scanned_files >= max_files:
                    truncated = True
                    break
                candidate = (current_path / name).resolve()
                try:
                    rel_posix = candidate.relative_to(root).as_posix()
                except ValueError:
                    # Symlink or junction escape to outside the selected scope.
                    continue
                if not candidate.is_file():
                    continue
                if not _matches_glob(rel_posix, name):
                    continue
                _scan_file(candidate, rel_posix)
                if truncated:
                    break
            if truncated:
                break
    else:
        return {
            "status": "error",
            "error": "INVALID_PATH",
            "message": "Requested path is neither a readable file nor directory.",
            "matches": [],
            "scanned_files": 0,
            "truncated": False,
        }

    return {
        "status": "ok",
        "scope": scope_norm,
        "matches": filename_matches + content_matches,
        "scanned_files": scanned_files,
        "truncated": truncated,
    }


__all__ = [
    "inspect_pc",
    "search_in_files",
    "MAX_INSPECT_FILES",
    "MAX_INSPECT_DEPTH",
    "MAX_INSPECT_FILE_BYTES",
    "MAX_INSPECT_SNIPPET_CHARS",
    "MAX_SEARCH_FILES",
    "MAX_SEARCH_DEPTH",
    "MAX_SEARCH_MATCH_SNIPPET",
    "MAX_SEARCH_OUTPUT_CHARS",
    "MAX_SEARCH_RESULTS",
    "INSPECT_TIMEOUT_SECONDS",
]

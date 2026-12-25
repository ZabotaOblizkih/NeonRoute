"""
services/tool_specs.py
Единый декларативный реестр инструментов (SSOT) и генератор блока промпта для режимов NeonRoute.
"""

import copy
import json
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Tuple


from urllib.parse import urlparse


SET_REMINDER_PARAMETERS_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {
            "type": "string",
            "description": "Short reminder text in the user's language.",
        },
        "time": {
            "type": "string",
            "description": (
                "When to remind: 'YYYY-MM-DD HH:MM:SS', 'HH:MM', "
                "or a relative value such as '+5m', '+1h', '+1d'."
            ),
        },
    },
    "required": ["text", "time"],
    "additionalProperties": False,
}

ASSISTANT_INSPECT_SCOPES = ("workspace", "docs", "downloads", "desktop")

INSPECT_PC_PARAMETERS_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "scope": {
            "type": "string",
            "enum": list(ASSISTANT_INSPECT_SCOPES),
            "description": "Restricted directory alias. No arbitrary search_root is accepted.",
        },
        "path": {
            "type": "string",
            "description": (
                "Optional relative path inside the selected scope. "
                "Absolute paths, '..' traversal and symlink escapes are rejected."
            ),
        },
    },
    "required": ["scope"],
    "additionalProperties": False,
}

WEB_SEARCH_PARAMETERS_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Search query.",
        },
        "scope": {
            "type": "string",
            "description": "Optional logical scope label; defaults to 'web'.",
        },
    },
    "required": ["query"],
    "additionalProperties": False,
}

GET_WEATHER_PARAMETERS_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "location": {
            "type": "string",
            "description": "City or place name (e.g., 'Moscow', 'Москва', 'London').",
        },
        "units": {
            "type": "string",
            "enum": ["metric", "imperial"],
            "description": "Optional units: 'metric' (default) or 'imperial'.",
        },
        "days": {
            "type": "integer",
            "minimum": 1,
            "maximum": 3,
            "description": "Optional forecast days (1-3, default 1).",
        },
    },
    "required": ["location"],
    "additionalProperties": False,
}

SEARCH_IN_FILES_MAX_RESULTS = 20

SEARCH_IN_FILES_PARAMETERS_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Case-insensitive text substring to search inside files.",
        },
        "scope": {
            "type": "string",
            "enum": list(ASSISTANT_INSPECT_SCOPES),
            "description": "Restricted directory alias (default: 'workspace').",
        },
        "path": {
            "type": "string",
            "description": "Optional relative subdirectory or file inside the selected scope.",
        },
        "glob": {
            "type": "string",
            "description": "Optional filename pattern filter (e.g., '*.py', '*.md').",
        },
        "max_results": {
            "type": "integer",
            "minimum": 1,
            "maximum": SEARCH_IN_FILES_MAX_RESULTS,
            "description": "Maximum number of matches to return (1-20, default 10).",
        },
    },
    "required": ["query"],
    "additionalProperties": False,
}


MANAGE_REMINDERS_MAX_LIMIT = 20
MANAGE_REMINDERS_ACTIONS = ("list", "complete", "delete")

MANAGE_REMINDERS_PARAMETERS_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": list(MANAGE_REMINDERS_ACTIONS),
            "description": (
                "Action for existing reminders: 'list', 'complete', or 'delete'. "
                "Use set_reminder to create a new reminder."
            ),
        },
        "id": {
            "type": "integer",
            "minimum": 1,
            "description": "Reminder ID (required for 'complete' and 'delete').",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": MANAGE_REMINDERS_MAX_LIMIT,
            "description": "Maximum reminders to return for 'list' (1-20, default 10).",
        },
        "include_done": {
            "type": "boolean",
            "description": "Whether 'list' includes completed reminders (default false).",
        },
    },
    "required": ["action"],
    "additionalProperties": False,
}


FETCH_WEBPAGE_MIN_CHARS = 500
FETCH_WEBPAGE_MAX_CHARS = 6000

FETCH_WEBPAGE_PARAMETERS_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {
            "type": "string",
            "description": "Public http/https URL to fetch readable text from.",
        },
        "max_chars": {
            "type": "integer",
            "minimum": FETCH_WEBPAGE_MIN_CHARS,
            "maximum": FETCH_WEBPAGE_MAX_CHARS,
            "description": "Maximum characters of extracted text (500-6000, default 3000).",
        },
    },
    "required": ["url"],
    "additionalProperties": False,
}


@dataclass
class ToolSpec:
    name: str
    mutating: bool
    allowed_modes: set[str]
    prompt_signature: str
    exposed_in_prompt_modes: set[str]
    description: str = ""
    parameters_schema: Optional[Dict[str, Any]] = None


TOOL_SPECS: Dict[str, ToolSpec] = {
    "write_file": ToolSpec(
        name="write_file",
        mutating=True,
        allowed_modes={"engineer"},
        prompt_signature='- Полная запись (<=250 строк): <<TOOL:write_file filename="...">>код<</TOOL:write_file>>',
        exposed_in_prompt_modes={"engineer"},
    ),
    "patch_file": ToolSpec(
        name="patch_file",
        mutating=True,
        allowed_modes={"engineer"},
        prompt_signature='- Точечный патч: <<TOOL:patch_file filename="...">><<<SEARCH\n...\n===\n...\n>>><</TOOL:patch_file>>',
        exposed_in_prompt_modes={"engineer"},
    ),
    "replace_symbol": ToolSpec(
        name="replace_symbol",
        mutating=True,
        allowed_modes={"engineer"},
        prompt_signature='- Замена узла (>250 строк): <<TOOL:replace_symbol filename="..." name="...">>код<</TOOL:replace_symbol>>',
        exposed_in_prompt_modes={"engineer"},
    ),
    "run_script": ToolSpec(
        name="run_script",
        mutating=True,
        allowed_modes={"engineer"},
        prompt_signature='- Запуск скрипта: <<TOOL:run_script filename="...">>',
        exposed_in_prompt_modes={"engineer"},
    ),
    "read_file": ToolSpec(
        name="read_file",
        mutating=False,
        allowed_modes={"analysis", "engineer"},
        prompt_signature='- Чтение (до 200 строк): <<TOOL:read_file filename="..." start_line="1" max_lines="200">>',
        exposed_in_prompt_modes={"analysis", "engineer"},
    ),
    "read_document": ToolSpec(
        name="read_document",
        mutating=False,
        allowed_modes={"analysis", "engineer"},
        prompt_signature='- Чтение документа: <<TOOL:read_document path="...">>',
        exposed_in_prompt_modes={"analysis", "engineer"},
    ),
    "find_files": ToolSpec(
        name="find_files",
        mutating=False,
        allowed_modes={"analysis", "engineer"},
        prompt_signature='- Поиск файлов: <<TOOL:find_files query="..." content_query="...">>',
        exposed_in_prompt_modes={"analysis", "engineer"},
    ),
    "get_ast_skeleton": ToolSpec(
        name="get_ast_skeleton",
        mutating=False,
        allowed_modes={"analysis", "engineer"},
        prompt_signature='- AST-скелет и строки: <<TOOL:get_ast_skeleton filename="...">>',
        exposed_in_prompt_modes={"analysis", "engineer"},
    ),
    "summarize_folder": ToolSpec(
        name="summarize_folder",
        mutating=False,
        allowed_modes={"analysis", "engineer"},
        prompt_signature='- Сводка папки: <<TOOL:summarize_folder path="...">>',
        exposed_in_prompt_modes={"analysis", "engineer"},
    ),
    "copy_file": ToolSpec(
        name="copy_file",
        mutating=True,
        allowed_modes={"engineer"},
        prompt_signature='- Копирование в workspace: <<TOOL:copy_file src="..." dst="...">>',
        exposed_in_prompt_modes=set(),
    ),
    "open_explorer": ToolSpec(
        name="open_explorer",
        mutating=True,
        allowed_modes=set(),
        prompt_signature="",
        exposed_in_prompt_modes=set(),
    ),
    "set_reminder": ToolSpec(
        name="set_reminder",
        mutating=True,
        allowed_modes={"assistant"},
        prompt_signature='- Напоминание: <<TOOL:set_reminder text="краткая суть" time="YYYY-MM-DD HH:MM:SS">> (или +5m, +1h, +1d)',
        exposed_in_prompt_modes={"assistant"},
        description="Create a one-off reminder for the user at the requested local date/time.",
        parameters_schema=SET_REMINDER_PARAMETERS_SCHEMA,
    ),
    "inspect_pc": ToolSpec(
        name="inspect_pc",
        mutating=False,
        allowed_modes={"assistant"},
        prompt_signature="",
        exposed_in_prompt_modes=set(),
        description=(
            "Read-only listing of a directory or reading a local file's text content "
            "within a restricted alias (workspace, docs, downloads, desktop)."
        ),
        parameters_schema=INSPECT_PC_PARAMETERS_SCHEMA,
    ),
    "web_search": ToolSpec(
        name="web_search",
        mutating=False,
        allowed_modes={"assistant"},
        prompt_signature="",
        exposed_in_prompt_modes=set(),
        description=(
            "Read-only web search returning a small title/url/snippet list. "
            "If status is 'provider_blocked' and results are empty, honestly state that "
            "search is unavailable and never invent facts, prices, or reviews. "
            "If a result has fallback=true, explicitly name the fallback provider and "
            "do not present it as live search results. "
            "Use needs_fetch/fetch_candidates to decide whether fetch_webpage is warranted; "
            "never invent names or facts not present in the returned results."
        ),
        parameters_schema=WEB_SEARCH_PARAMETERS_SCHEMA,
    ),
    "get_weather": ToolSpec(
        name="get_weather",
        mutating=False,
        allowed_modes={"assistant"},
        prompt_signature="",
        exposed_in_prompt_modes=set(),
        description="Read-only current weather and short forecast (1-3 days) for a city or location.",
        parameters_schema=GET_WEATHER_PARAMETERS_SCHEMA,
    ),
    "search_in_files": ToolSpec(
        name="search_in_files",
        mutating=False,
        allowed_modes={"assistant"},
        prompt_signature="",
        exposed_in_prompt_modes=set(),
        description=(
            "Read-only search by filename/path and text inside files within a restricted alias "
            "(workspace, docs, downloads, desktop). Use inspect_pc to read a matched file."
        ),
        parameters_schema=SEARCH_IN_FILES_PARAMETERS_SCHEMA,
    ),
    "manage_reminders": ToolSpec(
        name="manage_reminders",
        mutating=True,
        allowed_modes={"assistant"},
        prompt_signature="",
        exposed_in_prompt_modes=set(),
        description=(
            "List, complete, or delete existing reminders. "
            "Do not use to create new reminders (use set_reminder)."
        ),
        parameters_schema=MANAGE_REMINDERS_PARAMETERS_SCHEMA,
    ),
    "fetch_webpage": ToolSpec(
        name="fetch_webpage",
        mutating=False,
        allowed_modes={"assistant"},
        prompt_signature="",
        exposed_in_prompt_modes=set(),
        description=(
            "Read-only fetch of readable text from a public http/https webpage URL "
            "(not for local files; use inspect_pc for local files)."
        ),
        parameters_schema=FETCH_WEBPAGE_PARAMETERS_SCHEMA,
    ),
    "git_checkpoint": ToolSpec(
        name="git_checkpoint",
        mutating=True,
        allowed_modes={"engineer"},
        prompt_signature='- Git-чекпоинт: <<TOOL:git_checkpoint message="...">>',
        exposed_in_prompt_modes=set(),
    ),
}


def normalize_tool_mode(mode: Optional[Any]) -> Optional[str]:
    if mode is None:
        return None
    raw = mode.value if hasattr(mode, "value") else str(mode)
    norm = raw.strip().lower()
    return norm or None


def is_tool_allowed(tool_name: str, mode: Optional[Any]) -> Tuple[bool, str]:
    name = (tool_name or "").strip().lower()
    mode_norm = normalize_tool_mode(mode)
    if mode_norm is None:
        return True, ""
    spec = TOOL_SPECS.get(name)
    if spec is None:
        return False, f"Неизвестный инструмент: '{name}'"
    if mode_norm not in spec.allowed_modes:
        return False, f"Инструмент '{name}' запрещён в режиме '{mode_norm}'."
    return True, ""


def render_tools_prompt(mode: str, names: Optional[Iterable[str]] = None) -> str:
    m = normalize_tool_mode(mode) or ""
    lines = []
    if names is not None:
        seen = set()
        for raw_n in names:
            n = str(raw_n or "").strip().lower()
            if not n or n in seen or n not in TOOL_SPECS:
                continue
            seen.add(n)
            spec = TOOL_SPECS[n]
            if m in spec.allowed_modes and spec.prompt_signature:
                lines.append(spec.prompt_signature)
    else:
        for spec in TOOL_SPECS.values():
            if m in spec.exposed_in_prompt_modes and spec.prompt_signature:
                lines.append(spec.prompt_signature)
    return "\n".join(lines)


def build_tool_schema(tool_name: str) -> Optional[Dict[str, Any]]:
    """Builds an OpenAI-compatible function tool schema from the registry."""
    spec = TOOL_SPECS.get((tool_name or "").strip().lower())
    if spec is None or not spec.parameters_schema:
        return None
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description or spec.prompt_signature,
            "parameters": copy.deepcopy(spec.parameters_schema),
        },
    }


def build_tool_schemas(
    mode: Optional[str] = None,
    names: Optional[Iterable[str]] = None,
) -> list[Dict[str, Any]]:
    """Returns tool schemas allowed for a mode, in registry/name order."""
    mode_norm = normalize_tool_mode(mode)
    if names is not None:
        selected_names = [str(name or "").strip().lower() for name in names]
    else:
        selected_names = list(TOOL_SPECS.keys())
    schemas: list[Dict[str, Any]] = []
    for name in selected_names:
        spec = TOOL_SPECS.get(name)
        if spec is None or not spec.parameters_schema:
            continue
        if mode_norm is not None and mode_norm not in spec.allowed_modes:
            continue
        schema = build_tool_schema(name)
        if schema:
            schemas.append(schema)
    return schemas


def _parse_json_object(arguments: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if isinstance(arguments, str):
        raw_text = arguments.strip()
        if not raw_text:
            return None, "empty arguments"
        try:
            data = json.loads(raw_text)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None, "invalid JSON"
    elif isinstance(arguments, dict):
        data = arguments
    else:
        return None, "arguments must be a JSON object"

    if not isinstance(data, dict):
        return None, "arguments must be a JSON object"
    return data, None


def parse_set_reminder_arguments(arguments: Any) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """Safely parses and validates set_reminder arguments without raising."""
    data, error = _parse_json_object(arguments)
    if error:
        return None, error
    unexpected = sorted(set(data) - {"text", "time"})
    if unexpected:
        return None, f"unexpected argument(s): {', '.join(unexpected)}"
    text = data.get("text")
    time_value = data.get("time")
    if not isinstance(text, str) or not text.strip():
        return None, "text must be a non-empty string"
    if not isinstance(time_value, str) or not time_value.strip():
        return None, "time must be a non-empty string"
    return {"text": text.strip(), "time": time_value.strip()}, None


def parse_inspect_pc_arguments(arguments: Any) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """Safely parses inspect_pc arguments and validates the restricted scope alias."""
    data, error = _parse_json_object(arguments)
    if error:
        return None, error
    unexpected = sorted(set(data) - {"scope", "path"})
    if unexpected:
        return None, f"unexpected argument(s): {', '.join(unexpected)}"
    scope = data.get("scope")
    if not isinstance(scope, str) or scope.strip().lower() not in ASSISTANT_INSPECT_SCOPES:
        return None, "scope must be one of: " + ", ".join(ASSISTANT_INSPECT_SCOPES)
    path = data.get("path", "")
    if path is None:
        path = ""
    if not isinstance(path, str):
        return None, "path must be a string"
    return {"scope": scope.strip().lower(), "path": path.strip()}, None


def parse_web_search_arguments(arguments: Any) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """Safely parses web_search arguments without allowing arbitrary keys."""
    data, error = _parse_json_object(arguments)
    if error:
        return None, error
    unexpected = sorted(set(data) - {"query", "scope"})
    if unexpected:
        return None, f"unexpected argument(s): {', '.join(unexpected)}"
    query = data.get("query")
    if not isinstance(query, str) or not query.strip():
        return None, "query must be a non-empty string"
    if len(query.strip()) > 500:
        return None, "query is too long"
    scope = data.get("scope", "web")
    if scope is None:
        scope = "web"
    if not isinstance(scope, str) or not scope.strip():
        return None, "scope must be a non-empty string"
    if len(scope.strip()) > 32:
        return None, "scope is too long"
    return {"query": query.strip(), "scope": scope.strip().lower()}, None


def parse_get_weather_arguments(arguments: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Safely parses and validates get_weather arguments."""
    data, error = _parse_json_object(arguments)
    if error:
        return None, error
    unexpected = sorted(set(data) - {"location", "units", "days"})
    if unexpected:
        return None, f"unexpected argument(s): {', '.join(unexpected)}"
    location = data.get("location")
    if not isinstance(location, str) or not location.strip():
        return None, "location must be a non-empty string"
    location_clean = " ".join(location.split()).strip()
    if len(location_clean) > 120:
        return None, "location is too long"
    units = data.get("units", "metric")
    if units is None:
        units = "metric"
    if not isinstance(units, str) or units.strip().lower() not in ("metric", "imperial"):
        return None, "units must be 'metric' or 'imperial'"
    days = data.get("days", 1)
    if days is None:
        days = 1
    if isinstance(days, bool) or not isinstance(days, int):
        return None, "days must be an integer between 1 and 3"
    if days < 1 or days > 3:
        return None, "days must be an integer between 1 and 3"
    return {
        "location": location_clean,
        "units": units.strip().lower(),
        "days": days,
    }, None


def parse_search_in_files_arguments(arguments: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Safely parses and validates search_in_files arguments."""
    data, error = _parse_json_object(arguments)
    if error:
        return None, error
    unexpected = sorted(set(data) - {"query", "scope", "path", "glob", "max_results"})
    if unexpected:
        return None, f"unexpected argument(s): {', '.join(unexpected)}"
    query = data.get("query")
    if not isinstance(query, str) or not query.strip():
        return None, "query must be a non-empty string"
    query_clean = query.strip()
    if len(query_clean) > 200:
        return None, "query is too long"
    scope = data.get("scope", "workspace")
    if scope is None:
        scope = "workspace"
    if not isinstance(scope, str) or scope.strip().lower() not in ASSISTANT_INSPECT_SCOPES:
        return None, "scope must be one of: " + ", ".join(ASSISTANT_INSPECT_SCOPES)
    path = data.get("path", "")
    if path is None:
        path = ""
    if not isinstance(path, str):
        return None, "path must be a string"
    glob_pat = data.get("glob", "")
    if glob_pat is None:
        glob_pat = ""
    if not isinstance(glob_pat, str):
        return None, "glob must be a string"
    glob_clean = glob_pat.strip()
    if len(glob_clean) > 64:
        return None, "glob is too long"
    max_results = data.get("max_results", 10)
    if max_results is None:
        max_results = 10
    if isinstance(max_results, bool) or not isinstance(max_results, int):
        return None, f"max_results must be an integer between 1 and {SEARCH_IN_FILES_MAX_RESULTS}"
    if max_results < 1 or max_results > SEARCH_IN_FILES_MAX_RESULTS:
        return None, f"max_results must be an integer between 1 and {SEARCH_IN_FILES_MAX_RESULTS}"
    return {
        "query": query_clean,
        "scope": scope.strip().lower(),
        "path": path.strip(),
        "glob": glob_clean,
        "max_results": max_results,
    }, None


def parse_manage_reminders_arguments(arguments: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Safely parses and validates manage_reminders arguments."""
    data, error = _parse_json_object(arguments)
    if error:
        return None, error
    unexpected = sorted(set(data) - {"action", "id", "limit", "include_done"})
    if unexpected:
        return None, f"unexpected argument(s): {', '.join(unexpected)}"
    action = data.get("action")
    if not isinstance(action, str) or action.strip().lower() not in MANAGE_REMINDERS_ACTIONS:
        return None, "action must be one of: " + ", ".join(MANAGE_REMINDERS_ACTIONS)
    action_norm = action.strip().lower()

    raw_id = data.get("id")
    if action_norm in ("complete", "delete"):
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id < 1:
            return None, "id must be a positive integer for complete/delete"
        reminder_id: Optional[int] = raw_id
    else:
        if raw_id is not None:
            return None, "id is only allowed for complete/delete"
        reminder_id = None

    limit = data.get("limit", 10)
    if limit is None:
        limit = 10
    if isinstance(limit, bool) or not isinstance(limit, int):
        return None, f"limit must be an integer between 1 and {MANAGE_REMINDERS_MAX_LIMIT}"
    if limit < 1 or limit > MANAGE_REMINDERS_MAX_LIMIT:
        return None, f"limit must be an integer between 1 and {MANAGE_REMINDERS_MAX_LIMIT}"

    include_done = data.get("include_done", False)
    if include_done is None:
        include_done = False
    if not isinstance(include_done, bool):
        return None, "include_done must be a boolean"

    return {
        "action": action_norm,
        "id": reminder_id,
        "limit": limit,
        "include_done": include_done,
    }, None


def parse_fetch_webpage_arguments(arguments: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Safely parses and validates fetch_webpage arguments."""
    data, error = _parse_json_object(arguments)
    if error:
        return None, error
    unexpected = sorted(set(data) - {"url", "max_chars"})
    if unexpected:
        return None, f"unexpected argument(s): {', '.join(unexpected)}"
    raw_url = data.get("url")
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None, "url must be a non-empty string"
    url = raw_url.strip()
    if len(url) > 2048:
        return None, "url is too long"
    try:
        parsed = urlparse(url)
    except Exception:
        return None, "url is invalid"
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None, "url must use http or https scheme with a valid host"

    max_chars = data.get("max_chars", 3000)
    if max_chars is None:
        max_chars = 3000
    if isinstance(max_chars, bool) or not isinstance(max_chars, int):
        return None, f"max_chars must be an integer between {FETCH_WEBPAGE_MIN_CHARS} and {FETCH_WEBPAGE_MAX_CHARS}"
    if max_chars < FETCH_WEBPAGE_MIN_CHARS or max_chars > FETCH_WEBPAGE_MAX_CHARS:
        return None, f"max_chars must be an integer between {FETCH_WEBPAGE_MIN_CHARS} and {FETCH_WEBPAGE_MAX_CHARS}"
    return {"url": url, "max_chars": max_chars}, None


__all__ = [
    "ToolSpec",
    "TOOL_SPECS",
    "SET_REMINDER_PARAMETERS_SCHEMA",
    "ASSISTANT_INSPECT_SCOPES",
    "INSPECT_PC_PARAMETERS_SCHEMA",
    "WEB_SEARCH_PARAMETERS_SCHEMA",
    "GET_WEATHER_PARAMETERS_SCHEMA",
    "SEARCH_IN_FILES_MAX_RESULTS",
    "SEARCH_IN_FILES_PARAMETERS_SCHEMA",
    "MANAGE_REMINDERS_MAX_LIMIT",
    "MANAGE_REMINDERS_ACTIONS",
    "MANAGE_REMINDERS_PARAMETERS_SCHEMA",
    "FETCH_WEBPAGE_MIN_CHARS",
    "FETCH_WEBPAGE_MAX_CHARS",
    "FETCH_WEBPAGE_PARAMETERS_SCHEMA",
    "normalize_tool_mode",
    "is_tool_allowed",
    "render_tools_prompt",
    "build_tool_schema",
    "build_tool_schemas",
    "parse_set_reminder_arguments",
    "parse_inspect_pc_arguments",
    "parse_web_search_arguments",
    "parse_get_weather_arguments",
    "parse_search_in_files_arguments",
    "parse_manage_reminders_arguments",
    "parse_fetch_webpage_arguments",
]

"""
services/tool_specs.py
Единый декларативный реестр инструментов (SSOT) и генератор блока промпта для режимов NeonRoute.
"""

import copy
import json
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Tuple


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
            "Read-only inspection of a restricted directory alias "
            "(workspace, docs, downloads, desktop)."
        ),
        parameters_schema=INSPECT_PC_PARAMETERS_SCHEMA,
    ),
    "web_search": ToolSpec(
        name="web_search",
        mutating=False,
        allowed_modes={"assistant"},
        prompt_signature="",
        exposed_in_prompt_modes=set(),
        description="Read-only web search returning a small title/url/snippet list.",
        parameters_schema=WEB_SEARCH_PARAMETERS_SCHEMA,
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


__all__ = [
    "ToolSpec",
    "TOOL_SPECS",
    "SET_REMINDER_PARAMETERS_SCHEMA",
    "ASSISTANT_INSPECT_SCOPES",
    "INSPECT_PC_PARAMETERS_SCHEMA",
    "WEB_SEARCH_PARAMETERS_SCHEMA",
    "normalize_tool_mode",
    "is_tool_allowed",
    "render_tools_prompt",
    "build_tool_schema",
    "build_tool_schemas",
    "parse_set_reminder_arguments",
    "parse_inspect_pc_arguments",
    "parse_web_search_arguments",
]

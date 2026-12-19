"""
Presentation metadata for DSH tools shown in NeonRoute's Engineer UI.

This module is deliberately free of Qt and qfluentwidgets imports. It is the
single source of truth for Russian labels, detail extraction, status wording
and the inspector action policy. UI adapters resolve ``icon_key`` to a
``FluentIcon`` through ``ui.common.tool_icons``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


logger = logging.getLogger("NeonRoute.ToolPresentation")

DETAIL_MAX_CHARS = 60
UNKNOWN_TOOL_TITLE = "Инструмент"
EXTERNAL_TOOL_TITLE = "Внешний инструмент"

# Canonical semantic kinds. They select parsers; UI code must not branch on
# concrete tool names.
SEMANTIC_FILE = "file"
SEMANTIC_IMAGE = "image"
SEMANTIC_PATCH = "patch"
SEMANTIC_SEARCH = "search"
SEMANTIC_SHELL = "shell"
SEMANTIC_PRESENT = "present"
SEMANTIC_GENERIC = "generic"

# Detail extraction modes.
DETAIL_NONE = "none"
DETAIL_FILE = "file"
DETAIL_FILE_LIST = "file_list"
DETAIL_COMMAND = "command"
DETAIL_PATTERN = "pattern"
DETAIL_QUERIES = "queries"
DETAIL_URL = "url"
DETAIL_TEXT = "text"
DETAIL_TODO = "todo"
DETAIL_OBJECTIVE = "objective"
DETAIL_GOAL_ACTION = "goal_action"
DETAIL_JOB = "job"
DETAIL_QUESTION = "question"
DETAIL_WORKFLOW = "workflow"
DETAIL_METHOD = "method"
DETAIL_PLUGIN = "plugin"
DETAIL_SCHEDULE = "schedule"
DETAIL_SCHEDULE_EDIT = "schedule_edit"
DETAIL_FILE_FORMAT = "file_format"
DETAIL_WAIT = "wait"
DETAIL_PLAN = "plan"
DETAIL_TEAM_TASK = "team_task"
DETAIL_MODEL_ROUTE = "model_route"


_FILE_ARG_KEYS = ("file_path", "path", "filename", "file")
_INSPECTOR_TEXT_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyw",
        ".txt",
        ".md",
        ".rst",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".csv",
        ".tsv",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".less",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".vue",
        ".svelte",
        ".sql",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".psm1",
        ".bat",
        ".cmd",
        ".xml",
        ".log",
        ".java",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cs",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".kt",
        ".swift",
    }
)
_INSPECTOR_TEXT_NAMES = frozenset({".env", ".gitignore", "Dockerfile", "Makefile"})


@dataclass(frozen=True)
class InspectorPolicy:
    """Whether a step may offer the "В инспектор" action."""

    allowed: bool = False
    single_file_only: bool = True
    text_only: bool = True

    def __bool__(self) -> bool:
        return self.allowed


@dataclass(frozen=True)
class ToolPresentation:
    """Static description of one DSH tool in the Engineer UI."""

    title: str
    icon_key: str
    detail_kind: str
    arg_keys: Tuple[str, ...] = ()
    semantic_kind: str = SEMANTIC_GENERIC
    inspector_policy: InspectorPolicy = InspectorPolicy()
    path_keys: Tuple[str, ...] = ()
    line_keys: Tuple[str, ...] = ()
    test_run_title: str = ""
    aliases: Tuple[str, ...] = ()


def _inspector() -> InspectorPolicy:
    return InspectorPolicy(allowed=True, single_file_only=True, text_only=True)


TOOL_PRESENTATIONS: Dict[str, ToolPresentation] = {
    # Files and search
    "read": ToolPresentation(
        title="Чтение файла",
        icon_key="DOCUMENT",
        detail_kind=DETAIL_FILE,
        arg_keys=_FILE_ARG_KEYS,
        semantic_kind=SEMANTIC_FILE,
        inspector_policy=_inspector(),
        path_keys=_FILE_ARG_KEYS,
        line_keys=("offset",),
    ),
    "write": ToolPresentation(
        title="Запись файла",
        icon_key="SAVE",
        detail_kind=DETAIL_FILE,
        arg_keys=_FILE_ARG_KEYS,
        semantic_kind=SEMANTIC_FILE,
        inspector_policy=_inspector(),
        path_keys=_FILE_ARG_KEYS,
    ),
    "edit": ToolPresentation(
        title="Правка файла",
        icon_key="PENCIL_INK",
        detail_kind=DETAIL_FILE,
        arg_keys=_FILE_ARG_KEYS,
        semantic_kind=SEMANTIC_FILE,
        inspector_policy=_inspector(),
        path_keys=_FILE_ARG_KEYS,
    ),
    "apply_patch": ToolPresentation(
        title="Изменение файлов",
        icon_key="EDIT",
        detail_kind=DETAIL_FILE_LIST,
        arg_keys=("input",),
        semantic_kind=SEMANTIC_PATCH,
        inspector_policy=_inspector(),
    ),
    "read_image": ToolPresentation(
        title="Просмотр изображения",
        icon_key="PHOTO",
        detail_kind=DETAIL_FILE,
        arg_keys=("file_path", "path"),
        semantic_kind=SEMANTIC_IMAGE,
        path_keys=("file_path", "path"),
    ),
    "glob": ToolPresentation(
        title="Поиск файлов",
        icon_key="SEARCH",
        detail_kind=DETAIL_PATTERN,
        arg_keys=("pattern", "path"),
        semantic_kind=SEMANTIC_SEARCH,
        path_keys=("path",),
    ),
    "grep": ToolPresentation(
        title="Поиск по коду",
        icon_key="SEARCH",
        detail_kind=DETAIL_PATTERN,
        arg_keys=("pattern", "path", "include"),
        semantic_kind=SEMANTIC_SEARCH,
        path_keys=("path",),
    ),
    # Terminal and background jobs
    "pwsh": ToolPresentation(
        title="Команда PowerShell",
        icon_key="COMMAND_PROMPT",
        detail_kind=DETAIL_COMMAND,
        arg_keys=("description", "command"),
        semantic_kind=SEMANTIC_SHELL,
        test_run_title="Запуск тестов",
    ),
    "job_output": ToolPresentation(
        title="Вывод фоновой задачи",
        icon_key="DOCUMENT",
        detail_kind=DETAIL_JOB,
        arg_keys=("job_id",),
    ),
    "job_list": ToolPresentation(
        title="Фоновые задачи",
        icon_key="TILES",
        detail_kind=DETAIL_NONE,
    ),
    "job_kill": ToolPresentation(
        title="Остановка фоновой задачи",
        icon_key="CANCEL",
        detail_kind=DETAIL_JOB,
        arg_keys=("job_id",),
    ),
    # Planning, results and user interaction
    "todo_write": ToolPresentation(
        title="Обновление плана задач",
        icon_key="CHECKBOX",
        detail_kind=DETAIL_TODO,
        arg_keys=("todos",),
    ),
    "present": ToolPresentation(
        title="Файлы результата",
        icon_key="FOLDER",
        detail_kind=DETAIL_FILE_LIST,
        arg_keys=("files",),
        semantic_kind=SEMANTIC_PRESENT,
        inspector_policy=_inspector(),
    ),
    "ask_user_question": ToolPresentation(
        title="Вопрос пользователю",
        icon_key="QUESTION",
        detail_kind=DETAIL_QUESTION,
        arg_keys=("questions",),
    ),
    "skill": ToolPresentation(
        title="Загрузка навыка",
        icon_key="EDUCATION",
        detail_kind=DETAIL_TEXT,
        arg_keys=("name",),
    ),
    "get_goal": ToolPresentation(
        title="Текущая цель",
        icon_key="FLAG",
        detail_kind=DETAIL_NONE,
    ),
    "create_goal": ToolPresentation(
        title="Создание цели",
        icon_key="FLAG",
        detail_kind=DETAIL_OBJECTIVE,
        arg_keys=("objective",),
    ),
    "update_goal": ToolPresentation(
        title="Обновление цели",
        icon_key="SYNC",
        detail_kind=DETAIL_GOAL_ACTION,
        arg_keys=("action", "objective", "blocked_reason"),
    ),
    # Web, agents and automation
    "web_search": ToolPresentation(
        title="Поиск в интернете",
        icon_key="GLOBE",
        detail_kind=DETAIL_QUERIES,
        arg_keys=("queries",),
    ),
    "web_fetch": ToolPresentation(
        title="Загрузка страницы",
        icon_key="LINK",
        detail_kind=DETAIL_URL,
        arg_keys=("url",),
    ),
    "workflow": ToolPresentation(
        title="Сценарий автоматизации",
        icon_key="PLAY",
        detail_kind=DETAIL_WORKFLOW,
        arg_keys=("meta",),
    ),
    "subagent": ToolPresentation(
        title="Запуск субагента",
        icon_key="ROBOT",
        detail_kind=DETAIL_TEXT,
        arg_keys=("description", "name"),
    ),
    "subagent_fork": ToolPresentation(
        title="Ответвление субагента",
        icon_key="ROBOT",
        detail_kind=DETAIL_TEXT,
        arg_keys=("description", "name"),
    ),
    "list_agents": ToolPresentation(
        title="Список агентов",
        icon_key="PEOPLE",
        detail_kind=DETAIL_NONE,
    ),
    "wait_agent": ToolPresentation(
        title="Ожидание агента",
        icon_key="STOP_WATCH",
        detail_kind=DETAIL_WAIT,
        arg_keys=("timeout_ms",),
    ),
    "send_message": ToolPresentation(
        title="Сообщение агенту",
        icon_key="MESSAGE",
        detail_kind=DETAIL_TEXT,
        arg_keys=("agent",),
    ),
    "schedule_create": ToolPresentation(
        title="Создание напоминания",
        icon_key="CALENDAR",
        detail_kind=DETAIL_SCHEDULE,
        arg_keys=("title", "rrule", "target"),
    ),
    "schedule_list": ToolPresentation(
        title="Список напоминаний",
        icon_key="CALENDAR",
        detail_kind=DETAIL_NONE,
    ),
    "schedule_view": ToolPresentation(
        title="Просмотр напоминания",
        icon_key="CALENDAR",
        detail_kind=DETAIL_TEXT,
        arg_keys=("id",),
    ),
    "schedule_edit": ToolPresentation(
        title="Изменение напоминания",
        icon_key="CALENDAR",
        detail_kind=DETAIL_SCHEDULE_EDIT,
        arg_keys=("id", "action", "title"),
    ),
    # Diagnostics and Office
    "cordis_inspect": ToolPresentation(
        title="Диагностика API",
        icon_key="DEVELOPER_TOOLS",
        detail_kind=DETAIL_METHOD,
        arg_keys=("query",),
    ),
    "plugin_manager": ToolPresentation(
        title="Управление плагинами",
        icon_key="APPLICATION",
        detail_kind=DETAIL_PLUGIN,
        arg_keys=("action", "target"),
    ),
    "document_render": ToolPresentation(
        title="Рендер документа",
        icon_key="DOCUMENT",
        detail_kind=DETAIL_FILE,
        arg_keys=("input",),
        semantic_kind=SEMANTIC_FILE,
        path_keys=("input",),
    ),
    "document_convert": ToolPresentation(
        title="Конвертация документа",
        icon_key="SYNC",
        detail_kind=DETAIL_FILE_FORMAT,
        arg_keys=("input", "format"),
        semantic_kind=SEMANTIC_FILE,
        path_keys=("input",),
    ),
    "document_recalculate": ToolPresentation(
        title="Пересчёт формул",
        icon_key="SYNC",
        detail_kind=DETAIL_FILE,
        arg_keys=("input",),
        semantic_kind=SEMANTIC_FILE,
        path_keys=("input",),
    ),
    # Conditional / mode-specific DSH tools
    "exit_plan_mode": ToolPresentation(
        title="Утверждение плана",
        icon_key="ACCEPT",
        detail_kind=DETAIL_PLAN,
        arg_keys=("plan",),
    ),
    "team_task_create": ToolPresentation(
        title="Новая задача команды",
        icon_key="PEOPLE",
        detail_kind=DETAIL_TEXT,
        arg_keys=("subject",),
    ),
    "team_task_list": ToolPresentation(
        title="Задачи команды",
        icon_key="PEOPLE",
        detail_kind=DETAIL_NONE,
    ),
    "team_task_get": ToolPresentation(
        title="Просмотр задачи",
        icon_key="PEOPLE",
        detail_kind=DETAIL_TEAM_TASK,
        arg_keys=("task_id",),
    ),
    "team_task_update": ToolPresentation(
        title="Изменение задачи",
        icon_key="PEOPLE",
        detail_kind=DETAIL_TEAM_TASK,
        arg_keys=("task_id", "action"),
    ),
    "load_workspace_dependencies": ToolPresentation(
        title="Проверка окружения",
        icon_key="UNIT",
        detail_kind=DETAIL_NONE,
    ),
    "list_subagent_models": ToolPresentation(
        title="Модели субагентов",
        icon_key="ROBOT",
        detail_kind=DETAIL_MODEL_ROUTE,
        arg_keys=("provider", "model"),
    ),
    "interrupt_agent": ToolPresentation(
        title="Остановка агента",
        icon_key="CANCEL",
        detail_kind=DETAIL_TEXT,
        arg_keys=("agent",),
    ),
}


@dataclass(frozen=True)
class ToolStepView:
    """Rendered view of one tool step, independent of any Qt widget."""

    tool_name: str
    title: str
    detail: str = ""
    detail_full: str = ""
    tooltip: str = ""
    icon_key: str = "DEVELOPER_TOOLS"
    status: str = "unknown"
    status_label: str = "Неизвестно"
    semantic_kind: str = SEMANTIC_GENERIC
    is_test_run: bool = False
    show_inspector: bool = False
    file_path: Optional[str] = None
    inspect_path: Optional[str] = None
    line_number: Optional[int] = None

    @property
    def label(self) -> str:
        return f"{self.title} · {self.detail}" if self.detail else self.title


_STATUS_ALIASES = {
    "running": "running",
    "progress": "running",
    "active": "running",
    "in_progress": "running",
    "completed": "completed",
    "complete": "completed",
    "done": "completed",
    "success": "completed",
    "succeeded": "completed",
    "error": "error",
    "failed": "error",
    "failure": "error",
    "fail": "error",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "aborted": "cancelled",
    "stopped": "cancelled",
}
STATUS_LABELS = {
    "running": "Выполняется",
    "completed": "Готово",
    "error": "Ошибка",
    "cancelled": "Остановлено",
    "unknown": "Неизвестно",
}
STATUS_ICON_KEYS = {
    "running": "SYNC",
    "completed": "ACCEPT",
    "error": "CANCEL",
    "cancelled": "PAUSE",
    "unknown": "INFO",
}

_warned_unknown_tools: set[str] = set()
_unknown_warning_lock = threading.Lock()
_PATCH_FILE_RE = re.compile(
    r"\*\*\*\s*(?:Add|Update|Delete)\s+File:\s*([^\r\n]+)",
    flags=re.IGNORECASE,
)
_PATCH_MOVE_RE = re.compile(
    r"\*\*\*\s*Move\s+to:\s*([^\r\n]+)",
    flags=re.IGNORECASE,
)

_GOAL_ACTION_LABELS = {
    "edit": "Правка цели",
    "pause": "Пауза",
    "resume": "Возобновление",
    "complete": "Завершение",
    "blocked": "Блокировка",
}
_PLUGIN_ACTION_LABELS = {
    "list_plugins": "Список плагинов",
    "list_bundles": "Список бандлов",
    "set_plugin": "Изменение плагина",
    "set_bundle": "Изменение бандла",
    "install_bundle": "Установка бандла",
    "remove_bundle": "Удаление бандла",
    "list_version_exemptions": "Список исключений версий",
    "set_version_exemption": "Изменение исключения версии",
}
_SCHEDULE_ACTION_LABELS = {
    "update": "изменение",
    "delete": "удаление",
}


def normalize_tool_status(status: Any) -> str:
    """Normalize every historical/status alias to a canonical status."""

    raw = str(status or "").strip().lower()
    return _STATUS_ALIASES.get(raw, "unknown")


def get_status_label(status: Any) -> str:
    return STATUS_LABELS[normalize_tool_status(status)]


def get_status_icon_key(status: Any) -> str:
    return STATUS_ICON_KEYS[normalize_tool_status(status)]


def get_tool_presentation(tool_name: Any) -> Optional[ToolPresentation]:
    raw = str(tool_name or "").strip()
    if not raw:
        return None
    return TOOL_PRESENTATIONS.get(raw.lower())


def is_mcp_tool(tool_name: Any) -> bool:
    return str(tool_name or "").strip().lower().startswith("mcp__")


def _parse_mcp_name(tool_name: str) -> Tuple[str, str]:
    parts = tool_name.split("__", 2)
    if len(parts) == 3:
        server = parts[1].strip()
        raw_tool = parts[2].strip()
        if server or raw_tool:
            return server, raw_tool
        return "", tool_name
    return "", tool_name


def _warn_unknown_tool(name: str) -> None:
    label = name or "<empty>"
    with _unknown_warning_lock:
        if label in _warned_unknown_tools:
            return
        _warned_unknown_tools.add(label)
    logger.warning("Неизвестный инструмент DSH: %s", label)


def _as_mapping(arguments: Any) -> Mapping[str, Any]:
    if isinstance(arguments, Mapping):
        return arguments
    if isinstance(arguments, str) and arguments.strip():
        try:
            parsed = json.loads(arguments)
        except (TypeError, ValueError):
            return {}
        if isinstance(parsed, Mapping):
            return parsed
    return {}


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _first_text(mapping: Mapping[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").replace("\r", "\n").split())


def _shorten(value: Any, limit: int = DETAIL_MAX_CHARS) -> str:
    text = _one_line(value)
    if limit <= 0 or len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return text[: limit - 1].rstrip() + "…"


def _shorten_with_suffix(value: Any, suffix: str, limit: int = DETAIL_MAX_CHARS) -> str:
    text = _one_line(value)
    suffix = str(suffix or "")
    if not suffix:
        return _shorten(text, limit)
    available = max(1, limit - len(suffix))
    if len(text) > available:
        if available <= 1:
            text = "…"
        else:
            text = "…" + text[-(available - 1):]
    result = text + suffix
    if len(result) > limit:
        return result[: max(1, limit - 1)] + "…"
    return result


def _basename(path: Any) -> str:
    text = str(path or "").replace("\\", "/").rstrip("/")
    if not text:
        return ""
    return text.rsplit("/", 1)[-1]


def _as_path_strings(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (str, os.PathLike)):
        text = os.fspath(value).strip()
        return [text] if text else []
    if isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray, Mapping)):
        result: List[str] = []
        for item in value:
            if isinstance(item, (str, os.PathLike)):
                text = os.fspath(item).strip()
                if text:
                    result.append(text)
        return result
    return []


def _dedupe(values: Iterable[str]) -> List[str]:
    result: List[str] = []
    seen: set[str] = set()
    for raw in values:
        value = str(raw or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _files_from_items(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    result: List[str] = []
    for item in value:
        if isinstance(item, (str, os.PathLike)):
            path = os.fspath(item).strip()
            if path:
                result.append(path)
        elif isinstance(item, Mapping):
            raw = item.get("path") or item.get("file_path") or item.get("filename")
            if isinstance(raw, (str, os.PathLike)):
                path = os.fspath(raw).strip()
                if path:
                    result.append(path)
    return _dedupe(result)


def extract_apply_patch_paths(text: str) -> List[str]:
    """Extract file paths from DSH/Codex-compatible apply_patch text."""

    if not isinstance(text, str) or not text:
        return []
    paths: List[str] = []
    for match in _PATCH_FILE_RE.finditer(text):
        raw = match.group(1).strip()
        if raw:
            paths.append(raw)
    for match in _PATCH_MOVE_RE.finditer(text):
        raw = match.group(1).strip()
        if raw:
            paths.append(raw)
    return _dedupe(paths)


def _patch_text(arguments: Mapping[str, Any], raw_arguments: str) -> str:
    raw_input = arguments.get("input")
    if isinstance(raw_input, str) and raw_input:
        return raw_input
    if raw_arguments and "***" in raw_arguments:
        return (
            str(raw_arguments)
            .replace("\\r\\n", "\n")
            .replace("\\n", "\n")
            .replace('\\"', '"')
        )
    return ""


def _paths_from_result_meta(result_meta: Optional[Mapping[str, Any]]) -> List[str]:
    if not isinstance(result_meta, Mapping):
        return []
    result: List[str] = []
    raw_path = result_meta.get("path")
    if isinstance(raw_path, (str, os.PathLike)):
        result.append(os.fspath(raw_path))
    raw_paths = result_meta.get("paths")
    if isinstance(raw_paths, list):
        result.extend(str(item) for item in raw_paths if isinstance(item, (str, os.PathLike)))
    raw_diffs = result_meta.get("diffs")
    if isinstance(raw_diffs, list):
        for item in raw_diffs:
            if isinstance(item, Mapping):
                path = item.get("path")
                if isinstance(path, (str, os.PathLike)):
                    result.append(os.fspath(path))
    return _dedupe(result)


def _collect_file_paths(
    presentation: ToolPresentation,
    arguments: Mapping[str, Any],
    paths: Optional[Iterable[Any]],
    raw_arguments: str,
    result_meta: Optional[Mapping[str, Any]],
) -> List[str]:
    collected = _dedupe(_as_path_strings(paths))
    if not collected:
        collected.extend(_paths_from_result_meta(result_meta))

    semantic = presentation.semantic_kind
    if semantic == SEMANTIC_PATCH:
        if not collected:
            collected.extend(
                extract_apply_patch_paths(
                    _patch_text(arguments, raw_arguments)
                )
            )
    elif semantic == SEMANTIC_PRESENT:
        if not collected:
            collected.extend(_files_from_items(arguments.get("files")))
    elif semantic in (SEMANTIC_FILE, SEMANTIC_IMAGE, SEMANTIC_SEARCH):
        if not collected:
            for key in presentation.path_keys or presentation.arg_keys:
                value = arguments.get(key)
                if isinstance(value, (str, os.PathLike)):
                    text = os.fspath(value).strip()
                    if text:
                        collected.append(text)
                        break
    return _dedupe(collected)


def extract_tool_paths(
    tool_name: Any,
    arguments: Any,
    raw_arguments: str = "",
    result_meta: Optional[Mapping[str, Any]] = None,
) -> List[str]:
    """Extract the tool-relevant file paths using the registry semantic kind."""

    args = _as_mapping(arguments)
    presentation = get_tool_presentation(tool_name)
    if presentation is None:
        for key in _FILE_ARG_KEYS:
            value = args.get(key)
            if isinstance(value, (str, os.PathLike)):
                text = os.fspath(value).strip()
                if text:
                    return [text]
        return _paths_from_result_meta(result_meta)
    return _collect_file_paths(
        presentation,
        args,
        None,
        str(raw_arguments or ""),
        result_meta,
    )


def _line_number(presentation: ToolPresentation, arguments: Mapping[str, Any], result_meta: Optional[Mapping[str, Any]]) -> Optional[int]:
    keys = presentation.line_keys or ("offset",)
    for mapping in (result_meta or {}, arguments):
        if not isinstance(mapping, Mapping):
            continue
        for key in keys:
            value = _as_int(mapping.get(key))
            if value is not None and value > 0:
                return value
    return None


def _paths_text(paths: Sequence[str], line_number: Optional[int] = None) -> str:
    if not paths:
        return ""
    rendered = list(paths)
    if line_number and len(rendered) == 1:
        rendered[0] = f"{rendered[0]}:{line_number}"
    return "\n".join(rendered)


def _plural_ru(count: int, one: str, few: str, many: str) -> str:
    absolute = abs(int(count))
    if absolute % 10 == 1 and absolute % 100 != 11:
        return one
    if 2 <= absolute % 10 <= 4 and not 12 <= absolute % 100 <= 14:
        return few
    return many


def _files_detail(paths: Sequence[str]) -> str:
    count = len(paths)
    if count <= 0:
        return ""
    names = [_basename(path) for path in paths[:2]]
    label = f"{count} {_plural_ru(count, 'файл', 'файла', 'файлов')}"
    if names:
        label += ": " + ", ".join(name for name in names if name)
    if count > 2:
        label += f" +{count - 2}"
    return _shorten(label, DETAIL_MAX_CHARS)


def _command_detail(arguments: Mapping[str, Any]) -> Tuple[str, str]:
    description = _one_line(arguments.get("description"))
    raw_command = str(arguments.get("command") or arguments.get("cmd") or "").strip()
    command_first_line = next(
        (line.strip() for line in raw_command.splitlines() if line.strip()),
        "",
    )
    detail = description or command_first_line
    full_parts: List[str] = []
    if description:
        full_parts.append(description)
    if raw_command:
        full_parts.append(raw_command)
    workdir = _one_line(arguments.get("workdir"))
    if workdir:
        full_parts.append(f"Каталог: {workdir}")
    return _shorten(detail), "\n".join(full_parts)


def _pattern_detail(
    arguments: Mapping[str, Any],
    include_path: bool = True,
) -> Tuple[str, str]:
    pattern = _one_line(arguments.get("pattern"))
    path = _one_line(arguments.get("path"))
    include = _one_line(arguments.get("include"))
    detail = pattern
    if include_path and path:
        detail = f"{pattern} · {_basename(path)}" if pattern else _basename(path)
    full_parts: List[str] = []
    if pattern:
        full_parts.append(f"Шаблон: {pattern}")
    if path:
        full_parts.append(f"Путь: {path}")
    if include:
        full_parts.append(f"Фильтр: {include}")
    return _shorten(detail), "\n".join(full_parts)


def _queries_detail(arguments: Mapping[str, Any]) -> Tuple[str, str]:
    raw = arguments.get("queries")
    queries = [str(item).strip() for item in raw if isinstance(item, str) and item.strip()] if isinstance(raw, list) else []
    if not queries:
        return "", ""
    count = len(queries)
    detail = f"{count} {_plural_ru(count, 'запрос', 'запроса', 'запросов')}: {_one_line(queries[0])}"
    return _shorten(detail), "\n".join(queries)


def _todo_detail(arguments: Mapping[str, Any]) -> Tuple[str, str]:
    raw = arguments.get("todos")
    todos = [item for item in raw if isinstance(item, Mapping)] if isinstance(raw, list) else []
    if not todos:
        return "0 задач", ""
    count = len(todos)
    in_progress = sum(
        1 for item in todos if str(item.get("status") or "").strip().lower() == "in_progress"
    )
    detail = f"{count} {_plural_ru(count, 'задача', 'задачи', 'задач')}"
    if in_progress:
        detail += f" · {in_progress} в работе"
    lines = []
    for item in todos:
        content = _one_line(item.get("content"))
        if content:
            lines.append(content)
    return _shorten(detail), "\n".join(lines)


def _goal_action_detail(arguments: Mapping[str, Any]) -> Tuple[str, str]:
    action = str(arguments.get("action") or "").strip().lower()
    label = _GOAL_ACTION_LABELS.get(action, action)
    objective = _one_line(arguments.get("objective"))
    blocked_reason = _one_line(arguments.get("blocked_reason"))
    full = "\n".join(part for part in (label, objective, blocked_reason) if part)
    return _shorten(label), full


def _questions_detail(arguments: Mapping[str, Any]) -> Tuple[str, str]:
    raw = arguments.get("questions")
    if not isinstance(raw, list):
        return "", ""
    first = next((item for item in raw if isinstance(item, Mapping)), None)
    if first is None:
        return "", ""
    header = _one_line(first.get("header"))
    question = _one_line(first.get("question"))
    detail = header or question
    full = "\n".join(part for part in (header, question) if part)
    return _shorten(detail), full


def _method_detail(arguments: Mapping[str, Any]) -> Tuple[str, str]:
    query = arguments.get("query")
    if not isinstance(query, Mapping):
        return "", ""
    platform = _one_line(query.get("platform"))
    provider = _one_line(query.get("provider"))
    method = _one_line(query.get("method"))
    detail = f"{provider}.{method}".strip(".")
    full = "\n".join(part for part in (f"Платформа: {platform}" if platform else "", detail) if part)
    return _shorten(detail), full


def _plugin_detail(arguments: Mapping[str, Any]) -> Tuple[str, str]:
    action = str(arguments.get("action") or "").strip().lower()
    target = _one_line(arguments.get("target"))
    label = _PLUGIN_ACTION_LABELS.get(action, action)
    detail = f"{label}: {target}" if target else label
    return _shorten(detail), detail


def _workflow_detail(arguments: Mapping[str, Any]) -> Tuple[str, str]:
    meta = arguments.get("meta")
    if not isinstance(meta, Mapping):
        return "", ""
    name = _one_line(meta.get("name"))
    description = _one_line(meta.get("description"))
    return _shorten(name or description), "\n".join(
        part for part in (name, description) if part
    )


def _file_format_detail(
    arguments: Mapping[str, Any],
    file_paths: Sequence[str],
) -> Tuple[str, str]:
    path = file_paths[0] if file_paths else _first_text(arguments, ("input",))
    fmt = _one_line(arguments.get("format"))
    name = _basename(path)
    detail = f"{name} → {fmt}" if name and fmt else (name or fmt)
    return _shorten(detail), path


def _team_task_detail(arguments: Mapping[str, Any]) -> Tuple[str, str]:
    task_id = _one_line(arguments.get("task_id"))
    action = _one_line(arguments.get("action"))
    detail = f"{task_id} · {action}" if task_id and action else (task_id or action)
    return _shorten(detail), detail


def _detail_for(
    presentation: ToolPresentation,
    arguments: Mapping[str, Any],
    file_paths: Sequence[str],
    line_number: Optional[int],
    raw_arguments: str,
) -> Tuple[str, str]:
    kind = presentation.detail_kind
    if kind == DETAIL_NONE:
        return "", ""
    if kind == DETAIL_FILE:
        path = file_paths[0] if file_paths else ""
        if not path:
            return "", ""
        name = _basename(path)
        suffix = f":{line_number}" if line_number else ""
        return _shorten_with_suffix(name, suffix), _paths_text([path], line_number)
    if kind == DETAIL_FILE_LIST:
        return _files_detail(file_paths), _paths_text(file_paths)
    if kind == DETAIL_COMMAND:
        return _command_detail(arguments)
    if kind == DETAIL_PATTERN:
        return _pattern_detail(arguments)
    if kind == DETAIL_QUERIES:
        return _queries_detail(arguments)
    if kind == DETAIL_URL:
        url = _one_line(arguments.get("url"))
        return _shorten(url), url
    if kind == DETAIL_TEXT:
        value = _first_text(arguments, presentation.arg_keys)
        return _shorten(value), value
    if kind == DETAIL_TODO:
        return _todo_detail(arguments)
    if kind == DETAIL_OBJECTIVE:
        objective = _first_text(arguments, ("objective",))
        return _shorten(objective), objective
    if kind == DETAIL_GOAL_ACTION:
        return _goal_action_detail(arguments)
    if kind == DETAIL_JOB:
        job_id = _first_text(arguments, ("job_id",))
        return _shorten(job_id), job_id
    if kind == DETAIL_QUESTION:
        return _questions_detail(arguments)
    if kind == DETAIL_WORKFLOW:
        return _workflow_detail(arguments)
    if kind == DETAIL_METHOD:
        return _method_detail(arguments)
    if kind == DETAIL_PLUGIN:
        return _plugin_detail(arguments)
    if kind == DETAIL_SCHEDULE:
        title = _first_text(arguments, ("title", "rrule", "target"))
        full_parts: List[str] = []
        for key, label in (("title", "Название"), ("rrule", "Расписание"), ("target", "Получатель")):
            value = _one_line(arguments.get(key))
            if value:
                full_parts.append(f"{label}: {value}")
        return _shorten(title), "\n".join(full_parts)
    if kind == DETAIL_SCHEDULE_EDIT:
        task_id = _first_text(arguments, ("id",))
        action = _SCHEDULE_ACTION_LABELS.get(
            str(arguments.get("action") or "").strip().lower(),
            _one_line(arguments.get("action")),
        )
        detail = f"{task_id} · {action}" if task_id and action else (task_id or action)
        return _shorten(detail), detail
    if kind == DETAIL_FILE_FORMAT:
        return _file_format_detail(arguments, file_paths)
    if kind == DETAIL_WAIT:
        timeout_ms = _as_int(arguments.get("timeout_ms")) or 30000
        seconds = max(1, int(round(timeout_ms / 1000.0)))
        return f"до {seconds} с", f"Таймаут: {timeout_ms} мс"
    if kind == DETAIL_PLAN:
        plan = _first_text(arguments, ("plan",))
        first_line = next((line.strip() for line in plan.splitlines() if line.strip()), "")
        first_line = first_line.lstrip("#").strip()
        return _shorten(first_line), plan
    if kind == DETAIL_TEAM_TASK:
        return _team_task_detail(arguments)
    if kind == DETAIL_MODEL_ROUTE:
        provider = _first_text(arguments, ("provider",))
        model = _first_text(arguments, ("model",))
        detail = "/".join(part for part in (provider, model) if part)
        return _shorten(detail), detail
    # Unknown detail kind for a future registry entry: no detail text.
    return "", ""


def _is_inspectable_file(path: str, policy: InspectorPolicy) -> bool:
    try:
        if not os.path.isfile(path):
            return False
    except (OSError, ValueError):
        return False
    if not policy.text_only:
        return True
    path_obj = Path(path)
    if path_obj.name in _INSPECTOR_TEXT_NAMES:
        return True
    return path_obj.suffix.lower() in _INSPECTOR_TEXT_EXTENSIONS


def _build_tooltip(title: str, detail: str, detail_full: str, tool_name: str) -> str:
    parts: List[str] = [title]
    full = str(detail_full or "").strip()
    short = str(detail or "").strip()
    if full and full != short:
        parts.append(full)
    elif short:
        parts.append(short)
    if tool_name and not parts[-1].endswith(tool_name):
        # The technical name is useful for unknown/CDN tools; known labels are
        # already self-explanatory in the title.
        presentation = get_tool_presentation(tool_name)
        if presentation is None:
            parts.append(tool_name)
    return "\n".join(part for part in parts if part)


def reset_unknown_tool_warnings() -> None:
    """Test helper: allow warning assertions to run independently."""

    with _unknown_warning_lock:
        _warned_unknown_tools.clear()


def resolve_tool_view(
    tool_name: Any,
    arguments: Any,
    paths: Optional[Iterable[Any]],
    status: Any,
    raw_arguments: str,
    is_test_run: bool,
    result_meta: Optional[Mapping[str, Any]] = None,
) -> ToolStepView:
    """Build the complete view model for a DSH tool event."""

    raw_name = str(tool_name or "").strip()
    name_lower = raw_name.lower()
    canonical_status = normalize_tool_status(status)
    args = _as_mapping(arguments)
    meta = result_meta if isinstance(result_meta, Mapping) else None
    status_label = get_status_label(canonical_status)

    if name_lower.startswith("mcp__"):
        server, raw_tool = _parse_mcp_name(raw_name)
        detail = f"{server} · {raw_tool}" if server and raw_tool else (server or raw_tool or raw_name)
        detail_full = raw_name
        tooltip = _build_tooltip(EXTERNAL_TOOL_TITLE, detail, detail_full, raw_name)
        return ToolStepView(
            tool_name=raw_name,
            title=EXTERNAL_TOOL_TITLE,
            detail=_shorten(detail),
            detail_full=detail_full,
            tooltip=tooltip,
            icon_key="CONNECT",
            status=canonical_status,
            status_label=status_label,
            semantic_kind=SEMANTIC_GENERIC,
            is_test_run=bool(is_test_run),
        )

    presentation = get_tool_presentation(raw_name)
    if presentation is None:
        if raw_name:
            _warn_unknown_tool(raw_name)
        detail = _shorten(raw_name)
        detail_full = raw_name
        tooltip = _build_tooltip(
            UNKNOWN_TOOL_TITLE,
            detail,
            detail_full,
            raw_name,
        )
        return ToolStepView(
            tool_name=raw_name,
            title=UNKNOWN_TOOL_TITLE,
            detail=detail,
            detail_full=detail_full,
            tooltip=tooltip,
            icon_key="DEVELOPER_TOOLS",
            status=canonical_status,
            status_label=status_label,
            semantic_kind=SEMANTIC_GENERIC,
            is_test_run=bool(is_test_run),
        )

    file_paths = _collect_file_paths(
        presentation,
        args,
        paths,
        str(raw_arguments or ""),
        meta,
    )
    line_number = _line_number(presentation, args, meta)
    detail, detail_full = _detail_for(
        presentation,
        args,
        file_paths,
        line_number,
        str(raw_arguments or ""),
    )

    title = presentation.title
    if presentation.test_run_title and is_test_run:
        title = presentation.test_run_title

    inspect_path: Optional[str] = None
    if (
        presentation.inspector_policy.allowed
        and canonical_status == "completed"
        and len(file_paths) == 1
        and _is_inspectable_file(file_paths[0], presentation.inspector_policy)
    ):
        inspect_path = file_paths[0]

    tooltip = _build_tooltip(title, detail, detail_full, raw_name)
    if line_number and inspect_path and str(line_number) not in tooltip:
        tooltip += f"\nСтрока: {line_number}"

    return ToolStepView(
        tool_name=raw_name,
        title=title,
        detail=detail,
        detail_full=detail_full,
        tooltip=tooltip,
        icon_key=presentation.icon_key,
        status=canonical_status,
        status_label=status_label,
        semantic_kind=presentation.semantic_kind,
        is_test_run=bool(is_test_run),
        show_inspector=inspect_path is not None,
        file_path=file_paths[0] if file_paths else None,
        inspect_path=inspect_path,
        line_number=line_number if inspect_path else None,
    )


def _legacy_tool_prefix(action_text: str) -> str:
    text = str(action_text or "").strip()
    if not text:
        return ""
    if text.lower() in TOOL_PRESENTATIONS:
        return text
    prefix = text.split(" · ", 1)[0].strip()
    return prefix if prefix.lower() in TOOL_PRESENTATIONS else ""


def resolve_legacy_step_view(
    action_text: Any,
    *,
    tool_name: Any = "",
    paths: Optional[Iterable[Any]] = None,
    status: Any = "completed",
    line_number: Any = None,
    is_test_run: bool = False,
) -> ToolStepView:
    """Migrate a v1 ``action_text``-only step to the structured view."""

    name = str(tool_name or "").strip()
    if not name or name.lower() not in TOOL_PRESENTATIONS:
        name = _legacy_tool_prefix(str(action_text or ""))
    if name:
        meta = {"offset": _as_int(line_number)} if _as_int(line_number) else None
        view = resolve_tool_view(
            name,
            {},
            paths,
            status,
            "",
            is_test_run,
            result_meta=meta,
        )
        raw_action = str(action_text or "").strip()
        suffix = raw_action.split(" · ", 1)[1].strip() if " · " in raw_action else ""
        if not view.detail and suffix:
            view = replace(
                view,
                detail=_shorten(suffix),
                detail_full=suffix,
                tooltip=_build_tooltip(view.title, _shorten(suffix), suffix, view.tool_name),
            )
        return view

    text = _shorten(action_text)
    return ToolStepView(
        tool_name="",
        title=UNKNOWN_TOOL_TITLE,
        detail=text,
        detail_full=str(action_text or ""),
        tooltip="\n".join(part for part in (UNKNOWN_TOOL_TITLE, str(action_text or "")) if part),
        icon_key="DEVELOPER_TOOLS",
        status=normalize_tool_status(status),
        status_label=get_status_label(status),
        semantic_kind=SEMANTIC_GENERIC,
        is_test_run=bool(is_test_run),
    )


__all__ = [
    "DETAIL_COMMAND",
    "DETAIL_FILE",
    "DETAIL_FILE_FORMAT",
    "DETAIL_FILE_LIST",
    "DETAIL_GOAL_ACTION",
    "DETAIL_JOB",
    "DETAIL_METHOD",
    "DETAIL_MODEL_ROUTE",
    "DETAIL_NONE",
    "DETAIL_OBJECTIVE",
    "DETAIL_PATTERN",
    "DETAIL_PLAN",
    "DETAIL_PLUGIN",
    "DETAIL_QUESTION",
    "DETAIL_QUERIES",
    "DETAIL_SCHEDULE",
    "DETAIL_SCHEDULE_EDIT",
    "DETAIL_TEAM_TASK",
    "DETAIL_TEXT",
    "DETAIL_TODO",
    "DETAIL_URL",
    "DETAIL_WAIT",
    "DETAIL_WORKFLOW",
    "EXTERNAL_TOOL_TITLE",
    "InspectorPolicy",
    "STATUS_ICON_KEYS",
    "STATUS_LABELS",
    "SEMANTIC_FILE",
    "SEMANTIC_GENERIC",
    "SEMANTIC_IMAGE",
    "SEMANTIC_PATCH",
    "SEMANTIC_PRESENT",
    "SEMANTIC_SEARCH",
    "SEMANTIC_SHELL",
    "TOOL_PRESENTATIONS",
    "ToolPresentation",
    "ToolStepView",
    "UNKNOWN_TOOL_TITLE",
    "extract_tool_paths",
    "extract_apply_patch_paths",
    "get_status_icon_key",
    "get_status_label",
    "get_tool_presentation",
    "is_mcp_tool",
    "normalize_tool_status",
    "reset_unknown_tool_warnings",
    "resolve_legacy_step_view",
    "resolve_tool_view",
]

"""
Нормализация событий инструментов DSH (tool/call, tool/result).

Модуль не зависит от Qt и UI-виджетов: он превращает сырые DSH-события
в единый ``NormalizedToolEvent``, который затем используют контроллер и
будущие представления ленты шагов.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Mapping, Optional, Tuple


ToolStepStatus = Literal["running", "completed", "error", "cancelled"]

_SHELL_TOOL_NAMES = frozenset({"pwsh", "powershell", "bash", "shell", "terminal"})

_EXIT_MARKER_RE = re.compile(r"(?:^|\n)\[exit code: (\d+)\]\s*$")
_SIGNAL_MARKER_RE = re.compile(r"(?:^|\n)\[killed by signal: ([^\]\n]+)\]\s*$")

_PATCH_FILE_RE = re.compile(
    r"\*\*\*\s*(?:Add|Update|Delete)\s+File:\s*([^\r\n]+)",
    flags=re.IGNORECASE,
)
_PATCH_MOVE_RE = re.compile(
    r"\*\*\*\s*Move\s+to:\s*([^\r\n]+)",
    flags=re.IGNORECASE,
)

_TEST_RUN_PATTERNS = (
    re.compile(r"(?<![\w-])pytest(?![\w-])", flags=re.IGNORECASE),
    re.compile(r"(?<![\w-])py\.test(?![\w-])", flags=re.IGNORECASE),
    re.compile(r"(?<![\w-])vitest(?![\w-])", flags=re.IGNORECASE),
    re.compile(r"(?<![\w-])jest(?![\w-])", flags=re.IGNORECASE),
    re.compile(r"(?<![\w-])cargo\s+test(?![\w-])", flags=re.IGNORECASE),
    re.compile(
        r"(?<![\w-])(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test(?::[\w-]+)?(?![\w-])",
        flags=re.IGNORECASE,
    ),
    re.compile(r"(?<![\w-])go\s+test(?![\w-])", flags=re.IGNORECASE),
    re.compile(r"(?<![\w-])dotnet\s+test(?![\w-])", flags=re.IGNORECASE),
    re.compile(
        r"(?<![\w-])(?:mvn|gradle|gradlew)(?:\.bat|\.cmd)?\s+test(?![\w-])",
        flags=re.IGNORECASE,
    ),
    re.compile(
        r"(?<![\w-])python(?:3(?:\.\d+)?)?\s+-m\s+(?:pytest|unittest)(?![\w-])",
        flags=re.IGNORECASE,
    ),
    re.compile(r"(?<![\w-])(?:tox|nox)(?![\w-])", flags=re.IGNORECASE),
)


@dataclass
class NormalizedToolEvent:
    """Единое представление шага инструмента из DSH-событий."""

    call_id: str
    tool_name: str
    display_label: str
    status: ToolStepStatus = "running"
    is_error: bool = False
    error_code: Optional[str] = None
    error_name: Optional[str] = None
    exit_code: Optional[int] = None
    signal: Optional[str] = None
    file_path: Optional[str] = None
    line_number: Optional[int] = None
    affected_paths: List[str] = field(default_factory=list)
    diffs: List[Dict[str, Any]] = field(default_factory=list)
    stopped: bool = False
    output_text: str = ""
    is_test_run: bool = False
    seq: Optional[int] = None
    turn: Optional[int] = None
    step: Optional[int] = None
    time_ms: Optional[int] = None
    duration_ms: Optional[int] = None
    arguments: Dict[str, Any] = field(default_factory=dict)
    raw_arguments: str = ""


@dataclass
class _PendingCall:
    event: NormalizedToolEvent
    start_time_ms: Optional[int]
    session_id: Optional[str]


@dataclass(frozen=True)
class _ShellOutput:
    body: str
    exit_code: Optional[int]
    signal: Optional[str]
    has_marker: bool


def _now_ms() -> int:
    return int(time.time() * 1000)


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _as_optional_str(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _first_string(mapping: Mapping[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _basename(path: str) -> str:
    normalized = str(path).replace("\\", "/").rstrip("/")
    if not normalized:
        return ""
    return normalized.rsplit("/", 1)[-1]


def _merge_paths(*groups: Iterable[str]) -> List[str]:
    merged: List[str] = []
    seen: set[str] = set()
    for group in groups:
        for item in group:
            if not isinstance(item, str):
                continue
            value = item.strip()
            if not value or value in seen:
                continue
            seen.add(value)
            merged.append(value)
    return merged


def _normalize_string_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return _merge_paths(item for item in value if isinstance(item, str))


def _unwrap_event(event: Mapping[str, Any]) -> Tuple[Dict[str, Any], Optional[int], Optional[int]]:
    """Вернуть data, seq и time из полного события либо из его data-словаря."""
    if isinstance(event, Mapping) and isinstance(event.get("data"), Mapping):
        data = dict(event.get("data") or {})
        seq = _as_int(event.get("seq"))
        time_ms = _as_int(event.get("time"))
        return data, seq, time_ms
    if isinstance(event, Mapping):
        return dict(event), _as_int(event.get("seq")), _as_int(event.get("time"))
    return {}, None, None


def _extract_call_id(data: Mapping[str, Any], message: Mapping[str, Any]) -> str:
    raw = (
        data.get("callId")
        or data.get("call_id")
        or message.get("toolCallId")
        or message.get("tool_call_id")
    )
    if not raw:
        source = message.get("source")
        if isinstance(source, Mapping):
            raw = source.get("callId") or source.get("call_id")
    if raw is None:
        return ""
    return str(raw).strip()


def parse_tool_arguments(raw_arguments: Any) -> Tuple[Dict[str, Any], str]:
    """Безопасно разобрать arguments, сохранив исходный текст для диагностики."""
    if isinstance(raw_arguments, str):
        raw_text = raw_arguments
        if not raw_text.strip():
            return {}, raw_text
        try:
            parsed = json.loads(raw_text)
        except (TypeError, ValueError):
            return {}, raw_text
        if isinstance(parsed, dict):
            return dict(parsed), raw_text
        return {}, raw_text
    if isinstance(raw_arguments, Mapping):
        parsed = dict(raw_arguments)
        try:
            raw_text = json.dumps(parsed, ensure_ascii=False)
        except (TypeError, ValueError):
            raw_text = str(raw_arguments)
        return parsed, raw_text
    if raw_arguments is None:
        return {}, ""
    return {}, str(raw_arguments)


def extract_apply_patch_paths(text: str) -> List[str]:
    """Извлечь пути из заголовков Codex-совместимого apply_patch."""
    if not isinstance(text, str) or not text:
        return []
    paths: List[str] = []
    for match in _PATCH_FILE_RE.finditer(text):
        path = _as_optional_str(match.group(1))
        if path:
            paths.append(path)
    for match in _PATCH_MOVE_RE.finditer(text):
        path = _as_optional_str(match.group(1))
        if path:
            paths.append(path)
    return _merge_paths(paths)


def _patch_text(arguments: Mapping[str, Any], raw_arguments: str) -> str:
    raw_input = arguments.get("input")
    if isinstance(raw_input, str) and raw_input:
        return raw_input
    if raw_arguments and "***" in raw_arguments:
        # Битый JSON может содержать экранированные переводы строк.
        return (
            raw_arguments
            .replace("\\r\\n", "\n")
            .replace("\\n", "\n")
            .replace('\\"', '"')
        )
    return ""


def detect_test_run_command(command: str) -> bool:
    """Определить команду тестового прогона по тексту команды."""
    if not isinstance(command, str) or not command.strip():
        return False
    return any(pattern.search(command) for pattern in _TEST_RUN_PATTERNS)


def _is_shell_tool(tool_name: str) -> bool:
    return (tool_name or "").strip().lower() in _SHELL_TOOL_NAMES


def _detect_test_run(tool_name: str, arguments: Mapping[str, Any]) -> bool:
    if not _is_shell_tool(tool_name):
        return False
    command = _first_string(arguments, ("command", "cmd"))
    return detect_test_run_command(command)


def _parse_shell_output(text: str) -> _ShellOutput:
    candidate = text.rstrip()
    signal_match = _SIGNAL_MARKER_RE.search(candidate)
    if signal_match is not None:
        return _ShellOutput(
            body=candidate[:signal_match.start()],
            exit_code=None,
            signal=signal_match.group(1).strip(),
            has_marker=True,
        )
    exit_match = _EXIT_MARKER_RE.search(candidate)
    if exit_match is not None:
        return _ShellOutput(
            body=candidate[:exit_match.start()],
            exit_code=int(exit_match.group(1)),
            signal=None,
            has_marker=True,
        )
    return _ShellOutput(
        body=candidate,
        exit_code=None,
        signal=None,
        has_marker=False,
    )


def _normalize_diffs(meta: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw_diffs = meta.get("diffs") if isinstance(meta, Mapping) else None
    if not isinstance(raw_diffs, list):
        return []
    normalized: List[Dict[str, Any]] = []
    for item in raw_diffs:
        if not isinstance(item, Mapping):
            continue
        path = _as_optional_str(item.get("path"))
        if not path:
            continue
        old_text = item.get("oldText")
        if old_text is not None and not isinstance(old_text, str):
            old_text = None
        new_text = item.get("newText")
        if new_text is not None and not isinstance(new_text, str):
            new_text = str(new_text)
        if new_text is None:
            new_text = ""
        normalized.append({
            "path": path,
            "oldText": old_text,
            "newText": new_text,
        })
    return normalized


def _meta_search_paths(meta: Mapping[str, Any]) -> List[str]:
    if not isinstance(meta, Mapping):
        return []
    shape = meta.get("shape")
    if shape is not None and shape != "paths":
        return []
    return _normalize_string_list(meta.get("paths"))


def _message_text(message: Mapping[str, Any]) -> str:
    content = message.get("content")
    parts: List[str] = []
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, Mapping) or block.get("type") != "text":
                continue
            text = block.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
    elif isinstance(content, str) and content:
        parts.append(content)
    if not parts:
        fallback = message.get("text")
        if isinstance(fallback, str):
            parts.append(fallback)
    return "\n".join(parts).strip()


def _resolve_path(raw_path: Any, workspace_dir: Optional[Any]) -> Optional[str]:
    if not isinstance(raw_path, str):
        return None
    raw = raw_path.strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if workspace_dir is not None:
        workspace = Path(workspace_dir)
        if not candidate.is_absolute():
            candidate = workspace / candidate
    elif not candidate.is_absolute():
        # Без явного workspace не меняем относительную запись вызывающей стороны.
        return raw
    try:
        return str(candidate.resolve())
    except Exception:
        return str(candidate)


def _primary_path(
    tool_name_lower: str,
    arguments: Mapping[str, Any],
    raw_arguments: str,
) -> Tuple[str, List[str]]:
    """Вернуть (кандидат первичного пути, affected_paths) для tool/call."""
    if tool_name_lower == "apply_patch":
        paths = extract_apply_patch_paths(_patch_text(arguments, raw_arguments))
        return (paths[0] if len(paths) == 1 else ""), paths

    if tool_name_lower == "glob":
        raw_path = _first_string(arguments, ("path",))
        return raw_path, []

    raw_path = _first_string(arguments, ("file_path", "path", "filename", "file"))
    return raw_path, []


def _read_line_number(arguments: Mapping[str, Any]) -> Optional[int]:
    offset = _as_int(arguments.get("offset"))
    return offset if offset is not None and offset > 0 else None


def _display_label(
    tool_name: str,
    arguments: Mapping[str, Any],
    file_path: Optional[str],
    affected_paths: Iterable[str],
) -> str:
    label = (tool_name or "tool").strip() or "tool"
    if file_path:
        return f"{label} · {_basename(file_path)}"

    affected = list(affected_paths)
    if label.lower() == "apply_patch" and affected:
        if len(affected) == 1:
            return f"{label} · {_basename(affected[0])}"
        return f"{label} · {len(affected)} files"

    command = _first_string(arguments, ("command", "cmd"))
    if command:
        first_line = command.splitlines()[0].strip()
        if len(first_line) > 60:
            first_line = first_line[:57] + "..."
        return f"{label} · {first_line}"

    return label


class DshToolEventNormalizer:
    """
    Превращает DSH tool/call и tool/result в NormalizedToolEvent.

    Экземпляр хранит только незавершённые вызовы для расчёта duration_ms
    и наследования tool_name/аргументов при обработке tool/result.
    """

    def __init__(self) -> None:
        self._pending: Dict[str, _PendingCall] = {}

    def reset(self) -> None:
        self._pending.clear()

    @property
    def pending_call_ids(self) -> Tuple[str, ...]:
        return tuple(self._pending.keys())

    def normalize_tool_call(
        self,
        event: Mapping[str, Any],
        *,
        session_id: Optional[str] = None,
        workspace_dir: Optional[Any] = None,
        received_at_ms: Optional[int] = None,
    ) -> NormalizedToolEvent:
        data, seq, time_ms = _unwrap_event(event)
        raw_arguments = data.get("arguments")
        arguments, raw_arguments_text = parse_tool_arguments(raw_arguments)

        call_id = _extract_call_id(data, {})
        if not call_id:
            call_id = f"tool-{uuid.uuid4().hex}"
        tool_name = _as_str(data.get("name") or "tool")
        tool_name_lower = tool_name.strip().lower()

        primary_raw, affected_paths = _primary_path(
            tool_name_lower,
            arguments,
            raw_arguments_text,
        )
        file_path = _resolve_path(primary_raw, workspace_dir)
        display_label = _display_label(
            tool_name,
            arguments,
            file_path,
            affected_paths,
        )
        line_number = (
            _read_line_number(arguments)
            if tool_name_lower == "read"
            else None
        )

        normalized = NormalizedToolEvent(
            call_id=call_id,
            tool_name=tool_name,
            display_label=display_label,
            status="running",
            file_path=file_path,
            line_number=line_number,
            affected_paths=affected_paths,
            is_test_run=_detect_test_run(tool_name, arguments),
            seq=seq,
            turn=_as_int(data.get("turn")),
            step=_as_int(data.get("step")),
            time_ms=time_ms,
            arguments=arguments,
            raw_arguments=raw_arguments_text,
        )

        start_time_ms = time_ms
        if start_time_ms is None:
            start_time_ms = _as_int(received_at_ms)
        if start_time_ms is None:
            start_time_ms = _now_ms()

        existing = self._pending.get(call_id)
        if existing is not None and existing.start_time_ms is not None:
            start_time_ms = existing.start_time_ms
        self._pending[call_id] = _PendingCall(
            event=normalized,
            start_time_ms=start_time_ms,
            session_id=session_id,
        )
        return normalized

    def normalize_tool_result(
        self,
        event: Mapping[str, Any],
        *,
        session_id: Optional[str] = None,
        workspace_dir: Optional[Any] = None,
        received_at_ms: Optional[int] = None,
    ) -> NormalizedToolEvent:
        data, seq, time_ms = _unwrap_event(event)
        message = data.get("message") if isinstance(data.get("message"), Mapping) else {}
        message = dict(message)
        meta = data.get("meta") if isinstance(data.get("meta"), Mapping) else {}
        meta = dict(meta)
        error_info = data.get("error") if isinstance(data.get("error"), Mapping) else {}
        error_info = dict(error_info)

        call_id = _extract_call_id(data, message)
        if not call_id:
            call_id = f"tool-{uuid.uuid4().hex}"

        pending = self._pending.get(call_id)
        if pending is not None:
            session_mismatch = (
                session_id is not None
                and pending.session_id is not None
                and session_id != pending.session_id
            )
            pending_turn = pending.event.turn
            result_turn = _as_int(data.get("turn"))
            turn_mismatch = (
                result_turn is not None
                and pending_turn is not None
                and result_turn != pending_turn
            )
            if session_mismatch or turn_mismatch:
                pending = None
        if pending is not None:
            self._pending.pop(call_id, None)

        pending_event = pending.event if pending is not None else None
        tool_name = (
            pending_event.tool_name
            if pending_event is not None
            else _as_str(data.get("name") or "")
        )
        tool_name_lower = tool_name.strip().lower()
        arguments = dict(pending_event.arguments) if pending_event is not None else {}
        raw_arguments = pending_event.raw_arguments if pending_event is not None else ""

        diffs = _normalize_diffs(meta)
        diff_paths = [item["path"] for item in diffs]

        affected_paths: List[str] = []
        if tool_name_lower == "glob" or meta.get("shape") == "paths":
            affected_paths = _meta_search_paths(meta)
        elif tool_name_lower == "apply_patch":
            prior_paths = (
                pending_event.affected_paths
                if pending_event is not None
                else []
            )
            affected_paths = _merge_paths(prior_paths, diff_paths)
        else:
            affected_paths = _merge_paths(diff_paths)

        result_file_path: Optional[str] = (
            pending_event.file_path if pending_event is not None else None
        )
        if tool_name_lower == "apply_patch":
            result_file_path = (
                _resolve_path(affected_paths[0], workspace_dir)
                if len(affected_paths) == 1
                else None
            )
        elif not result_file_path:
            meta_path = _first_string(meta, ("path",))
            if meta_path:
                result_file_path = _resolve_path(meta_path, workspace_dir)
            elif len(diff_paths) == 1:
                result_file_path = _resolve_path(diff_paths[0], workspace_dir)

        output_raw = _message_text(message)
        message_is_error = bool(message.get("isError", False))
        stopped = bool(meta.get("stopped") is True)

        treat_as_shell = _is_shell_tool(tool_name)
        shell_output: Optional[_ShellOutput] = None
        if not treat_as_shell and not tool_name:
            parsed = _parse_shell_output(output_raw)
            if parsed.has_marker:
                treat_as_shell = True
                shell_output = parsed
        elif treat_as_shell:
            shell_output = _parse_shell_output(output_raw)

        if shell_output is not None:
            output_text = shell_output.body.strip()
            exit_code = shell_output.exit_code
            signal = shell_output.signal
        else:
            output_text = output_raw
            exit_code = None
            signal = None

        is_error = (
            message_is_error
            or stopped
            or (
                shell_output is not None
                and (signal is not None or (exit_code is not None and exit_code != 0))
            )
        )
        if (
            shell_output is not None
            and signal is None
            and exit_code is None
            and not is_error
        ):
            exit_code = 0

        duration_ms: Optional[int] = None
        if pending is not None and pending.start_time_ms is not None:
            finish_time = time_ms
            if finish_time is None:
                finish_time = _as_int(received_at_ms)
            if finish_time is None:
                finish_time = _now_ms()
            duration_ms = max(0, finish_time - pending.start_time_ms)

        turn = _as_int(data.get("turn"))
        if turn is None and pending_event is not None:
            turn = pending_event.turn
        step = _as_int(data.get("step"))
        if step is None and pending_event is not None:
            step = pending_event.step
        line_number = (
            pending_event.line_number if pending_event is not None else None
        )
        if tool_name_lower == "read":
            meta_offset = _as_int(meta.get("offset"))
            if meta_offset is not None and meta_offset > 0:
                line_number = meta_offset

        display_label = (
            pending_event.display_label
            if pending_event is not None
            else _display_label(tool_name, arguments, result_file_path, affected_paths)
        )

        return NormalizedToolEvent(
            call_id=call_id,
            tool_name=tool_name,
            display_label=display_label,
            status="error" if is_error else "completed",
            is_error=is_error,
            error_code=_as_optional_str(error_info.get("code")),
            error_name=_as_optional_str(error_info.get("name")),
            exit_code=exit_code,
            signal=signal,
            file_path=result_file_path,
            line_number=line_number,
            affected_paths=affected_paths,
            diffs=diffs,
            stopped=stopped,
            output_text=output_text,
            is_test_run=(
                pending_event.is_test_run if pending_event is not None else False
            ),
            seq=seq,
            turn=turn,
            step=step,
            time_ms=time_ms,
            duration_ms=duration_ms,
            arguments=arguments,
            raw_arguments=raw_arguments,
        )


__all__ = [
    "DshToolEventNormalizer",
    "NormalizedToolEvent",
    "ToolStepStatus",
    "detect_test_run_command",
    "extract_apply_patch_paths",
    "parse_tool_arguments",
]

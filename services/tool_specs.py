"""
services/tool_specs.py
Единый декларативный реестр инструментов (SSOT) и генератор блока промпта для режимов NeonRoute.
"""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Tuple


@dataclass
class ToolSpec:
    name: str
    mutating: bool
    allowed_modes: set[str]
    prompt_signature: str
    exposed_in_prompt_modes: set[str]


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


__all__ = [
    "ToolSpec",
    "TOOL_SPECS",
    "normalize_tool_mode",
    "is_tool_allowed",
    "render_tools_prompt",
]

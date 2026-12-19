import logging
import os
import re

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import FluentIcon

from services.tool_presentation import (
    EXTERNAL_TOOL_TITLE,
    STATUS_ICON_KEYS,
    STATUS_LABELS,
    TOOL_PRESENTATIONS,
    UNKNOWN_TOOL_TITLE,
    ToolStepView,
    get_status_label,
    get_tool_presentation,
    normalize_tool_status,
    reset_unknown_tool_warnings,
    resolve_legacy_step_view,
    resolve_tool_view,
)
from ui.common.elided_label import ElidedStrongBodyLabel
from ui.common.tool_icons import get_tool_icon


ACTIVE_TOOL_NAMES = {
    "read",
    "write",
    "edit",
    "apply_patch",
    "read_image",
    "glob",
    "grep",
    "pwsh",
    "job_output",
    "job_list",
    "job_kill",
    "todo_write",
    "present",
    "ask_user_question",
    "skill",
    "get_goal",
    "create_goal",
    "update_goal",
    "web_search",
    "web_fetch",
    "workflow",
    "subagent",
    "subagent_fork",
    "list_agents",
    "wait_agent",
    "send_message",
    "schedule_create",
    "schedule_list",
    "schedule_view",
    "schedule_edit",
    "cordis_inspect",
    "plugin_manager",
    "document_render",
    "document_convert",
    "document_recalculate",
}
CONDITIONAL_TOOL_NAMES = {
    "exit_plan_mode",
    "team_task_create",
    "team_task_list",
    "team_task_get",
    "team_task_update",
    "load_workspace_dependencies",
    "list_subagent_models",
    "interrupt_agent",
}
_EMOJI_RE = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]")


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication(["-platform", "offscreen"])
    return app


def _patch_text(*paths):
    body = ["*** Begin Patch"]
    for path in paths:
        body.extend([
            f"*** Update File: {path}",
            "@@",
            "-old",
            "+new",
        ])
    body.append("*** End Patch")
    return "\n".join(body)


def test_registry_contains_all_active_and_conditional_tools():
    expected = ACTIVE_TOOL_NAMES | CONDITIONAL_TOOL_NAMES
    assert len(ACTIVE_TOOL_NAMES) == 35
    assert expected <= set(TOOL_PRESENTATIONS)
    assert len(TOOL_PRESENTATIONS) == 43


@pytest.mark.parametrize("tool_name", sorted(TOOL_PRESENTATIONS))
def test_every_presentation_has_verified_icon_and_clean_title(tool_name):
    presentation = TOOL_PRESENTATIONS[tool_name]
    assert presentation.title
    assert presentation.icon_key in {item.name for item in FluentIcon}
    assert isinstance(get_tool_icon(presentation.icon_key), FluentIcon)
    assert not _EMOJI_RE.search(presentation.title)
    assert not _EMOJI_RE.search(presentation.detail_kind)


def test_unknown_icon_key_uses_neutral_fluent_fallback():
    assert get_tool_icon("NOT_A_REAL_FLUENT_ICON") is FluentIcon.DEVELOPER_TOOLS
    assert get_tool_icon("") is FluentIcon.DEVELOPER_TOOLS


def test_status_labels_are_canonical_and_russian():
    assert normalize_tool_status("failed") == "error"
    assert normalize_tool_status("aborted") == "cancelled"
    assert normalize_tool_status("done") == "completed"
    assert normalize_tool_status("what") == "unknown"
    assert get_status_label("running") == "Выполняется"
    assert get_status_label("error") == "Ошибка"
    assert set(STATUS_LABELS.values()) == {
        "Выполняется",
        "Готово",
        "Ошибка",
        "Остановлено",
        "Неизвестно",
    }
    assert not any(_EMOJI_RE.search(value) for value in STATUS_LABELS.values())
    assert all(
        key in {item.name for item in FluentIcon}
        for key in STATUS_ICON_KEYS.values()
    )


def test_russian_file_pluralization_and_tooltip_keeps_all_paths(tmp_path):
    paths = [tmp_path / f"f{index}.py" for index in range(5)]
    paths_for_display = [str(path) for path in paths]
    patch = _patch_text(*paths_for_display)

    one = resolve_tool_view(
        "apply_patch",
        {"input": _patch_text(paths_for_display[0])},
        paths_for_display[:1],
        "completed",
        "",
        False,
    )
    assert one.detail == "1 файл: f0.py"

    two = resolve_tool_view(
        "apply_patch",
        {"input": _patch_text(*paths_for_display[:2])},
        paths_for_display[:2],
        "completed",
        "",
        False,
    )
    assert two.detail == "2 файла: f0.py, f1.py"

    five = resolve_tool_view(
        "apply_patch",
        {"input": patch},
        paths_for_display,
        "completed",
        "",
        False,
    )
    assert five.detail == "5 файлов: f0.py, f1.py +3"
    assert all(path in five.tooltip for path in paths_for_display)


def test_pwsh_prefers_description_and_test_run_title():
    regular = resolve_tool_view(
        "pwsh",
        {
            "description": "Проверить версию Python",
            "command": "python --version",
            "workdir": "workspace",
        },
        [],
        "completed",
        "",
        False,
    )
    assert regular.title == "Команда PowerShell"
    assert regular.detail == "Проверить версию Python"
    assert "python --version" in regular.tooltip

    test_run = resolve_tool_view(
        "pwsh",
        {"description": "Прогнать тесты", "command": "pytest -q"},
        [],
        "completed",
        "",
        True,
    )
    assert test_run.title == "Запуск тестов"
    assert test_run.detail == "Прогнать тесты"

    fallback_description = resolve_tool_view(
        "pwsh",
        {"command": "Write-Output 'first'\nWrite-Output 'second'"},
        [],
        "completed",
        "",
        False,
    )
    assert fallback_description.detail == "Write-Output 'first'"


def test_mcp_and_unknown_fallback(monkeypatch, caplog):
    mcp = resolve_tool_view(
        "mcp__github__search_issues",
        {},
        [],
        "running",
        "",
        False,
    )
    assert mcp.title == EXTERNAL_TOOL_TITLE
    assert mcp.detail == "github · search_issues"
    assert mcp.icon_key == "CONNECT"
    assert mcp.status_label == "Выполняется"

    reset_unknown_tool_warnings()
    with caplog.at_level(logging.WARNING, logger="NeonRoute.ToolPresentation"):
        first = resolve_tool_view("brand_new_tool", None, [], "running", "{bad", False)
        second = resolve_tool_view("brand_new_tool", {}, [], "running", "", False)
    assert first.title == UNKNOWN_TOOL_TITLE
    assert first.detail == "brand_new_tool"
    assert second.title == UNKNOWN_TOOL_TITLE
    assert len([record for record in caplog.records if "brand_new_tool" in record.message]) == 1


def test_empty_and_broken_arguments_do_not_raise():
    for raw_arguments in (None, "", "{bad json", "[]", "null"):
        view = resolve_tool_view(
            "write",
            None,
            [],
            "running",
            raw_arguments,
            False,
        )
        assert isinstance(view, ToolStepView)
        assert view.title == "Запись файла"
        assert view.detail == ""
        assert not view.show_inspector

    unknown = resolve_tool_view(
        "some_new_tool",
        "broken",
        [],
        "running",
        "broken",
        False,
    )
    assert unknown.title == UNKNOWN_TOOL_TITLE
    assert unknown.detail == "some_new_tool"


def test_long_paths_and_descriptions_are_shortened(tmp_path):
    long_name = "a" * 100 + ".py"
    long_path = tmp_path / long_name
    long_path.write_text("print(1)\n", encoding="utf-8")
    read_view = resolve_tool_view(
        "read",
        {"file_path": str(long_path), "offset": 12},
        [str(long_path)],
        "completed",
        "",
        False,
    )
    assert len(read_view.detail) <= 60
    assert read_view.detail.endswith(":12")
    assert str(long_path) in read_view.tooltip

    shell = resolve_tool_view(
        "pwsh",
        {"description": "Очень длинное описание " * 20, "command": "pytest"},
        [],
        "running",
        "",
        False,
    )
    assert len(shell.detail) <= 60
    assert shell.detail.endswith("…")


def test_inspector_policy_is_strict(tmp_path):
    text_path = tmp_path / "module.py"
    text_path.write_text("print(1)\n", encoding="utf-8")
    second_path = tmp_path / "second.py"
    second_path.write_text("print(2)\n", encoding="utf-8")
    binary_path = tmp_path / "image.png"
    binary_path.write_bytes(b"\x89PNG\r\n\x1a\n")

    def view(tool, status, paths, arguments=None):
        return resolve_tool_view(
            tool,
            arguments or {},
            [str(path) for path in paths],
            status,
            "",
            False,
        )

    assert view("read", "completed", [text_path]).show_inspector is True
    assert view("read", "running", [text_path]).show_inspector is False
    assert view("read", "error", [text_path]).show_inspector is False
    assert view("read", "cancelled", [text_path]).show_inspector is False
    assert view("read", "completed", [binary_path]).show_inspector is False
    assert view("read", "completed", [tmp_path]).show_inspector is False
    assert view("read", "completed", [tmp_path / "missing.py"]).show_inspector is False

    assert view("write", "completed", [text_path]).show_inspector is True
    assert view("edit", "completed", [text_path]).show_inspector is True
    assert view("apply_patch", "completed", [text_path]).show_inspector is True
    assert view("apply_patch", "completed", [text_path, second_path]).show_inspector is False
    assert view("present", "completed", [text_path]).show_inspector is True
    assert view("present", "completed", [text_path, second_path]).show_inspector is False
    assert view("read_image", "completed", [text_path]).show_inspector is False
    assert view("pwsh", "completed", [text_path]).show_inspector is False
    assert view("glob", "completed", [text_path]).show_inspector is False
    assert view("document_render", "completed", [text_path]).show_inspector is False


def test_plain_text_elision_and_no_emoji(qapp):
    label = ElidedStrongBodyLabel()
    label.resize(90, 20)
    full = "Очень длинное название шага, которое должно быть обрезано"
    label.setText(full)
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert label.full_text() == full
    assert label.text() != full
    assert "…" in label.text()
    assert not _EMOJI_RE.search(label.text())

    view = resolve_tool_view(
        "pwsh",
        {"description": "Проверить окружение", "command": "pytest -q"},
        [],
        "completed",
        "",
        False,
    )
    assert not _EMOJI_RE.search(view.label)
    assert not _EMOJI_RE.search(view.status_label)
    assert not _EMOJI_RE.search(view.title)


def test_legacy_v1_action_text_is_mapped_by_registry(tmp_path):
    path = tmp_path / "legacy.py"
    path.write_text("print(1)\n", encoding="utf-8")
    view = resolve_legacy_step_view(
        "read · legacy.py",
        paths=[str(path)],
        status="running",
    )
    assert view.title == "Чтение файла"
    assert view.detail == "legacy.py"
    assert view.show_inspector is False

    unknown = resolve_legacy_step_view("arbitrary legacy label", status="completed")
    assert unknown.title == UNKNOWN_TOOL_TITLE
    assert unknown.detail == "arbitrary legacy label"


def test_known_presentation_lookup_is_case_insensitive():
    assert get_tool_presentation("PWSH").title == "Команда PowerShell"
    assert get_tool_presentation("  read  ").icon_key == "DOCUMENT"

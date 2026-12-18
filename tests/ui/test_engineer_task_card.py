import os
import pytest
from pathlib import Path
from unittest.mock import MagicMock
from PyQt6.QtWidgets import QApplication, QWidget
from ui.widgets.engineer_task_card import CompactWorkspaceFileBadge, EngineerTaskCardWidget
from ui.components.thought_spoiler_widget import ThoughtSpoilerWidget
from ui.components.bubbles.workspace_cards import ConsoleOutputSpoilerWidget

@pytest.fixture(scope="session")
def qapp():
    """Headless Qt Application fixture."""
    app = QApplication.instance()
    if app is None:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        app = QApplication(["-platform", "offscreen"])
    return app

def test_badge_inspector_nav_does_not_execute_script(qapp):
    """Регрессионный тест: клик 'В инспектор' открывает файл без побочного запуска процесса."""
    mock_inspector = MagicMock()
    mock_window = QWidget()
    mock_window.workspace_inspector = mock_inspector

    run_mock = MagicMock()
    test_file = Path("C:/NeonRoute/workspace/game.py")

    badge = CompactWorkspaceFileBadge(
        file_path=test_file,
        on_run=run_mock,
        action_text="workspace / game.py",
        parent=mock_window
    )
    badge.window = MagicMock(return_value=mock_window)

    # Имитируем клик по кнопке «📄 В инспектор»
    badge._on_inspect_clicked()

    # 1. Проверяем, что инспектор отобразился и принял файл
    assert mock_inspector.setVisible.called, "Инспектор должен стать видимым (setVisible(True))"
    assert mock_inspector.open_file.called, "Метод open_file должен быть вызван"
    assert mock_inspector.open_file.call_args[0][0] == test_file, "open_file должен получить целевой файл"

    # 2. Ключевая проверка отсутствия сайд-эффекта запуска
    assert not run_mock.called, "on_run НЕ должен вызываться при навигации в инспектор!"


def test_engineer_task_card_dual_thought_spoilers(qapp):
    """
    Проверяет разделение хода мыслей в EngineerTaskCardWidget на два отдельных
    ThoughtSpoilerWidget для фаз 'architect' и 'worker' с разными заголовками.
    """
    widget = EngineerTaskCardWidget(sender="Элария", text="Запуск задачи", is_active=True)

    # 1. Стриминг мыслей Архитектора
    widget.append_thought_chunk("Проектирую структуру игры...", phase="architect")
    widget.finalize_thought(duration_sec=1.2, token_count=45, phase="architect")

    # 2. Стриминг мыслей Работяги-Инженера
    widget.append_thought_chunk("Пишу игровой цикл и обработку событий...", phase="worker")
    widget.finalize_thought(duration_sec=2.8, token_count=130, phase="worker")

    # Проверяем наличие двух независимых спойлеров
    assert len(widget._thought_spoilers) == 2
    assert "architect" in widget._thought_spoilers
    assert "worker" in widget._thought_spoilers

    arch_spoiler = widget._thought_spoilers["architect"]
    worker_spoiler = widget._thought_spoilers["worker"]

    assert isinstance(arch_spoiler, ThoughtSpoilerWidget)
    assert isinstance(worker_spoiler, ThoughtSpoilerWidget)

    # Проверяем заголовки
    assert arch_spoiler.title_lbl.text() == "Ход мыслей · Архитектор"
    assert worker_spoiler.title_lbl.text() == "Ход мыслей · Инженер"

    # Проверяем содержимое
    assert "Проектирую структуру" in arch_spoiler.get_thought_text()
    assert "Пишу игровой цикл" in worker_spoiler.get_thought_text()

    # Проверяем метрики завершения
    assert "45 токенов" in arch_spoiler.metrics_label.text()
    assert "130 токенов" in worker_spoiler.metrics_label.text()

    widget.deleteLater()


def test_console_block_is_attached_under_its_step_and_hidden_with_steps(qapp):
    widget = EngineerTaskCardWidget(sender="Элария", text="Запуск задачи", is_active=True)
    try:
        badge = widget.add_step(
            "apply_patch · a.py",
            status="running",
            step_key="call-1",
            tool_name="apply_patch",
        )
        spoiler = widget.add_console_spoiler(
            title="Diff: a.py",
            output="--- a.py\n+++ a.py",
            step_key="call-1",
        )
        assert spoiler is not None
        badge_index = widget.steps_body_layout.indexOf(badge)
        assert badge_index >= 0
        assert widget.steps_body_layout.indexOf(spoiler) == badge_index + 1
        assert widget.card_layout.indexOf(spoiler) == -1

        second_badge = widget.add_step(
            "read · b.py",
            status="completed",
            step_key="call-2",
            tool_name="read",
        )
        assert widget.steps_body_layout.indexOf(spoiler) < widget.steps_body_layout.indexOf(second_badge)

        widget.toggle_steps_spoiler()
        assert widget.steps_body_widget.isHidden()
        assert not spoiler.isHidden()
    finally:
        widget.deleteLater()


def test_thought_spoiler_is_independent_of_steps_collapse(qapp):
    widget = EngineerTaskCardWidget(sender="Элария", text="Запуск задачи", is_active=True)
    try:
        widget.add_step("read · a.py", status="running", step_key="call-1", tool_name="read")
        spoiler = widget.get_or_create_thought_spoiler(phase="worker")
        assert spoiler is not None
        assert widget.thoughts_layout.indexOf(spoiler) >= 0
        assert widget.steps_body_layout.indexOf(spoiler) == -1

        widget.toggle_steps_spoiler()
        assert widget.steps_body_widget.isHidden()
        assert not spoiler.isHidden()
        assert not widget.thoughts_container.isHidden()
    finally:
        widget.deleteLater()


def test_badge_inspector_hidden_without_valid_file(qapp, tmp_path):
    empty_badge = CompactWorkspaceFileBadge(file_path=None, action_text="pwsh · pytest")
    assert empty_badge.btn_inspect.isHidden()
    assert not empty_badge.btn_inspect.isEnabled()

    directory_badge = CompactWorkspaceFileBadge(file_path=tmp_path, action_text="glob · src")
    assert directory_badge.btn_inspect.isHidden()
    mock_inspector = MagicMock()
    host = QWidget()
    host.workspace_inspector = mock_inspector
    directory_badge.window = MagicMock(return_value=host)
    directory_badge._on_inspect_clicked()
    assert not mock_inspector.open_file.called


def test_badge_read_line_is_passed_to_inspector(qapp, tmp_path):
    read_path = tmp_path / "r.py"
    read_path.write_text("print(1)\n", encoding="utf-8")
    badge = CompactWorkspaceFileBadge(file_path=read_path, action_text="read · r.py")
    badge.configure_inspector(tool_name="read", line_number=7)
    mock_inspector = MagicMock()
    host = QWidget()
    host.workspace_inspector = mock_inspector
    badge.window = MagicMock(return_value=host)
    badge._on_inspect_clicked()
    assert mock_inspector.open_file.call_args[0][0] == read_path
    assert mock_inspector.open_file.call_args.kwargs.get("line") == 7


def test_card_apply_patch_multiple_paths_open_first_file(qapp, tmp_path):
    first = tmp_path / "a.py"
    second = tmp_path / "b.py"
    first.write_text("a = 1\n", encoding="utf-8")
    second.write_text("b = 2\n", encoding="utf-8")
    widget = EngineerTaskCardWidget(sender="Элария", text="", is_active=True)
    try:
        widget.add_step("apply_patch · 2 files", status="completed", step_key="patch")
        badge = widget.set_step_context(
            "patch",
            tool_name="apply_patch",
            affected_paths=[first, second],
        )
        assert badge is not None
        assert badge.btn_inspect.isEnabled()
        mock_inspector = MagicMock()
        host = QWidget()
        host.workspace_inspector = mock_inspector
        badge.window = MagicMock(return_value=host)
        badge._on_inspect_clicked()
        assert mock_inspector.open_file.call_args[0][0] == first
    finally:
        widget.deleteLater()


def test_card_glob_and_pwsh_hide_inspector(qapp, tmp_path):
    widget = EngineerTaskCardWidget(sender="Элария", text="", is_active=True)
    try:
        widget.add_step("glob · **/*.py", step_key="glob", tool_name="glob")
        glob_badge = widget.set_step_context(
            "glob",
            tool_name="glob",
            file_path=tmp_path,
            affected_paths=[tmp_path / "a.py"],
        )
        assert glob_badge is not None
        assert glob_badge.btn_inspect.isHidden()

        widget.add_step("pwsh · pytest -q", step_key="tests", tool_name="pwsh")
        pwsh_badge = widget.set_step_context("tests", tool_name="pwsh")
        assert pwsh_badge is not None
        assert pwsh_badge.btn_inspect.isHidden()
    finally:
        widget.deleteLater()


def test_console_widget_truncates_display_but_keeps_full_text(qapp):
    full_output = "\n".join(f"line {i}" for i in range(600))
    widget = ConsoleOutputSpoilerWidget(
        title="Большой вывод",
        output=full_output,
        is_error=False,
        return_code=0,
    )
    try:
        assert widget.output == full_output
        assert widget.full_output == full_output
        assert widget.is_truncated is True
        assert not widget.controls_widget.isHidden()

        preview = widget.console_browser.toPlainText()
        assert "Вывод усечён" in preview
        assert "line 0" in preview
        assert "line 599" not in preview

        widget.full_output_btn.click()
        expanded = widget.console_browser.toPlainText()
        assert "line 599" in expanded
        assert "Вывод усечён" not in expanded

        widget.copy_full_btn.click()
        assert QApplication.clipboard().text() == full_output
    finally:
        widget.deleteLater()

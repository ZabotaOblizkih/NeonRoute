import os
import pytest
from pathlib import Path
from unittest.mock import MagicMock
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QWidget
from services.tool_presentation import resolve_legacy_step_view, resolve_tool_view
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

def test_badge_inspector_nav_does_not_execute_script(qapp, tmp_path):
    """Регрессионный тест: клик 'В инспектор' открывает файл без побочного запуска процесса."""
    mock_inspector = MagicMock()
    mock_window = QWidget()
    mock_window.workspace_inspector = mock_inspector

    run_mock = MagicMock()
    test_file = tmp_path / "game.py"
    test_file.write_text("print('ok')\n", encoding="utf-8")

    view = resolve_tool_view(
        "read",
        {"file_path": str(test_file)},
        [str(test_file)],
        "completed",
        "",
        False,
    )
    badge = CompactWorkspaceFileBadge(
        view,
        on_run=run_mock,
        parent=mock_window
    )
    badge.window = MagicMock(return_value=mock_window)

    # Имитируем клик по кнопке «В инспектор»
    badge._on_inspect_clicked()

    # 1. Проверяем, что инспектор отобразился и принял файл
    assert mock_inspector.setVisible.called, "Инспектор должен стать видимым (setVisible(True))"
    assert mock_inspector.open_file.called, "Метод open_file должен быть вызван"
    assert mock_inspector.open_file.call_args[0][0] == test_file.resolve(), "open_file должен получить целевой файл"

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
    assert arch_spoiler.title_lbl.full_text() == "Ход мыслей · Архитектор"
    assert worker_spoiler.title_lbl.full_text() == "Ход мыслей · Инженер"

    # Проверяем, что лейблы шапки и степпера не сжимаются в "Г..0..." и "В(..."
    widget.resize(640, 260)
    widget.show()
    qapp.processEvents()
    assert widget.phase_indicator.text() == widget.phase_indicator.full_text()
    assert widget.timer_lbl.text() == widget.timer_lbl.full_text()
    assert widget.stepper_title.text() == widget.stepper_title.full_text()

    # Проверяем, что при расширении окна высота summary_browser сжимается автоматически
    widget.resize(260, 260)
    qapp.processEvents()
    widget.set_final_summary(
        "Отлично! Вижу, что drawPlayer() вызывается в инициализации (строка 686), "
        "а затем выводятся логи. Давайте добавим отладочный вывод в restartGame() для проверки."
    )
    qapp.processEvents()
    narrow_h = widget.summary_browser.height()

    widget.resize(1200, 260)
    qapp.processEvents()
    wide_h = widget.summary_browser.height()
    assert wide_h < narrow_h

    # Проверяем содержимое
    assert "Проектирую структуру" in arch_spoiler.get_thought_text()
    assert "Пишу игровой цикл" in worker_spoiler.get_thought_text()

    # Проверяем метрики завершения
    assert "45 токенов" in arch_spoiler.metrics_label.full_text()
    assert "130 токенов" in worker_spoiler.metrics_label.full_text()

    widget.deleteLater()


def test_console_block_is_attached_under_its_step_and_hidden_with_steps(qapp):
    widget = EngineerTaskCardWidget(sender="Элария", text="Запуск задачи", is_active=True)
    try:
        badge = widget.add_step(
            resolve_legacy_step_view(
                "apply_patch · a.py",
                tool_name="apply_patch",
                status="running",
            ),
            step_key="call-1",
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
            resolve_legacy_step_view(
                "read · b.py",
                tool_name="read",
                status="completed",
            ),
            step_key="call-2",
        )
        assert widget.steps_body_layout.indexOf(spoiler) < widget.steps_body_layout.indexOf(second_badge)

        # По умолчанию шаги свёрнуты, кнопка показывает «Развернуть»
        assert widget._steps_collapsed is True
        assert widget.steps_body_widget.isHidden()
        assert widget.steps_toggle_btn.text() == "Развернуть"

        # Разворачиваем и затем снова сворачиваем
        widget.toggle_steps_spoiler()
        assert not widget.steps_body_widget.isHidden()
        assert widget.steps_toggle_btn.text() == "Свернуть"

        widget.toggle_steps_spoiler()
        assert widget.steps_body_widget.isHidden()
        assert not spoiler.isHidden()
    finally:
        widget.deleteLater()


def test_thought_spoiler_is_independent_of_steps_collapse(qapp):
    widget = EngineerTaskCardWidget(sender="Элария", text="Запуск задачи", is_active=True)
    try:
        widget.add_step(
            resolve_legacy_step_view(
                "read · a.py",
                tool_name="read",
                status="running",
            ),
            step_key="call-1",
        )
        spoiler = widget.get_or_create_thought_spoiler(phase="worker")
        assert spoiler is not None
        assert widget.thoughts_layout.indexOf(spoiler) >= 0
        assert widget.steps_body_layout.indexOf(spoiler) == -1

        # По умолчанию шаги свёрнуты, но блок мыслей независим и видим
        assert widget.steps_body_widget.isHidden()
        assert not spoiler.isHidden()
        assert not widget.thoughts_container.isHidden()

        widget.toggle_steps_spoiler()
        assert not widget.steps_body_widget.isHidden()
        assert not spoiler.isHidden()
        assert not widget.thoughts_container.isHidden()
    finally:
        widget.deleteLater()


def test_badge_inspector_hidden_without_valid_file(qapp, tmp_path):
    empty_view = resolve_tool_view(
        "pwsh",
        {"description": "Запуск тестов", "command": "pytest"},
        [],
        "completed",
        "",
        True,
    )
    empty_badge = CompactWorkspaceFileBadge(empty_view)
    assert empty_badge.btn_inspect.isHidden()
    assert not empty_badge.btn_inspect.isEnabled()

    directory_view = resolve_tool_view(
        "glob",
        {"pattern": "**/*.py", "path": str(tmp_path)},
        [str(tmp_path)],
        "completed",
        "",
        False,
    )
    directory_badge = CompactWorkspaceFileBadge(directory_view)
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
    view = resolve_tool_view(
        "read",
        {"file_path": str(read_path), "offset": 7},
        [str(read_path)],
        "completed",
        "",
        False,
    )
    badge = CompactWorkspaceFileBadge(view)
    mock_inspector = MagicMock()
    host = QWidget()
    host.workspace_inspector = mock_inspector
    badge.window = MagicMock(return_value=host)
    badge._on_inspect_clicked()
    assert mock_inspector.open_file.call_args[0][0] == read_path
    assert mock_inspector.open_file.call_args.kwargs.get("line") == 7


def test_card_apply_patch_multiple_paths_hides_inspector(qapp, tmp_path):
    first = tmp_path / "a.py"
    second = tmp_path / "b.py"
    first.write_text("a = 1\n", encoding="utf-8")
    second.write_text("b = 2\n", encoding="utf-8")
    widget = EngineerTaskCardWidget(sender="Элария", text="", is_active=True)
    try:
        patch = tmp_path / "multi.patch"
        patch.write_text(
            "*** Begin Patch\n*** Update File: a.py\n@@\n-a\n+b\n"
            "*** Update File: b.py\n@@\n-a\n+b\n*** End Patch",
            encoding="utf-8",
        )
        view = resolve_tool_view(
            "apply_patch",
            {"input": patch.read_text(encoding="utf-8")},
            [str(first), str(second)],
            "completed",
            "",
            False,
        )
        badge = widget.add_step(view, step_key="patch")
        assert badge is not None
        assert badge.btn_inspect.isHidden()
        assert not badge.btn_inspect.isEnabled()
        mock_inspector = MagicMock()
        host = QWidget()
        host.workspace_inspector = mock_inspector
        badge.window = MagicMock(return_value=host)
        badge._on_inspect_clicked()
        assert not mock_inspector.open_file.called
    finally:
        widget.deleteLater()


def test_card_glob_and_pwsh_hide_inspector(qapp, tmp_path):
    widget = EngineerTaskCardWidget(sender="Элария", text="", is_active=True)
    try:
        glob_badge = widget.add_step(
            resolve_tool_view(
                "glob",
                {"pattern": "**/*.py", "path": str(tmp_path)},
                [str(tmp_path)],
                "completed",
                "",
                False,
            ),
            step_key="glob",
        )
        assert glob_badge.btn_inspect.isHidden()

        pwsh_badge = widget.add_step(
            resolve_tool_view(
                "pwsh",
                {"description": "Запуск тестов", "command": "pytest -q"},
                [],
                "completed",
                "",
                True,
            ),
            step_key="tests",
        )
        assert pwsh_badge.btn_inspect.isHidden()
    finally:
        widget.deleteLater()


def test_update_step_refreshes_detail_and_inspector_button(qapp, tmp_path):
    game_path = tmp_path / "game.py"
    game_path.write_text("print('ok')\n", encoding="utf-8")
    widget = EngineerTaskCardWidget(sender="Элария", text="", is_active=True)
    try:
        initial = resolve_tool_view(
            "present",
            {"files": []},
            [],
            "running",
            "",
            False,
        )
        badge = widget.add_step(initial, step_key="present-step")
        assert badge.btn_inspect.isHidden()

        updated = resolve_tool_view(
            "present",
            {"files": []},
            [str(game_path)],
            "completed",
            "",
            False,
        )
        assert widget.update_step("present-step", updated) is badge
        assert badge.name_lbl.full_text() == "Файлы результата · 1 файл: game.py"
        assert not badge.btn_inspect.isHidden()
        assert badge.btn_inspect.isEnabled()
    finally:
        widget.deleteLater()


def test_phase_and_step_labels_are_russian_plain_text(qapp):
    widget = EngineerTaskCardWidget(sender="Элария", text="", is_active=True)
    try:
        view = resolve_tool_view(
            "pwsh",
            {"description": "Проверить проект", "command": "pytest -q"},
            [],
            "completed",
            "",
            True,
        )
        badge = widget.add_step(view, step_key="tests")
        assert badge.name_lbl.textFormat() == Qt.TextFormat.PlainText
        assert badge.view.title == "Запуск тестов"
        assert "✓" not in badge.name_lbl.full_text()

        widget.mark_completed()
        assert widget.phase_indicator.full_text() == "Готово"
        widget.mark_failed("сбой")
        assert widget.phase_indicator.full_text() == "Ошибка"
        assert "⚠" not in widget.phase_indicator.full_text()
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
        assert widget.toggle_btn.text() == "Большой вывод"
        assert widget.status_lbl.full_text() == "Код: 0"
        assert "✔" not in widget.status_lbl.full_text()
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


def test_steps_activity_starts_only_explicitly_and_is_idempotent(qapp, monkeypatch):
    widget = EngineerTaskCardWidget(sender="Элария", text="Задача", is_active=True)
    bar = widget.steps_activity_bar
    assert bar.isStarted() is False
    assert bar.isHidden()
    assert bar.height() == 3
    assert bar.maximumHeight() == 3

    start_calls = []
    original_start = bar.start

    def counted_start():
        start_calls.append(True)
        return original_start()

    monkeypatch.setattr(bar, "start", counted_start)
    widget.start_steps_activity()
    widget.start_steps_activity()
    assert bar.isStarted() is True
    assert bar.isHidden() is False
    assert len(start_calls) == 1

    widget.stop_steps_activity()
    assert bar.isStarted() is False
    assert bar.isHidden()
    widget.stop_steps_activity()
    assert bar.isStarted() is False
    widget.deleteLater()


def test_steps_activity_stops_on_terminal_methods_and_survives_deletion(qapp):
    widget = EngineerTaskCardWidget(sender="Элария", text="Задача", is_active=True)
    widget.start_steps_activity()
    widget.mark_completed()
    assert widget.steps_activity_bar.isStarted() is False
    assert widget.steps_activity_bar.isHidden()

    failed = EngineerTaskCardWidget(sender="Элария", text="Задача", is_active=True)
    failed.start_steps_activity()
    failed.mark_failed("ошибка")
    assert failed.steps_activity_bar.isStarted() is False
    assert failed.steps_activity_bar.isHidden()

    # После C++ удаления вызов обязан быть безопасным no-op.
    failed.deleteLater()
    QApplication.processEvents()
    failed.stop_steps_activity()
    widget.deleteLater()


def test_thought_append_uses_incremental_cursor_insertion(qapp, monkeypatch):
    widget = ThoughtSpoilerWidget()
    try:
        full_repaint_calls = []
        monkeypatch.setattr(
            widget.text_browser,
            "setPlainText",
            lambda text: full_repaint_calls.append(text),
        )
        widget.append_thought_chunk("Первая мысль. ")
        widget.append_thought_chunk("Вторая мысль.")
        assert full_repaint_calls == []
        assert widget.get_thought_text() == "Первая мысль. Вторая мысль."
        assert widget.text_browser.toPlainText() == "Первая мысль. Вторая мысль."
    finally:
        widget._stop_timers()
        widget.deleteLater()


def test_engineer_card_restore_thought_text_rolls_back_live_preview(qapp):
    widget = EngineerTaskCardWidget(sender="Элария", text="Задача", is_active=True)
    try:
        widget.append_thought_chunk("Незакоммиченная мысль", phase="worker")
        spoiler = widget._thought_spoilers["worker"]
        assert not widget.get_or_create_thought_spoiler("worker").isHidden()
        assert spoiler.get_thought_text() == "Незакоммиченная мысль"

        widget.restore_thought_text("", phase="worker")
        assert spoiler.get_thought_text() == ""
        assert spoiler.isHidden()
        assert spoiler.icon_widget.is_animating is False

        widget.append_thought_chunk("Рабочая мысль", phase="worker")
        assert spoiler.get_thought_text() == "Рабочая мысль"
        assert not spoiler.isHidden()
        widget.restore_thought_text("Рабочая мысль", phase="worker")
        assert spoiler.get_thought_text() == "Рабочая мысль"
    finally:
        for spoiler in (getattr(widget, "_thought_spoilers", {}) or {}).values():
            try:
                spoiler._stop_timers()
            except Exception:
                pass
        widget.deleteLater()

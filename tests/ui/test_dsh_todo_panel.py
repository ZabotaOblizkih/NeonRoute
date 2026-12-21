import os

import pytest
from PyQt6.QtCore import QAbstractAnimation
from PyQt6.QtWidgets import QApplication, QLabel
from qfluentwidgets import ProgressBar

from ui.widgets.dsh_todo_panel import DshTodoPanel


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication(["-platform", "offscreen"])
    return app


def _snapshot(todos, owner="session-1"):
    return {
        "schema_version": 1,
        "owner_session_id": owner,
        "todos": list(todos),
        "updated_at": 1.0,
    }


def test_todo_panel_counts_expansion_and_scroll_limit(qapp):
    panel = DshTodoPanel()
    try:
        assert panel.isHidden()
        todos = [
            {"content": "Активный пункт", "status": "in_progress"},
            {"content": "Ожидающий пункт", "status": "pending"},
            {"content": "Завершённый пункт", "status": "completed"},
        ]
        panel.set_snapshot(_snapshot(todos), active=True)
        assert panel.isVisible()
        assert panel.is_expanded is False
        assert panel.todos == todos
        assert panel._header.title.text() == "Дела"
        assert panel._header.counts.text() == "1 в процессе · 1 в ожидании · 1 выполнено"
        assert isinstance(panel._progress_bar, ProgressBar)
        assert panel._progress_bar.useAni is False
        assert panel._progress_bar.ani.state() == QAbstractAnimation.State.Stopped
        assert panel._progress_bar.lightBarColor().name() == "#5c82a8"
        assert panel._progress_bar.darkBarColor().name() == "#789dc2"
        assert panel._progress_bar.height() == 3
        assert panel._progress_bar.isHidden() is False
        assert panel.progress_total == 3
        assert panel.progress_value == 1
        assert panel._scroll.maximumHeight() == 260
        assert panel._scroll.isHidden()
        labels = panel.findChildren(QLabel, "DshTodoContent")
        assert len(labels) == 3
        assert all(label.wordWrap() for label in labels)

        panel.toggle_expanded()
        assert panel.is_expanded is True
        assert panel._scroll.isVisible()
        assert panel._scroll.maximumHeight() == 260
        assert len(panel._active_rings) == 1
        ring = panel._active_rings[0]
        assert ring.aniGroup.state() == QAbstractAnimation.State.Running

        panel.toggle_expanded()
        assert panel._scroll.isHidden()
        assert ring.aniGroup.state() == QAbstractAnimation.State.Stopped
    finally:
        panel.cleanup()
        panel.deleteLater()


def test_todo_progress_tracks_completed_fraction_and_hides_on_empty(qapp):
    panel = DshTodoPanel()
    try:
        assert panel._progress_bar.isHidden()
        pending = [
            {"content": f"Пункт {index}", "status": "pending"}
            for index in range(5)
        ]
        panel.set_snapshot(_snapshot(pending), active=True)
        assert panel._progress_bar.isHidden() is False
        assert panel.progress_total == 5
        assert panel.progress_value == 0

        mixed = [
            {"content": "Готово", "status": "completed"},
            {"content": "В работе", "status": "in_progress"},
            {"content": "Ждёт", "status": "pending"},
        ]
        panel.set_snapshot(_snapshot(mixed), active=True)
        assert panel.progress_total == 3
        assert panel.progress_value == 1

        panel.set_snapshot(
            _snapshot(
                [
                    {"content": "Первое", "status": "completed"},
                    {"content": "Второе", "status": "completed"},
                ]
            ),
            active=True,
        )
        assert panel.progress_total == 2
        assert panel.progress_value == 2

        panel.set_snapshot(_snapshot([]), active=True)
        assert panel.isHidden()
        assert panel._progress_bar.isHidden()
        assert panel.progress_value == 0

        panel.set_snapshot(_snapshot(mixed), active=False)
        assert panel._progress_bar.isHidden() is False
        assert panel.progress_total == 3
        assert panel.progress_value == 1
        panel.set_snapshot(None, active=False)
        assert panel.isHidden()
        assert panel._progress_bar.isHidden()
    finally:
        panel.cleanup()
        panel.deleteLater()


def test_todo_panel_stopped_or_empty_snapshot_has_no_running_spinner(qapp):
    panel = DshTodoPanel()
    try:
        todos = [{"content": "В работе", "status": "in_progress"}]
        panel.set_snapshot(_snapshot(todos), active=True)
        panel.toggle_expanded()
        ring = panel._active_rings[0]
        assert ring.aniGroup.state() == QAbstractAnimation.State.Running

        panel.set_snapshot(_snapshot(todos), active=False)
        assert ring.aniGroup.state() == QAbstractAnimation.State.Stopped
        assert panel._active_rings == []
        assert panel.todos == todos

        panel.set_snapshot(_snapshot([]), active=True)
        assert panel.isHidden()
        assert panel.todos == []

        panel.set_snapshot(None, active=True)
        assert panel.isHidden()
    finally:
        panel.cleanup()
        panel.deleteLater()

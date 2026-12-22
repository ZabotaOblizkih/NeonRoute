import os
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog
from qfluentwidgets import TransparentToolButton

import config
from services.engineer_workspace import EngineerWorkspace
from ui.components.workspace_inspector import WorkspaceInspectorWidget
from ui.controllers.dsh_engineer_controller import DshEngineerControllerMixin


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication(["-platform", "offscreen"])
    return app


@pytest.fixture
def isolated_workspaces(qapp, monkeypatch, tmp_path):
    app_root = tmp_path / "app"
    workspace_root = app_root / "workspace"
    workspace_root.mkdir(parents=True)
    monkeypatch.setattr(config, "BASE_DIR", app_root)
    monkeypatch.setattr(config, "WORKSPACE_DIR", workspace_root)
    EngineerWorkspace.reset_to_default()
    return tmp_path


def _dispose(widget):
    try:
        widget._debounce_timer.stop()
        widget.deleteLater()
    except Exception:
        pass


def _make_window():
    class FakeStatusBar:
        def __init__(self):
            self.messages = []

        def showMessage(self, message, timeout=0):
            self.messages.append((message, timeout))

    class FakeWindow(DshEngineerControllerMixin):
        def __init__(self):
            self.current_session = {"id": "session-1", "mode": "engineer"}
            self._status_bar = FakeStatusBar()
            self.is_busy = False
            self._init_dsh_engineer_controller()

        def statusBar(self):
            return self._status_bar

    return FakeWindow()


def test_inspector_has_fluent_folder_button_left_of_refresh(isolated_workspaces, qapp):
    widget = WorkspaceInspectorWidget()
    try:
        button = widget.btn_change_workspace
        header = widget.layout().itemAt(0).layout()

        assert isinstance(button, TransparentToolButton)
        assert not button.icon().isNull()
        assert button.accessibleName() == "Выбрать рабочую папку"
        assert "Выбрать рабочую папку" in button.toolTip()
        assert str(EngineerWorkspace.get_workspace_dir(create=True)) in button.toolTip()
        assert header.indexOf(button) == header.indexOf(widget.btn_refresh) - 1

        requests = []
        widget.workspace_change_requested.connect(lambda: requests.append(True))
        button.click()
        qapp.processEvents()
        assert requests == [True]
    finally:
        _dispose(widget)


def test_inspector_reset_clears_old_file_watcher_and_loads_new_folder(
    isolated_workspaces,
    qapp,
):
    first = isolated_workspaces / "first-project"
    second = isolated_workspaces / "second-project"
    first.mkdir()
    second.mkdir()
    old_file = first / "old.py"
    new_file = second / "new.py"
    old_file.write_text("print('old')\n", encoding="utf-8")
    new_file.write_text("print('new')\n", encoding="utf-8")
    EngineerWorkspace.set_workspace_dir(first)
    widget = WorkspaceInspectorWidget()
    try:
        widget.refresh_files()
        assert widget.active_file_path == old_file
        widget.editor.appendPlainText("# dirty edit")
        assert widget.is_dirty is True

        EngineerWorkspace.set_workspace_dir(second)
        widget.reset_for_workspace_change()
        qapp.processEvents()

        assert widget.is_dirty is False
        assert widget.active_file_path == new_file
        assert old_file.resolve() not in [
            type(old_file)(item).resolve() for item in widget._watcher.directories()
        ]
        assert str(second.resolve()) in widget._watcher.directories()
        assert "print('new')" in widget.editor.toPlainText()
        assert "print('old')" not in widget.editor.toPlainText()
    finally:
        _dispose(widget)


def test_workspace_change_is_blocked_while_engineer_is_busy(
    isolated_workspaces,
    monkeypatch,
):
    window = _make_window()
    window._dsh_busy = True
    calls = []
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        lambda *args, **kwargs: calls.append(True) or "",
    )

    window._on_engineer_workspace_change_requested()

    assert calls == []
    assert any("Дождитесь завершения" in message for message, _ in window._status_bar.messages)


def test_workspace_change_cancel_keeps_current_folder(isolated_workspaces, monkeypatch):
    window = _make_window()
    current = EngineerWorkspace.get_workspace_dir(create=True)
    other = isolated_workspaces / "other"
    other.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args, **kwargs: "")

    window._on_engineer_workspace_change_requested()

    assert EngineerWorkspace.get_workspace_dir() == current
    assert not (current / "new.py").exists()


def test_workspace_change_cancels_when_dirty_editor_is_not_saved(
    isolated_workspaces,
    monkeypatch,
):
    window = _make_window()
    window._workspace_inspector = SimpleNamespace(is_dirty=True)

    class CancelledDialog:
        def __init__(self, *args, **kwargs):
            self.choice = "cancel"

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(
        "ui.common.isolated_frameless_dialog.ConfirmDialog",
        CancelledDialog,
    )
    calls = []
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        lambda *args, **kwargs: calls.append(True) or "",
    )

    window._on_engineer_workspace_change_requested()

    assert calls == []


def test_workspace_change_applies_to_shared_project_and_resets_agent_context(
    isolated_workspaces,
    monkeypatch,
):
    window = _make_window()
    new_workspace = isolated_workspaces / "selected-project"
    new_workspace.mkdir()
    (new_workspace / "project.py").write_text("print('project')\n", encoding="utf-8")
    widget = WorkspaceInspectorWidget()
    window._workspace_inspector = widget
    window._dsh_runtime_session_id = "old-runtime"
    window._dsh_active_session_id = "old-dsh-session"
    window._dsh_started_sessions = {"old-dsh-session"}
    stopped = []
    monkeypatch.setattr(
        window,
        "_stop_dsh_engineer_runtime",
        lambda synchronous=False: stopped.append(bool(synchronous)),
    )
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        lambda *args, **kwargs: str(new_workspace),
    )
    try:
        window._on_engineer_workspace_change_requested()

        assert EngineerWorkspace.get_workspace_dir() == new_workspace.resolve()
        assert stopped == [True]
        assert window._dsh_runtime_session_id is None
        assert window._dsh_active_session_id is None
        assert window._dsh_started_sessions == set()
        assert widget.active_file_path == new_workspace / "project.py"
        assert any("Рабочая папка изменена" in message for message, _ in window._status_bar.messages)
    finally:
        _dispose(widget)


def test_workspace_change_rejects_invalid_folder_without_switching(
    isolated_workspaces,
    monkeypatch,
):
    window = _make_window()
    current = EngineerWorkspace.get_workspace_dir(create=True)
    invalid = isolated_workspaces / "not-a-directory.txt"
    invalid.write_text("file", encoding="utf-8")
    warnings = []
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        lambda *args, **kwargs: str(invalid),
    )
    monkeypatch.setattr(
        "ui.common.toast_helper.toast_warning",
        lambda parent, title, content="", *args, **kwargs: warnings.append(content),
    )

    window._on_engineer_workspace_change_requested()

    assert EngineerWorkspace.get_workspace_dir() == current
    assert warnings

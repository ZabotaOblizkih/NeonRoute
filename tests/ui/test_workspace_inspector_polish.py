import os
import re

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import InfoLevel, ScrollBar, SmoothScrollDelegate

from services.engineer_workspace import EngineerWorkspace
from ui.components.workspace_inspector import CodeEditorViewer, WorkspaceInspectorWidget


_EMOJI_RE = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]")


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication(["-platform", "offscreen"])
    return app


@pytest.fixture
def inspector(qapp, monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(
        EngineerWorkspace,
        "get_workspace_dir",
        classmethod(lambda cls, *args, **kwargs: workspace),
    )
    widget = WorkspaceInspectorWidget()
    yield widget, workspace
    try:
        widget._debounce_timer.stop()
        widget.deleteLater()
    except Exception:
        pass


def _walk_tree(item):
    yield item
    for index in range(item.childCount()):
        yield from _walk_tree(item.child(index))


def test_inspector_fluent_icons_theme_aware_status_and_line_navigation(inspector):
    widget, workspace = inspector
    (workspace / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (workspace / "data.csv").write_text("a,b\n", encoding="utf-8")
    (workspace / "notes.docx").write_bytes(b"doc")
    src = workspace / "src"
    src.mkdir()
    (src / "app.py").write_text("print('app')\n", encoding="utf-8")
    target = workspace / "sample.py"
    target.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")

    assert widget.title_btn.text() == "Песочница"
    assert not widget.title_btn.icon().isNull()
    assert "#00F0FF" not in widget.title_btn.styleSheet()
    widget.update_title("Проект")
    assert widget.title_btn.text() == "Проект"
    assert not widget.title_btn.icon().isNull()

    widget.refresh_files()
    top = {
        widget.file_tree.topLevelItem(index).text(0): widget.file_tree.topLevelItem(index)
        for index in range(widget.file_tree.topLevelItemCount())
    }
    assert {"main.py", "data.csv", "notes.docx", "src"} <= set(top)
    for item in top.values():
        for child in _walk_tree(item):
            assert not _EMOJI_RE.search(child.text(0))
            assert child.icon(0).isNull() is False

    widget.open_file(target, line=3)
    assert widget.active_file_path == target
    assert widget.file_name_lbl.text() == "sample.py"
    assert widget.editor.textCursor().blockNumber() == 2
    assert not widget.file_icon.icon.isNull()
    assert "#00F0FF" not in widget.editor.styleSheet()
    assert all(
        rule_format.foreground().color().name().lower() != "#00f0ff"
        for _, rule_format in widget.editor.highlighter.rules
    )

    panel = widget.verification_panel
    assert panel.badge_status.level == InfoLevel.INFOAMTION
    assert panel.badge_status.text() == "Ожидание"
    assert not panel.status_icon.icon.isNull()
    assert panel.styleSheet() == ""

    panel.set_success()
    assert panel.badge_status.level == InfoLevel.SUCCESS
    assert panel.badge_status.text() == "УСПЕХ"
    assert panel.lbl_title.text() == "Код стабилен (exit_code == 0)"
    assert not _EMOJI_RE.search(panel.lbl_title.text())

    panel.set_error("SyntaxError", "bad line", line=7)
    assert panel.badge_status.level == InfoLevel.ERROR
    assert panel.badge_status.text() == "СБОЙ"
    assert panel.lbl_title.text() == "Ошибка: SyntaxError [Строка 7]"
    assert not _EMOJI_RE.search(panel.lbl_title.text())

    panel.set_running()
    assert panel.badge_status.level == InfoLevel.ATTENTION
    assert panel.badge_status.text() == "ТЕСТ"
    assert panel.lbl_title.text() == "Проверка кода"
    assert not _EMOJI_RE.search(panel.lbl_title.text())

    panel.reset_status()
    assert panel.badge_status.level == InfoLevel.INFOAMTION
    assert panel.badge_status.text() == "Ожидание"
    assert panel.lbl_title.text() == "Статус песочницы: готов к работе"
    assert panel.lbl_details.text() == "Тесты не запускались"


def test_code_editor_uses_fluent_scrollbars(qapp):
    editor = CodeEditorViewer()
    try:
        editor.setPlainText("\n".join(f"line {i}: " + "x" * 220 for i in range(120)))
        editor.resize(520, 300)
        editor.show()
        qapp.processEvents()

        delegate = editor._scroll_delegate
        assert isinstance(delegate, SmoothScrollDelegate)
        assert editor.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert editor.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert editor.verticalScrollBar().isVisible() is False
        assert editor.verticalScrollBar().maximum() > 0

        fluent_bars = editor.findChildren(ScrollBar)
        assert len(fluent_bars) == 2
        assert delegate.vScrollBar in fluent_bars
        assert delegate.hScrollBar in fluent_bars
        assert delegate.vScrollBar.parent() is editor
        assert delegate.vScrollBar.isVisible() is True
        assert delegate.vScrollBar.maximum() == editor.verticalScrollBar().maximum()

        delegate.vScrollBar.setValue(50, useAni=False)
        qapp.processEvents()
        assert editor.verticalScrollBar().value() == 50
        editor.verticalScrollBar().setValue(80)
        qapp.processEvents()
        assert delegate.vScrollBar.value() == 80
    finally:
        editor.close()
        editor.deleteLater()
        qapp.processEvents()

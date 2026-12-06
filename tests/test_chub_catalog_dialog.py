"""Smoke tests for ChubCatalogDialog unified Fluent UI and readability."""

from PyQt6.QtWidgets import QApplication, QWidget
from qfluentwidgets import FluentTitleBar

from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog
import ui.dialogs.chub_catalog_dialog as chub_mod


def test_chub_catalog_dialog_unified_window_and_readable_styles(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(chub_mod, "AVATAR_CACHE_DIR", tmp_path)
    monkeypatch.setattr(chub_mod.ChubSearchWorker, "start", lambda self: None)

    parent = QWidget()
    dlg = chub_mod.ChubCatalogDialog(parent=parent)
    try:
        assert isinstance(dlg, IsolatedFramelessDialog)
        assert dlg.parent() is None
        assert dlg.logical_parent() is parent
        assert isinstance(dlg.titleBar, FluentTitleBar)
        assert dlg.titleBar.height() == 46

        qss = dlg.styleSheet()
        assert "QCheckBox {" in qss
        assert "QComboBox QAbstractItemView {" in qss
        assert "QComboBox QAbstractItemView::item {" in qss
        assert "FluentTitleBar {" in qss
        assert "ChubCatalogBody" in qss
    finally:
        dlg.reject()
        dlg.deleteLater()
        parent.deleteLater()
        app.processEvents()

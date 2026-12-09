"""
Modal safety guard tests for IsolatedFramelessDialog and ConfirmDialog.
Ensures qfluentwidgets MaskDialogBase/MessageBox/MessageBoxBase are not nested
inside modal dialogs (Invariant 8 in ARCHITECTURE.md).
"""

import ast
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from ui.common.isolated_frameless_dialog import ConfirmDialog, IsolatedFramelessDialog


FORBIDDEN_QFW_MODAL_SYMBOLS = {"MessageBox", "MessageBoxBase", "MaskDialogBase"}


def test_no_qfluentwidgets_mask_dialogs_in_modal_dialogs():
    """
    Аудит AST: в ui/models_manager/, ui/models_manager_dialog.py и ui/dialogs/
    не должно быть импортов MessageBox / MessageBoxBase / MaskDialogBase из qfluentwidgets.
    """
    roots = [
        Path("ui/models_manager_dialog.py"),
        *sorted(Path("ui/models_manager").rglob("*.py")),
        *sorted(Path("ui/dialogs").rglob("*.py")),
    ]
    violations = []
    for file_path in roots:
        source = file_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "qfluentwidgets":
                for alias in node.names:
                    if alias.name in FORBIDDEN_QFW_MODAL_SYMBOLS:
                        violations.append(f"{file_path}:{node.lineno} imports {alias.name}")
    assert not violations, f"Forbidden nested qfluentwidgets modal imports found: {violations}"


def test_confirm_dialog_is_top_level_and_cleans_override_cursor(qapp):
    parent_dlg = IsolatedFramelessDialog()
    confirm = ConfirmDialog(
        "Перезапись ручных полей",
        "Заменить данные?",
        parent=parent_dlg,
        yes_text="Заменить",
        cancel_text="Сохранить мои",
    )
    try:
        assert confirm.isWindow() is True
        assert confirm.windowModality() == Qt.WindowModality.ApplicationModal
        assert confirm.logical_parent() is parent_dlg
        assert confirm.yesButton.text() == "Заменить"
        assert confirm.cancelButton.text() == "Сохранить мои"

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        confirm.yesButton.click()
        assert confirm.result() == ConfirmDialog.DialogCode.Accepted
        assert QApplication.overrideCursor() is None
    finally:
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        confirm.close()
        parent_dlg.close()


def test_confirm_dialog_reject_returns_rejected(qapp):
    confirm = ConfirmDialog("Подтверждение", "Отменить?")
    try:
        confirm.cancelButton.click()
        assert confirm.result() == ConfirmDialog.DialogCode.Rejected
    finally:
        confirm.close()

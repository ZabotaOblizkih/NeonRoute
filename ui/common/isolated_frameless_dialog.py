"""
Isolated FramelessDialog base class for NeonRoute.
Prevents Windows 11 DWM / Mica owner-HWND coupling (GWLP_HWNDPARENT) with
FramelessMainWindow by initializing Qt with parent=None and ApplicationModal,
while preserving logical parent references for adaptive palette & centering.
"""

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qframelesswindow import FramelessDialog
from qfluentwidgets import FluentTitleBar, PrimaryPushButton, PushButton


class IsolatedFramelessDialog(FramelessDialog):
    """
    Базовый модальный диалог без Win32 owner-связи с главным окном.
    Хранит логического родителя в self._parent_ref (доступен через logical_parent()).
    """

    def __init__(self, parent: Optional[QWidget] = None):
        self._parent_ref = parent
        super().__init__(parent=None)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

    def logical_parent(self) -> Optional[QWidget]:
        """Возвращает логического родителя (обычно MainWindow), не привязанного на уровне Win32 HWND."""
        return getattr(self, "_parent_ref", None) or super().parent()

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_isolated_shown_once", False):
            self._isolated_shown_once = True
            ref = self.logical_parent()
            if ref is not None and hasattr(ref, "geometry"):
                try:
                    pg = ref.geometry()
                    x = pg.x() + (pg.width() - self.width()) // 2
                    y = pg.y() + (pg.height() - self.height()) // 2
                    self.move(max(20, x), max(20, y))
                    return
                except Exception:
                    pass
            screen = self.screen() or QApplication.primaryScreen()
            if screen:
                avail = screen.availableGeometry()
                geo = self.frameGeometry()
                geo.moveCenter(avail.center())
                self.move(geo.topLeft())

    def reject(self):
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        super().reject()

    def accept(self):
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        super().accept()


class ConfirmDialog(IsolatedFramelessDialog):
    """
    Унифицированный модальный диалог подтверждения на базе IsolatedFramelessDialog.
    Заменяет вложенный qfluentwidgets.MessageBox (MaskDialogBase) поверх модальных окон,
    исключая дедлоки фокуса/маски и сохраняя совместимость с yesButton / cancelButton.
    """

    def __init__(
        self,
        title: str,
        content: str,
        parent: Optional[QWidget] = None,
        yes_text: str = "Да",
        cancel_text: str = "Отмена",
        discard_text: Optional[str] = None,
    ):
        super().__init__(parent=parent)
        self.choice = "yes"
        self.setObjectName("ConfirmDialog")
        self.setWindowTitle(f"{title} — NeonRoute" if title else "Подтверждение — NeonRoute")
        self.setMinimumWidth(420)
        self.setMaximumWidth(560)

        title_bar = FluentTitleBar(self)
        title_bar.minBtn.hide()
        title_bar.maxBtn.hide()
        title_bar.setDoubleClickEnabled(False)
        self.setTitleBar(title_bar)
        self.titleBar.raise_()

        self.setStyleSheet("""
            QDialog#ConfirmDialog {
                background-color: #111827;
                border: 1px solid rgba(148, 163, 184, 0.25);
                border-radius: 12px;
            }
            QLabel#confirmTitleLabel {
                color: #F8FAFC;
                font-size: 16px;
                font-weight: 700;
            }
            QLabel#confirmContentLabel {
                color: #CBD5E1;
                font-size: 13px;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 52, 24, 22)
        layout.setSpacing(12)

        self.titleLabel = QLabel(title, self)
        self.titleLabel.setObjectName("confirmTitleLabel")
        self.titleLabel.setWordWrap(True)
        layout.addWidget(self.titleLabel)

        self.contentLabel = QLabel(content, self)
        self.contentLabel.setObjectName("confirmContentLabel")
        self.contentLabel.setWordWrap(True)
        self.contentLabel.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.contentLabel)

        layout.addSpacing(8)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)

        self.yesButton = PrimaryPushButton(yes_text, self)
        self.yesButton.setMinimumWidth(110)
        self.yesButton.setDefault(True)
        self.yesButton.clicked.connect(lambda: self._finish_with_choice("yes"))

        self.cancelButton = PushButton(cancel_text, self)
        self.cancelButton.setMinimumWidth(110)
        self.cancelButton.clicked.connect(lambda: self._finish_with_choice("cancel"))

        btn_row.addWidget(self.yesButton)
        self.discardButton = None
        if discard_text:
            self.discardButton = PushButton(discard_text, self)
            self.discardButton.setMinimumWidth(110)
            self.discardButton.clicked.connect(lambda: self._finish_with_choice("discard"))
            btn_row.addWidget(self.discardButton)
        btn_row.addWidget(self.cancelButton)
        layout.addLayout(btn_row)

        self.adjustSize()

    def _finish_with_choice(self, choice: str) -> None:
        self.choice = choice
        if choice == "cancel":
            self.reject()
        else:
            self.accept()

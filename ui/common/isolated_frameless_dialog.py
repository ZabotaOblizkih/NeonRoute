"""
Isolated FramelessDialog base class for NeonRoute.
Prevents Windows 11 DWM / Mica owner-HWND coupling (GWLP_HWNDPARENT) with
FramelessMainWindow by initializing Qt with parent=None and ApplicationModal,
while preserving logical parent references for adaptive palette & centering.
"""

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QWidget
from qframelesswindow import FramelessDialog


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

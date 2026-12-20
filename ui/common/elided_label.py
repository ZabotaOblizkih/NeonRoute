"""Plain-text Fluent labels that elide long content instead of expanding."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import QSizePolicy
from qfluentwidgets import BodyLabel, CaptionLabel, StrongBodyLabel


class _ElidedLabelMixin:
    """Elide a QLabel's full text to the currently available width."""

    def _init_elision(self) -> None:
        self._elided_full_text = ""
        self._elision_ready = True
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)

    def setText(self, text):  # noqa: N802 (Qt API)
        full = str(text or "")
        changed = full != getattr(self, "_elided_full_text", None)
        self._elided_full_text = full
        if not getattr(self, "_elision_ready", False):
            super().setText(full)
            return
        if changed:
            self.updateGeometry()
        self._apply_elision()

    def full_text(self) -> str:
        return self._elided_full_text

    def sizeHint(self):  # noqa: N802 (Qt API)
        hint = super().sizeHint()
        full = getattr(self, "_elided_full_text", "")
        if full:
            fm = self.fontMetrics()
            m = self.contentsMargins()
            w = fm.horizontalAdvance(full) + m.left() + m.right() + 2
            hint.setWidth(max(hint.width(), w))
        return hint

    def _apply_elision(self) -> None:
        if not getattr(self, "_elision_ready", False):
            return
        width = self.contentsRect().width()
        if width <= 0:
            super().setText(self._elided_full_text)
            return
        text = self.fontMetrics().elidedText(
            self._elided_full_text,
            Qt.TextElideMode.ElideRight,
            max(0, width - 2),
        )
        super().setText(text)

    def resizeEvent(self, event):  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._apply_elision()

    def changeEvent(self, event):  # noqa: N802 (Qt API)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._apply_elision()
        super().changeEvent(event)


class ElidedStrongBodyLabel(_ElidedLabelMixin, StrongBodyLabel):
    def __init__(self, text: str = "", parent=None):
        StrongBodyLabel.__init__(self, parent)
        self._init_elision()
        self.setText(text)


class ElidedCaptionLabel(_ElidedLabelMixin, CaptionLabel):
    def __init__(self, text: str = "", parent=None):
        CaptionLabel.__init__(self, parent)
        self._init_elision()
        self.setText(text)


class ElidedBodyLabel(_ElidedLabelMixin, BodyLabel):
    def __init__(self, text: str = "", parent=None):
        BodyLabel.__init__(self, parent)
        self._init_elision()
        self.setText(text)


__all__ = [
    "ElidedBodyLabel",
    "ElidedCaptionLabel",
    "ElidedStrongBodyLabel",
]

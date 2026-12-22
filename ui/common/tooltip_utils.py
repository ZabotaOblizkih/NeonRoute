"""
ui/common/tooltip_utils.py
==========================
Общие Fluent-подсказки для интерактивных элементов интерфейса.

Используют штатное оформление QFluentWidgets, переносят длинный текст
и не добавляют тень, сохраняя единый вид в статус-баре и диалогах.
"""

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget
from qfluentwidgets import ToolTip, ToolTipFilter


class StatusToolTip(ToolTip):
    """Fluent-подсказка с переносом текста и без тени."""

    MAX_TEXT_WIDTH = 360

    def __init__(self, text: str = "", parent: Optional[QWidget] = None):
        super().__init__(text, parent)
        if getattr(self, "container", None) is not None:
            self.container.setGraphicsEffect(None)
        self.label.setWordWrap(True)
        self.label.setMaximumWidth(self.MAX_TEXT_WIDTH)
        self.label.setTextFormat(Qt.TextFormat.PlainText)


class StatusToolTipFilter(ToolTipFilter):
    """Общий Fluent-механизм подсказок для интерактивных элементов."""

    def _createToolTip(self):  # noqa: N802
        return StatusToolTip(self.parent().toolTip(), self.parent().window())

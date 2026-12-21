"""Компактная Fluent-панель «Дела» для канонического снимка DSH todo/write."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from PyQt6 import sip
from PyQt6.QtCore import QAbstractAnimation, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    FluentIcon as FIF,
    IconWidget,
    IndeterminateProgressRing,
    ProgressBar,
    SimpleCardWidget,
    TransparentToolButton,
    isDarkTheme,
)

from ui.common.tool_icons import get_tool_icon, get_tool_qicon


_ALLOWED_STATUSES = frozenset({"pending", "in_progress", "completed"})
_SCROLL_MAX_HEIGHT = 260


def _theme_colors() -> Dict[str, QColor]:
    """Спокойные цвета из палитры заголовка/спойлеров EngineerTaskCardWidget."""
    if isDarkTheme():
        return {
            "title": QColor(242, 242, 242),
            "muted": QColor(165, 165, 165),
            "completed": QColor(145, 205, 160),
            "ring": QColor(170, 170, 170),
            "dot": QColor(150, 150, 150),
        }
    return {
        "title": QColor(36, 36, 36),
        "muted": QColor(95, 95, 95),
        "completed": QColor(35, 95, 55),
        "ring": QColor(100, 100, 100),
        "dot": QColor(125, 125, 125),
    }


def _format_counts(todos: List[Dict[str, str]]) -> str:
    counts = {"in_progress": 0, "pending": 0, "completed": 0}
    for item in todos:
        status = item.get("status")
        if status in counts:
            counts[status] += 1
    parts: List[str] = []
    if counts["in_progress"]:
        parts.append(f"{counts['in_progress']} в процессе")
    if counts["pending"]:
        parts.append(f"{counts['pending']} в ожидании")
    if counts["completed"]:
        parts.append(f"{counts['completed']} выполнено")
    return " · ".join(parts)


class _DshTodoHeader(QWidget):
    clicked = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("DshTodoHeader")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 6, 6)
        layout.setSpacing(8)

        self.icon = IconWidget(FIF.CHECKBOX, self)
        self.icon.setFixedSize(16, 16)
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self.title = QLabel("Дела", self)
        self.title.setObjectName("DshTodoTitle")
        layout.addWidget(self.title, 0, Qt.AlignmentFlag.AlignVCenter)

        self.counts = QLabel("", self)
        self.counts.setObjectName("DshTodoCounts")
        layout.addWidget(self.counts, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)

        self.chevron = TransparentToolButton(self)
        self.chevron.setObjectName("DshTodoChevron")
        self.chevron.setFixedSize(24, 24)
        self.chevron.setIconSize(self.chevron.size())
        self.chevron.clicked.connect(self.clicked.emit)
        layout.addWidget(self.chevron, 0, Qt.AlignmentFlag.AlignVCenter)

        colors = _theme_colors()
        self.title.setStyleSheet(
            f"color: rgba({colors['title'].red()}, {colors['title'].green()}, "
            f"{colors['title'].blue()}, 255); background: transparent; font-weight: 600;"
        )
        self.counts.setStyleSheet(
            f"color: rgba({colors['muted'].red()}, {colors['muted'].green()}, "
            f"{colors['muted'].blue()}, 220); background: transparent;"
        )

    def set_counts(self, text: str) -> None:
        self.counts.setText(text)
        self.counts.setVisible(bool(text))

    def set_expanded(self, expanded: bool) -> None:
        self.chevron.setIcon(
            get_tool_qicon("CHEVRON_DOWN_MED" if expanded else "CHEVRON_RIGHT", alpha=160)
        )
        self.chevron.setToolTip("Свернуть список дел" if expanded else "Раскрыть список дел")

    def mousePressEvent(self, event):  # noqa: N802 (Qt API)
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class DshTodoPanel(QWidget):
    """Свёрнутая пилюля/раскрытая карточка последнего снимка todo/write."""

    toggled = pyqtSignal(bool)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("DshTodoPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setStyleSheet("QWidget#DshTodoPanel { background: transparent; border: none; }")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._owner_session_id: Optional[str] = None
        self._todos: List[Dict[str, str]] = []
        self._activity_active = False
        self._expanded = False
        self._active_rings: List[IndeterminateProgressRing] = []

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._card = SimpleCardWidget(self)
        self._card.setObjectName("DshTodoCard")
        self._card.setBorderRadius(14)
        self._card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        outer.addWidget(self._card, 0, Qt.AlignmentFlag.AlignLeft)
        outer.addStretch(1)

        self._card_layout = QVBoxLayout(self._card)
        self._card_layout.setContentsMargins(0, 0, 0, 0)
        self._card_layout.setSpacing(0)
        self._header = _DshTodoHeader(self._card)
        self._header.clicked.connect(self.toggle_expanded)
        self._card_layout.addWidget(self._header)

        # Детерминированный прогресс по каноническому todo/write:
        # completed / total. Никакого бесконечного indeterminate-цикла.
        self._progress_bar = ProgressBar(self._card, useAni=False)
        self._progress_bar.setObjectName("DshTodoProgressBar")
        self._progress_bar.setFixedHeight(3)
        self._progress_bar.setTextVisible(False)
        self._progress_bar.setRange(0, 1)
        self._progress_bar.setVal(0.0)
        self._progress_bar.setCustomBarColor(
            QColor("#5C82A8"),
            QColor("#789DC2"),
        )
        self._progress_bar.setCustomBackgroundColor(
            QColor("#DCE5EE"),
            QColor(120, 157, 194, 58),
        )
        self._progress_bar.setVisible(False)
        self._card_layout.addWidget(self._progress_bar)

        self._scroll = QScrollArea(self._card)
        self._scroll.setObjectName("DshTodoScroll")
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setMaximumHeight(_SCROLL_MAX_HEIGHT)
        self._scroll.viewport().setStyleSheet("background: transparent; border: none;")
        self._scroll.setStyleSheet("QScrollArea#DshTodoScroll { background: transparent; border: none; }")
        self._scroll.setVisible(False)
        self._card_layout.addWidget(self._scroll)

        self._rows_container = QWidget(self._scroll)
        self._rows_container.setObjectName("DshTodoRows")
        self._rows_container.setStyleSheet("background: transparent; border: none;")
        self._rows_layout = QVBoxLayout(self._rows_container)
        self._rows_layout.setContentsMargins(8, 2, 8, 8)
        self._rows_layout.setSpacing(4)
        self._scroll.setWidget(self._rows_container)

        self.destroyed.connect(self.stop_animations)
        self.hide()

    @property
    def todos(self) -> List[Dict[str, str]]:
        return [dict(item) for item in self._todos]

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    @property
    def is_activity_active(self) -> bool:
        return self._activity_active

    @property
    def progress_value(self) -> int:
        return int(round(float(self._progress_bar.val)))

    @property
    def progress_total(self) -> int:
        return int(self._progress_bar.maximum())

    def set_snapshot(
        self,
        snapshot: Optional[Mapping[str, Any]],
        *,
        active: bool = False,
    ) -> None:
        """Показать снимок целиком; None/[] скрывают панель и останавливают анимации."""
        snapshot_data = snapshot if isinstance(snapshot, Mapping) else {}
        owner = str(snapshot_data.get("owner_session_id") or "").strip() or None
        if owner != self._owner_session_id:
            self._expanded = False
            self._owner_session_id = owner
        raw = snapshot_data.get("todos") if isinstance(snapshot, Mapping) else []
        todos: List[Dict[str, str]] = []
        if isinstance(raw, list):
            for item in raw[:100]:
                if not isinstance(item, Mapping):
                    continue
                content = item.get("content")
                status = item.get("status")
                if not isinstance(content, str) or not content.strip():
                    continue
                if status not in _ALLOWED_STATUSES:
                    continue
                todos.append({"content": content.strip(), "status": str(status)})

        self._stop_active_rings()
        self._todos = todos
        self._activity_active = bool(active) and bool(todos)
        self._header.set_counts(_format_counts(todos))
        self._rebuild_rows()
        if not todos:
            self._expanded = False
            self._progress_bar.setRange(0, 1)
            self._progress_bar.setVal(0.0)
            self._progress_bar.hide()
            self._scroll.hide()
            self.hide()
            return
        completed = sum(1 for item in todos if item.get("status") == "completed")
        self._progress_bar.setRange(0, len(todos))
        self._progress_bar.setVal(float(completed))
        self._progress_bar.show()
        self._apply_expanded_state()
        self.show()
        self._start_visible_rings()

    def toggle_expanded(self) -> None:
        if not self._todos:
            return
        self._expanded = not self._expanded
        self._apply_expanded_state()
        self.toggled.emit(self._expanded)

    def _apply_expanded_state(self) -> None:
        if self._expanded:
            self._card.setBorderRadius(8)
            self._card.setMinimumWidth(340)
            self._header.set_expanded(True)
            self._scroll.setFixedHeight(
                min(_SCROLL_MAX_HEIGHT, max(36, len(self._todos) * 30 + 12))
            )
            self._scroll.setMaximumHeight(_SCROLL_MAX_HEIGHT)
            self._scroll.setVisible(True)
            self._start_visible_rings()
        else:
            self._stop_active_rings()
            self._card.setBorderRadius(14)
            self._card.setMinimumWidth(0)
            self._header.set_expanded(False)
            self._scroll.hide()

    def _make_in_progress_indicator(self, parent: QWidget) -> QWidget:
        host = QWidget(parent)
        host.setObjectName("DshTodoStatus")
        host.setFixedSize(14, 14)
        host.setStyleSheet("background: transparent; border: none;")
        layout = QHBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        colors = _theme_colors()
        ring = IndeterminateProgressRing(host, start=False)
        ring.setFixedSize(14, 14)
        ring.setStrokeWidth(2)
        ring.setCustomBarColor(colors["ring"], colors["ring"])
        layout.addWidget(ring)
        self._active_rings.append(ring)
        return host

    def _make_static_icon(self, icon_key: str, color: QColor, tooltip: str = "") -> IconWidget:
        icon = IconWidget(FIF.INFO, self._rows_container)
        icon.setFixedSize(14, 14)
        icon.setIcon(get_tool_icon(icon_key).icon(color=color))
        if tooltip:
            icon.setToolTip(tooltip)
        return icon

    def _make_pending_dot(self) -> QLabel:
        colors = _theme_colors()
        dot = QLabel("•", self._rows_container)
        dot.setObjectName("DshTodoPendingDot")
        dot.setFixedSize(14, 14)
        dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dot.setStyleSheet(
            f"color: rgba({colors['dot'].red()}, {colors['dot'].green()}, "
            f"{colors['dot'].blue()}, 210); background: transparent;"
        )
        return dot

    def _rebuild_rows(self) -> None:
        self._stop_active_rings()
        self._active_rings = []
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        colors = _theme_colors()
        for todo in self._todos:
            status = todo["status"]
            row = QWidget(self._rows_container)
            row.setObjectName("DshTodoRow")
            row.setStyleSheet("QWidget#DshTodoRow { background: transparent; border: none; }")
            row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 1, 0, 1)
            layout.setSpacing(7)
            layout.setAlignment(Qt.AlignmentFlag.AlignTop)

            if status == "in_progress" and self._activity_active:
                layout.addWidget(self._make_in_progress_indicator(row), 0, Qt.AlignmentFlag.AlignTop)
            elif status == "in_progress":
                layout.addWidget(
                    self._make_static_icon("PAUSE", colors["muted"], "Ход остановлен"),
                    0,
                    Qt.AlignmentFlag.AlignTop,
                )
            elif status == "completed":
                layout.addWidget(
                    self._make_static_icon("ACCEPT", colors["completed"], "Выполнено"),
                    0,
                    Qt.AlignmentFlag.AlignTop,
                )
            else:
                layout.addWidget(self._make_pending_dot(), 0, Qt.AlignmentFlag.AlignTop)

            label = QLabel(todo["content"], row)
            label.setObjectName("DshTodoContent")
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            color = colors["muted"] if status == "completed" else colors["title"]
            label.setStyleSheet(
                f"color: rgba({color.red()}, {color.green()}, {color.blue()}, 235); "
                "background: transparent; border: none;"
            )
            layout.addWidget(label, 1)
            self._rows_layout.addWidget(row)
        self._rows_layout.addStretch(1)

    def _start_visible_rings(self) -> None:
        if not self._activity_active or not self._expanded or not self.isVisible():
            return
        for ring in list(self._active_rings):
            try:
                if not sip.isdeleted(ring) and not ring.isVisible():
                    ring.show()
                if (
                    not sip.isdeleted(ring)
                    and ring.aniGroup.state() != QAbstractAnimation.State.Running
                ):
                    ring.start()
            except (RuntimeError, AttributeError):
                continue

    def _stop_active_rings(self) -> None:
        rings = list(getattr(self, "_active_rings", []) or [])
        for ring in rings:
            try:
                if not sip.isdeleted(ring):
                    ring.stop()
            except (RuntimeError, AttributeError):
                pass

    def stop_animations(self) -> None:
        """Явная остановка всех спиннеров (терминальные состояния/cleanup)."""
        self._stop_active_rings()

    def cleanup(self) -> None:
        self.stop_animations()
        self._active_rings = []
        self._todos = []
        self._activity_active = False
        self._progress_bar.setRange(0, 1)
        self._progress_bar.setVal(0.0)
        self._progress_bar.hide()
        self.hide()

    def showEvent(self, event):  # noqa: N802 (Qt API)
        super().showEvent(event)
        self._start_visible_rings()

    def hideEvent(self, event):  # noqa: N802 (Qt API)
        self._stop_active_rings()
        super().hideEvent(event)

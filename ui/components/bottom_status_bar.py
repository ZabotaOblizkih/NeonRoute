"""
NeonRoute BottomStatusBar (QWidget).

Replaces the native QStatusBar permanent/message layout with an explicit,
responsive row:

    [compact RAM/VRAM chip] [Session] [Cache] [Context ring] [stretch] [services]

The three metric pills are clickable and lazily create Fluent Flyout popovers.
Hardware and service data come from service-layer stores, never from NVML or
QVariant polling in widgets.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional, Tuple

from PyQt6.QtCore import QAbstractAnimation, QEvent, QPoint, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    DotInfoBadge,
    FluentIcon as FIF,
    Flyout,
    FlyoutAnimationType,
    FlyoutViewBase,
    IndeterminateProgressRing,
    InfoLevel,
    PillPushButton,
    ProgressBar,
    StrongBodyLabel,
    ToolTipPosition,
    TransparentToolButton,
    isDarkTheme,
)
from qfluentwidgets.components.widgets.flyout import PullUpFlyoutAnimationManager

from services.service_state import ServiceStateStore
from services.telemetry import (
    CacheState,
    ContextSnapshot,
    HardwareSnapshot,
    ServiceStateSnapshot,
    TelemetrySnapshot,
    context_usage_segments,
    model_ids_match,
)
from services.telemetry_store import TelemetryStore
from ui.common.tool_icons import get_tool_icon, get_tool_qicon
from ui.common.tooltip_utils import StatusToolTip, StatusToolTipFilter

logger = logging.getLogger("NeonRoute.BottomStatusBar")


_COLOR_OK = "#10B981"
_COLOR_WARN = "#F59E0B"
_COLOR_BAD = "#EF4444"
_COLOR_RAM = "#38BDF8"
_TOGGLE_REOPEN_GUARD_SECONDS = 0.25
_ACTION_EMOJI_RE = re.compile(
    r"^[\s\u2190-\u2BFF\u2600-\u27BF\uFE0F\u200D\U0001F000-\U0001FAFF]+"
)
_CSS_COLOR_RE = re.compile(r"(?<![a-zA-Z-])color\s*:\s*(#[0-9a-fA-F]{3,8})")
_ACTION_ICON_SIZE = QSize(10, 10)
# QFluent paints the leading icon from x=12; 28px left padding reserves
# 12px origin + 10px icon + 6px icon/text gap.
_ICON_PADDING_QSS = """
QPushButton[hasIcon=true], PillPushButton[hasIcon=true] {
    padding: 4px 10px 4px 28px;
}
QPushButton[hasIcon=false], PillPushButton[hasIcon=false] {
    padding: 4px 10px;
}
"""

_METRIC_PILL_QSS = """
PillPushButton {
    background-color: transparent;
    border: none;
    border-radius: 12px;
    padding: 3px 9px;
    color: #CBD5E1;
    font-size: 11px;
    font-weight: 600;
}
PillPushButton:hover {
    background-color: rgba(255, 255, 255, 0.08);
    border: none;
    color: #E2E8F0;
}
PillPushButton:checked {
    background-color: rgba(255, 255, 255, 0.14);
    border: none;
    color: #F8FAFC;
}
PillPushButton:checked:hover {
    background-color: rgba(255, 255, 255, 0.18);
    border: none;
}
PillPushButton:pressed {
    background-color: rgba(255, 255, 255, 0.18);
    border: none;
    color: #E2E8F0;
    padding-top: 4px;
    padding-bottom: 2px;
}
"""


class MetricPillButton(PillPushButton):
    """Flat metric pill with an optional leading ring gauge.

    The payload drives structured ring data (percent + visibility), so the
    widget never parses display strings.  The class keeps the checkable
    behaviour and Flyout integration of ``PillPushButton`` while painting a
    compact Fluent-style flat pill with a thin anti-aliased ring.
    """

    _PAD_X = 9
    _RING_SIZE = 14
    _RING_WIDTH = 2.0
    _RING_GAP = 4
    _ring_visible = False
    _ring_percent: Optional[float] = None

    @staticmethod
    def _clamp_percent(value: Optional[float]) -> Optional[float]:
        if value is None:
            return None
        try:
            return max(0.0, min(100.0, float(value)))
        except (TypeError, ValueError):
            return None

    def set_metric_content(
        self,
        text: str,
        *,
        ring_percent: Optional[float] = None,
        ring_visible: bool = False,
    ) -> None:
        """Update display text and ring state without rebuilding the widget."""
        text = str(text or "")
        new_percent = self._clamp_percent(ring_percent)
        new_visible = bool(ring_visible)
        text_changed = self.text() != text
        visibility_changed = new_visible != self._ring_visible
        ring_changed = (
            new_percent != self._ring_percent or visibility_changed
        )
        if not text_changed and not ring_changed:
            return
        if text_changed:
            super().setText(text)
        self._ring_percent = new_percent
        self._ring_visible = new_visible
        if text_changed or visibility_changed:
            self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        text_width = self.fontMetrics().horizontalAdvance(self.text() or "")
        ring_width = (
            self._RING_SIZE + self._RING_GAP
            if self._ring_visible
            else 0
        )
        return QSize(
            max(0, int(self._PAD_X * 2 + ring_width + text_width)),
            26,
        )

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing,
            True,
        )
        rect = self.rect()
        radius = rect.height() / 2.0

        if not self.isEnabled():
            bg_color = QColor(255, 255, 255, 10)
        elif self.isChecked():
            bg_color = QColor(255, 255, 255, 36)
        elif getattr(self, "isPressed", False):
            bg_color = QColor(255, 255, 255, 28)
        elif getattr(self, "isHover", False):
            bg_color = QColor(255, 255, 255, 18)
        else:
            bg_color = QColor(0, 0, 0, 0)
        if bg_color.alpha() > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg_color)
            painter.drawRoundedRect(QRectF(rect), radius, radius)

        content_left = float(self._PAD_X)
        if self._ring_visible:
            ring_top = (rect.height() - self._RING_SIZE) / 2.0
            ring_rect = QRectF(content_left, ring_top, self._RING_SIZE, self._RING_SIZE)
            track_pen = QPen(QColor(148, 163, 184, 95), self._RING_WIDTH)
            track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(track_pen)
            painter.drawEllipse(ring_rect)

            percent = self._ring_percent
            if percent is not None and percent > 0.0:
                if percent >= 95.0:
                    active_color = QColor(_COLOR_BAD)
                elif percent >= 75.0:
                    active_color = QColor(_COLOR_WARN)
                else:
                    active_color = QColor("#E2E8F0")
                active_pen = QPen(active_color, self._RING_WIDTH)
                active_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(active_pen)
                if percent >= 100.0:
                    painter.drawEllipse(ring_rect)
                else:
                    span_angle = int(round(-360.0 * 16.0 * percent / 100.0))
                    painter.drawArc(ring_rect, 90 * 16, span_angle)
            content_left += self._RING_SIZE + self._RING_GAP

        if not self.isEnabled():
            text_color = QColor("#64748B")
        elif self.isChecked():
            text_color = QColor("#F8FAFC")
        elif getattr(self, "isHover", False):
            text_color = QColor("#E2E8F0")
        else:
            text_color = QColor("#CBD5E1")
        painter.setPen(text_color)
        painter.setFont(self.font())
        text_rect = QRectF(
            content_left,
            0.0,
            max(0.0, rect.width() - content_left - self._PAD_X),
            float(rect.height()),
        )
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text() or "",
        )


def _fmt_duration(ms: Optional[float]) -> str:
    if ms is None:
        return "—"
    try:
        value = max(0.0, float(ms))
    except (TypeError, ValueError):
        return "—"
    if value < 1000:
        return f"{value:.0f} мс"
    return f"{value / 1000.0:.2f} с"


def _fmt_tps(value: Optional[float]) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.1f} tok/s"
    except (TypeError, ValueError):
        return "—"


def _fmt_int(value: Optional[int]) -> str:
    if value is None:
        return "—"
    try:
        return f"{int(value):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def _fmt_k(value: Optional[int]) -> str:
    if value is None:
        return "—"
    try:
        n = int(value)
    except (TypeError, ValueError):
        return "—"
    if abs(n) >= 1000:
        return f"{n / 1000.0:.1f}K"
    return str(n)


def _fmt_cache_source(source: str) -> str:
    return {
        "server_usage": "данные сервера",
        "estimate": "оценка",
        "none": "нет данных",
        "pending": "ожидание ответа",
    }.get(str(source or "none"), str(source or "—"))


def _fmt_context_source(source: str) -> str:
    raw = str(source or "none")
    label = {
        "server_usage": "данные сервера",
        "estimate": "оценка",
        "none": "нет данных",
        "pending": "ожидание ответа",
    }.get(raw)
    return f"{label} ({raw})" if label else raw


def _fmt_limit_source(source: str) -> str:
    raw = str(source or "unknown")
    if raw == "unknown":
        return "неизвестно"
    label = {
        "chat_override": "переопределение чата",
        "cloud_api": "облачный API",
        "model_override": "ручной лимит модели",
        "mode_config": "конфиг режима",
        "model_default": "значение модели",
    }.get(raw)
    return f"{label} ({raw})" if label else "неизвестно"


def _metric_identity(
    cache: Optional[CacheState],
    context: Optional[ContextSnapshot],
) -> Dict[str, Any]:
    """Resolve visible model/backend identity without inventing missing fields.

    Cache telemetry is authoritative while it is present; a context-only
    snapshot is still useful after cache invalidation or before the first
    streaming chunk.  Mismatch provenance from either source is preserved.
    """
    cache_model = str(cache.model_id or "").strip() if cache is not None else ""
    context_model = str(context.model_id or "").strip() if context is not None else ""
    model_id = cache_model or context_model

    cache_backend = str(cache.backend_kind or "").strip() if cache is not None else ""
    context_backend = str(context.backend_kind or "").strip() if context is not None else ""
    backend_kind = (
        cache_backend
        if cache_backend and cache_backend != "unknown"
        else context_backend
    )
    if not backend_kind:
        backend_kind = "unknown"

    requested_model_id = (
        str(cache.requested_model_id or "") if cache is not None else ""
    )
    if not requested_model_id and context is not None:
        requested_model_id = str(context.requested_model_id or "")
    server_model_id = (
        str(cache.server_model_id or "") if cache is not None else ""
    )
    if not server_model_id and context is not None:
        server_model_id = str(context.server_model_id or "")

    model_mismatch = bool(
        (cache is not None and cache.model_mismatch)
        or (context is not None and context.model_mismatch)
    )
    if (
        not model_mismatch
        and requested_model_id
        and server_model_id
        and not model_ids_match(server_model_id, requested_model_id)
    ):
        model_mismatch = True
    if (
        not model_mismatch
        and server_model_id
        and model_id
        and not model_ids_match(server_model_id, model_id)
    ):
        model_mismatch = True
        if not requested_model_id:
            requested_model_id = model_id

    return {
        "model_id": model_id,
        "backend_kind": backend_kind,
        "requested_model_id": requested_model_id,
        "server_model_id": server_model_id,
        "model_mismatch": model_mismatch,
    }


class HardwareChip(QFrame):
    """Компактный чип RAM/VRAM; обновляется только из HardwareSnapshot."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("HardwareChip")
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            "QFrame#HardwareChip { background-color: transparent;"
            " border: none; border-radius: 0px; }"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 2, 9, 2)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.lbl_vram = QLabel("VRAM —", self)
        self.bar_vram = ProgressBar(self)
        self.bar_vram.setFixedSize(38, 4)
        self.bar_vram.setRange(0, 100)
        self.bar_vram.setValue(0)

        self.lbl_ram = QLabel("RAM —", self)
        self.bar_ram = ProgressBar(self)
        self.bar_ram.setFixedSize(32, 4)
        self.bar_ram.setRange(0, 100)
        self.bar_ram.setValue(0)

        for label in (self.lbl_vram, self.lbl_ram):
            label.setStyleSheet("font-size: 10px; font-weight: 600; color: #CBD5E1;")
        layout.addWidget(self.lbl_vram)
        layout.addWidget(self.bar_vram)
        layout.addWidget(self.lbl_ram)
        layout.addWidget(self.bar_ram)
        self.setToolTip("Ресурсы: ожидание телеметрии SystemMonitor")
        self.installEventFilter(StatusToolTipFilter(self, showDelay=250, position=ToolTipPosition.TOP))

    def apply_snapshot(self, hw: HardwareSnapshot) -> None:
        if hw.vram_total_mb <= 0:
            self.lbl_vram.setText("VRAM —")
            self.bar_vram.setValue(0)
            self.bar_vram.setCustomBarColor("#64748B", "#64748B")
        else:
            self.lbl_vram.setText(f"VRAM {hw.vram_percent:.0f}%")
            self.bar_vram.setValue(max(0, min(100, int(round(hw.vram_percent)))))
            color = {"warning": _COLOR_WARN, "critical": _COLOR_BAD}.get(hw.severity, _COLOR_OK)
            self.bar_vram.setCustomBarColor(color, color)
            self.lbl_vram.setStyleSheet(
                f"font-size: 10px; font-weight: 600; color: {color};"
            )

        if hw.ram_total_gb <= 0:
            self.lbl_ram.setText("RAM —")
            self.bar_ram.setValue(0)
        else:
            self.lbl_ram.setText(f"RAM {hw.ram_percent:.0f}%")
            self.bar_ram.setValue(max(0, min(100, int(round(hw.ram_percent)))))
            self.bar_ram.setCustomBarColor(_COLOR_RAM, _COLOR_RAM)

        temp = f" • {hw.gpu_temp_c}°C" if hw.gpu_temp_c is not None else ""
        vram_tip = (
            f"VRAM: {hw.vram_used_mb} / {hw.vram_total_mb} MB ({hw.vram_percent:.1f}%)"
            f"{temp} | Свободно: {hw.free_vram_mb} MB"
            if hw.vram_total_mb > 0
            else "VRAM: данные ещё не получены"
        )
        ram_tip = (
            f"RAM: {hw.ram_used_gb:.1f} / {hw.ram_total_gb:.1f} GB ({hw.ram_percent:.1f}%)"
            if hw.ram_total_gb > 0
            else "RAM: данные ещё не получены"
        )
        self.setToolTip(f"{vram_tip}\n{ram_tip}")


class AdaptiveActionButton(PillPushButton):
    """Кнопка запуска/остановки сервиса с адаптивным icon-only представлением."""

    full_text_changed = pyqtSignal(str)

    def __init__(self, text: str, parent=None):
        super().__init__(parent=parent)
        self._full_text = ""
        self._compact = False
        self._icon_color = ""
        self.setCheckable(False)
        self.setFixedHeight(24)
        self.setText(text)

    def setText(self, text: str):  # noqa: N802 (Qt API)
        full = _ACTION_EMOJI_RE.sub("", str(text or ""))
        self._full_text = full
        self._apply_action_icon(full)
        super().setText(self._compact_display(full) if self._compact else full)
        self._refresh_size_from_hint()
        self.full_text_changed.emit(full)

    def full_text(self) -> str:
        return self._full_text

    def setStyleSheet(self, styleSheet: str):  # noqa: N802 (Qt API)
        base = str(styleSheet or "")
        match = _CSS_COLOR_RE.search(base)
        if match and hasattr(self, "_icon_color"):
            self._icon_color = match.group(1)
        if hasattr(self, "_full_text"):
            self._apply_action_icon(self._full_text)
            base = f"{base}\n{_ICON_PADDING_QSS}"
        super().setStyleSheet(base)
        if hasattr(self, "_full_text"):
            self._refresh_size_from_hint()

    def set_compact(self, compact: bool) -> None:
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        self._apply_action_icon(self._full_text)
        super().setText(self._compact_display(self._full_text) if compact else self._full_text)
        self._refresh_size_from_hint()

    def _uses_icon_only_compact(self) -> bool:
        if not getattr(self, "_compact", False):
            return False
        return bool(self._action_icon_key(getattr(self, "_full_text", "")))

    def sizeHint(self):  # noqa: N802 (Qt API)
        if self._uses_icon_only_compact():
            return QSize(max(_ACTION_ICON_SIZE.width(), self.iconSize().width()) + 24, 24)
        return super().sizeHint()

    def minimumSizeHint(self):  # noqa: N802 (Qt API)
        if self._uses_icon_only_compact():
            return self.sizeHint()
        return super().minimumSizeHint()

    def _refresh_size_from_hint(self) -> None:
        self.setMinimumWidth(0)
        self.ensurePolished()
        self.setMinimumWidth(self.sizeHint().width())
        self.updateGeometry()

    @staticmethod
    def _action_icon_key(text: str) -> str:
        if "Cloud Art" in text:
            return "CLOUD"
        if "Останов" in text or "Стоп" in text:
            return "PAUSE"
        if "Запустить" in text or "Старт" in text:
            return "PLAY"
        if "Запуск" in text:
            return "SYNC"
        return ""

    def _apply_action_icon(self, text: str) -> None:
        icon_key = self._action_icon_key(text)
        if icon_key:
            color = QColor(self._icon_color) if getattr(self, "_icon_color", "") else QColor()
            if color.isValid():
                self.setIcon(get_tool_icon(icon_key).icon(color=color))
            else:
                self.setIcon(get_tool_qicon(icon_key, alpha=175))
            self.setIconSize(_ACTION_ICON_SIZE)
        else:
            self.setIcon(QIcon())

    def _compact_display(self, text: str) -> str:
        if self._action_icon_key(text):
            return ""
        return (text or "")[:1]


class ServiceStatusBadge(QWidget):
    """LED-капсула сервиса. Источник состояния — ServiceStateStore/BottomStatusBar."""

    label_changed = pyqtSignal()

    def __init__(self, name: str, port: int, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.name = name
        self.port = port
        self.is_online = False
        self._compact = False
        self._message = ""
        self.setFixedHeight(24)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._setup_ui()

    def _setup_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 10, 2)
        layout.setSpacing(6)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self._layout = layout

        self.dot = DotInfoBadge(self)
        self.dot.setFixedSize(6, 6)
        self.dot.setLevel(InfoLevel.ERROR)
        self.dot.setCustomBackgroundColor(_COLOR_BAD, _COLOR_BAD)
        self.dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.dot)

        self.label = QLabel(f"{self.name} ({self.port})", self)
        self.label.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 500;")
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.label)

        self.setStyleSheet("""
            ServiceStatusBadge {
                background-color: transparent;
                border: none;
                border-radius: 12px;
            }
            ServiceStatusBadge:hover {
                background-color: rgba(56, 189, 248, 0.12);
                border: none;
            }
        """)
        self.setToolTip(f"{self.name} ({self.port}) — Офлайн: Сервис недоступен")
        self.installEventFilter(StatusToolTipFilter(self, showDelay=250, position=ToolTipPosition.TOP))

    def set_status(self, online: bool, message: str = ""):
        self.is_online = bool(online)
        self._message = str(message or "")
        if online:
            self.dot.setLevel(InfoLevel.SUCCESS)
            self.dot.setCustomBackgroundColor(_COLOR_OK, _COLOR_OK)
            self.label.setStyleSheet("color: #E2E8F0; font-size: 11px; font-weight: 500;")
            self.setToolTip(f"{self.name} — Онлайн ({message or 'Готов к работе'})")
        else:
            self.dot.setLevel(InfoLevel.ERROR)
            self.dot.setCustomBackgroundColor(_COLOR_BAD, _COLOR_BAD)
            self.label.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 500;")
            self.setToolTip(f"{self.name} — Офлайн ({message or 'Сервис недоступен'})")

    def apply_state(self, state: ServiceStateSnapshot) -> None:
        self.is_online = bool(state.online)
        self._message = state.message
        text = state.label_text
        if self.label.text() != text:
            self.label.setText(text)
            self.label_changed.emit()
        self.set_status(state.online, state.message)

    def set_compact(self, compact: bool) -> None:
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        self.label.setVisible(not compact)
        self._layout.setContentsMargins(8, 2, 10 if not compact else 8, 2)

    def label_text(self) -> str:
        return self.label.text()


_METRIC_FLYOUT_QSS = """
#MetricFlyoutView,
#MetricFlyoutView QLabel,
#MetricFlyoutScroll,
#MetricFlyoutScroll QWidget,
#MetricFlyoutViewport,
#MetricFlyoutContent {
    background-color: transparent;
    background: transparent;
}
"""


class ElidedCaptionLabel(CaptionLabel):
    """CaptionLabel with width-aware elide and the full value in its tooltip."""

    def __init__(self, text: str = "", parent=None):
        # FluentLabelBase.__init__ is a singledispatchmethod: passing a str
        # would call ``self.__init__(parent)`` and recurse into this override.
        self._full_text = ""
        self._elide_mode = Qt.TextElideMode.ElideRight
        self._elide_ready = False
        super().__init__(parent)
        self.setObjectName("MetricSubtitleLabel")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self._elide_ready = True
        self.setFullText(text)

    @property
    def full_text(self) -> str:
        return self._full_text

    def setFullText(self, text: str) -> None:  # noqa: N802 (Qt API)
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._apply_elide()

    def _apply_elide(self) -> None:
        if not getattr(self, "_elide_ready", False):
            return
        if not self._full_text:
            super().setText("")
            return
        width = max(0, self.contentsRect().width() - 2)
        if width <= 0:
            super().setText(self._full_text)
            return
        super().setText(
            self.fontMetrics().elidedText(self._full_text, self._elide_mode, width)
        )

    def resizeEvent(self, event):  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._apply_elide()

    def changeEvent(self, event):  # noqa: N802 (Qt API)
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._apply_elide()


class MetricScrollArea(QScrollArea):
    """Scrollable metric body whose height is capped by the anchor screen."""

    _QWIDGETSIZE_MAX = 16777215

    def __init__(self, parent=None):
        super().__init__(parent)
        self._height_cap: Optional[int] = None
        self._emergency_scroll = False
        self.setObjectName("MetricFlyoutScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(0)
        viewport = self.viewport()
        if viewport is not None:
            viewport.setObjectName("MetricFlyoutViewport")

    def _content_width(self) -> int:
        width = self.viewport().width()
        if width > 0:
            return width
        return max(0, self.width() - 2 * self.frameWidth())

    def _content_height(self, viewport_width: int) -> int:
        content = self.widget()
        if content is None:
            return 0
        layout = content.layout()
        if viewport_width > 0 and layout is not None and layout.hasHeightForWidth():
            wrapped = layout.heightForWidth(viewport_width)
            if wrapped and wrapped > 0:
                return int(wrapped)
        return int(content.sizeHint().height())

    def _refresh_scroll_mode(self) -> None:
        """Show the scrollbar only when content exceeds the screen height cap."""
        content = self.widget()
        cap = self._height_cap
        emergency = False
        if content is not None and cap is not None:
            emergency = self._content_height(self._content_width()) > cap
        changed = emergency != self._emergency_scroll
        self._emergency_scroll = emergency
        desired = (
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if emergency
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if self.verticalScrollBarPolicy() != desired:
            self.setVerticalScrollBarPolicy(desired)
        if changed:
            self.updateGeometry()

    def refresh_scroll_mode(self) -> None:
        self._refresh_scroll_mode()

    def set_height_cap(self, height: Optional[int]) -> None:
        self._height_cap = None if height is None else max(0, int(height))
        self.setMaximumHeight(
            self._QWIDGETSIZE_MAX if self._height_cap is None else self._height_cap
        )
        self._refresh_scroll_mode()
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        content = self.widget()
        if content is None:
            return super().sizeHint()
        hint = content.sizeHint()
        viewport_width = self.viewport().width()
        if viewport_width > 0 and content.layout() is not None:
            if content.layout().hasHeightForWidth():
                wrapped = content.layout().heightForWidth(viewport_width)
                if wrapped and wrapped > 0:
                    hint.setHeight(wrapped)
        width = hint.width() + 2 * self.frameWidth()
        height = hint.height() + 2 * self.frameWidth()
        if self._height_cap is not None:
            height = min(height, self._height_cap)
            if self._emergency_scroll:
                width += self.verticalScrollBar().sizeHint().width()
        return QSize(width, height)

    def resizeEvent(self, event):  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._refresh_scroll_mode()


class ContextUsageBar(QWidget):
    """Multi-segment context usage bar with rounded clipping and live updates."""

    HEIGHT = 6
    _TOOLTIP_BASE = (
        "Доли системного промта и истории — оценка, нормализованы к "
        "«Использовано». Резерв ответа недоступен для промпта."
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ContextUsageBar")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._segments: List[Tuple[str, float]] = []
        self._overflow = False
        self.setVisible(False)

    def set_segments(self, segments: Any, overflow: bool = False) -> None:
        normalized: List[Tuple[str, float]] = []
        for segment in segments or []:
            try:
                key, ratio = segment
            except (TypeError, ValueError):
                continue
            try:
                value = max(0.0, float(ratio))
            except (TypeError, ValueError):
                continue
            if value > 0.0:
                normalized.append((str(key), value))
        self._segments = normalized
        self._overflow = bool(overflow)
        self._update_tooltip()
        if not normalized:
            self.hide()
            self.update()
            return
        self.show()
        self.updateGeometry()
        self.update()

    def clear(self) -> None:
        self._segments = []
        self._overflow = False
        self._update_tooltip()
        self.hide()
        self.updateGeometry()
        self.update()

    def has_segments(self) -> bool:
        return bool(self._segments)

    def _update_tooltip(self) -> None:
        text = self._TOOLTIP_BASE
        if self._overflow:
            text += " Превышен лимит контекста."
        self.setToolTip(text)
        self.setAccessibleDescription(text)

    def _colors(self) -> Dict[str, QColor]:
        if isDarkTheme():
            return {
                "system": QColor("#FCA5A5"),
                "history": QColor("#93C5FD"),
                "reserve": QColor(148, 163, 184, 128),
                "free": QColor("#6EE7B7"),
            }
        return {
            "system": QColor("#F87171"),
            "history": QColor("#60A5FA"),
            "reserve": QColor(100, 116, 139, 115),
            "free": QColor("#34D399"),
        }

    def _track_color(self) -> QColor:
        if isDarkTheme():
            return QColor(255, 255, 255, 22)
        return QColor(15, 23, 42, 24)

    @staticmethod
    def _pixel_widths(ratios: List[float], width: int) -> List[int]:
        if width <= 0 or not ratios:
            return []
        count = len(ratios)
        widths = [0] * count
        cumulative = 0.0
        previous = 0
        for index, ratio in enumerate(ratios):
            cumulative += max(0.0, float(ratio))
            if index == count - 1:
                edge = width
            else:
                edge = int(round(cumulative * width))
            edge = max(previous, min(width, edge))
            widths[index] = edge - previous
            previous = edge

        required = [1 if float(ratio) > 0.0 else 0 for ratio in ratios]
        if width < sum(required):
            return widths
        for index in range(count):
            while widths[index] < required[index]:
                deficit = required[index] - widths[index]
                donor = -1
                donor_spare = 0
                for candidate in range(count):
                    if candidate == index:
                        continue
                    spare = widths[candidate] - required[candidate]
                    if spare > donor_spare:
                        donor = candidate
                        donor_spare = spare
                if donor < 0:
                    break
                take = min(deficit, donor_spare)
                widths[index] += take
                widths[donor] -= take
        return widths

    def paintEvent(self, event):  # noqa: N802 (Qt API)
        if not self._segments or self.width() <= 0 or self.height() <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        radius = rect.height() / 2.0
        clip_path = QPainterPath()
        clip_path.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip_path)
        painter.fillRect(rect, self._track_color())

        colors = self._colors()
        ratios = [ratio for _key, ratio in self._segments]
        widths = self._pixel_widths(ratios, int(rect.width()))
        x = 0.0
        for (key, _ratio), segment_width in zip(self._segments, widths):
            if segment_width <= 0:
                continue
            painter.fillRect(
                QRectF(x, 0.0, float(segment_width), rect.height()),
                colors.get(key, self._track_color()),
            )
            x += float(segment_width)

    def changeEvent(self, event):  # noqa: N802 (Qt API)
        super().changeEvent(event)
        event_type = event.type()
        theme_event = getattr(QEvent.Type, "ThemeChange", None)
        palette_event = getattr(QEvent.Type, "PaletteChange", None)
        app_palette_event = getattr(QEvent.Type, "ApplicationPaletteChange", None)
        if event_type in {
            value
            for value in (theme_event, palette_event, app_palette_event)
            if value is not None
        }:
            self.update()


class MetricFlyoutView(FlyoutViewBase):
    """Fluent-карточка с заголовком, строками метрик и footer."""

    close_requested = pyqtSignal()

    def __init__(self, key: str, payload: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.key = key
        self._payload: Dict[str, Any] = {}
        self.setObjectName("MetricFlyoutView")
        self.setMinimumWidth(300)
        # No fixed 420 px cap: StatusFlyout applies a cap derived from the
        # anchor screen before showing, while wordWrap/elide keep content sane.
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(16, 12, 16, 12)
        self._root_layout.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(0)
        self.title_label = StrongBodyLabel("", self)
        self.title_label.setObjectName("MetricTitleLabel")
        self.title_label.setWordWrap(True)
        self.title_label.setStyleSheet(self._label_style("#E2E8F0", weight=600, size=14))
        header.addWidget(self.title_label, 1)
        # Keep the widget for compatibility, but do not add it to the layout:
        # the card is closed by Esc/outside click and must not reserve a slot.
        self.close_btn = TransparentToolButton(FIF.CLOSE, self)
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setToolTip("Закрыть (Esc)")
        self.close_btn.clicked.connect(self.close_requested.emit)
        self.close_btn.setVisible(False)
        self._root_layout.addLayout(header)

        self.context_usage_bar = ContextUsageBar(self)
        self._root_layout.addWidget(self.context_usage_bar)

        self.scroll_area = MetricScrollArea(self)
        self.body = QWidget(self.scroll_area)
        self.body.setObjectName("MetricFlyoutContent")
        self.body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(6)
        self._body_layout = body_layout

        self.subtitle_label = ElidedCaptionLabel("", self.body)
        self.subtitle_label.setStyleSheet(self._label_style("#94A3B8"))
        body_layout.addWidget(self.subtitle_label)

        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 4, 0, 4)
        self._grid.setHorizontalSpacing(18)
        self._grid.setVerticalSpacing(5)
        self._grid.setColumnStretch(1, 1)
        body_layout.addLayout(self._grid)

        self.footer_label = CaptionLabel("", self.body)
        self.footer_label.setObjectName("MetricFooterLabel")
        self.footer_label.setWordWrap(True)
        self.footer_label.setStyleSheet(self._label_style("#64748B"))
        body_layout.addWidget(self.footer_label)

        self.scroll_area.setWidget(self.body)
        self._root_layout.addWidget(self.scroll_area, 1)
        self.setStyleSheet(_METRIC_FLYOUT_QSS)
        self.set_payload(payload)

    @staticmethod
    def _label_style(
        color: str,
        *,
        weight: Optional[int] = None,
        size: Optional[int] = None,
    ) -> str:
        parts = [
            "background-color: transparent;",
            "background: transparent;",
            f"color: {color};",
        ]
        if weight is not None:
            parts.append(f"font-weight: {int(weight)};")
        if size is not None:
            parts.append(f"font-size: {int(size)}px;")
        return " ".join(parts)

    def set_payload(self, payload: Dict[str, Any]) -> None:
        self._payload = payload if isinstance(payload, dict) else {}
        self.title_label.setText(str(self._payload.get("title") or self.key))
        subtitle = str(self._payload.get("subtitle") or "")
        self.subtitle_label.setFullText(subtitle)
        self.subtitle_label.setVisible(bool(subtitle))
        footer = str(self._payload.get("footer") or "")
        self.footer_label.setText(footer)
        self.footer_label.setVisible(bool(footer))
        usage = self._payload.get("usage_segments")
        segments = usage.get("segments") if isinstance(usage, dict) else None
        if self.key == "context" and segments:
            self.context_usage_bar.set_segments(
                segments,
                overflow=bool(self._payload.get("usage_overflow")),
            )
        else:
            self.context_usage_bar.clear()

        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        rows = self._payload.get("rows") or []
        for row_idx, row in enumerate(rows):
            if isinstance(row, (list, tuple)) and len(row) >= 2:
                name, value = row[0], row[1]
            else:
                name, value = str(row), ""
            name_label = CaptionLabel(str(name), self.body)
            name_label.setObjectName("MetricRowKeyLabel")
            name_label.setWordWrap(True)
            name_label.setStyleSheet(self._label_style("#94A3B8"))
            value_label = BodyLabel(str(value), self.body)
            value_label.setObjectName("MetricRowValueLabel")
            value_label.setStyleSheet(self._label_style("#E2E8F0", weight=600))
            value_label.setWordWrap(True)
            self._grid.addWidget(name_label, row_idx, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self._grid.addWidget(value_label, row_idx, 1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        self.body.adjustSize()
        self.scroll_area.updateGeometry()
        self.scroll_area.refresh_scroll_mode()
        self.updateGeometry()
        self.adjustSize()

    def apply_available_size(
        self,
        max_width: Optional[int],
        max_height: Optional[int],
    ) -> None:
        """Caps width/height using the anchor screen's availableGeometry()."""
        if max_width is not None and max_width > 0:
            self.setMaximumWidth(int(max_width))
        if max_height is not None:
            total = max(0, int(max_height))
            margins = self._root_layout.contentsMargins()
            spacing = self._root_layout.spacing()
            header_height = self.title_label.sizeHint().height()
            bar_height = 0
            if not self.context_usage_bar.isHidden():
                bar_height = ContextUsageBar.HEIGHT + spacing
            body_cap = max(
                0,
                total
                - margins.top()
                - margins.bottom()
                - header_height
                - spacing
                - bar_height,
            )
            self.scroll_area.set_height_cap(body_cap)
            self.setMaximumHeight(total)
        else:
            self.scroll_area.set_height_cap(None)
            self.setMaximumHeight(16777215)
        self.updateGeometry()
        self.adjustSize()


class AnchorPullUpFlyoutAnimationManager(PullUpFlyoutAnimationManager):
    """PULL_UP с clamp по availableGeometry экрана якоря (а не экрана курсора)."""

    def __init__(self, flyout: Flyout, anchor: QWidget):
        super().__init__(flyout)
        self._anchor = anchor

    def _screen_rect(self):
        screen = None
        try:
            screen = self._anchor.screen()
        except Exception:
            screen = None
        if screen is None:
            try:
                screen = QApplication.screenAt(self._anchor.mapToGlobal(QPoint(0, 0)))
            except Exception:
                screen = None
        if screen is None:
            screen = QApplication.primaryScreen()
        return screen.availableGeometry() if screen is not None else None

    def _adjustPosition(self, pos: QPoint) -> QPoint:
        rect = self._screen_rect()
        if rect is None:
            return pos
        w = self.flyout.sizeHint().width() + 5
        h = self.flyout.sizeHint().height()
        x = max(rect.left(), min(pos.x(), rect.right() - w + 1))
        y = max(rect.top(), min(pos.y() - 4, rect.bottom() - h + 1))
        return QPoint(x, y)


class StatusFlyout(Flyout):
    """Flyout с явным закрытием по Esc и размещением над якорем."""

    def _anchor_screen_rect(self, anchor: QWidget):
        screen = None
        try:
            screen = anchor.screen()
        except Exception:
            screen = None
        if screen is None:
            try:
                screen = QApplication.screenAt(anchor.mapToGlobal(QPoint(0, 0)))
            except Exception:
                screen = None
        if screen is None:
            screen = QApplication.primaryScreen()
        return screen.availableGeometry() if screen is not None else None

    def _fit_view_to_anchor_screen(self, anchor: QWidget) -> None:
        rect = self._anchor_screen_rect(anchor)
        view = self.view
        if rect is None or not hasattr(view, "apply_available_size"):
            return
        margins = self.hBoxLayout.contentsMargins()
        anchor_top = anchor.mapToGlobal(QPoint(0, 0)).y()
        max_width = max(0, rect.width() - margins.left() - margins.right())
        max_height = max(
            0,
            anchor_top - rect.top() - margins.top() - margins.bottom() - 4,
        )
        view.apply_available_size(max_width, max_height)

    def _stop_animation(self) -> None:
        manager = getattr(self, "aniManager", None)
        ani_group = getattr(manager, "aniGroup", None) if manager is not None else None
        if ani_group is not None:
            try:
                ani_group.stop()
            except RuntimeError:
                pass

    def open_above(self, anchor: QWidget) -> None:
        self._closed_by_escape = False
        self._closed_emitted = False
        self._fit_view_to_anchor_screen(anchor)
        self.adjustSize()
        self.show()
        manager = AnchorPullUpFlyoutAnimationManager(self, anchor)
        self.aniManager = manager
        manager.exec(manager.position(anchor))

    def hideEvent(self, event):  # noqa: N802 (Qt API)
        self._stop_animation()
        super().hideEvent(event)
        if not getattr(self, "_closed_emitted", False):
            self._closed_emitted = True
            self.closed.emit()

    def closeEvent(self, event):  # noqa: N802 (Qt API)
        self._stop_animation()
        self._closed_emitted = True
        super().closeEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 (Qt API)
        if event.key() == Qt.Key.Key_Escape:
            self._closed_by_escape = True
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)


class StatusPopoverManager(QWidget):
    """Один активный ленивый поповер; закрывается по Esc/клику вне/геометрии окна."""

    closed = pyqtSignal()

    def __init__(self, bar: "BottomStatusBar"):
        # QWidget parent = bar's window is set lazily in open(); QObject is enough
        # for event filtering, but QWidget(QWidget) requires a valid parent.
        super().__init__(bar)
        self._bar = bar
        self._active_key: Optional[str] = None
        self._popup: Optional[StatusFlyout] = None
        self._view: Optional[MetricFlyoutView] = None
        self._target: Optional[QWidget] = None
        self._window_filter_installed = False
        self._last_closed_key: Optional[str] = None
        self._last_closed_anchor: Optional[QWidget] = None
        self._last_closed_at: float = 0.0
        self._last_closed_on_anchor: bool = False

    def is_open(self, key: Optional[str] = None) -> bool:
        if self._popup is None:
            return False
        if key is not None and self._active_key != key:
            return False
        try:
            return bool(self._popup.isVisible())
        except RuntimeError:
            return False

    def _clear_toggle_guard(self) -> None:
        self._last_closed_key = None
        self._last_closed_anchor = None
        self._last_closed_at = 0.0
        self._last_closed_on_anchor = False

    def clear_toggle_guard(self) -> None:
        self._clear_toggle_guard()

    def _consume_toggle_close_guard(self, key: str, target: QWidget) -> bool:
        """Swallow the click that was already consumed closing a Qt.Popup."""
        if key != self._last_closed_key or target is not self._last_closed_anchor:
            return False
        closed_at = self._last_closed_at
        closed_on_anchor = self._last_closed_on_anchor
        self._clear_toggle_guard()
        if closed_on_anchor:
            return True
        return (time.monotonic() - closed_at) <= _TOGGLE_REOPEN_GUARD_SECONDS

    def toggle(self, key: str, target: QWidget) -> None:
        if self.is_open(key):
            self.close()
            return
        if self._consume_toggle_close_guard(key, target):
            return
        self._clear_toggle_guard()
        self.close()
        payload = self._bar.metric_payload(key)
        view = MetricFlyoutView(key, payload, parent=None)
        window = getattr(self._bar, "window", None)
        popup = StatusFlyout(view, parent=window, isDeleteOnClose=True)
        view.close_requested.connect(popup.close)
        popup.closed.connect(self._on_popup_closed)
        self._active_key = key
        self._popup = popup
        self._view = view
        self._target = target
        if window is not None and not self._window_filter_installed:
            window.installEventFilter(self)
            self._window_filter_installed = True
        popup.open_above(target)
        self._clear_toggle_guard()

    def update_from_snapshot(self, snapshot: TelemetrySnapshot) -> None:
        if not self._active_key or self._view is None:
            return
        try:
            if self._popup is None or not self._popup.isVisible():
                return
            self._view.set_payload(self._bar.metric_payload(self._active_key, snapshot))
        except RuntimeError:
            self._reset()

    def close(self) -> None:
        popup = self._popup
        if popup is None:
            self._reset()
            self._clear_toggle_guard()
            return
        try:
            if popup.isVisible():
                popup.close()
        except RuntimeError:
            pass
        self._reset()
        self._clear_toggle_guard()

    @staticmethod
    def _cursor_over_widget(widget: Optional[QWidget]) -> bool:
        if widget is None:
            return False
        try:
            from PyQt6.QtGui import QCursor

            local_pos = widget.mapFromGlobal(QCursor.pos())
            return bool(widget.rect().contains(local_pos))
        except Exception:
            return False

    def _on_popup_closed(self) -> None:
        popup = self._popup
        if popup is None and self._active_key is None:
            return
        escaped = bool(getattr(popup, "_closed_by_escape", False)) if popup is not None else False
        if not escaped and self._active_key is not None and self._target is not None:
            self._last_closed_key = self._active_key
            self._last_closed_anchor = self._target
            self._last_closed_at = time.monotonic()
            self._last_closed_on_anchor = self._cursor_over_widget(self._target)
        self._reset()
        self.closed.emit()

    def _reset(self) -> None:
        window = getattr(self._bar, "window", None) if self._bar is not None else None
        if window is not None and self._window_filter_installed:
            try:
                window.removeEventFilter(self)
            except Exception:
                pass
        self._window_filter_installed = False
        self._popup = None
        self._view = None
        self._active_key = None
        self._target = None

    def eventFilter(self, watched, event):  # noqa: N802
        if self._popup is not None:
            if event.type() in (
                QEvent.Type.Move,
                QEvent.Type.Resize,
                QEvent.Type.WindowStateChange,
                QEvent.Type.Hide,
                QEvent.Type.Close,
            ):
                self.close()
                self._clear_toggle_guard()
        return False


class BottomStatusBar(QWidget):
    """Нижняя панель состояния NeonRoute."""

    def __init__(self, window: Any):
        super().__init__(window)
        self.window = window
        self._responsive_busy = False
        self._compact = False
        self._metric_detail_last_signature: Optional[Tuple[Any, ...]] = None
        self._metric_detail_last_debug_revision: Optional[int] = None

        self.service_state_store = getattr(window, "service_state_store", None)
        telemetry_store = getattr(window, "telemetry_store", None)
        if telemetry_store is not None and getattr(telemetry_store, "service_state_store", None) is not None:
            self.service_state_store = telemetry_store.service_state_store
        if self.service_state_store is None:
            self.service_state_store = ServiceStateStore(parent=window)
        if telemetry_store is None:
            telemetry_store = TelemetryStore(self.service_state_store, parent=window)
        if getattr(window, "service_state_store", None) is None:
            window.service_state_store = self.service_state_store
        if getattr(window, "telemetry_store", None) is None:
            window.telemetry_store = telemetry_store
        self.telemetry_store = telemetry_store

        self.setObjectName("BottomStatusBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(34)
        self.setStyleSheet(
            "BottomStatusBar#BottomStatusBar {"
            " background-color: rgba(10, 13, 20, 0.86);"
            " border-top: 1px solid rgba(0, 240, 255, 0.18);"
            "}"
        )

        self._build_ui()
        self._popovers = StatusPopoverManager(self)
        self._popovers.closed.connect(self._on_popover_closed)
        self.telemetry_store.snapshot_changed.connect(self._on_snapshot)
        self._on_snapshot(self.telemetry_store.snapshot())
        # Keep initial cloud display consistent with the previous status bar.
        self.refresh_llm_cloud_status()
        self.refresh_forge_cloud_status()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(6)
        self._root_layout = layout

        self.hardware_chip = HardwareChip(self)
        layout.addWidget(self.hardware_chip)
        self.lbl_vram = self.hardware_chip.lbl_vram
        self.lbl_ram = self.hardware_chip.lbl_ram
        self.bar_vram = self.hardware_chip.bar_vram
        self.bar_ram = self.hardware_chip.bar_ram

        self.session_btn = MetricPillButton("Сеанс · —", self)
        self.tokens_btn = MetricPillButton("Кэш —", self)
        self.context_btn = MetricPillButton("—", self)
        self.context_btn.set_metric_content("—", ring_visible=True)
        self._metric_buttons: Dict[str, MetricPillButton] = {
            "session": self.session_btn,
            "tokens": self.tokens_btn,
            "context": self.context_btn,
        }
        self._metric_short_names = {
            "session": "Сеанс",
            "tokens": "Кэш",
            "context": "",
        }
        self._metric_badge_texts: Dict[str, str] = {
            "session": "Сеанс · —",
            "tokens": "Кэш —",
            "context": "—",
        }
        self._metric_compact_texts: Dict[str, str] = {
            "session": "Сеанс",
            "tokens": "Кэш",
            "context": "—",
        }
        self._metric_ring_percents: Dict[str, Optional[float]] = {
            "session": None,
            "tokens": None,
            "context": None,
        }
        self._metric_ring_visible: Dict[str, bool] = {
            "session": False,
            "tokens": False,
            "context": True,
        }
        self._metric_tooltip_filters: Dict[str, StatusToolTipFilter] = {}
        self._metric_texts_compact = False
        for key, btn in self._metric_buttons.items():
            btn.setCheckable(True)
            btn.setFixedHeight(26)
            btn.setStyleSheet(_METRIC_PILL_QSS)
            btn.setToolTip("Нажмите, чтобы открыть подробности")
            tooltip_filter = StatusToolTipFilter(
                btn,
                showDelay=250,
                position=ToolTipPosition.TOP,
            )
            btn.installEventFilter(tooltip_filter)
            self._metric_tooltip_filters[key] = tooltip_filter
            btn.clicked.connect(lambda checked, k=key: self._on_metric_clicked(k))
            layout.addWidget(btn)

        layout.addStretch(1)

        # Center Fluent inline activity indicator (e.g. "Загрузка модели...")
        self.center_status = QWidget(self)
        self.center_status.setObjectName("BottomBarCenterStatus")
        self.center_status.setStyleSheet("background: transparent; border: none;")
        center_layout = QHBoxLayout(self.center_status)
        center_layout.setContentsMargins(6, 0, 6, 0)
        center_layout.setSpacing(6)
        center_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.center_ring = IndeterminateProgressRing(self.center_status, start=False)
        self.center_ring.setFixedSize(13, 13)
        self.center_ring.setStrokeWidth(2)
        self.center_ring.setCustomBarColor(QColor("#38BDF8"), QColor("#00F0FF"))
        center_layout.addWidget(self.center_ring, 0, Qt.AlignmentFlag.AlignVCenter)

        self.center_status_label = QLabel("", self.center_status)
        self.center_status_label.setObjectName("BottomBarCenterStatusLabel")
        self.center_status_label.setStyleSheet(
            "color: #CBD5E1; "
            "font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif; "
            "font-size: 11px; "
            "font-weight: 500; "
            "background: transparent; "
            "border: none;"
        )
        center_layout.addWidget(self.center_status_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.center_status.setVisible(False)
        self._center_model_loading = False
        self._center_model_text = ""
        self._center_typing = False
        self._center_typing_text = ""
        layout.addWidget(self.center_status, 0, Qt.AlignmentFlag.AlignVCenter)

        layout.addStretch(1)

        self.service_cluster = QWidget(self)
        svc_layout = QHBoxLayout(self.service_cluster)
        svc_layout.setContentsMargins(0, 0, 0, 0)
        svc_layout.setSpacing(4)
        self._service_layout = svc_layout

        self.btn_update_available = AdaptiveActionButton("Обновиться", self.service_cluster)
        self.btn_update_available.setObjectName("UpdateAvailableButton")
        self.btn_update_available.setVisible(False)
        self.btn_update_available.setToolTip("Доступно обновление")
        self.btn_update_available.installEventFilter(
            StatusToolTipFilter(self.btn_update_available, showDelay=250, position=ToolTipPosition.TOP)
        )
        self.btn_update_available.setStyleSheet(self._action_button_style("#34D399"))
        if hasattr(self.window, "_open_updates_dialog"):
            self.btn_update_available.clicked.connect(self.window._open_updates_dialog)
        self.btn_update_available.full_text_changed.connect(self._on_action_text_changed)
        svc_layout.addWidget(self.btn_update_available)

        self.btn_lms_toggle = AdaptiveActionButton("Старт LLM", self.service_cluster)
        self.btn_forge_toggle = AdaptiveActionButton("Запустить Forge", self.service_cluster)
        self.btn_lms_toggle.setToolTip("Запустить / остановить локальный сервер llama-server.exe (порт 1234)")
        self.btn_lms_toggle.installEventFilter(
            StatusToolTipFilter(self.btn_lms_toggle, showDelay=250, position=ToolTipPosition.TOP)
        )
        self.btn_forge_toggle.installEventFilter(
            StatusToolTipFilter(self.btn_forge_toggle, showDelay=250, position=ToolTipPosition.TOP)
        )
        self.btn_lms_toggle.setStyleSheet(self._action_button_style("#38BDF8"))
        self.btn_forge_toggle.setStyleSheet(self._action_button_style("#00F0FF"))
        if hasattr(self.window, "_toggle_lms_server"):
            self.btn_lms_toggle.clicked.connect(self.window._toggle_lms_server)
        if hasattr(self.window, "_toggle_forge_server"):
            self.btn_forge_toggle.clicked.connect(self.window._toggle_forge_server)
        self.btn_lms_toggle.full_text_changed.connect(self._on_action_text_changed)
        self.btn_forge_toggle.full_text_changed.connect(self._on_action_text_changed)
        svc_layout.addWidget(self.btn_lms_toggle)

        self.pill_lm = ServiceStatusBadge("LLM Server", 1234, self.service_cluster)
        self.pill_forge = ServiceStatusBadge("Forge", 7860, self.service_cluster)
        for pill in (self.pill_lm, self.pill_forge):
            pill.label_changed.connect(self._on_service_label_changed)
        svc_layout.addWidget(self.pill_lm)
        svc_layout.addWidget(self.btn_forge_toggle)
        svc_layout.addWidget(self.pill_forge)
        layout.addWidget(self.service_cluster)

    @staticmethod
    def _action_button_style(color: str) -> str:
        qc = QColor(color)
        if qc.isValid():
            hover_bg = f"rgba({qc.red()}, {qc.green()}, {qc.blue()}, 0.14)"
            pressed_bg = f"rgba({qc.red()}, {qc.green()}, {qc.blue()}, 0.24)"
            checked_bg = f"rgba({qc.red()}, {qc.green()}, {qc.blue()}, 0.18)"
        else:
            hover_bg = "rgba(56, 189, 248, 0.14)"
            pressed_bg = "rgba(14, 116, 144, 0.30)"
            checked_bg = "rgba(0, 240, 255, 0.16)"
        return f"""
            QPushButton, PillPushButton {{
                background-color: transparent;
                color: {color};
                border: none;
                border-radius: 12px;
                padding: 2px 9px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton:hover, PillPushButton:hover {{
                background-color: {hover_bg};
                border: none;
            }}
            QPushButton:pressed, PillPushButton:pressed {{
                background-color: {pressed_bg};
                border: none;
            }}
            QPushButton:checked, PillPushButton:checked {{
                background-color: {checked_bg};
                border: none;
            }}
        """

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # The bar must never force MainWindow wider than its 960 logical px minimum.
        return QSize(0, 34)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._apply_responsive_mode()

    def set_center_status(self, active: bool, text: str = "Загрузка модели...") -> None:
        """Show or hide the centered Fluent model-loading indicator inside the bottom status bar."""
        self._center_model_loading = bool(active)
        if active:
            clean = re.sub(r"[\.\s]+$", "", str(text or "").strip())
            self._center_model_text = f"{clean}..." if clean else "Загрузка модели..."
        else:
            self._center_model_text = ""
        self._sync_center_status()

    def set_center_typing(self, active: bool, text: str = "Элария думает...") -> None:
        """Show or hide the centered Fluent thinking/typing indicator inside the bottom status bar."""
        self._center_typing = bool(active)
        if active:
            clean = re.sub(r"[\.\s]+$", "", str(text or "").strip())
            self._center_typing_text = f"{clean}..." if clean else "Элария думает..."
        else:
            self._center_typing_text = ""
        self._sync_center_status()

    def is_center_typing_active(self) -> bool:
        return bool(getattr(self, "_center_typing", False))

    def _sync_center_status(self) -> None:
        if not hasattr(self, "center_status") or self.center_status is None:
            return
        if getattr(self, "_center_model_loading", False):
            display = self._center_model_text or "Загрузка модели..."
            should_show = True
        elif getattr(self, "_center_typing", False):
            display = self._center_typing_text or "Элария думает..."
            should_show = True
        else:
            display = ""
            should_show = False

        if should_show:
            self.center_status_label.setText(display)
            self.center_status.setVisible(True)
            if self.isVisible() and self.center_ring.aniGroup.state() != QAbstractAnimation.State.Running:
                self.center_ring.start()
        else:
            if self.center_ring.aniGroup.state() == QAbstractAnimation.State.Running:
                self.center_ring.stop()
            self.center_status_label.setText("")
            self.center_status.setVisible(False)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if hasattr(self, "center_status") and self.center_status.isVisible():
            if self.center_ring.aniGroup.state() != QAbstractAnimation.State.Running:
                self.center_ring.start()
        self._apply_responsive_mode()

    def hideEvent(self, event):  # noqa: N802
        if hasattr(self, "center_ring") and self.center_ring.aniGroup.state() == QAbstractAnimation.State.Running:
            self.center_ring.stop()
        self._popovers.close()
        self._popovers.clear_toggle_guard()
        super().hideEvent(event)

    # ------------------------------------------------------------------
    # Responsive layout
    # ------------------------------------------------------------------
    def _apply_responsive_mode(self) -> None:
        if self._responsive_busy or self.width() <= 0:
            return
        self._responsive_busy = True
        try:
            self._set_compact(False)
            self._set_metric_texts_compact(False)
            self._root_layout.activate()
            if self._root_layout.sizeHint().width() > self.width():
                self._set_compact(True)
                self._root_layout.activate()
                if self._root_layout.sizeHint().width() > self.width():
                    self._set_metric_texts_compact(True)
                    self._root_layout.activate()
        finally:
            self._responsive_busy = False

    def set_update_available(self, available: bool, version: str = "") -> None:
        """Show or hide the update button in the bottom status bar with a Fluent tooltip."""
        if not hasattr(self, "btn_update_available") or self.btn_update_available is None:
            return
        show = bool(available)
        clean_ver = str(version or "").strip()
        if clean_ver and not clean_ver.lower().startswith("v"):
            clean_ver = f"v{clean_ver}"
        if show:
            if clean_ver:
                tip = f"Доступно обновление {clean_ver}\nНажмите, чтобы открыть окно обновлений"
            else:
                tip = "Доступно обновление\nНажмите, чтобы открыть окно обновлений"
            self.btn_update_available.setToolTip(tip)
        self.btn_update_available.setVisible(show)
        self._apply_responsive_mode()

    def _set_compact(self, compact: bool) -> None:
        compact = bool(compact)
        self._compact = compact
        if hasattr(self, "btn_update_available") and self.btn_update_available is not None:
            self.btn_update_available.set_compact(compact)
        self.btn_lms_toggle.set_compact(compact)
        self.btn_forge_toggle.set_compact(compact)
        for pill in (self.pill_lm, self.pill_forge):
            pill.set_compact(compact)

    def _on_action_text_changed(self, _text: str) -> None:
        self._apply_responsive_mode()

    def _on_service_label_changed(self) -> None:
        self._apply_responsive_mode()

    def _set_metric_texts_compact(self, compact: bool) -> None:
        compact = bool(compact)
        self._metric_texts_compact = compact
        for key in self._metric_buttons:
            self._refresh_metric_button(key)

    def _refresh_metric_button(self, key: str) -> None:
        btn = self._metric_buttons.get(key)
        if btn is None:
            return
        texts = (
            self._metric_compact_texts
            if self._metric_texts_compact
            else self._metric_badge_texts
        )
        btn.set_metric_content(
            texts.get(key, btn.text()),
            ring_percent=self._metric_ring_percents.get(key),
            ring_visible=bool(self._metric_ring_visible.get(key, False)),
        )

    # ------------------------------------------------------------------
    # State rendering
    # ------------------------------------------------------------------
    def _on_snapshot(self, snapshot: TelemetrySnapshot) -> None:
        if not isinstance(snapshot, TelemetrySnapshot):
            return
        self._apply_snapshot(snapshot)
        self._popovers.update_from_snapshot(snapshot)

    def _apply_snapshot(self, snapshot: TelemetrySnapshot) -> None:
        self.hardware_chip.apply_snapshot(snapshot.hardware)
        for service_id, pill in (
            ("llm_server", self.pill_lm),
            ("forge", self.pill_forge),
        ):
            state = snapshot.services.get(service_id)
            if isinstance(state, ServiceStateSnapshot):
                pill.apply_state(state)

        payload = self._metric_payloads(snapshot)
        self._metric_badge_texts = {
            key: str(payload[key].get("badge") or "")
            for key in self._metric_buttons
        }
        self._metric_compact_texts = {
            key: str(
                payload[key].get("compact_badge", payload[key].get("badge"))
                or ""
            )
            for key in self._metric_buttons
        }
        self._metric_ring_percents = {
            key: payload[key].get("ring_percent")
            for key in self._metric_buttons
        }
        self._metric_ring_visible = {
            key: bool(payload[key].get("ring_visible", False))
            for key in self._metric_buttons
        }
        for key, btn in self._metric_buttons.items():
            self._refresh_metric_button(key)
            btn.setToolTip(str(payload[key].get("tooltip") or btn.toolTip()))
        self._apply_responsive_mode()

    def _metric_payloads(self, snapshot: TelemetrySnapshot) -> Dict[str, Dict[str, Any]]:
        metrics = snapshot.session
        cache = snapshot.cache
        context = snapshot.context
        revision = snapshot.revision

        # Session / speed.
        tps = metrics.average_tokens_per_second
        session_badge = f"Сеанс · {tps:.1f} tok/s" if tps is not None else (
            f"Сеанс · {metrics.turns}" if metrics.turns else "Сеанс · —"
        )
        session_rows = [
            ("Запросов", _fmt_int(metrics.turns)),
            ("Средний TTFT", _fmt_duration(metrics.average_ttft_ms)),
            ("Скорость", _fmt_tps(tps)),
            ("Последний ход", _fmt_duration(snapshot.last_turn.total_ms if snapshot.last_turn else None)),
            ("Ожидание очереди", _fmt_duration(metrics.total_queue_wait_ms if metrics.total_queue_wait_ms else None)),
            ("Шагов модели", _fmt_int(metrics.total_steps if metrics.total_steps else None)),
            ("Инструменты, время", _fmt_duration(metrics.total_tool_ms if metrics.total_tool_ms else None)),
        ]
        session_payload = {
            "badge": session_badge,
            "compact_badge": "Сеанс",
            "ring_visible": False,
            "ring_percent": None,
            "title": "Сеанс и скорость",
            "subtitle": f"Сессия {str(snapshot.session_id or '—')[:8]} · revision {revision}",
            "rows": session_rows,
            "footer": "",
            "tooltip": (
                "Сеанс: TTFT, скорость, длительность, очередь, шаги модели "
                "и время инструментов (только при наличии данных)"
            ),
        }
        session_detail = (
            "TTFT и скорость — по завершённым запросам. Шаги модели и время "
            "инструментов показываются только при наличии продюсера; без него «—»."
        )

        # Tokens and KV/prompt cache.
        identity = _metric_identity(cache, context)
        is_cloud_cache = identity["backend_kind"] == "cloud"
        cache_pending = bool(
            cache is not None
            and (cache.pending or cache.source == "pending")
        )
        cache_known = bool(
            cache is not None
            and cache.known
            and cache.source == "server_usage"
            and not cache_pending
            and cache.hit_rate is not None
        )
        if cache_pending:
            cache_hit = "…"
        elif cache_known:
            cache_hit = f"{cache.hit_rate * 100.0:.0f}%"
        else:
            cache_hit = "—"
        cache_label = "Prompt cache" if is_cloud_cache else "Кэш"
        session_cached_known = bool(
            getattr(metrics, "total_cached_tokens_known", False)
        )
        session_cached_value = max(0, int(metrics.total_cached_tokens or 0))
        session_cached_source = str(
            getattr(metrics, "total_cached_tokens_source", "none") or "none"
        )
        if session_cached_known:
            session_cached_text = _fmt_int(session_cached_value)
        else:
            session_cached_text = "—"

        total_prompt_tokens = max(0, int(metrics.total_prompt_tokens or 0))
        session_cache_fallback = bool(
            not cache_pending
            and not cache_known
            and session_cached_known
            and total_prompt_tokens > 0
        )
        if session_cache_fallback:
            session_cache_rate = min(
                1.0, max(0.0, session_cached_value / total_prompt_tokens)
            )
            badge_cache_hit = f"{session_cache_rate * 100.0:.0f}%"
        else:
            badge_cache_hit = cache_hit
        tokens_badge = f"{cache_label} {badge_cache_hit}"

        last_cache_row_label = (
            "Prompt cache последнего хода"
            if is_cloud_cache
            else "Кэш последнего хода"
        )
        token_rows = [
            ("Prompt (сессия)", _fmt_int(metrics.total_prompt_tokens)),
            ("Completion (сессия)", _fmt_int(metrics.total_completion_tokens)),
            ("Cached (сессия)", session_cached_text),
            (last_cache_row_label, cache_hit),
            ("Токенов всего", _fmt_int(metrics.total_tokens)),
        ]

        cache_reason = (
            str(cache.reason or "").strip() if cache is not None else ""
        )
        if cache_pending:
            cache_state_text = (
                "Состояние: pending (ожидание ответа сервера; "
                "попадание ещё неизвестно)."
            )
        elif cache_known:
            cache_state_text = (
                "Состояние: server_usage (попадание подтверждено сервером)."
            )
        elif cache is not None:
            cache_state_text = (
                "Состояние: known=False (данные попадания не подтверждены)."
            )
        else:
            cache_state_text = "Состояние: данных нет."
        if is_cloud_cache:
            cache_scope_text = (
                "Тип: облачный prompt cache (не локальный KV-кэш)."
            )
        elif identity["backend_kind"] != "unknown":
            cache_scope_text = "Тип: локальный KV/prefix cache."
        else:
            cache_scope_text = "Тип: не определён."
        tokens_detail = (
            f"Источник кэша: {_fmt_cache_source(cache.source if cache is not None else 'none')}; "
            f"{cache_scope_text} {cache_state_text} "
            "Отсутствие cache usage у бэкенда показывается как «—», а не 0%."
        )
        if cache_reason:
            tokens_detail += f" Причина: {cache_reason}."
        tokens_detail += (
            f" Сессионный Cached: known={session_cached_known}, "
            f"source={session_cached_source}."
        )
        if identity["model_mismatch"]:
            requested = (
                identity["requested_model_id"]
                or identity["model_id"]
                or "—"
            )
            server = identity["server_model_id"] or "—"
            tokens_detail += (
                " Расхождение модели: model_mismatch=True; "
                f"запрошена {requested}, сервер вернул {server}."
            )

        if is_cloud_cache:
            tokens_title = "Токены и prompt cache"
            tokens_tooltip_base = (
                "Токены prompt/completion и попадание в облачный prompt cache "
                "(не локальный KV-кэш)"
            )
        else:
            tokens_title = "Токены и KV-кэш"
            tokens_tooltip_base = (
                "Токены prompt/completion и попадание в KV-кэш"
            )

        subtitle_parts = [
            identity["model_id"] or "—",
            identity["backend_kind"] or "—",
        ]
        if identity["model_mismatch"]:
            requested = (
                identity["requested_model_id"]
                or identity["model_id"]
                or "—"
            )
            server = identity["server_model_id"] or "—"
            subtitle_parts.append(
                f"запрошена {requested} · сервер {server}"
            )
        tokens_subtitle = " · ".join(subtitle_parts)

        token_tooltip_parts = [tokens_tooltip_base, cache_state_text]
        if not session_cached_known:
            token_tooltip_parts.append(
                "сессионный Cached не подтверждён полностью "
                f"(source={session_cached_source})"
            )
        if cache_reason:
            token_tooltip_parts.append(f"причина: {cache_reason}")
        if identity["model_mismatch"]:
            requested = (
                identity["requested_model_id"]
                or identity["model_id"]
                or "—"
            )
            server = identity["server_model_id"] or "—"
            token_tooltip_parts.append(
                "модель не совпадает: "
                f"запрошена {requested}, сервер вернул {server}"
            )

        tokens_payload = {
            "badge": tokens_badge,
            "compact_badge": tokens_badge,
            "ring_visible": False,
            "ring_percent": None,
            "title": tokens_title,
            "subtitle": tokens_subtitle,
            "rows": token_rows,
            "footer": "",
            "tooltip": "; ".join(token_tooltip_parts),
        }

        # Context.
        configured_limit = (
            max(0, int(context.limit_tokens))
            if context is not None
            else 0
        )
        runtime_limit = (
            int(context.runtime_limit_tokens)
            if context is not None
            and context.runtime_limit_tokens is not None
            and context.runtime_limit_tokens > 0
            else 0
        )
        # The loaded runtime can exceed the configured target (for example
        # after reusing a larger slot).  Percent/free/ring must use the actual
        # capacity, otherwise the UI shows false 0 free and a ring that does
        # not match the reported usage.
        effective_limit = max(configured_limit, runtime_limit)
        usage_context = context
        if (
            context is not None
            and effective_limit > 0
            and effective_limit != configured_limit
        ):
            usage_context = replace(context, limit_tokens=effective_limit)
        context_usage = context_usage_segments(usage_context)
        if context is None or effective_limit <= 0:
            context_badge = "—"
            context_compact_badge = "—"
            ring_percent = None
            context_rows = [
                ("Лимит", "—"),
                ("Загружено у модели", "—"),
                ("Использовано", "—"),
                ("Резерв ответа", "—"),
                ("Свободно", "—"),
                ("Системный промт", "—"),
                ("История / ход", "—"),
            ]
            context_subtitle = ""
            context_detail = (
                "Источник лимита: —; Источник total: —; Источник слоёв: —; "
                f"Total: — · слои: — · revision {revision}; "
                "Нет снимка контекста. Свободно = лимит − использовано − резерв."
            )
            context_tooltip = "Текущий контекст: нет данных"
        else:
            pct = (
                max(0, int(context.used_tokens))
                / float(effective_limit)
            ) * 100.0
            pct_text = f"{pct:.0f}%" if pct is not None else "—"
            ring_percent = (
                max(0.0, min(100.0, float(pct)))
                if pct is not None
                else None
            )
            context_badge = (
                f"{pct_text} · {_fmt_k(context.used_tokens)}/{_fmt_k(effective_limit)}"
            )
            context_compact_badge = pct_text
            has_runtime = runtime_limit > 0
            mismatch = bool(
                has_runtime
                and configured_limit > 0
                and runtime_limit != configured_limit
            )
            runtime_text = (
                f"{_fmt_int(runtime_limit)} ток. ({_fmt_k(runtime_limit)})"
                if has_runtime
                else "—"
            )
            if has_runtime:
                if mismatch:
                    runtime_text += " ≠ лимит настройки"
                elif configured_limit > 0:
                    runtime_text += " (= лимит настройки)"
                else:
                    runtime_text += " (лимит настройки не задан)"
            free_tokens = max(
                0,
                effective_limit
                - max(0, int(context.used_tokens))
                - max(0, int(context.reserved_output_tokens)),
            )
            configured_limit_text = (
                f"{_fmt_int(configured_limit)} ток. "
                f"({_fmt_k(configured_limit)})"
                if configured_limit > 0
                else "—"
            )
            context_rows = [
                ("Лимит", configured_limit_text),
                ("Загружено у модели", runtime_text),
                ("Использовано", f"{_fmt_int(context.used_tokens)} ток. ({pct_text})"),
                ("Резерв ответа", f"{_fmt_int(context.reserved_output_tokens)} ток."),
                ("Свободно", f"{_fmt_int(free_tokens)} ток."),
                ("Системный промт", _fmt_int(context.system_tokens)),
                ("История / ход", _fmt_int(context.history_tokens)),
            ]
            context_subtitle = ""
            footer_parts = [
                "Свободно = лимит − использовано − резерв.",
                "System/History — оценка (estimate); tools/RAG отдельно бэкендом не отдаются.",
            ]
            if has_runtime and runtime_limit > configured_limit:
                configured_note = (
                    _fmt_int(configured_limit)
                    if configured_limit > 0
                    else "не задан"
                )
                footer_parts.append(
                    "Процент, кольцо и свободно рассчитаны от загруженного "
                    f"лимита ({_fmt_int(runtime_limit)}), а не от лимита "
                    f"настройки ({configured_note})."
                )
            estimate_normalized = bool(
                context.source == "server_usage"
                and context.breakdown_source == "estimate"
                and int(context.used_tokens or 0) > 0
                and (
                    int(context.system_tokens or 0) > 0
                    or int(context.history_tokens or 0) > 0
                )
            )
            if estimate_normalized:
                footer_parts.append(
                    "Доли System/History (estimate) нормализованы под "
                    "серверный used_tokens; это не отдельные серверные "
                    "измерения."
                )
            if mismatch:
                footer_parts.append(
                    f"Лимит настройки ({_fmt_int(configured_limit)}) ≠ "
                    f"загруженному контексту ({_fmt_int(runtime_limit)})."
                )
            context_detail = (
                f"Источник лимита: {_fmt_limit_source(context.limit_source)}; "
                f"Источник total: {_fmt_context_source(context.source)}; "
                f"Источник слоёв: {_fmt_context_source(context.breakdown_source)}; "
                f"Total: {context.source} · слои: {context.breakdown_source} "
                f"· revision {revision}; "
                + " ".join(footer_parts)
            )
            tooltip_parts = [
                "Текущий контекст",
                f"лимит {_fmt_int(effective_limit)} ток.",
                f"использовано {_fmt_int(context.used_tokens)} ток.",
                f"резерв ответа {_fmt_int(context.reserved_output_tokens)} ток.",
                f"свободно с учётом резерва {_fmt_int(free_tokens)} ток.",
            ]
            if has_runtime:
                runtime_tip = (
                    f"загружено у модели: {_fmt_int(runtime_limit)} ток."
                )
                if mismatch:
                    runtime_tip += " (отличается от лимита настройки)"
                tooltip_parts.append(runtime_tip)
            if has_runtime and runtime_limit > configured_limit:
                tooltip_parts.append(
                    "процент и свободно рассчитаны от загруженного лимита "
                    f"{_fmt_int(runtime_limit)} ток."
                )
            if estimate_normalized:
                tooltip_parts.append(
                    "доли System/History нормализованы под серверный "
                    "used_tokens"
                )
            context_tooltip = "; ".join(tooltip_parts)
        context_payload = {
            "badge": context_badge,
            "compact_badge": context_compact_badge,
            "ring_visible": True,
            "ring_percent": ring_percent,
            "title": "Контекст",
            "subtitle": context_subtitle,
            "rows": context_rows,
            "footer": "",
            "tooltip": context_tooltip,
            "usage_segments": context_usage,
            "usage_overflow": bool(context_usage and context_usage.get("overflow")),
        }

        self._log_metric_details(
            snapshot,
            {
                "session": session_detail,
                "tokens": tokens_detail,
                "context": context_detail,
            },
        )
        return {
            "session": session_payload,
            "tokens": tokens_payload,
            "context": context_payload,
        }

    @staticmethod
    def _metric_state_signature(snapshot: TelemetrySnapshot) -> Tuple[Any, ...]:
        """Stable state signature used to suppress repeated metric-detail INFO lines."""
        cache = snapshot.cache
        context = snapshot.context
        metrics = snapshot.session
        context_limit = int(context.limit_tokens) if context is not None else 0
        context_runtime_limit = (
            int(context.runtime_limit_tokens or 0)
            if context is not None
            else 0
        )
        context_source = str(context.source) if context is not None else ""
        identity = _metric_identity(cache, context)
        cache_pending = bool(
            cache is not None
            and (cache.pending or cache.source == "pending")
        )
        return (
            str(snapshot.session_id or ""),
            str(identity["model_id"] or ""),
            str(identity["backend_kind"] or ""),
            context_limit,
            str(cache.source) if cache is not None else "",
            str(context.limit_source) if context is not None else "",
            bool(context is not None and context_limit > 0),
            bool(identity["model_mismatch"]),
            str(identity["requested_model_id"] or ""),
            str(identity["server_model_id"] or ""),
            cache_pending,
            bool(cache.known) if cache is not None else False,
            str(cache.reason or "") if cache is not None else "",
            bool(getattr(metrics, "total_cached_tokens_known", False)),
            str(
                getattr(metrics, "total_cached_tokens_source", "") or ""
            ),
            context_runtime_limit,
            max(context_limit, context_runtime_limit),
            context_source,
            bool(
                context is not None
                and (context.pending or context.source == "pending")
            ),
        )

    def _log_metric_details(self, snapshot: TelemetrySnapshot, details: Dict[str, str]) -> None:
        """Emit the service digest on state changes; keep unchanged ticks at DEBUG."""
        try:
            revision = int(snapshot.revision)
        except (TypeError, ValueError):
            revision = 0
        signature = self._metric_state_signature(snapshot)
        digest = " | ".join(f"{key}: {detail}" for key, detail in details.items())

        if signature != self._metric_detail_last_signature:
            self._metric_detail_last_signature = signature
            self._metric_detail_last_debug_revision = revision
            # An empty startup state is not a lifecycle event; keep it at DEBUG.
            if any(signature):
                (
                    session_id,
                    model_id,
                    backend_kind,
                    context_limit,
                    cache_source,
                    limit_source,
                    has_context,
                    model_mismatch,
                    requested_model,
                    server_model,
                    cache_pending,
                    cache_known,
                    cache_reason,
                    session_cached_known,
                    session_cached_source,
                    context_runtime_limit,
                    effective_context_limit,
                    context_source,
                    context_pending,
                ) = signature
                logger.info(
                    "[StatusMetricDetail] session=%s model=%s backend=%s context_limit=%s "
                    "cache_source=%s limit_source=%s has_context=%s "
                    "model_mismatch=%s requested_model=%s server_model=%s "
                    "cache_pending=%s cache_known=%s cache_reason=%s "
                    "session_cached_known=%s session_cached_source=%s "
                    "context_runtime_limit=%s effective_context_limit=%s "
                    "context_source=%s context_pending=%s "
                    "revision=%s %s",
                    session_id,
                    model_id,
                    backend_kind,
                    context_limit,
                    cache_source,
                    limit_source,
                    has_context,
                    model_mismatch,
                    requested_model,
                    server_model,
                    cache_pending,
                    cache_known,
                    cache_reason,
                    session_cached_known,
                    session_cached_source,
                    context_runtime_limit,
                    effective_context_limit,
                    context_source,
                    context_pending,
                    revision,
                    digest,
                )
            else:
                logger.debug("[StatusMetricDetail] revision=%s %s", revision, digest)
            return

        if revision != self._metric_detail_last_debug_revision:
            self._metric_detail_last_debug_revision = revision
            logger.debug("[StatusMetricDetail] revision=%s %s", revision, digest)

    def metric_payload(self, key: str, snapshot: Optional[TelemetrySnapshot] = None) -> Dict[str, Any]:
        snap = snapshot if isinstance(snapshot, TelemetrySnapshot) else self.telemetry_store.snapshot()
        return self._metric_payloads(snap).get(key, {"badge": key, "title": key, "rows": []})

    # ------------------------------------------------------------------
    # Popover interaction
    # ------------------------------------------------------------------
    def _on_metric_clicked(self, key: str) -> None:
        btn = self._metric_buttons.get(key)
        if btn is None:
            return
        if self._popovers.is_open(key):
            self._popovers.close()
            self._popovers.clear_toggle_guard()
            btn.setChecked(False)
            return
        self._popovers.toggle(key, btn)
        btn.setChecked(self._popovers.is_open(key))

    def _on_popover_closed(self) -> None:
        for btn in self._metric_buttons.values():
            btn.setChecked(False)

    def close_popovers(self) -> None:
        self._popovers.close()
        self._popovers.clear_toggle_guard()

    # ------------------------------------------------------------------
    # Compatibility API for existing cloud/service code
    # ------------------------------------------------------------------
    def refresh_llm_cloud_status(self, cfg: Optional[dict] = None) -> bool:
        return self.service_state_store.refresh_llm_cloud_status(cfg)

    def refresh_forge_cloud_status(self, cfg: Optional[dict] = None) -> bool:
        return self.service_state_store.refresh_forge_cloud_status(cfg)

    def showMessage(self, message: str, timeout: int = 0):  # noqa: N802
        presenter = getattr(self.window, "notification_presenter", None)
        if presenter is not None:
            presenter.notify(message, timeout, legacy=True)

    def set_visible(self, visible: bool) -> None:
        self.setVisible(bool(visible))

    # ------------------------------------------------------------------
    # Service aliases for legacy hardware mixin
    # ------------------------------------------------------------------
    @property
    def is_service_cluster_visible(self) -> bool:
        return self.service_cluster.isVisible()


# Compatibility name used by existing imports/tests.
MainStatusBar = BottomStatusBar

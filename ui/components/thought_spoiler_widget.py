"""
Thought Spoiler Widget for NeonRoute Assistant (Elaria).

Theme-aware, neutral Fluent surface with a smooth Fluent rotating spinner
that transitions into a static completed ring, plain-text labels with proper
layout sizing, and live stopwatch + token count metrics.
"""

import math
import re
import time
from typing import Optional, Union
from PyQt6.QtCore import Qt, QRectF, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QConicalGradient, QTextCursor
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout,
    QTextBrowser, QSizePolicy
)
from qfluentwidgets import (
    TransparentToolButton,
    ToolTipFilter,
    ToolTipPosition,
    isDarkTheme,
)
from services.thought_styles import ThoughtStyleConfig, resolve_thought_style
from ui.common.elided_label import ElidedCaptionLabel, ElidedStrongBodyLabel
from ui.common.tool_icons import get_tool_qicon


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    inv = 1.0 - t
    return 1.0 - inv * inv * inv


def _resolve_fluent_accent(color_str: str, dark: bool) -> QColor:
    """Returns a refined Fluent accent color for the spinner."""
    s = str(color_str or "").strip().lower()
    # Neutral default from thought_styles -> Fluent accent blue/cyan
    if not s or s in ("#9a9a9a", "#808080", "gray", "grey"):
        return QColor("#38BDF8") if dark else QColor("#0078D4")
    c = QColor(color_str)
    if c.isValid():
        return c
    return QColor("#38BDF8") if dark else QColor("#0078D4")


class ThoughtFluentSpinner(QWidget):
    """
    Compact Fluent-style animated indicator for the thought spoiler header.
    - While streaming: smoothly rotating gradient arc + subtle pulsing core dot.
    - When finished: smoothly morphs into a static closed ring with a subtle checkmark
      and stops its internal QTimer (0% idle CPU).
    - When restored from history: renders directly in the static completed state
      without ever spinning.
    - Drawn purely via QPainter alpha (no QGraphicsOpacityEffect, no DWM glitches).
    """

    def __init__(self, parent: Optional[QWidget] = None, size: int = 18):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._accent_color_str: str = "#9A9A9A"
        self._spinning: bool = False
        self._angle: float = 0.0
        self._pulse_phase: float = 0.0
        # 0.0 = active spinner, 1.0 = static completed ring + checkmark
        self._completion: float = 1.0
        # 0.0 = hidden/transparent, 1.0 = fully visible
        self._opacity: float = 1.0
        self._last_tick: Optional[float] = None

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)  # ~60 FPS
        self._anim_timer.timeout.connect(self._on_tick)
        self.destroyed.connect(self._anim_timer.stop)

    def set_accent_color(self, color_str: str) -> None:
        self._accent_color_str = str(color_str or "")
        self.update()

    @property
    def is_spinning(self) -> bool:
        return self._spinning

    @property
    def is_animating(self) -> bool:
        return self._anim_timer.isActive()

    def set_spinning(self, spinning: bool, instant: bool = False) -> None:
        """
        Transitions between active rotating state and static completed state.
        If instant=True, jumps directly without starting the animation timer.
        """
        spinning = bool(spinning)
        if instant:
            self._anim_timer.stop()
            self._last_tick = None
            self._spinning = spinning
            self._completion = 0.0 if spinning else 1.0
            self._opacity = 1.0
            self.update()
            return

        if spinning:
            was_idle = not self._spinning and self._completion >= 0.99
            self._spinning = True
            if was_idle:
                self._opacity = 0.15
                self._angle = 0.0
                self._pulse_phase = 0.0
            self._last_tick = time.monotonic()
            if not self._anim_timer.isActive():
                self._anim_timer.start()
            self.update()
        else:
            if not self._spinning and self._completion >= 1.0:
                self._anim_timer.stop()
                self._last_tick = None
                return
            self._spinning = False
            self._last_tick = time.monotonic()
            if not self._anim_timer.isActive():
                self._anim_timer.start()
            self.update()

    def stop_immediately(self) -> None:
        self._anim_timer.stop()
        self._last_tick = None

    def _on_tick(self) -> None:
        now = time.monotonic()
        if self._last_tick is None:
            self._last_tick = now
            return
        dt = min(0.05, max(0.001, now - self._last_tick))
        self._last_tick = now

        if self._spinning:
            # Smooth continuous rotation (~330 deg/sec)
            self._angle = (self._angle + dt * 330.0) % 360.0
            self._pulse_phase = (self._pulse_phase + dt * 3.8) % (math.pi * 2.0)
            # Smooth fade-in
            if self._opacity < 1.0:
                self._opacity = min(1.0, self._opacity + dt / 0.18)
            # Smooth morph back into active ring if re-started
            if self._completion > 0.0:
                self._completion = max(0.0, self._completion - dt / 0.22)
        else:
            # Keep rotating slightly while decelerating into static ring
            rem = 1.0 - self._completion
            self._angle = (self._angle + dt * (180.0 * rem)) % 360.0
            self._completion = min(1.0, self._completion + dt / 0.30)
            self._opacity = 1.0
            if self._completion >= 1.0:
                self._anim_timer.stop()
                self._last_tick = None

        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        dark = isDarkTheme()
        accent = _resolve_fluent_accent(self._accent_color_str, dark)
        eased = _ease_out_cubic(self._completion)
        base_alpha = self._opacity

        margin = 2.0
        rect = QRectF(margin, margin, self.width() - margin * 2.0, self.height() - margin * 2.0)
        center = rect.center()

        # 1. Subtle track ring
        track_color = QColor(255, 255, 255, int(36 * base_alpha)) if dark else QColor(0, 0, 0, int(28 * base_alpha))
        track_pen = QPen(track_color, 1.8)
        track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(track_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(rect)

        # 2. Active rotating arc (fades/closes into full ring as completion -> 1.0)
        arc_opacity = (1.0 - eased) * base_alpha
        if arc_opacity > 0.01:
            span_deg = 220.0 + 30.0 * math.sin(self._pulse_phase)
            grad = QConicalGradient(center, -self._angle)
            c_head = QColor(accent)
            c_head.setAlphaF(min(1.0, arc_opacity))
            c_mid = QColor(accent)
            c_mid.setAlphaF(min(1.0, arc_opacity * 0.55))
            c_tail = QColor(accent)
            c_tail.setAlphaF(0.0)
            grad.setColorAt(0.0, c_head)
            grad.setColorAt(0.35, c_mid)
            grad.setColorAt(0.75, c_tail)
            grad.setColorAt(1.0, c_tail)

            arc_pen = QPen()
            arc_pen.setBrush(grad)
            arc_pen.setWidthF(2.0)
            arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(arc_pen)
            painter.drawArc(rect, int((-self._angle) * 16), int(-span_deg * 16))

            # Subtle pulsing core dot during active thinking
            dot_radius = 1.6 + 0.5 * math.sin(self._pulse_phase)
            dot_color = QColor(accent)
            dot_color.setAlphaF(min(1.0, arc_opacity * (0.65 + 0.35 * math.sin(self._pulse_phase))))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_color)
            painter.drawEllipse(center, dot_radius, dot_radius)

        # 3. Static completed ring + crisp Fluent checkmark
        if eased > 0.01:
            ring_color = QColor(accent)
            ring_color.setAlphaF(min(1.0, eased * base_alpha * 0.65))
            ring_pen = QPen(ring_color, 1.5)
            ring_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(ring_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(rect)

            scale = 0.75 + 0.25 * eased
            check_color = QColor(accent)
            check_color.setAlphaF(min(1.0, eased * base_alpha * 0.95))
            check_pen = QPen(check_color, 1.7)
            check_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            check_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(check_pen)

            painter.save()
            painter.translate(center)
            painter.scale(scale, scale)
            path = QPainterPath()
            r = self.width() * 0.22
            path.moveTo(-r, 0.2)
            path.lineTo(-r * 0.25, r * 0.75)
            path.lineTo(r * 1.05, -r * 0.65)
            painter.drawPath(path)
            painter.restore()

        painter.end()


def _color_to_border_rgba(color_str: str, alpha: float = 0.25) -> str:
    """Конвертирует hex или rgb строку цвета в rgba с заданной прозрачностью."""
    s = str(color_str or "").strip()
    if s.startswith("#"):
        c = s.lstrip("#")
        if len(c) == 6:
            r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
            return f"rgba({r}, {g}, {b}, {alpha})"
        elif len(c) == 3:
            r, g, b = int(c[0]*2, 16), int(c[1]*2, 16), int(c[2]*2, 16)
            return f"rgba({r}, {g}, {b}, {alpha})"
    elif s.startswith("rgba"):
        return s
    elif s.startswith("rgb"):
        nums = re.findall(r'\d+', s)
        if len(nums) >= 3:
            return f"rgba({nums[0]}, {nums[1]}, {nums[2]}, {alpha})"
    return f"rgba(128, 128, 128, {alpha})"


def clean_thought_chunk(chunk: str) -> str:
    """Вырезает служебные теги инструментов из потока мыслей модели."""
    # Удаляем <<TOOL:write_file ...>> и <</TOOL>>
    cleaned = re.sub(r'<<?/?(?:TOOL|tool)(?::\w+)?(?:\s+[^>\r\n]*?)?>>?', '', chunk)
    # Удаляем маркеры Markdown-блоков кода и имена файлов
    cleaned = re.sub(r'`{3}(?:python|py)?(?:\s+filename=[^\r\n]+)?', '', cleaned)
    cleaned = re.sub(r'`{3}', '', cleaned)
    return cleaned


class ThoughtHeaderWidget(QWidget):
    """Кликабельная шапка спойлера с иконкой, заголовком и метриками."""
    clicked = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
        else:
            super().mousePressEvent(event)


class ThoughtSpoilerWidget(QFrame):
    """
    Сворачиваемый виджет «Ход мыслей» в стилистике NeonRoute Glassmorphism.
    Размещается в бабле ассистента над основным текстом ответа.
    """

    toggled = pyqtSignal(bool)  # is_collapsed

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("ThoughtSpoilerWidget")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        self._thought_text: str = ""
        self._is_collapsed: bool = True
        self._is_streaming: bool = False
        self._duration: float = 0.0
        self._duration_base: float = 0.0
        self._token_count: int = 0
        self._thinking_started_monotonic: Optional[float] = None
        self._style: ThoughtStyleConfig = resolve_thought_style(None)

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(100)
        self._elapsed_timer.timeout.connect(self._on_elapsed_tick)
        self.destroyed.connect(self._stop_timers)

        self._setup_ui()
        self.apply_style(self._style)
        self.set_collapsed(True)

    def _stop_timers(self) -> None:
        if hasattr(self, "_elapsed_timer") and self._elapsed_timer is not None:
            self._elapsed_timer.stop()
        if hasattr(self, "icon_widget") and hasattr(self.icon_widget, "stop_immediately"):
            self.icon_widget.stop_immediately()

    def _format_metrics_text(self, tokens: int, duration_sec: float) -> str:
        dur_text = f"{max(0.0, float(duration_sec)):.1f}".replace(",", ".")
        return f"{max(0, int(tokens))} токенов • {dur_text} сек"

    def _current_elapsed_duration(self) -> float:
        if self._thinking_started_monotonic is not None:
            return max(self._duration_base, self._duration_base + (time.monotonic() - self._thinking_started_monotonic))
        return max(0.0, float(self._duration))

    def _on_elapsed_tick(self) -> None:
        if not self._is_streaming:
            self._elapsed_timer.stop()
            return
        self._duration = self._current_elapsed_duration()
        if not self._style.is_rp:
            self.metrics_label.setText(self._format_metrics_text(self._token_count, self._duration))
            self.metrics_label.setVisible(True)

    def start_thinking(self) -> None:
        """Запускает секундомер, счетчик токенов и вращающуюся Fluent-анимацию."""
        if self._is_streaming and self._thinking_started_monotonic is not None:
            return
        self._is_streaming = True
        self._duration_base = max(0.0, float(self._duration))
        self._thinking_started_monotonic = time.monotonic()
        if not self._elapsed_timer.isActive():
            self._elapsed_timer.start()
        if hasattr(self, "icon_widget") and hasattr(self.icon_widget, "set_spinning"):
            self.icon_widget.set_spinning(True, instant=False)
        if self._style.is_rp:
            self.metrics_label.setText(self._style.active_label)
        else:
            self.metrics_label.setText(self._format_metrics_text(self._token_count, self._duration_base))
        self.metrics_label.setVisible(True)

    def _setup_ui(self):
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        # 1. Шапка спойлера
        self.header_widget = ThoughtHeaderWidget(self)
        self.header_layout = QHBoxLayout(self.header_widget)
        self.header_layout.setContentsMargins(10, 6, 8, 6)
        self.header_layout.setSpacing(8)

        # Fluent-анимация (вращается во время стриминга мыслей, затем плавно фиксируется)
        self.icon_widget = ThoughtFluentSpinner(self.header_widget, size=18)
        self.icon_lbl = self.icon_widget
        self.header_layout.addWidget(self.icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)

        # Заголовок (Preferred + minimumWidth=0, чтобы stretch не сжимал текст до "...")
        self.title_lbl = ElidedStrongBodyLabel(self._style.collapsed_label, self.header_widget)
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.title_lbl.setMinimumWidth(0)
        self.title_lbl.setTextColor(QColor(36, 36, 36), QColor(242, 242, 242))
        self.header_layout.addWidget(self.title_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        # Метрики генерации: токены • секунды
        self.metrics_label = ElidedCaptionLabel(self._format_metrics_text(0, 0.0), self.header_widget)
        self.metrics_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.metrics_label.setMinimumWidth(0)
        self.metrics_label.setTextColor(QColor(95, 95, 95), QColor(165, 165, 165))
        self.header_layout.addWidget(self.metrics_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.header_layout.addStretch(1)

        # Кнопка сворачивания/разворачивания
        self.chevron_btn = TransparentToolButton(self.header_widget)
        self.chevron_btn.setIcon(get_tool_qicon("CHEVRON_RIGHT", alpha=170))
        self.chevron_btn.setFixedSize(24, 24)
        self.chevron_btn.setToolTip("Развернуть ход мыслей")
        self.chevron_btn.installEventFilter(ToolTipFilter(self.chevron_btn, showDelay=150, position=ToolTipPosition.TOP))
        self.chevron_btn.clicked.connect(self.toggle_collapsed)
        self.header_layout.addWidget(self.chevron_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.header_widget.clicked.connect(self.toggle_collapsed)
        self.main_layout.addWidget(self.header_widget)

        # 2. Область содержимого мыслей
        self.content_area = QFrame(self)
        self.content_area.setObjectName("ThoughtContentArea")
        self.content_layout = QVBoxLayout(self.content_area)
        self.content_layout.setContentsMargins(10, 0, 10, 8)
        self.content_layout.setSpacing(0)

        self.text_browser = QTextBrowser(self.content_area)
        self.text_browser.setObjectName("ThoughtTextBrowser")
        self.text_browser.setReadOnly(True)
        self.text_browser.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.text_browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.text_browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.text_browser.setMaximumHeight(260)
        self.text_browser.setMinimumHeight(40)
        self.text_browser.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

        self.content_layout.addWidget(self.text_browser)
        self.main_layout.addWidget(self.content_area)

    def apply_style(self, style: ThoughtStyleConfig) -> None:
        """Применяет визуальный стиль блока рассуждений (Ассистент vs РП-архетипы)."""
        self._style = style
        if hasattr(self, "icon_widget") and hasattr(self.icon_widget, "set_accent_color"):
            self.icon_widget.set_accent_color(style.accent_color)
        if hasattr(self, "title_lbl"):
            self.title_lbl.setText(style.collapsed_label)

        if hasattr(self, "metrics_label"):
            if self._is_streaming:
                if style.is_rp:
                    self.metrics_label.setText(style.active_label)
                else:
                    self.metrics_label.setText(self._format_metrics_text(self._token_count, self._current_elapsed_duration()))
                self.metrics_label.setVisible(True)
            else:
                metrics_text = self._format_metrics_text(self._token_count, self._duration)
                if style.is_rp:
                    self.metrics_label.setText("")
                    self.metrics_label.setVisible(False)
                    self.setToolTip(metrics_text)
                else:
                    self.metrics_label.setText(metrics_text)
                    self.metrics_label.setVisible(True)
                    self.setToolTip("")

        self._apply_styles()

    def _apply_styles(self):
        style = getattr(self, "_style", None)
        if style is None:
            border_rgba = "rgba(128, 128, 128, 0.30)"
            is_rp = False
        else:
            border_rgba = _color_to_border_rgba(style.accent_color, 0.25)
            is_rp = style.is_rp
        dark = isDarkTheme()
        panel_bg = "rgba(255, 255, 255, 0.06)" if dark else "rgba(0, 0, 0, 0.035)"
        body_text = "#D0D0D0" if dark else "#404040"
        rp_text = "#D8D8D8" if dark else "#404040"

        if is_rp:
            text_browser_style = f"""
                #ThoughtTextBrowser {{
                    background: transparent;
                    border: none;
                    color: {rp_text};
                    font-family: 'Inter', 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
                    font-style: italic;
                    font-size: 11px;
                    line-height: 1.45;
                    padding: 4px;
                }}
            """
        else:
            text_browser_style = f"""
                #ThoughtTextBrowser {{
                    background: transparent;
                    border: none;
                    color: {body_text};
                    font-family: 'Consolas', 'Fira Code', 'Cascadia Code', 'Segoe UI', monospace;
                    font-style: normal;
                    font-size: 11px;
                    line-height: 1.45;
                    padding: 4px;
                }}
            """

        self.setStyleSheet(f"""
            #ThoughtSpoilerWidget {{
                background-color: {panel_bg};
                border: 1px solid {border_rgba};
                border-radius: 8px;
            }}
            #ThoughtContentArea {{
                background: transparent;
                border: none;
            }}
            {text_browser_style}
        """)

    @property
    def is_collapsed(self) -> bool:
        return self._is_collapsed

    def get_thought_text(self) -> str:
        return self._thought_text

    def append_thought_chunk(self, chunk: str):
        """
        Дописывание входящего потока токенов рассуждений.
        Во время стриминга запускаются секундомер, живой счетчик токенов и
        вращающаяся Fluent-анимация.
        В режиме Ассистента спойлер разворачивается автоматически,
        в режиме РП остаётся аккуратно свёрнутым.
        """
        if not chunk:
            return

        cleaned = clean_thought_chunk(chunk)
        if not cleaned:
            return

        if not self._is_streaming or self._thinking_started_monotonic is None:
            self.start_thinking()

        self._thought_text += cleaned
        sb = self.text_browser.verticalScrollBar()
        was_at_bottom = True
        if sb is not None:
            was_at_bottom = sb.maximum() - sb.value() <= 4

        # Инкрементальная вставка вместо повторного setPlainText всего текста:
        # стоимость одного тика не растёт квадратично с длиной рассуждения.
        cursor = QTextCursor(self.text_browser.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(cleaned)

        # Автопрокрутка только если пользователь уже находился внизу.
        if sb is not None and was_at_bottom:
            sb.setValue(sb.maximum())

        raw_stripped = self._thought_text.strip()
        self._token_count = max(1, len(raw_stripped) // 4) if raw_stripped else 0
        self._duration = self._current_elapsed_duration()

        if self._style.is_rp:
            self.metrics_label.setText(self._style.active_label)
            self.metrics_label.setVisible(True)
        else:
            self.metrics_label.setText(self._format_metrics_text(self._token_count, self._duration))
            self.metrics_label.setVisible(True)
            if self._is_collapsed:
                self.set_collapsed(False)

    def finalize_thought(self, duration_sec: float = 0.0, token_count: Union[int, str] = 0):
        """
        Фиксация таймера мыслей, плавная остановка анимации в статичный вид,
        смена бейджа на результат и автоматическое сворачивание спойлера.
        """
        elapsed_local = self._current_elapsed_duration()
        self._is_streaming = False
        self._thinking_started_monotonic = None
        if hasattr(self, "_elapsed_timer"):
            self._elapsed_timer.stop()

        passed_duration = max(0.0, float(duration_sec))
        self._duration = passed_duration if passed_duration > 0.0 else elapsed_local
        self._duration_base = self._duration

        if isinstance(token_count, str) and not token_count.isdigit():
            self._thought_text = clean_thought_chunk(token_count)
            self.text_browser.setPlainText(self._thought_text)
            self._token_count = max(1, len(self._thought_text.strip()) // 4) if self._thought_text.strip() else 0
        else:
            self._token_count = int(token_count)
            if self._token_count <= 0 and self._thought_text.strip():
                self._token_count = max(1, len(self._thought_text.strip()) // 4)

        if hasattr(self, "icon_widget") and hasattr(self.icon_widget, "set_spinning"):
            self.icon_widget.set_spinning(False, instant=False)

        metrics_text = self._format_metrics_text(self._token_count, self._duration)

        if self._style.is_rp:
            self.metrics_label.setText("")
            self.metrics_label.setVisible(False)
            if "·" not in self.title_lbl.full_text():
                self.title_lbl.setText(self._style.collapsed_label)
            self.setToolTip(metrics_text)
        else:
            self.metrics_label.setText(metrics_text)
            self.metrics_label.setVisible(True)
            if "·" not in self.title_lbl.full_text():
                self.title_lbl.setText(self._style.collapsed_label)

        # Автоматическое сворачивание после завершения
        self.set_collapsed(True)

    def set_thought_data(self, text: str, duration: float = 0.0, token_count: int = 0):
        """Восстановление мыслей из истории (в свёрнутом виде, без вращения)."""
        clean_text = clean_thought_chunk(str(text or "")).strip()
        if not clean_text:
            self._stop_timers()
            self._is_streaming = False
            self._thinking_started_monotonic = None
            self.setVisible(False)
            self.hide()
            return

        self._thought_text = clean_text
        self._is_streaming = False
        self._thinking_started_monotonic = None
        if hasattr(self, "_elapsed_timer"):
            self._elapsed_timer.stop()

        self._duration = max(0.0, float(duration))
        self._duration_base = self._duration
        self._token_count = int(token_count)
        if self._token_count <= 0:
            self._token_count = max(1, len(clean_text) // 4)

        # Сразу переходим в статичное завершенное состояние — при перезапуске не вращается
        if hasattr(self, "icon_widget") and hasattr(self.icon_widget, "set_spinning"):
            self.icon_widget.set_spinning(False, instant=True)

        self.text_browser.setPlainText(clean_text)
        metrics_text = self._format_metrics_text(self._token_count, self._duration)

        if self._style.is_rp:
            self.metrics_label.setText("")
            self.metrics_label.setVisible(False)
            if "·" not in self.title_lbl.full_text():
                self.title_lbl.setText(self._style.collapsed_label)
            self.setToolTip(metrics_text)
        else:
            self.metrics_label.setText(metrics_text)
            self.metrics_label.setVisible(True)
            if "·" not in self.title_lbl.full_text():
                self.title_lbl.setText(self._style.collapsed_label)

        self.set_collapsed(True)
        self.setVisible(True)
        self.show()

    def restore_thought_text(self, text: str) -> None:
        """Точечно вернуть текст мыслей к состоянию до незавершённой live-попытки."""
        clean_text = clean_thought_chunk(str(text or ""))
        self._thought_text = clean_text
        self.text_browser.setPlainText(clean_text)
        stripped = clean_text.strip()
        self._token_count = max(1, len(stripped) // 4) if stripped else 0
        sb = self.text_browser.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())
        if not stripped:
            self._is_streaming = False
            self._thinking_started_monotonic = None
            if hasattr(self, "_elapsed_timer"):
                self._elapsed_timer.stop()
            if hasattr(self, "icon_widget") and hasattr(self.icon_widget, "stop_immediately"):
                self.icon_widget.stop_immediately()

    def toggle_collapsed(self):
        """Переключение состояния спойлера (развернуть/свернуть)."""
        self.set_collapsed(not self._is_collapsed)

    def set_collapsed(self, collapsed: bool):
        """Установка состояния свёрнутости."""
        self._is_collapsed = collapsed
        self.content_area.setVisible(not collapsed)
        if collapsed:
            self.chevron_btn.setIcon(get_tool_qicon("CHEVRON_RIGHT", alpha=170))
            self.chevron_btn.setToolTip("Развернуть ход мыслей")
        else:
            self.chevron_btn.setIcon(get_tool_qicon("CHEVRON_DOWN_MED", alpha=170))
            self.chevron_btn.setToolTip("Свернуть ход мыслей")

        self.toggled.emit(self._is_collapsed)
        # Уведомляем ближайшего предка (ChatMessageWidget) об изменении геометрии
        parent = self.parentWidget()
        while parent is not None:
            if hasattr(parent, "_update_bubble_geometry"):
                parent._update_bubble_geometry()
                break
            parent = parent.parentWidget()

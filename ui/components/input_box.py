"""
Cyberpunk / Glassmorphic Multi-line Input Box for NeonRoute.
Features:
- Integrated circular Fluent action button (36x36 px): Send (FIF.SEND) ⇄ Stop (⏹)
- Dynamic Mode Highlighting: Button turns Neon Cyan (#00F0FF) on text entry,
  Soft Purple (#C084FC) on !art prompt, and Warning Crimson (#FF007F) during generation
- Viewport right padding (48px) to prevent text overlap with action button
- Dynamic smooth height expansion (42px base up to 250px)
- Enter to send, Shift+Enter for newline
- Direct clipboard image capture (Ctrl+V)
- Drag and drop file support
- Guaranteed translucent Glassmorphism styling with outline disabled
"""

import time
import re
from pathlib import Path
from typing import Optional, List

from PyQt6.QtCore import Qt, pyqtSignal, QSize, QEvent, QPointF, QVariantAnimation, QEasingCurve
from PyQt6.QtGui import QKeyEvent, QImage, QCursor, QColor, QPalette, QIcon, QPixmap, QPainter, QPen, QFont
from PyQt6.QtWidgets import QTextEdit, QApplication
from qfluentwidgets import (
    TransparentToolButton,
    FluentIcon as FIF,
    ToolTipFilter,
    ToolTipPosition,
)

from config import OUTPUTS_DIR
from ui.components.chat_model_selector import ChatModelPillButton


def _hex_to_rgba(hex_color: str, alpha: float) -> str:
    """Convert '#RRGGBB' to CSS 'rgba(r, g, b, a)'."""
    c = QColor(hex_color)
    if not c.isValid():
        c = QColor("#6366F1")
    a = max(0, min(255, int(round(alpha * 255))))
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {a})"


def _create_fluent_arrow_up_icon(color: str = "#FFFFFF", size: int = 64) -> QIcon:
    """Create a crisp hi-DPI Fluent-style rounded up-arrow icon (ArrowUpFilled/Regular)."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color))
        pen.setWidthF(size * 0.115)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        cx = size * 0.5
        top_y = size * 0.21
        bottom_y = size * 0.79
        head_y = size * 0.45
        head_dx = size * 0.24

        # Vertical shaft
        painter.drawLine(QPointF(cx, bottom_y), QPointF(cx, top_y))
        # Rounded chevron head
        painter.drawLine(QPointF(cx - head_dx, head_y), QPointF(cx, top_y))
        painter.drawLine(QPointF(cx + head_dx, head_y), QPointF(cx, top_y))
    finally:
        painter.end()
    return QIcon(pix)


def _create_stop_square_icon(color: str = "#FFFFFF", size: int = 64) -> QIcon:
    """Creates a high-DPI rounded square stop icon."""
    pix = QPixmap(size, size)
    pix.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pix)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(color))
        painter.setPen(Qt.PenStyle.NoPen)
        sq = size * 0.40
        offset = (size - sq) / 2.0
        r = size * 0.08
        painter.drawRoundedRect(int(offset), int(offset), int(sq), int(sq), r, r)
    finally:
        painter.end()
    return QIcon(pix)


def _to_qicon(icon_obj) -> QIcon:
    """Convert QIcon or qfluentwidgets FluentIcon/ColoredFluentIcon to a plain QIcon."""
    if isinstance(icon_obj, QIcon):
        return icon_obj
    if icon_obj is not None and hasattr(icon_obj, "icon") and callable(icon_obj.icon):
        qicon = icon_obj.icon()
        if isinstance(qicon, QIcon):
            return qicon
    return QIcon()


def _render_morph_icon(from_icon, to_icon, t: float, px_size: int = 32) -> QIcon:
    """Crossfade + subtle scale/rotate morph between two icons (t in [0, 1])."""
    src_icon = _to_qicon(from_icon)
    dst_icon = _to_qicon(to_icon)
    pix = QPixmap(px_size, px_size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        cx = px_size / 2.0
        cy = px_size / 2.0
        draw_sz = px_size

        if t < 1.0 and not src_icon.isNull():
            from_pm = src_icon.pixmap(draw_sz, draw_sz)
            painter.save()
            painter.setOpacity(max(0.0, 1.0 - t))
            painter.translate(cx, cy)
            scale = 1.0 - 0.35 * t
            painter.scale(scale, scale)
            painter.rotate(-18.0 * t)
            painter.drawPixmap(int(-from_pm.width() / 2), int(-from_pm.height() / 2), from_pm)
            painter.restore()

        if t > 0.0 and not dst_icon.isNull():
            to_pm = dst_icon.pixmap(draw_sz, draw_sz)
            painter.save()
            painter.setOpacity(min(1.0, t))
            painter.translate(cx, cy)
            scale = 0.65 + 0.35 * t
            painter.scale(scale, scale)
            painter.rotate(18.0 * (1.0 - t))
            painter.drawPixmap(int(-to_pm.width() / 2), int(-to_pm.height() / 2), to_pm)
            painter.restore()
    finally:
        painter.end()
    return QIcon(pix)


class ChatInputBox(QTextEdit):
    """
    Modern glassmorphic multi-line chat input with dynamic mode highlighting,
    auto-expansion up to 250px, and integrated circular Fluent action button.
    """
    send_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    voice_requested = pyqtSignal()
    image_pasted = pyqtSignal(Path)
    files_dropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ChatInputField")
        self.setPlaceholderText("Введите сообщение... (Enter — отправить, Shift+Enter — новая строка)")

        self.min_height = 42
        self.max_height = 250
        self.is_busy = False
        self.is_recording = False
        self.has_attachments = False
        self.is_engineer_mode = False
        self._action_mode = ""
        self._morph_from_icon = QIcon()
        self._morph_to_icon = QIcon()
        self._morph_anim = QVariantAnimation(self)
        self._morph_anim.setDuration(180)
        self._morph_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._morph_anim.valueChanged.connect(self._on_morph_step)

        self.setFixedHeight(self.min_height)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._accent_color = "#6366F1"
        self._text_primary = "#F8FAFC"
        self._text_secondary = "#94A3B8"
        self._btn_bg = "#2D3748"
        self._toolbar_mode = False

        # Ensure margins keep text clean from edges.
        # Top/bottom margins are strictly 0 to avoid viewport clipping/caret offset artifacts.
        self.setViewportMargins(12, 0, 46, 0)
        self.document().setDocumentMargin(6)
        self.setCursorWidth(2)

        # Synchronize programmatic font and document font with UI font metrics
        ui_font = QFont("Segoe UI Variable Text", 10)
        ui_font.setFamilies(["Segoe UI Variable Text", "Segoe UI", "sans-serif"])
        self.setFont(ui_font)
        self.document().setDefaultFont(ui_font)

        # Install event filter on viewport to intercept mouse leave/enter cleanly
        self.viewport().installEventFilter(self)

        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Text, QColor("#F1F5F9"))
        pal.setColor(QPalette.ColorRole.Highlight, QColor(0, 240, 255, 110))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
        self.setPalette(pal)

        # Seamless Sunken Well: deep dark base, no border, no outline, no QSS padding.
        # :hover is scoped to :!focus so focused blinking caret background is 100% stable.
        self.setStyleSheet("""
            QTextEdit#ChatInputField, ChatInputBox#ChatInputField {
                background-color: rgba(10, 15, 26, 0.75);
                color: #F8FAFC;
                border: none;
                border-radius: 11px;
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 14px;
                outline: none;
            }
            QTextEdit#ChatInputField:hover:!focus, ChatInputBox#ChatInputField:hover:!focus {
                background-color: rgba(13, 20, 34, 0.82);
                border: none;
                outline: none;
            }
            QTextEdit#ChatInputField:focus, ChatInputBox#ChatInputField:focus {
                background-color: rgba(15, 23, 42, 0.92);
                border: none;
                outline: none;
            }
        """)

        # Circular Fluent UI Transformer Action Button (32x32 px)
        self.action_btn = TransparentToolButton(parent=self)
        self.action_btn.setObjectName("ChatInputTransformerBtn")
        self.action_btn.setFixedSize(32, 32)
        self.action_btn.setIconSize(QSize(15, 15))
        self.action_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.action_btn.installEventFilter(
            ToolTipFilter(self.action_btn, showDelay=300, position=ToolTipPosition.TOP)
        )
        self.action_btn.clicked.connect(self._on_action_clicked)
        self.action_btn.destroyed.connect(self._morph_anim.stop)

        # Pre-create icon variants for optimal performance (Fluent rounded arrow-up send & mic icons)
        self._icon_idle = FIF.MICROPHONE.colored(QColor("#CBD5E1"), QColor("#F8FAFC"))
        self._icon_recording = FIF.MICROPHONE.colored(QColor("#FFFFFF"), QColor("#FFFFFF"))
        self._icon_accent = _create_fluent_arrow_up_icon("#FFFFFF", 64)
        self._icon_purple = _create_fluent_arrow_up_icon("#FFFFFF", 64)
        self._icon_stop = _create_stop_square_icon("#FFFFFF", 64)

        # Compact per-chat model & thinking selector pill positioned inside input box left of send button
        self.model_pill = ChatModelPillButton(parent=self)
        self.model_pill.size_changed.connect(self._update_button_position)

        self._update_action_button_style()
        self._update_button_position()

        self.textChanged.connect(self._on_text_changed)

    def set_engineer_mode(self, is_engineer: bool):
        self.is_engineer_mode = is_engineer
        self._update_action_button_style()

    def _is_art_prompt(self, text: str) -> bool:
        if self.is_engineer_mode or not text:
            return False
        clean = text.strip().lower()
        if clean.startswith(("!art", "!арт", "!img", "!картинка")):
            return True
        art_triggers = [
            r'^(?:нарисуй|сгенерируй|сделай арт|изобрази|нарисуй мне|draw|generate art|paint)\b',
            r'\b(?:портрет|пейзаж|аниме арт|фотосессия|концепт-арт)\b'
        ]
        return any(bool(re.search(pat, clean)) for pat in art_triggers)

    def _on_text_changed(self):
        self._adjust_height()
        self._update_action_button_style()

    def _adjust_height(self):
        doc_h = int(self.document().size().height()) + 8
        target_h = max(self.min_height, min(doc_h, self.max_height))

        if abs(self.height() - target_h) >= 2:
            self.setFixedHeight(target_h)

        if doc_h > self.max_height:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._update_button_position()

    def set_toolbar_mode(self, enabled: bool) -> None:
        """Enable seamless transparent top-row mode when action_btn/model_pill live in parent toolbar."""
        self._toolbar_mode = bool(enabled)
        if self._toolbar_mode:
            self.setViewportMargins(10, 0, 10, 0)
            self._apply_transparent_style()
        else:
            self._update_button_position()

    def _apply_transparent_style(self) -> None:
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Text, QColor(self._text_primary))
        pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(self._text_secondary))
        accent = QColor(self._accent_color)
        accent.setAlpha(110)
        pal.setColor(QPalette.ColorRole.Highlight, accent)
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
        self.setPalette(pal)
        self.setStyleSheet(f"""
            QTextEdit#ChatInputField, ChatInputBox#ChatInputField {{
                background-color: transparent;
                color: {self._text_primary};
                border: none;
                border-radius: 0px;
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 14px;
                outline: none;
            }}
            QTextEdit#ChatInputField:hover:!focus, ChatInputBox#ChatInputField:hover:!focus,
            QTextEdit#ChatInputField:focus, ChatInputBox#ChatInputField:focus {{
                background-color: transparent;
                border: none;
                outline: none;
            }}
        """)

    def apply_palette(self, palette: dict) -> None:
        """Apply adaptive Fluent palette derived from active wallpaper."""
        self._accent_color = str(palette.get("accent", "#6366F1"))
        self._text_primary = str(palette.get("text_primary", "#F8FAFC"))
        self._text_secondary = str(palette.get("text_secondary", "#94A3B8"))
        self._btn_bg = str(palette.get("btn", "#2D3748"))
        self._icon_idle = FIF.MICROPHONE.colored(QColor(self._text_primary), QColor(self._text_primary))
        if self._toolbar_mode:
            self._apply_transparent_style()
        self._update_action_button_style(animate=False)

    def _on_morph_step(self, value) -> None:
        btn = getattr(self, "action_btn", None)
        if btn is None:
            self._morph_anim.stop()
            return
        try:
            t = float(value)
            btn.setIcon(_render_morph_icon(self._morph_from_icon, self._morph_to_icon, t, 64))
        except RuntimeError:
            self._morph_anim.stop()

    def _set_action_icon(self, mode: str, target_icon, animate: bool = True) -> None:
        prev_mode = self._action_mode
        target_qicon = _to_qicon(target_icon)
        if prev_mode == mode:
            # Keep any in-progress morph animation running uninterrupted while typing.
            if self._morph_anim.state() != QVariantAnimation.State.Running and self._morph_to_icon.cacheKey() != target_qicon.cacheKey():
                self._morph_from_icon = target_qicon
                self._morph_to_icon = target_qicon
                self.action_btn.setIcon(target_qicon)
            return
        self._action_mode = mode
        can_animate = animate and prev_mode and self.isVisible()
        if can_animate:
            self._morph_anim.stop()
            self._morph_from_icon = _to_qicon(self.action_btn.icon())
            self._morph_to_icon = target_qicon
            self._morph_anim.setStartValue(0.0)
            self._morph_anim.setEndValue(1.0)
            self._morph_anim.start()
        else:
            self._morph_anim.stop()
            self._morph_from_icon = target_qicon
            self._morph_to_icon = target_qicon
            self.action_btn.setIcon(target_qicon)

    def _update_button_position(self):
        if self._toolbar_mode:
            return
        if hasattr(self, "action_btn") and self.action_btn and self.action_btn.parentWidget() is self:
            pad_right = 5
            # Center vertically when at base single-line height, otherwise anchor near bottom
            if self.height() <= self.min_height + 4:
                by = max(0, (self.height() - self.action_btn.height()) // 2)
            else:
                by = max(0, self.height() - self.action_btn.height() - 4)
            bx = self.width() - self.action_btn.width() - pad_right
            self.action_btn.move(max(0, bx), max(0, by))
            self.action_btn.raise_()

            right_margin = pad_right + self.action_btn.width() + 5
            pill = getattr(self, "model_pill", None)
            if pill is not None and pill.parentWidget() is self and not pill.isHidden():
                pill_gap = 6
                text_guard = 8
                avail_for_pill = max(84, self.width() - self.action_btn.width() - pad_right - pill_gap - 140)
                max_pill_w = min(205, avail_for_pill)
                hint_w = pill.sizeHint().width()
                pill_w = max(min(pill.minimumWidth(), max_pill_w), min(max_pill_w, hint_w))
                if pill.width() != pill_w:
                    pill.resize(pill_w, pill.height())
                px = bx - pill_gap - pill_w
                if self.height() <= self.min_height + 4:
                    py = max(0, (self.height() - pill.height()) // 2)
                else:
                    py = max(0, self.height() - pill.height() - 7)
                pill.move(max(0, px), max(0, py))
                pill.raise_()
                right_margin = pad_right + self.action_btn.width() + pill_gap + pill_w + text_guard

            cur_m = self.viewportMargins()
            if cur_m.right() != right_margin:
                self.setViewportMargins(12, 0, right_margin, 0)

    def _update_action_button_style(self, animate: bool = True):
        if not hasattr(self, "action_btn") or not self.action_btn:
            return

        radius = max(12, self.action_btn.height() // 2)
        if self.is_busy:
            self._set_action_icon("stop", self._icon_stop, animate=animate)
            self.action_btn.setText("")
            self.action_btn.setToolTip("Остановить генерацию (Stop)")
            self.action_btn.setStyleSheet(f"""
                TransparentToolButton#ChatInputTransformerBtn {{
                    background-color: rgba(255, 0, 127, 0.78);
                    border: none;
                    border-radius: {radius}px;
                }}
                TransparentToolButton#ChatInputTransformerBtn:hover {{
                    background-color: rgba(255, 0, 127, 0.92);
                    border: none;
                }}
                TransparentToolButton#ChatInputTransformerBtn:pressed {{
                    background-color: rgba(255, 0, 127, 1.0);
                    border: none;
                }}
            """)
        elif self.is_recording:
            self._set_action_icon("recording", self._icon_recording, animate=animate)
            self.action_btn.setText("")
            self.action_btn.setToolTip("Остановить запись голоса")
            self.action_btn.setStyleSheet(f"""
                TransparentToolButton#ChatInputTransformerBtn {{
                    background-color: rgba(255, 0, 127, 0.82);
                    border: none;
                    border-radius: {radius}px;
                }}
                TransparentToolButton#ChatInputTransformerBtn:hover {{
                    background-color: rgba(255, 0, 127, 0.96);
                    border: none;
                }}
                TransparentToolButton#ChatInputTransformerBtn:pressed {{
                    background-color: rgba(225, 29, 72, 1.0);
                    border: none;
                }}
            """)
        else:
            raw_text = self.toPlainText()
            has_content = bool(raw_text.strip()) or self.has_attachments
            self.action_btn.setText("")

            if has_content:
                if self._is_art_prompt(raw_text):
                    self._set_action_icon("art", self._icon_purple, animate=animate)
                    self.action_btn.setToolTip("Создать арт в Forge (Enter)")
                    self.action_btn.setStyleSheet(f"""
                        TransparentToolButton#ChatInputTransformerBtn {{
                            background-color: rgba(168, 85, 247, 0.85);
                            border: none;
                            border-radius: {radius}px;
                        }}
                        TransparentToolButton#ChatInputTransformerBtn:hover {{
                            background-color: rgba(192, 132, 252, 0.95);
                            border: none;
                        }}
                        TransparentToolButton#ChatInputTransformerBtn:pressed {{
                            background-color: rgba(147, 51, 234, 1.0);
                            border: none;
                        }}
                    """)
                else:
                    self._set_action_icon("send", self._icon_accent, animate=animate)
                    self.action_btn.setToolTip("Отправить сообщение (Enter)")
                    accent_base = _hex_to_rgba(self._accent_color, 0.85)
                    accent_hover = _hex_to_rgba(self._accent_color, 1.0)
                    accent_press = _hex_to_rgba(self._accent_color, 0.72)
                    self.action_btn.setStyleSheet(f"""
                        TransparentToolButton#ChatInputTransformerBtn {{
                            background-color: {accent_base};
                            border: none;
                            border-radius: {radius}px;
                        }}
                        TransparentToolButton#ChatInputTransformerBtn:hover {{
                            background-color: {accent_hover};
                            border: none;
                        }}
                        TransparentToolButton#ChatInputTransformerBtn:pressed {{
                            background-color: {accent_press};
                            border: none;
                        }}
                    """)
            else:
                self._set_action_icon("mic", self._icon_idle, animate=animate)
                self.action_btn.setToolTip("Голосовой ввод (Faster-Whisper)")
                idle_bg = _hex_to_rgba(self._accent_color, 0.22)
                idle_hover = _hex_to_rgba(self._accent_color, 0.34)
                idle_press = _hex_to_rgba(self._accent_color, 0.44)
                self.action_btn.setStyleSheet(f"""
                    TransparentToolButton#ChatInputTransformerBtn {{
                        background-color: {idle_bg};
                        border: none;
                        border-radius: {radius}px;
                    }}
                    TransparentToolButton#ChatInputTransformerBtn:hover {{
                        background-color: {idle_hover};
                        border: none;
                    }}
                    TransparentToolButton#ChatInputTransformerBtn:pressed {{
                        background-color: {idle_press};
                        border: none;
                    }}
                """)

    def _on_action_clicked(self):
        if self.is_busy:
            self.stop_requested.emit()
        elif self.is_recording:
            self.voice_requested.emit()
        elif self.toPlainText().strip() or self.has_attachments:
            self.send_requested.emit()
        else:
            self.voice_requested.emit()

    def set_recording(self, is_recording: bool):
        self.is_recording = bool(is_recording)
        self._update_action_button_style(animate=True)

    def set_busy(self, is_busy: bool):
        self.is_busy = is_busy
        self._update_action_button_style()
        if hasattr(self, "model_pill") and self.model_pill is not None:
            self.model_pill.set_busy(is_busy)

    def set_has_attachments(self, has_attachments: bool):
        self.has_attachments = has_attachments
        self._update_action_button_style()

    def clear(self):
        super().clear()
        self.setFixedHeight(self.min_height)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._update_action_button_style()
        self._update_button_position()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_button_position()

    def eventFilter(self, obj, event: QEvent):
        if obj is self.viewport() and event.type() in (QEvent.Type.Leave, QEvent.Type.Enter):
            self.viewport().update()
        return super().eventFilter(obj, event)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.viewport().update()

    def hideEvent(self, event):
        self._morph_anim.stop()
        super().hideEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                if not self.is_busy and (self.toPlainText().strip() or self.has_attachments):
                    self.send_requested.emit()
                event.accept()
                return

        if event.key() == Qt.Key.Key_V and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            clipboard = QApplication.clipboard()
            mime_data = clipboard.mimeData()
            if mime_data.hasImage():
                image: QImage = clipboard.image()
                if not image.isNull():
                    filename = f"clip_{int(time.time())}.png"
                    img_path = OUTPUTS_DIR / filename
                    image.save(str(img_path), "PNG")
                    self.image_pasted.emit(img_path)
                    event.accept()
                    return

        super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            paths = []
            for url in event.mimeData().urls():
                p = Path(url.toLocalFile())
                if p.exists():
                    paths.append(p)
            if paths:
                self.files_dropped.emit(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

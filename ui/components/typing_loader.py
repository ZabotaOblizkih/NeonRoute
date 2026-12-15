"""
Typing & Model Loading Status Indicators for NeonRoute.
Provides FloatingChatStatusWidget (a transparent Fluent UI floating overlay over the chat
viewport for model loading and assistant thinking/typing states) and retains TypingLoaderWidget
for backwards compatibility.
"""

import re
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import QAbstractAnimation, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget
from qfluentwidgets import IndeterminateProgressRing

from ui.components.chat_bubble import render_circular_avatar


class FloatingChatStatusWidget(QWidget):
    """
    Transparent Fluent UI floating status capsule mounted on the chat scroll viewport.
    Displays either local model loading ("Загрузка модели...") with higher priority
    or active assistant/character inference ("Элария думает..." / "<Имя> печатает...")
    without shifting chat scroll layout or intercepting mouse events.
    """

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        on_geometry_changed: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self._on_geometry_changed = on_geometry_changed
        self._model_loading: bool = False
        self._model_loading_text: str = "Загрузка модели..."
        self._typing_active: bool = False
        self._typing_text: str = "Элария думает..."
        self._disposed: bool = False

        self.setObjectName("FloatingChatStatusWidget")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoFillBackground(False)
        self.setStyleSheet("background: transparent;")

        root_layout = QHBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.capsule = QFrame(self)
        self.capsule.setObjectName("FloatingChatStatusCapsule")
        self.capsule.setStyleSheet("""
            QFrame#FloatingChatStatusCapsule {
                background-color: rgba(14, 19, 31, 0.56);
                border: 1px solid rgba(148, 163, 184, 0.16);
                border-radius: 15px;
            }
        """)

        capsule_layout = QHBoxLayout(self.capsule)
        capsule_layout.setContentsMargins(12, 5, 14, 5)
        capsule_layout.setSpacing(8)

        self.ring = IndeterminateProgressRing(self.capsule, start=False)
        self.ring.setFixedSize(16, 16)
        self.ring.setStrokeWidth(2)
        self.ring.setCustomBarColor(QColor("#00F0FF"), QColor("#38BDF8"))
        capsule_layout.addWidget(self.ring, 0, Qt.AlignmentFlag.AlignVCenter)

        self.lbl_status = QLabel("", self.capsule)
        self.lbl_status.setObjectName("FloatingChatStatusLabel")
        self.lbl_status.setStyleSheet(
            "color: #E2E8F0; "
            "font-family: 'Segoe UI Variable Text', 'Segoe UI', 'Inter', sans-serif; "
            "font-size: 12px; "
            "font-weight: 500; "
            "background: transparent;"
        )
        capsule_layout.addWidget(self.lbl_status, 0, Qt.AlignmentFlag.AlignVCenter)

        root_layout.addWidget(self.capsule)
        self.hide()

    @staticmethod
    def _format_status_text(text: str, default: str) -> str:
        raw = (text or "").strip()
        if not raw:
            return default
        clean = re.sub(r'[\.\s]+$', '', raw).strip()
        if not clean:
            return default
        return f"{clean}..."

    def set_model_loading(self, active: bool, text: str = "Загрузка модели...") -> None:
        if self._disposed:
            return
        self._model_loading = bool(active)
        if active:
            self._model_loading_text = self._format_status_text(text, "Загрузка модели...")
        self._sync_state()

    def set_typing(self, active: bool, text: str = "Элария думает...") -> None:
        if self._disposed:
            return
        self._typing_active = bool(active)
        if active:
            self._typing_text = self._format_status_text(text, "Элария думает...")
        self._sync_state()

    @property
    def is_typing_active(self) -> bool:
        return bool(self._typing_active)

    def clear_typing(self) -> None:
        if self._disposed:
            return
        if not self._typing_active:
            return
        self._typing_active = False
        self._sync_state()

    def _sync_state(self) -> None:
        if self._disposed:
            return

        if self._model_loading:
            target_text = self._model_loading_text
            should_show = True
        elif self._typing_active:
            target_text = self._typing_text
            should_show = True
        else:
            target_text = ""
            should_show = False

        if should_show:
            if self.lbl_status.text() != target_text:
                self.lbl_status.setText(target_text)
            self.adjustSize()
            if self.ring.aniGroup.state() != QAbstractAnimation.State.Running:
                self.ring.start()
            if not self.isVisible():
                self.show()
            self.raise_()
            if callable(self._on_geometry_changed):
                self._on_geometry_changed()
        else:
            if self.ring.aniGroup.state() == QAbstractAnimation.State.Running:
                self.ring.stop()
            if self.isVisible():
                self.hide()

    def stop_animation(self) -> None:
        """Stops ring animation without permanently disposing the widget."""
        try:
            self.ring.stop()
        except Exception:
            pass

    def cleanup(self) -> None:
        """Disposes the floating overlay safely on window shutdown."""
        self._disposed = True
        self._model_loading = False
        self._typing_active = False
        self.stop_animation()
        if self.isVisible():
            self.hide()


class TypingLoaderWidget(QWidget):
    """
    Compact animated typing loader bubble in Telegram/WhatsApp style.
    Retained for backwards compatibility with legacy callers/tests.
    """

    def __init__(
        self,
        sender_name: str = "NeonRoute",
        action_text: str = "печатает",
        avatar_path: Optional[Path | str] = None,
        icon: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.sender_name = sender_name
        clean_action = re.sub(r'[\.\s]+$', '', action_text).strip()
        self.action_text = clean_action
        self.avatar_path = Path(avatar_path) if avatar_path else None
        self.dot_count = 1

        self.setStyleSheet("background: transparent;")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 10, 4)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        # 1. Circular Avatar (36x36)
        self.avatar_lbl = QLabel(self)
        self.avatar_lbl.setFixedSize(36, 36)
        self.avatar_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar_lbl.setStyleSheet("background: transparent;")
        self.avatar_lbl.setPixmap(
            render_circular_avatar(
                avatar_path=self.avatar_path,
                name=self.sender_name,
                size=36,
                is_user=False,
            )
        )
        layout.addWidget(self.avatar_lbl, alignment=Qt.AlignmentFlag.AlignTop)

        # 2. Glassmorphic Bubble
        self.bubble = QFrame(self)
        self.bubble.setObjectName("TypingLoaderBubble")
        self.bubble.setStyleSheet("""
            #TypingLoaderBubble {
                background-color: rgba(28, 30, 38, 0.82);
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 16px;
                border-top-left-radius: 4px;
                padding: 8px 14px;
            }
        """)

        bubble_layout = QHBoxLayout(self.bubble)
        bubble_layout.setContentsMargins(4, 2, 4, 2)
        bubble_layout.setSpacing(4)

        self.lbl_text = QLabel(self.action_text, self.bubble)
        self.lbl_text.setStyleSheet("color: #38BDF8; font-size: 12px; font-weight: 500; background: transparent;")
        bubble_layout.addWidget(self.lbl_text)

        self.lbl_dots = QLabel(".", self.bubble)
        self.lbl_dots.setFixedWidth(24)
        self.lbl_dots.setStyleSheet("color: #00F0FF; font-size: 14px; font-weight: bold; background: transparent;")
        bubble_layout.addWidget(self.lbl_dots)

        layout.addWidget(self.bubble, alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)

        # Dynamic Animation timer (every 350 ms: . -> .. -> ... -> "")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._animate_tick)
        self.timer.start(350)

    def _animate_tick(self):
        self.dot_count = (self.dot_count + 1) % 4
        self.lbl_dots.setText("." * self.dot_count)

    def stop_animation(self):
        """Stops the animation timer cleanly."""
        self.cleanup()

    def cleanup(self):
        """Stops the animation timer cleanly."""
        if hasattr(self, "timer") and self.timer.isActive():
            self.timer.stop()

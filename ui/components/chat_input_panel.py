"""
Chat Input Panel Component for NeonRoute.
Encapsulates the bottom input capsule, attachment chips, action buttons
(Attach, Mic, Emoji), and ChatInputBox.
Modernized with QFluentWidgets components under Agentrules.md.
"""

from pathlib import Path
from typing import List, Optional, TYPE_CHECKING
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QCursor, QColor
from PyQt6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QWidget, QGraphicsDropShadowEffect
)
from qfluentwidgets import (
    TransparentToolButton,
    FluentIcon as FIF,
    ToolTipFilter,
    ToolTipPosition,
)
from ui.components.input_box import ChatInputBox
from ui.components.chat_model_selector import (
    ChatModelPopover,
    ChatModelViewState,
)

if TYPE_CHECKING:
    from ui.main_window import MainWindow


class ChatInputPanel(QFrame):
    chat_model_override_changed = pyqtSignal(str)
    chat_thinking_override_changed = pyqtSignal(str)

    def __init__(self, window: 'MainWindow', parent=None):
        super().__init__(parent or window)
        self.window = window
        self.attached_files: List[Path] = []
        self._model_popover: Optional[ChatModelPopover] = None
        self._chat_model_state: ChatModelViewState = ChatModelViewState.build_preview_state(window)
        self.setObjectName("InputAreaContainer")
        self._setup_style()
        self._setup_ui()

    def _setup_style(self):
        self.setStyleSheet("""
            QFrame#InputAreaContainer {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(16, 22, 36, 0.72), stop:1 rgba(10, 14, 22, 0.82));
                border: 1px solid rgba(255, 255, 255, 0.10);
                border-bottom: 2px solid rgba(0, 0, 0, 0.55);
                border-radius: 14px;
                margin: 0px 14px 12px 14px;
            }
            TransparentToolButton#AttachButton,
            TransparentToolButton#MicButton,
            TransparentToolButton#EmojiButton {
                border-radius: 9px;
                border: 1px solid transparent;
            }
            TransparentToolButton#AttachButton:hover,
            TransparentToolButton#MicButton:hover,
            TransparentToolButton#EmojiButton:hover {
                background-color: rgba(0, 240, 255, 0.12);
                border: 1px solid rgba(0, 240, 255, 0.35);
            }
            TransparentToolButton#AttachButton:pressed,
            TransparentToolButton#MicButton:pressed,
            TransparentToolButton#EmojiButton:pressed {
                background-color: rgba(0, 240, 255, 0.22);
                border: 1px solid #00F0FF;
            }
        """)

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        # 1. Attachments Chips Container
        self.attachments_container = QWidget(self)
        self.attachments_layout = QHBoxLayout(self.attachments_container)
        self.attachments_layout.setContentsMargins(0, 0, 0, 0)
        self.attachments_layout.setSpacing(6)
        self.attachments_container.setVisible(False)
        layout.addWidget(self.attachments_container)

        # 2. Main Input Row
        edit_row = QHBoxLayout()
        edit_row.setSpacing(6)
        edit_row.setContentsMargins(0, 0, 0, 0)

        # Attach button
        attach_icon = getattr(FIF, "ATTACH", getattr(FIF, "DOCUMENT", FIF.PIN))
        self.btn_attach = TransparentToolButton(attach_icon, self)
        self.btn_attach.setObjectName("AttachButton")
        self.btn_attach.setToolTip("Прикрепить файл или изображение")
        self.btn_attach.setFixedSize(34, 34)
        self.btn_attach.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_attach.installEventFilter(
            ToolTipFilter(self.btn_attach, showDelay=300, position=ToolTipPosition.TOP)
        )
        self.btn_attach.clicked.connect(self.window._select_attachment)
        edit_row.addWidget(self.btn_attach, alignment=Qt.AlignmentFlag.AlignBottom)

        # Mic (voice input) button
        self.btn_mic = TransparentToolButton(FIF.MICROPHONE, self)
        self.btn_mic.setObjectName("MicButton")
        self.btn_mic.setToolTip("Голосовой ввод (Faster-Whisper)")
        self.btn_mic.setFixedSize(34, 34)
        self.btn_mic.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_mic.installEventFilter(
            ToolTipFilter(self.btn_mic, showDelay=300, position=ToolTipPosition.TOP)
        )
        self.btn_mic.clicked.connect(self.window._toggle_voice_input)

        # Intercept setText to support STT recording indicator ("🔴" / "🎙️") seamlessly
        orig_mic_setText = self.btn_mic.setText

        def _mic_setText(text: str):
            if text == "🔴":
                self.btn_mic.setStyleSheet("""
                    TransparentToolButton#MicButton {
                        background-color: rgba(255, 0, 127, 0.28);
                        border: 1px solid #FF007F;
                        border-radius: 9px;
                    }
                """)
            else:
                self.btn_mic.setStyleSheet("")
                self.btn_mic.setIcon(FIF.MICROPHONE)
            orig_mic_setText(text)

        self.btn_mic.setText = _mic_setText
        edit_row.addWidget(self.btn_mic, alignment=Qt.AlignmentFlag.AlignBottom)

        # Emoji button
        emoji_icon = getattr(FIF, "EMOJI_TAB_SYM", getattr(FIF, "EMOJI_TAB_SYMBOLS", FIF.CHAT))
        self.btn_emoji = TransparentToolButton(emoji_icon, self)
        self.btn_emoji.setObjectName("EmojiButton")
        self.btn_emoji.setToolTip("Вставить эмодзи")
        self.btn_emoji.setFixedSize(34, 34)
        self.btn_emoji.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_emoji.installEventFilter(
            ToolTipFilter(self.btn_emoji, showDelay=300, position=ToolTipPosition.TOP)
        )
        self.btn_emoji.clicked.connect(self.window._show_emoji_picker)
        edit_row.addWidget(self.btn_emoji, alignment=Qt.AlignmentFlag.AlignBottom)

        # Chat input text box
        self.input_box = ChatInputBox(self)
        self.input_box.send_requested.connect(self.window._on_send_clicked)
        self.input_box.stop_requested.connect(self.window._on_stop_clicked)
        self.input_box.image_pasted.connect(self.window._on_image_pasted)
        self.input_box.files_dropped.connect(self.window._on_files_dropped)
        edit_row.addWidget(self.input_box, stretch=1)

        # Per-chat model & thinking selector pill inside input box left of send button
        self.model_selector_btn = self.input_box.model_pill
        self.model_selector_btn.set_state(self._chat_model_state)
        self.model_selector_btn.clicked.connect(self._toggle_model_popover)

        layout.addLayout(edit_row)

    # --- Per-Chat Model & Thinking Selector Scaffold ---
    def set_busy(self, is_busy: bool) -> None:
        busy = bool(is_busy)
        self.input_box.set_busy(busy)
        if busy and self._model_popover is not None and self._model_popover.isVisible():
            self._model_popover.close()

    def set_chat_model_view_state(self, state: ChatModelViewState) -> None:
        self._chat_model_state = state
        self.model_selector_btn.set_state(state)
        if self._model_popover is not None and self._model_popover.isVisible():
            self._model_popover.set_state(state)

    def _ensure_model_popover(self) -> ChatModelPopover:
        if self._model_popover is None:
            pop = ChatModelPopover(
                window=self.window,
                target_input=self.input_box,
                parent=self,
            )
            pop.model_selected.connect(self._on_popover_model_selected)
            pop.thinking_mode_selected.connect(self._on_popover_thinking_selected)
            pop.closed.connect(self._on_popover_closed)
            self._model_popover = pop
        return self._model_popover

    def _toggle_model_popover(self) -> None:
        if getattr(self.input_box, "is_busy", False) or not self.model_selector_btn.isEnabled():
            return
        pop = self._ensure_model_popover()
        if pop.isVisible():
            pop.close()
            return
        if self.window is not None and hasattr(self.window, "_build_chat_model_view_state"):
            try:
                self._chat_model_state = self.window._build_chat_model_view_state()
                self.model_selector_btn.set_state(self._chat_model_state)
            except Exception:
                pass
        pop.set_state(self._chat_model_state)
        self.model_selector_btn.set_open(True)
        pop.show_above_widget(self.model_selector_btn, align_widget=self.model_selector_btn)

    def _on_popover_model_selected(self, model_id: str) -> None:
        self._chat_model_state.selected_model_id = str(model_id or "").strip()
        self.model_selector_btn.set_state(self._chat_model_state)
        self.chat_model_override_changed.emit(self._chat_model_state.selected_model_id)

    def _on_popover_thinking_selected(self, mode: str) -> None:
        norm = str(mode or "auto").strip().lower()
        if norm not in ("auto", "on", "off"):
            norm = "auto"
        self._chat_model_state.thinking_mode = norm
        self.model_selector_btn.set_state(self._chat_model_state)
        self.chat_thinking_override_changed.emit(norm)

    def _on_popover_closed(self) -> None:
        self.model_selector_btn.set_open(False)

    # --- Attachment Management ---
    def add_attachment(self, file_path: Path):
        if file_path not in self.attached_files:
            self.attached_files.append(file_path)
            self.update_attachments_ui()

    def remove_attachment(self, file_path: Path):
        if file_path in self.attached_files:
            self.attached_files.remove(file_path)
            self.update_attachments_ui()

    def clear_attachments(self):
        self.attached_files.clear()
        self.update_attachments_ui()

    def update_attachments_ui(self):
        while self.attachments_layout.count():
            item = self.attachments_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not self.attached_files:
            self.attachments_container.setVisible(False)
            self.input_box.set_has_attachments(False)
            return

        self.input_box.set_has_attachments(True)
        self.attachments_container.setVisible(True)

        for f in self.attached_files:
            chip = QFrame(self.attachments_container)
            chip.setStyleSheet("""
                QFrame {
                    background-color: rgba(30, 41, 59, 0.75);
                    border: 1px solid rgba(0, 240, 255, 0.35);
                    border-radius: 12px;
                }
                QFrame:hover {
                    border-color: rgba(0, 240, 255, 0.60);
                    background-color: rgba(30, 41, 59, 0.90);
                }
            """)
            c_layout = QHBoxLayout(chip)
            c_layout.setContentsMargins(8, 3, 6, 3)
            c_layout.setSpacing(6)

            suffix = f.suffix.lower()
            if suffix in ('.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif'):
                icon_prefix = "🖼️"
            else:
                icon_prefix = "📄"

            display_name = f.name if len(f.name) <= 18 else f.name[:15] + "..."
            lbl = QLabel(f"{icon_prefix} {display_name}", chip)
            lbl.setStyleSheet("color: #F1F5F9; font-size: 12px; font-weight: 500; background: transparent; border: none;")
            c_layout.addWidget(lbl)

            rm_btn = QPushButton("✕", chip)
            rm_btn.setFixedSize(18, 18)
            rm_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            rm_btn.setToolTip(f"Удалить {f.name}")
            rm_btn.installEventFilter(
                ToolTipFilter(rm_btn, showDelay=300, position=ToolTipPosition.TOP)
            )
            rm_btn.setStyleSheet("""
                QPushButton {
                    background: transparent;
                    border: none;
                    color: #94A3B8;
                    font-size: 11px;
                    font-weight: bold;
                    border-radius: 9px;
                    padding: 0px;
                }
                QPushButton:hover {
                    background-color: rgba(255, 0, 127, 0.25);
                    color: #FF007F;
                }
                QPushButton:pressed {
                    background-color: rgba(255, 0, 127, 0.45);
                    color: #FFFFFF;
                }
            """)
            rm_btn.clicked.connect(lambda checked=False, target=f: self.remove_attachment(target))
            c_layout.addWidget(rm_btn)

            self.attachments_layout.addWidget(chip)

        self.attachments_layout.addStretch()

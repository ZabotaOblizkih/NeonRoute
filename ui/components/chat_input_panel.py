"""
Chat Input Panel Component for NeonRoute.
Encapsulates the bottom input capsule, attachment chips, action buttons
(Attach, Mic, Emoji), and ChatInputBox.
Modernized with QFluentWidgets components under Agentrules.md.
"""

from pathlib import Path
from typing import List, Optional, TYPE_CHECKING
from PyQt6.QtCore import Qt, pyqtSignal, QSize, QPoint
from PyQt6.QtGui import QCursor, QColor, QAction
from PyQt6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QWidget
)
from qfluentwidgets import (
    TransparentToolButton,
    FluentIcon as FIF,
    RoundMenu,
    ToolTipFilter,
    ToolTipPosition,
)
from ui.common.palette_utils import extract_adaptive_palette
from ui.components.input_box import ChatInputBox
from ui.widgets.dsh_todo_panel import DshTodoPanel
from ui.components.chat_model_selector import (
    ChatModelPopover,
    ChatModelViewState,
    _hex_to_rgba,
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
        self._is_recording: bool = False
        self._palette: dict = extract_adaptive_palette(self._resolve_window_bg_pixmap())
        self.setObjectName("InputAreaContainer")
        self._setup_ui()
        self._setup_style()

    def _resolve_window_bg_pixmap(self):
        win = self.window
        if win is None:
            return None
        pix = getattr(win, "_session_bg_pixmap", None)
        if pix is not None and not pix.isNull():
            return pix
        pix = getattr(win, "background_pixmap", None)
        if pix is not None and not pix.isNull():
            return pix
        return None

    def apply_adaptive_palette(self, pixmap=None) -> None:
        """Update composer card and controls to harmonize with the current background."""
        self._palette = extract_adaptive_palette(pixmap)
        self._setup_style()
        if hasattr(self, "input_box") and self.input_box is not None:
            self.input_box.apply_palette(self._palette)
        if hasattr(self, "model_selector_btn") and self.model_selector_btn is not None:
            self.model_selector_btn.apply_palette(self._palette)

    def _setup_style(self):
        pal = self._palette or extract_adaptive_palette(None)
        card_bg = _hex_to_rgba(pal.get("bg", "#161B26"), 0.80)
        card_border = _hex_to_rgba(pal.get("card_border", "#334155"), 0.55)
        plus_bg = _hex_to_rgba(pal.get("card", "#21293B"), 0.85)
        plus_hover = _hex_to_rgba(pal.get("card_hover", "#273144"), 0.96)
        plus_press = _hex_to_rgba(pal.get("accent", "#6366F1"), 0.25)
        text_primary = pal.get("text_primary", "#F8FAFC")

        self.setStyleSheet(f"""
            QFrame#InputAreaContainer {{
                background-color: {card_bg};
                border: 1px solid {card_border};
                border-radius: 18px;
                margin: 0px 14px 12px 14px;
            }}
        """)

        if hasattr(self, "btn_plus") and self.btn_plus is not None:
            self.btn_plus.setIcon(FIF.ADD.colored(QColor(text_primary), QColor(text_primary)))
            self.btn_plus.setToolTip("Вложения и эмодзи")
            self.btn_plus.setStyleSheet(f"""
                TransparentToolButton#PlusMenuButton {{
                    background-color: {plus_bg};
                    border: none;
                    border-radius: 15px;
                }}
                TransparentToolButton#PlusMenuButton:hover {{
                    background-color: {plus_hover};
                    border: none;
                }}
                TransparentToolButton#PlusMenuButton:pressed {{
                    background-color: {plus_press};
                    border: none;
                }}
            """)

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        # 0. Per-session DSH todo/write snapshot (hidden until a non-empty list arrives)
        self.todo_panel = DshTodoPanel(self)
        layout.addWidget(self.todo_panel)

        # 1. Attachments Chips Container
        self.attachments_container = QWidget(self)
        self.attachments_layout = QHBoxLayout(self.attachments_container)
        self.attachments_layout.setContentsMargins(0, 0, 0, 0)
        self.attachments_layout.setSpacing(6)
        self.attachments_container.setVisible(False)
        layout.addWidget(self.attachments_container)

        # 2. Hidden proxy buttons kept alive for external bindings & recording signals
        attach_icon = getattr(FIF, "ATTACH", getattr(FIF, "DOCUMENT", FIF.PIN))
        self.btn_attach = TransparentToolButton(attach_icon, self)
        self.btn_attach.setObjectName("AttachButton")
        self.btn_attach.setToolTip("Прикрепить файл или изображение")
        self.btn_attach.setFixedSize(34, 34)
        self.btn_attach.clicked.connect(self.window._select_attachment)
        self.btn_attach.hide()

        self.btn_mic = TransparentToolButton(FIF.MICROPHONE, self)
        self.btn_mic.setObjectName("MicButton")
        self.btn_mic.setToolTip("Голосовой ввод (Faster-Whisper)")
        self.btn_mic.setFixedSize(34, 34)
        self.btn_mic.clicked.connect(self.window._toggle_voice_input)
        self.btn_mic.hide()

        # Intercept setText to support STT recording indicator ("🔴" / "🎙️") seamlessly
        orig_mic_setText = self.btn_mic.setText

        def _mic_setText(text: str):
            self._is_recording = (text == "🔴")
            if hasattr(self, "input_box") and self.input_box is not None:
                self.input_box.set_recording(self._is_recording)
            orig_mic_setText(text)

        self.btn_mic.setText = _mic_setText

        emoji_icon = getattr(FIF, "EMOJI_TAB_SYM", getattr(FIF, "EMOJI_TAB_SYMBOLS", FIF.CHAT))
        self.btn_emoji = TransparentToolButton(emoji_icon, self)
        self.btn_emoji.setObjectName("EmojiButton")
        self.btn_emoji.setToolTip("Вставить эмодзи")
        self.btn_emoji.setFixedSize(34, 34)
        self.btn_emoji.clicked.connect(self.window._show_emoji_picker)
        self.btn_emoji.hide()

        # 3. Top Row: Full-width seamless input field
        self.input_box = ChatInputBox(self)
        self.input_box.set_toolbar_mode(True)
        self.input_box.apply_palette(self._palette)
        self.input_box.send_requested.connect(self.window._on_send_clicked)
        self.input_box.stop_requested.connect(self.window._on_stop_clicked)
        self.input_box.voice_requested.connect(self.btn_mic.click)
        self.input_box.image_pasted.connect(self.window._on_image_pasted)
        self.input_box.files_dropped.connect(self.window._on_files_dropped)
        layout.addWidget(self.input_box)

        # 4. Bottom Toolbar Row: [+]   ...   [Model v] [↑]
        toolbar_row = QHBoxLayout()
        toolbar_row.setContentsMargins(2, 0, 0, 0)
        toolbar_row.setSpacing(6)
        self._toolbar_row = toolbar_row

        self.btn_plus = TransparentToolButton(FIF.ADD, self)
        self.btn_plus.setObjectName("PlusMenuButton")
        self.btn_plus.setFixedSize(30, 30)
        self.btn_plus.setIconSize(QSize(14, 14))
        self.btn_plus.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_plus.installEventFilter(
            ToolTipFilter(self.btn_plus, showDelay=300, position=ToolTipPosition.TOP)
        )
        self.btn_plus.clicked.connect(self._show_plus_menu)
        toolbar_row.addWidget(self.btn_plus, alignment=Qt.AlignmentFlag.AlignVCenter)

        toolbar_row.addStretch(1)

        # Per-chat model & thinking selector pill moved to bottom toolbar left of send button
        self.model_selector_btn = self.input_box.model_pill
        self.model_selector_btn.setParent(self)
        self.model_selector_btn.set_state(self._chat_model_state)
        self.model_selector_btn.apply_palette(self._palette)
        self.model_selector_btn.clicked.connect(self._toggle_model_popover)
        toolbar_row.addWidget(self.model_selector_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        # Circular send/stop action button moved to far right of bottom toolbar
        action_btn = self.input_box.action_btn
        action_btn.setParent(self)
        action_btn.show()
        toolbar_row.addWidget(action_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        layout.addLayout(toolbar_row)

    def _show_plus_menu(self) -> None:
        menu = RoundMenu(parent=self)
        attach_icon = getattr(FIF, "ATTACH", getattr(FIF, "DOCUMENT", FIF.PIN))
        emoji_icon = getattr(FIF, "EMOJI_TAB_SYM", getattr(FIF, "EMOJI_TAB_SYMBOLS", FIF.CHAT))

        act_attach = QAction(attach_icon.icon(), "Прикрепить файл", menu)
        act_attach.triggered.connect(self.btn_attach.click)
        menu.addAction(act_attach)

        act_emoji = QAction(emoji_icon.icon(), "Эмодзи", menu)
        act_emoji.triggered.connect(self.btn_emoji.click)
        menu.addAction(act_emoji)

        anchor = self.btn_plus.mapToGlobal(QPoint(0, 0))
        menu_h = menu.sizeHint().height()
        menu.exec(QPoint(anchor.x(), max(0, anchor.y() - menu_h - 6)))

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

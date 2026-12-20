"""
Sidebar Widget Component for NeonRoute.
Contains Brand Header, Roleplay Character Card,
LM Studio Model Selector, Chat Sessions List, and Quick Storage buttons.
Modernized with QFluentWidgets components under Agentrules.md.
"""

import os
import logging
from pathlib import Path
from typing import TYPE_CHECKING
from PyQt6.QtCore import Qt, pyqtSignal, QSize, QPointF, QRectF
from PyQt6.QtGui import QCursor, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QLabel,
    QListWidget, QSizePolicy
)
from qfluentwidgets import (
    ComboBox,
    PushButton,
    TransparentToolButton,
    FluentIcon as FIF,
    IconWidget,
    ToolTipFilter,
    ToolTipPosition,
)
from config import WORKSPACE_DIR, OUTPUTS_DIR

logger = logging.getLogger("NeonRoute.SidebarWidget")

if TYPE_CHECKING:
    from ui.main_window import MainWindow


def _create_new_session_icon(color: str = "#E2E8F0", size: int = 64) -> QIcon:
    """Create a crisp hi-DPI Fluent speech-bubble-with-plus icon."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color))
        pen.setWidthF(size * 0.075)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # Rounded speech bubble arc with a subtle bottom-left tail
        rect = QRectF(size * 0.14, size * 0.14, size * 0.72, size * 0.68)
        path = QPainterPath()
        path.moveTo(size * 0.30, size * 0.76)
        path.lineTo(size * 0.18, size * 0.86)
        path.lineTo(size * 0.22, size * 0.68)
        path.arcTo(rect, 212, -310)
        path.closeSubpath()
        painter.drawPath(path)

        # Centered '+' inside the bubble
        cx = size * 0.50
        cy = size * 0.48
        arm = size * 0.15
        painter.drawLine(QPointF(cx - arm, cy), QPointF(cx + arm, cy))
        painter.drawLine(QPointF(cx, cy - arm), QPointF(cx, cy + arm))
    finally:
        painter.end()
    return QIcon(pix)


class SidebarWidget(QFrame):
    # Сигнал запроса открытия галереи компаньонов
    character_gallery_requested = pyqtSignal()

    def __init__(self, window: 'MainWindow'):
        super().__init__(window)
        self.window = window
        self.setObjectName("SidebarWidget")
        self.setMinimumWidth(260)
        self.setMaximumWidth(320)
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 6, 14, 14)
        layout.setSpacing(14)

        # Brand Header removed for clean minimalist layout

        # 2. Character Card Panel (Roleplay Mode)
        self.char_card_widget = QFrame(self)
        self.char_card_widget.setObjectName("CharCardPanel")
        self.char_card_widget.setStyleSheet(
            "#CharCardPanel { background-color: #131A28; border: 1px solid #1E2B42; border-radius: 8px; padding: 8px; }"
        )
        self.char_card_widget.setMaximumWidth(260)
        char_layout = QVBoxLayout(self.char_card_widget)
        char_layout.setContentsMargins(8, 8, 8, 8)
        char_layout.setSpacing(8)

        char_hdr_row = QHBoxLayout()
        char_hdr_row.setContentsMargins(0, 0, 0, 0)
        char_hdr_row.setSpacing(6)
        char_icon = IconWidget(FIF.PEOPLE, self.char_card_widget)
        char_icon.setFixedSize(16, 16)
        char_hdr_row.addWidget(char_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.char_name_lbl = QLabel("Персонаж не выбран", self.char_card_widget)
        self.char_name_lbl.setStyleSheet("color: #FF007F; font-weight: bold; font-size: 13px;")
        char_hdr_row.addWidget(self.char_name_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        char_layout.addLayout(char_hdr_row)

        self.btn_campaign_info = PushButton("📜 Правила мира и Лор ↗", self.char_card_widget)
        self.btn_campaign_info.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_campaign_info.setMaximumWidth(240)
        self.btn_campaign_info.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.btn_campaign_info.clicked.connect(self.window._open_campaign_info_dialog)
        char_layout.addWidget(self.btn_campaign_info)

        self.btn_load_character = PushButton("🎴 Выбор компаньона", self.char_card_widget)
        self.btn_load_character.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_load_character.setMaximumWidth(240)
        self.btn_load_character.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.btn_load_character.clicked.connect(self.character_gallery_requested.emit)
        char_layout.addWidget(self.btn_load_character)

        self.char_card_widget.setVisible(False)
        layout.addWidget(self.char_card_widget)

        # Backward compatibility placeholders
        self.lm_combo = None
        self.btn_refresh_models = None

        # 4. Chat Sessions List
        chats_header = QHBoxLayout()
        chats_header.setContentsMargins(6, 2, 6, 4)
        chats_header.setSpacing(0)

        self.btn_new_chat = PushButton("", self)
        self.btn_new_chat.setFixedHeight(36)
        self.btn_new_chat.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.btn_new_chat.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_new_chat.setStyleSheet("""
            PushButton {
                background-color: rgba(255, 255, 255, 0.05);
                border: 1px solid rgba(255, 255, 255, 0.10);
                border-radius: 10px;
                padding: 0px 14px;
            }
            PushButton:hover {
                background-color: rgba(255, 255, 255, 0.10);
                border: 1px solid rgba(255, 255, 255, 0.16);
            }
            PushButton:pressed {
                background-color: rgba(255, 255, 255, 0.04);
                border: 1px solid rgba(255, 255, 255, 0.10);
            }
        """)
        btn_inner = QHBoxLayout(self.btn_new_chat)
        btn_inner.setContentsMargins(0, 0, 0, 0)
        btn_inner.setSpacing(8)
        btn_inner.setAlignment(Qt.AlignmentFlag.AlignCenter)

        new_chat_icon_lbl = QLabel(self.btn_new_chat)
        new_chat_icon_lbl.setFixedSize(16, 16)
        new_chat_icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        new_chat_icon_lbl.setStyleSheet("background: transparent; border: none;")
        new_chat_icon_lbl.setPixmap(_create_new_session_icon("#E2E8F0", 64).pixmap(16, 16))
        btn_inner.addWidget(new_chat_icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        new_chat_text_lbl = QLabel("Новая сессия", self.btn_new_chat)
        new_chat_text_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        new_chat_text_lbl.setStyleSheet(
            "color: #F1F5F9; "
            "font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif; "
            "font-size: 13px; "
            "font-weight: 500; "
            "background: transparent; "
            "border: none;"
        )
        btn_inner.addWidget(new_chat_text_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_new_chat.clicked.connect(self._handle_new_chat_clicked)
        chats_header.addWidget(self.btn_new_chat)
        layout.addLayout(chats_header)

        self.chat_list_widget = QListWidget(self)
        self.chat_list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chat_list_widget.setStyleSheet("""
            QListWidget {
                background-color: transparent;
                border: none;
                color: #CBD5E1;
                outline: none;
                padding: 2px 0px;
            }
            QListWidget:focus {
                outline: none;
            }
            /* Fluent flat borderless rows */
            QListWidget::item {
                background-color: transparent;
                border: none;
                border-radius: 8px;
                margin: 1px 6px;
                padding: 2px 4px;
                outline: none;
            }
            QListWidget::item:hover {
                background-color: rgba(255, 255, 255, 0.06);
                border: none;
            }
            QListWidget::item:selected {
                background-color: rgba(255, 255, 255, 0.11);
                border: none;
                border-radius: 8px;
                color: #FFFFFF;
            }
            QListWidget::item:selected:hover {
                background-color: rgba(255, 255, 255, 0.15);
                border: none;
            }
        """)
        self.chat_list_widget.itemClicked.connect(self.window._on_chat_list_item_clicked)
        layout.addWidget(self.chat_list_widget)

        # 5. Quick Storage Actions
        storage_row = QHBoxLayout()
        storage_row.setSpacing(8)
        storage_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        btn_open_workspace = TransparentToolButton(FIF.FOLDER, self)
        btn_open_workspace.setToolTip("Рабочая папка песочницы (workspace)")
        btn_open_workspace.setFixedSize(34, 34)
        btn_open_workspace.installEventFilter(
            ToolTipFilter(btn_open_workspace, showDelay=300, position=ToolTipPosition.TOP)
        )
        btn_open_workspace.clicked.connect(lambda: SidebarWidget._safe_open_folder(WORKSPACE_DIR))

        btn_open_outputs = TransparentToolButton(FIF.PHOTO, self)
        btn_open_outputs.setToolTip("Папка сгенерированных изображений (outputs)")
        btn_open_outputs.setFixedSize(34, 34)
        btn_open_outputs.installEventFilter(
            ToolTipFilter(btn_open_outputs, showDelay=300, position=ToolTipPosition.TOP)
        )
        btn_open_outputs.clicked.connect(lambda: SidebarWidget._safe_open_folder(OUTPUTS_DIR))

        self.btn_mobile_server = TransparentToolButton(FIF.WIFI, self)
        self.btn_mobile_server.setToolTip("Запуск мобильного сервера")
        self.btn_mobile_server.setFixedSize(34, 34)
        self.btn_mobile_server.installEventFilter(
            ToolTipFilter(self.btn_mobile_server, showDelay=300, position=ToolTipPosition.TOP)
        )
        self.btn_mobile_server.clicked.connect(self._on_mobile_server_clicked)

        self.btn_settings = TransparentToolButton(FIF.SETTING, self)
        self.btn_settings.setToolTip("Параметры и настройки")
        self.btn_settings.setFixedSize(34, 34)
        self.btn_settings.installEventFilter(
            ToolTipFilter(self.btn_settings, showDelay=300, position=ToolTipPosition.TOP)
        )
        self.btn_settings.clicked.connect(self._on_settings_clicked)

        storage_row.addWidget(btn_open_workspace)
        storage_row.addWidget(btn_open_outputs)
        storage_row.addWidget(self.btn_mobile_server)
        storage_row.addWidget(self.btn_settings)
        layout.addLayout(storage_row)


    def _on_mobile_server_clicked(self):
        """Запускает мобильный сервер или открывает QR-окно управления."""
        if hasattr(self.window, "_on_mobile_server_clicked"):
            self.window._on_mobile_server_clicked()

    def update_mobile_server_state(self, is_running: bool):
        """Обновляет подсветку и подсказку кнопки мобильного сервера."""
        if not hasattr(self, "btn_mobile_server") or self.btn_mobile_server is None:
            return
        if is_running:
            self.btn_mobile_server.setToolTip("Мобильный сервер запущен (показать QR-код / остановить)")
            self.btn_mobile_server.setStyleSheet("""
                TransparentToolButton {
                    background-color: rgba(0, 240, 255, 0.14);
                    border: 1px solid rgba(0, 240, 255, 0.45);
                    border-radius: 6px;
                }
                TransparentToolButton:hover {
                    background-color: rgba(0, 240, 255, 0.24);
                }
            """)
        else:
            self.btn_mobile_server.setToolTip("Запуск мобильного сервера")
            self.btn_mobile_server.setStyleSheet("")

    def _on_settings_clicked(self):
        """Открывает неоновое меню настроек по клику на шестеренку."""
        if hasattr(self.window, "_open_main_settings_menu"):
            self.window._open_main_settings_menu(self.btn_settings)

    def update_companion_state(self, is_roleplay: bool, active_character=None, has_user_messages: bool = False):
        """Управляет видимостью и текстом карточки компаньона без раздувания геометрии."""
        self.char_card_widget.setVisible(is_roleplay)
        if not is_roleplay:
            return

        if active_character:
            char_name = getattr(active_character, "name", "Компаньон")
            self.char_name_lbl.setText(char_name)
            self.btn_campaign_info.setEnabled(True)
            self.btn_campaign_info.setText("📜 Правила мира и Лор ↗")
            self.btn_campaign_info.setToolTip("Просмотреть лор, правила мира и системный контекст")

            if has_user_messages:
                self.btn_load_character.setEnabled(False)
                self.btn_load_character.setText("🔒 Персонаж зафиксирован")
                self.btn_load_character.setToolTip("Смена персонажа заблокирована после старта диалога. Для выбора другого начните новый чат.")
            else:
                self.btn_load_character.setEnabled(True)
                self.btn_load_character.setText("🎴 Сменить компаньона")
                self.btn_load_character.setToolTip("Выбрать другую карточку персонажа из галереи")
        else:
            self.char_name_lbl.setText("Компаньон не выбран")
            self.btn_campaign_info.setEnabled(False)
            self.btn_campaign_info.setText("📜 Модуль не загружен")
            self.btn_campaign_info.setToolTip("Выберите персонажа для загрузки лора")

            self.btn_load_character.setEnabled(True)
            self.btn_load_character.setText("🎴 Выбор компаньона")
            self.btn_load_character.setToolTip("Открыть галерею персонажей")

    def _handle_new_chat_clicked(self):
        """Открытие диалога NewChatDialog с выбором целевого режима (РП / Ассистент / Инженер)."""
        if hasattr(self.window, "show_new_chat_dialog"):
            self.window.show_new_chat_dialog()
        elif hasattr(self.window, "_open_new_chat_dialog"):
            self.window._open_new_chat_dialog()
        else:
            from ui.dialogs.new_chat_dialog import NewChatDialog
            from PyQt6.QtCore import QPoint
            from PyQt6.QtWidgets import QDialog
            dlg = NewChatDialog(parent=self.window)
            btn = self.btn_new_chat
            pos = btn.mapToGlobal(QPoint(0, btn.height() + 4))
            dlg.move(pos)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_mode:
                if hasattr(self.window, "create_chat"):
                    self.window.create_chat(mode=dlg.selected_mode)

    @staticmethod
    def _safe_open_folder(folder_path):
        try:
            p = Path(folder_path)
            p.mkdir(parents=True, exist_ok=True)
            os.startfile(str(p.resolve()))
        except Exception as e:
            logger.warning(f"[Sidebar] Не удалось открыть папку {folder_path}: {e}")

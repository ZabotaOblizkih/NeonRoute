"""
Chat Header Bar Component for NeonRoute.
Contains Avatar, Title, Status Label, Scene Background Menu,
Forge Checkpoint Selector, Export, Audio (TTS), and Fullscreen toggle buttons.
Modernized with QFluentWidgets components under Agentrules.md.
"""

from typing import TYPE_CHECKING
from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtGui import QCursor, QColor
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QVBoxLayout, QLabel, QGraphicsDropShadowEffect
)
from qfluentwidgets import (
    ComboBox,
    DropDownPushButton,
    TransparentToolButton,
    FluentIcon as FIF,
    RoundMenu,
    Action,
    ToolTipFilter,
    ToolTipPosition,
)

from ui.components.web_search_panel import WebSearchPanel, WebSearchPlanetButton

if TYPE_CHECKING:
    from ui.main_window import MainWindow


WEB_SEARCH_POPUP_MARGIN_RIGHT = 14


class HeaderAvatarWidget(QLabel):
    """
    Интерактивный аватар собеседника для ChatHeaderBar.
    Использует физическую глубину и бархатную тень (Ambient Occlusion + Hover Lift)
    вместо плоской кислотной неоновой подсветки.
    Обеспечивает тактильный отклик при нажатии с сохранением кликабельности (ЛКМ / ПКМ).
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(48, 48)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setStyleSheet("""
            QLabel {
                border: none;
                outline: none;
                background: transparent;
                padding: 0px;
                margin: 0px;
            }
        """)

        self._is_hovered = False
        self._is_pressed = False
        self._click_handler = None

    def set_click_handler(self, handler):
        self._click_handler = handler

    def set_hovered(self, hovered: bool):
        self._is_hovered = hovered
        self.update()

    def reset_hover(self):
        self._is_pressed = False
        self.set_hovered(False)

    def enterEvent(self, event):
        self.set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.reset_hover()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        # Тактильный эффект нажатия: аватар визуально мягко прижимается к подложке
        self._is_pressed = True
        self.update()
        if self._click_handler:
            self._click_handler(event)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._is_pressed = False
        if self._is_hovered:
            self.set_hovered(True)
        else:
            self.reset_hover()
        super().mouseReleaseEvent(event)

class ChatHeaderWidget(QFrame):
    def __init__(self, window: 'MainWindow', parent=None):
        super().__init__(parent or window)
        self.window = window
        self.setObjectName("ChatHeaderBar")
        self.setStyleSheet("""
            QFrame#ChatHeaderBar {
                background-color: rgba(15, 19, 28, 0.45);
                border-bottom: 1px solid rgba(255, 255, 255, 0.07);
            }
        """)
        self._setup_ui()

    def _setup_ui(self):
        header_layout = QHBoxLayout(self)
        header_layout.setContentsMargins(16, 6, 16, 6)
        header_layout.setSpacing(12)

        # 1. Avatar (interactive: LMB lightbox, RMB context menu)
        self.avatar_lbl = HeaderAvatarWidget(self)

        def _on_avatar_mouse_press(event):
            self.avatar_lbl.reset_hover()
            if hasattr(self.window, "_on_header_avatar_mouse_press"):
                self.window._on_header_avatar_mouse_press(event)

        self.avatar_lbl.set_click_handler(_on_avatar_mouse_press)
        self.avatar_lbl.mousePressEvent = _on_avatar_mouse_press
        header_layout.addWidget(self.avatar_lbl)

        # 2. Name & Status Info (Glassmorphism styling)
        info_layout = QVBoxLayout()
        info_layout.setSpacing(2)
        info_layout.setContentsMargins(0, 0, 0, 0)

        self.name_lbl = QLabel("Элария", self)
        self.name_lbl.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 14px; background: transparent;")
        self.name_lbl.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.name_lbl.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.name_lbl.customContextMenuRequested.connect(self.window._show_avatar_menu)
        info_layout.addWidget(self.name_lbl)

        self.status_lbl = QLabel("В сети", self)
        self.status_lbl.setStyleSheet("color: #94A3B8; font-size: 11px; background: transparent;")
        info_layout.addWidget(self.status_lbl)
        header_layout.addLayout(info_layout)

        header_layout.addStretch()

        # 3. Scene Background Button & Menu (Roleplay mode)
        self.btn_scene_bg = DropDownPushButton("🖼️ Фон сцены", self)
        self.btn_scene_bg.setToolTip("Управление фоном сцены диалога")
        self.btn_scene_bg.setFixedHeight(34)
        self.btn_scene_bg.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_scene_bg.installEventFilter(
            ToolTipFilter(self.btn_scene_bg, showDelay=300, position=ToolTipPosition.TOP)
        )
        self.btn_scene_bg.setStyleSheet("""
            DropDownPushButton {
                background-color: rgba(255, 255, 255, 0.05);
                border: 1px solid rgba(255, 255, 255, 0.10);
                border-radius: 6px;
                color: #E2E8F0;
                font-size: 12px;
                font-weight: 500;
                padding: 4px 10px;
            }
            DropDownPushButton:hover {
                background-color: rgba(0, 240, 255, 0.12);
                border-color: rgba(0, 240, 255, 0.35);
                color: #00F0FF;
            }
            DropDownPushButton:pressed {
                background-color: rgba(0, 240, 255, 0.08);
            }
        """)

        bg_menu = RoundMenu(parent=self.btn_scene_bg)
        act_choose_bg = Action(FIF.FOLDER, "📁 Выбрать изображение...", parent=self.btn_scene_bg)
        act_choose_bg.triggered.connect(self.window._on_choose_background_clicked)
        bg_menu.addAction(act_choose_bg)

        act_gen_bg = Action(FIF.PALETTE, "🎨 Сгенерировать фон (Forge)", parent=self.btn_scene_bg)
        act_gen_bg.triggered.connect(self.window._on_generate_background_clicked)
        bg_menu.addAction(act_gen_bg)

        bg_menu.addSeparator()

        act_reset_bg = Action(FIF.DELETE, "❌ Сбросить фон", parent=self.btn_scene_bg)
        act_reset_bg.triggered.connect(self.window._on_reset_background_clicked)
        bg_menu.addAction(act_reset_bg)

        self.btn_scene_bg.setMenu(bg_menu)
        self.btn_scene_bg.setVisible(False)
        header_layout.addWidget(self.btn_scene_bg)

        # 3.5. Web Search Fluent globe button + flyout menu (left of role/model selector)
        self.btn_web_search = WebSearchPlanetButton(self)
        self.btn_web_search.setToolTip("Управление веб-поиском и Tavily API Key")
        self.btn_web_search.installEventFilter(
            ToolTipFilter(self.btn_web_search, showDelay=300, position=ToolTipPosition.TOP)
        )
        header_layout.addWidget(self.btn_web_search)

        self.web_search_menu = RoundMenu(parent=self.btn_web_search)
        self.web_search_panel = WebSearchPanel(compact=True)
        self.web_search_panel.setFixedWidth(380)
        self.web_search_panel.adjustSize()
        self.web_search_panel.web_search_changed.connect(self.refresh_web_search_state)
        self.web_search_menu.addWidget(self.web_search_panel, selectable=False)
        self.web_search_menu.aboutToShow.connect(self._refresh_web_search_menu)
        self.btn_web_search.clicked.connect(self._on_web_search_clicked)
        self.refresh_web_search_state()

        # 4. Forge Model Selector Combo
        self.forge_combo = ComboBox(self)
        self.forge_combo.setToolTip("Выбор активной модели для генерации арта (Forge)")
        self.forge_combo.setFixedHeight(34)
        self.forge_combo.setMinimumWidth(190)
        self.forge_combo.installEventFilter(
            ToolTipFilter(self.forge_combo, showDelay=300, position=ToolTipPosition.TOP)
        )

        combined = ["✨ Арт-директор (Авто)"]
        try:
            from services.art_director_config import load_art_director_models
            models_list = load_art_director_models()
        except Exception:
            import json
            from config import DATA_DIR
            json_path = DATA_DIR / "art_director_models.json"
            models_list = []
            if json_path.exists():
                try:
                    with open(json_path, "r", encoding="utf-8-sig") as f:
                        data = json.load(f)
                    models_list = data if isinstance(data, list) else data.get("models", [])
                except Exception:
                    models_list = []

        for prof in models_list:
            if isinstance(prof, dict) and prof.get("active", True) is not False and prof.get("name"):
                name = prof["name"]
                if name not in combined:
                    combined.append(name)

        self.window.available_forge_checkpoints = combined
        self.forge_combo.addItems(combined)
        self.forge_combo.currentTextChanged.connect(self.window._on_forge_model_changed)
        header_layout.addWidget(self.forge_combo)

        # 5. Export Button
        self.btn_export = TransparentToolButton(FIF.DOWNLOAD, self)
        self.btn_export.setToolTip("Экспорт сессии (HTML / JSON / Текст)")
        self.btn_export.setFixedSize(34, 34)
        self.btn_export.installEventFilter(
            ToolTipFilter(self.btn_export, showDelay=300, position=ToolTipPosition.BOTTOM)
        )
        self.btn_export.clicked.connect(self.window._on_action_export_clicked)
        header_layout.addWidget(self.btn_export)

        # 6. Audio (TTS) Button
        self.btn_audio = TransparentToolButton(FIF.MICROPHONE, self)
        self.btn_audio.setToolTip("Озвучить диалог / TTS")
        self.btn_audio.setFixedSize(34, 34)
        self.btn_audio.installEventFilter(
            ToolTipFilter(self.btn_audio, showDelay=300, position=ToolTipPosition.BOTTOM)
        )
        self.btn_audio.clicked.connect(self.window._on_action_audio_clicked)
        header_layout.addWidget(self.btn_audio)

        # 7. Fullscreen Button
        self.btn_fullscreen = TransparentToolButton(self)
        self.btn_fullscreen.setText("⛶")
        self.btn_fullscreen.setToolTip("Полноэкранный режим (F11 / Esc)")
        self.btn_fullscreen.setFixedSize(34, 34)
        self.btn_fullscreen.installEventFilter(
            ToolTipFilter(self.btn_fullscreen, showDelay=300, position=ToolTipPosition.BOTTOM)
        )
        self.btn_fullscreen.clicked.connect(self.window._toggle_fullscreen)
        header_layout.addWidget(self.btn_fullscreen)

        # 8. Inspector (Sandbox) Toggle Button
        self.btn_toggle_inspector = TransparentToolButton(FIF.CODE, self)
        self.btn_toggle_inspector.setToolTip("Панель песочницы / инспектора (Ctrl+B)")
        self.btn_toggle_inspector.setFixedSize(34, 34)
        self.btn_toggle_inspector.installEventFilter(
            ToolTipFilter(self.btn_toggle_inspector, showDelay=300, position=ToolTipPosition.BOTTOM)
        )
        self.btn_toggle_inspector.clicked.connect(self.window.toggle_workspace_inspector)
        header_layout.addWidget(self.btn_toggle_inspector)

    def refresh_web_search_state(self):
        """Refreshes globe state/tooltip from persisted web-search settings."""
        try:
            return self.btn_web_search.refresh_from_service()
        except Exception:
            return None

    def _refresh_web_search_menu(self):
        try:
            self.btn_web_search.refresh_from_service()
            self.web_search_panel.refresh()
        except Exception:
            pass

    def _on_web_search_clicked(self):
        try:
            if self.web_search_menu.isVisible():
                self.web_search_menu.close()
                return
            self.web_search_panel.refresh()
            self.web_search_panel.adjustSize()
            self.web_search_menu.adjustSize()
            pos = self._web_search_popup_position()
            self.web_search_menu.exec(pos, ani=True)
        except Exception:
            pass

    def _web_search_popup_position(self) -> QPoint:
        """Places the flyout below the globe while keeping a window-edge margin."""
        pos = self.btn_web_search.mapToGlobal(
            QPoint(0, self.btn_web_search.height() + 6)
        )
        try:
            parent_window = self.window
            if parent_window is not None and hasattr(parent_window, "geometry"):
                window_rect = parent_window.geometry()
                popup_width = self.web_search_menu.width()
                if popup_width <= 0:
                    popup_width = self.web_search_menu.sizeHint().width()
                # RoundMenu/DropDownMenuAnimationManager offsets the shown menu
                # left by its layout content margin; clamp the *visible* popup.
                try:
                    popup_left_inset = int(
                        self.web_search_menu.layout().contentsMargins().left()
                    )
                except Exception:
                    popup_left_inset = 0
                raw_left = pos.x() - popup_left_inset
                max_left = (
                    window_rect.right()
                    - popup_width
                    - WEB_SEARCH_POPUP_MARGIN_RIGHT
                    + 1
                )
                min_left = window_rect.left() + WEB_SEARCH_POPUP_MARGIN_RIGHT
                if max_left >= min_left:
                    seated_left = max(min(raw_left, max_left), min_left)
                else:
                    seated_left = min_left
                pos.setX(seated_left + popup_left_inset)
        except Exception:
            pass
        return pos

    def shutdown(self):
        """Closes the flyout and waits for any in-flight BYOK key check."""
        try:
            self.web_search_menu.close()
        except Exception:
            pass
        try:
            self.web_search_panel.shutdown()
        except Exception:
            pass

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)

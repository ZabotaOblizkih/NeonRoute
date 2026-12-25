"""
Main Window Controller for NeonRoute
Integrates UI, Task Queue (8GB VRAM safety), Local Backends, and Tool Calling.
"""

import os
import sys
import re
import time
import shutil
import base64
import json
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Optional, Any, Union, TYPE_CHECKING

from PyQt6.QtCore import Qt, QTimer, pyqtSlot, pyqtSignal, QEvent, QThread, QPoint, QPointF
from PyQt6.QtGui import (
    QIcon, QPixmap, QAction, QPainter, QColor,
    QPainterPath, QCursor, QKeySequence, QShortcut, QMouseEvent
)
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QFileDialog, QSplitter, QListWidgetItem,
    QSizePolicy, QApplication, QDialog, QMenu
)
from qframelesswindow import FramelessMainWindow
if sys.platform == "win32":
    from qframelesswindow.windows import WindowsFramelessWindow
from qfluentwidgets import FluentTitleBar

from config import (
    APP_NAME, DEFAULT_LM_STUDIO_URL,
    DEFAULT_FORGE_URL, DEFAULT_TTS_URL,
    VRAM_MONITOR_INTERVAL_MS
)
from services.task_queue import TaskQueueWorker, InferenceTask
from services.lm_studio import LMStudioClient
from services.forge_client import ForgeClient
from services.process_manager import ProcessManager
from services.session_manager import SessionManager
from utils.system_monitor import SystemMonitor
from utils.health_checker import HealthCheckWorker
from utils.config_manager import ConfigManager

if TYPE_CHECKING:
    from services.art_director import ArtDirector
    from services.tts_service import TTSService
    from services.tavern_parser import TavernParser, CharacterCard
    from services.stt_service import AudioInputService
    from ui.log_console import LogConsoleDialog
    from ui.components.workspace_inspector import WorkspaceInspectorWidget

from ui.components.chat_bubble import (
    ChatMessageWidget,
    render_circular_avatar
)
from ui.components.chat_list_item import ChatSessionItemWidget
from ui.components.chat_stream_widget import ChatStreamWidget
from ui.components.typing_loader import TypingLoaderWidget, FloatingChatStatusWidget
from ui.components.bottom_status_bar import BottomStatusBar
from ui.components.search_bar import SearchBarWidget
from ui.components.sidebar_widget import SidebarWidget
from ui.components.chat_header_widget import ChatHeaderWidget
from ui.components.chat_input_panel import ChatInputPanel
from ui.components.scroll_button import FloatingScrollDownButton
from ui.controllers.reminder_controller import ReminderController
from ui.builders.menu_builder import MenuBuilder
from ui.controllers.window_state_controller import WindowStateMixin
from ui.controllers.dialog_controller import DialogControllerMixin
from ui.controllers.task_lifecycle_controller import TaskLifecycleMixin
from ui.controllers.search_controller import ChatSearchMixin
from ui.controllers.avatar_controller import AvatarControllerMixin
from ui.controllers.session_controller import SessionControllerMixin
from ui.builders.chat_bubble_builder import ChatBubbleBuilderMixin
from ui.controllers.chat_flow_controller import ChatFlowControllerMixin
from ui.controllers.roleplay_controller import RoleplayControllerMixin
from services.roleplay_flow_controller import RoleplayFlowControllerMixin
from ui.controllers.assistant_flow_controller import AssistantFlowControllerMixin
from ui.controllers.hardware_engine import HardwareEngineMixin, resolve_server_state_name
from ui.controllers.engineer_controller import EngineerControllerMixin
from ui.controllers.dsh_engineer_controller import DshEngineerControllerMixin
from ui.controllers.header_controller import HeaderStateController
from ui.workers.tool_execution_worker import ToolExecutionWorker
from ui.log_console import setup_global_log_handler
from ui.common.ui_context import UIContext, ServiceReadiness
from ui.common.notification_presenter import LegacyStatusBarAdapter, NotificationPresenter
from services.service_state import ServiceStateStore
from services.telemetry_store import TelemetryStore
from ui.styles import NEON_THEME_QSS

logger = logging.getLogger("NeonRoute.MainWindow")
_DETACHED_UPDATE_WORKERS: set = set()

class MainWindow(
    FramelessMainWindow,
    WindowStateMixin,
    DialogControllerMixin,
    TaskLifecycleMixin,
    ChatSearchMixin,
    AvatarControllerMixin,
    SessionControllerMixin,
    ChatBubbleBuilderMixin,
    ChatFlowControllerMixin,
    AssistantFlowControllerMixin,
    RoleplayControllerMixin,
    RoleplayFlowControllerMixin,
    HardwareEngineMixin,
    EngineerControllerMixin,
    DshEngineerControllerMixin
):
    models_refreshed = pyqtSignal()
    startup_ready = pyqtSignal()
    _startup_milestone_done = pyqtSignal(str)
    _sig_reload_lms = pyqtSignal(float)
    _sig_cancel_lms = pyqtSignal()
    _sig_engineer_plan_card = pyqtSignal(str)
    _sig_engineer_thought = pyqtSignal(str, str, str)
    _sig_inspector_status = pyqtSignal(str, str, int, str)
    _sig_dsh_event = pyqtSignal(str, object)
    _sig_dsh_live_delta = pyqtSignal(str, str, str)
    _sig_dsh_status = pyqtSignal(str, str)
    _sig_dsh_host_request = pyqtSignal(str, object)
    _sig_dsh_run_finished = pyqtSignal(str, object)
    _sig_sessions_loaded = pyqtSignal(int, list)
    _sig_session_switch_loaded = pyqtSignal(int, str, object)
    _sig_deps_checked = pyqtSignal(list)
    _sig_bg_image_loaded = pyqtSignal(str, object)
    _sig_service_state_changed = pyqtSignal(str, str, str)

    def __init__(self):
        super().__init__()
        self.ui_context = UIContext(self)
        self._status_bar_adapter = None
        self.notification_presenter = NotificationPresenter(window=self)
        self.service_state_store = ServiceStateStore(parent=self)
        self.telemetry_store = TelemetryStore(self.service_state_store, parent=self)
        setup_global_log_handler()
        self.setWindowTitle(APP_NAME)
        self._is_initializing = True  # Флаг подавления фоновых триггеров при старте
        self._is_closing = False
        self._shutdown_started = False
        self._sessions_load_generation = 0
        self._sessions_load_lock = threading.RLock()
        self.resize(1200, 820)
        self.setMinimumSize(960, 640)
        try:
            screen = self.screen() or QApplication.primaryScreen()
            if screen:
                avail = screen.availableGeometry()
                geo = self.frameGeometry()
                geo.moveCenter(avail.center())
                self.move(geo.topLeft())
        except Exception:
            pass
        self.setStyleSheet(NEON_THEME_QSS)

        # Аппаратное размытие Mica / Acrylic под Windows 11
        if sys.platform == "win32":
            try:
                self.windowEffect.setMicaEffect(self.winId(), isDarkMode=True)
            except Exception:
                try:
                    self.windowEffect.setAcrylicEffect(self.winId())
                except Exception:
                    pass

        # Config & Preferences
        self.app_config = ConfigManager.load_config()
        self.chat_font_size = self.app_config.get("chat_font_size", 13)
        self.auto_translate = self.app_config.get("auto_translate", False)
        self.active_lms_model = self.app_config.get("active_model", "")

        # Wallpaper & Dimming settings (MainWindow background rendering)
        from ui.common.image_utils import load_display_master_pixmap
        from config import DEFAULT_BACKGROUND_PATH, BACKGROUNDS_DIR, CANONICAL_BACKGROUND_NAME
        self.background_path: Optional[str] = self.app_config.get("background_path", None)
        self.background_dim_opacity: int = self.app_config.get("background_dim_opacity", 140)

        # Выбираем активный фон: кастомный из конфига или защищённый системный по умолчанию
        active_bg_path: Optional[str] = None
        if self.background_path and Path(self.background_path).exists():
            active_bg_path = self.background_path
        elif DEFAULT_BACKGROUND_PATH.exists():
            active_bg_path = str(DEFAULT_BACKGROUND_PATH)
        elif (BACKGROUNDS_DIR / CANONICAL_BACKGROUND_NAME).exists():
            active_bg_path = str(BACKGROUNDS_DIR / CANONICAL_BACKGROUND_NAME)

        self.background_pixmap: Optional[QPixmap] = None
        self._bg_render_cache: Optional[QPixmap] = None
        self._active_bg_path: Optional[str] = active_bg_path
        if active_bg_path and Path(active_bg_path).exists():
            QTimer.singleShot(0, self._load_initial_background)

        self._log_console_dialog: Optional["LogConsoleDialog"] = None
        self._lazy_service_lock = threading.RLock()
        self._art_director: Optional["ArtDirector"] = None
        self._tts_service: Optional["TTSService"] = None
        self._stt_service: Optional["AudioInputService"] = None

        # Service Backends
        self.lm_client = LMStudioClient(DEFAULT_LM_STUDIO_URL)
        self.forge_client = ForgeClient(DEFAULT_FORGE_URL)
        from services.vram_arbiter import VRAMArbiter
        VRAMArbiter.get_instance().set_clients(self.lm_client, self.forge_client)
        self.task_queue = TaskQueueWorker()
        self.system_monitor = SystemMonitor(interval_ms=VRAM_MONITOR_INTERVAL_MS)
        self.forge_client.system_monitor = self.system_monitor
        self.lm_client.system_monitor = self.system_monitor
        self.health_worker = HealthCheckWorker(interval_ms=3500)
        self.process_manager = ProcessManager(self)
        self.process_manager.lm_client = self.lm_client
        self.lm_client.set_process_manager(self.process_manager)
        self.chat_controller = self
        self._knowledge_sync_worker = None

        # State Variables
        self.current_mode = "assistant"  # "assistant" or "roleplay"
        self.active_character: Optional["CharacterCard"] = None
        self.chat_history: List[Dict[str, str]] = []
        self.attached_files: List[Path] = []
        self.is_busy = False
        self.current_mode_is_art = False
        self._active_assistant_skill: str = "auto"
        self._forge_launching = False
        self._is_refreshing_models = False

        # Smart Sticky Bottom & Floating Scroll Down Button State
        self._is_at_bottom: bool = True
        self._prev_scroll_max: int = 0
        self._is_loading_more_history: bool = False
        self.btn_scroll_down: Optional[FloatingScrollDownButton] = None

        # Live Inference & Tasks
        self.typing_loader: Optional[TypingLoaderWidget] = None
        self.floating_status: Optional[FloatingChatStatusWidget] = None
        self._active_tasks: Dict[str, InferenceTask] = {}
        self._active_generation_status: Optional[str] = None
        if hasattr(self, "forge_client") and self.forge_client:
            self.forge_client.generation_progress.connect(self._on_forge_generation_progress)
            if hasattr(self.forge_client, "image_saved") and hasattr(self, "_on_forge_image_saved"):
                self.forge_client.image_saved.connect(
                    self._on_forge_image_saved,
                    Qt.ConnectionType.QueuedConnection,
                )
        self.header_controller = HeaderStateController(parent=self)
        self.header_controller.state_updated.connect(self._apply_header_state)
        self._active_avatar_menu: Optional[QMenu] = None
        self._tool_worker: Optional[ToolExecutionWorker] = None
        self._tool_loop_count: int = 0
        self._tool_executed_this_turn: bool = False
        self._active_manual_script_worker: Optional[ToolExecutionWorker] = None
        self._turn_bubble: Any = None
        self._is_post_tool_synthesis: bool = False
        self._synthesis_first_chunk: bool = False
        self._turn_assistant_widget: Any = None
        self._greeting_cycler_widget: Optional[QWidget] = None

        # Session History Variables
        self.current_session: Optional[Dict[str, Any]] = None
        self._session_items: Dict[str, Any] = {}  # session_id -> (QListWidgetItem, ChatSessionItemWidget)
        self._is_switching_session = False

        # Forge Checkpoint (Configured via Menu)
        self.selected_forge_checkpoint: str = "✨ Арт-директор (Авто)"

        # In-chat Search State
        self._search_matching_widgets: List[ChatMessageWidget] = []
        self._current_search_idx: int = -1

        self._lms_reload_timer: Optional[QTimer] = None
        self._pending_scene_art_request: Optional[Dict[str, Any]] = None

        # Таймер дебаунса для переключения весов моделей
        self._model_switch_timer = QTimer(self)
        self._model_switch_timer.setSingleShot(True)
        self._model_switch_timer.setInterval(400)  # 400 мс задержки
        self._pending_switch_model: Optional[str] = None
        self._pending_switch_mode: Optional[str] = None
        self._model_switch_timer.timeout.connect(self._execute_debounced_model_switch)

        self._sig_reload_lms.connect(self._do_reload_active_lms_timer)
        self._sig_cancel_lms.connect(self._do_cancel_lms_reload)
        self._sig_engineer_plan_card.connect(self._on_engineer_plan_card)
        self._sig_engineer_thought.connect(self._on_engineer_thought)
        self._sig_inspector_status.connect(self._on_inspector_status)
        self._sig_dsh_event.connect(self._on_dsh_event, Qt.ConnectionType.QueuedConnection)
        self._sig_dsh_live_delta.connect(self._on_dsh_live_delta, Qt.ConnectionType.QueuedConnection)
        self._sig_dsh_status.connect(self._on_dsh_status, Qt.ConnectionType.QueuedConnection)
        self._sig_dsh_host_request.connect(self._on_dsh_host_request, Qt.ConnectionType.QueuedConnection)
        self._sig_dsh_run_finished.connect(self._on_dsh_run_finished, Qt.ConnectionType.QueuedConnection)
        self._init_dsh_engineer_controller()
        self._sig_sessions_loaded.connect(self._on_sessions_loaded, Qt.ConnectionType.QueuedConnection)
        self._sig_session_switch_loaded.connect(self._on_session_switch_loaded, Qt.ConnectionType.QueuedConnection)
        self._sig_deps_checked.connect(self._on_deps_checked, Qt.ConnectionType.QueuedConnection)
        self._sig_bg_image_loaded.connect(self._on_bg_image_loaded, Qt.ConnectionType.QueuedConnection)
        self._sig_service_state_changed.connect(self._on_service_readiness_updated, Qt.ConnectionType.QueuedConnection)

        # Startup Readiness: барьер показа окна снят, статусы отслеживаются неблокирующе
        self._pending_startup_milestones = set()
        self._startup_barrier_released = False
        self._startup_milestone_done.connect(self._on_startup_milestone_done)
        self._startup_watchdog_timer = None

        from services.mode_coordinator import ModeCoordinator, AppMode
        self.mode_coordinator = ModeCoordinator(self)

        t_setup_ui = time.perf_counter()
        self._setup_ui()
        logger.info(f"[StartupPerf] _setup_ui(): {(time.perf_counter() - t_setup_ui) * 1000.0:.1f} ms")
        self._setup_shortcuts()
        self._setup_signals()
        self._start_background_services()
        self._update_header_for_current_state()
        self._release_startup_barrier()

        self.reminder_controller = ReminderController(parent_window=self)
        self.reminder_controller.reminder_triggered.connect(self._on_reminder_triggered)

    @property
    def active_mode(self) -> str:
        return getattr(self, "current_mode", "assistant")

    @property
    def font_size(self) -> int:
        return getattr(self, "chat_font_size", 13)

    @property
    def chat_scroll_content(self) -> Optional[QWidget]:
        return getattr(self, "chat_container", None)


    def _open_main_settings_menu(self, target_widget=None):
        """Открывает современное окно параметров и настроек в стиле Fluent Design."""
        try:
            if hasattr(self, "_open_settings_dialog"):
                self._open_settings_dialog("system")
            else:
                from ui.dialogs.settings_dialog import SettingsDialog
                dialog = SettingsDialog(self)
                self._active_settings_dialog = dialog
                try:
                    dialog.exec()
                finally:
                    self._active_settings_dialog = None
                    dialog.deleteLater()
        except Exception as e:
            logger.error(f"Ошибка при открытии окна настроек: {e}", exc_info=True)
            try:
                menu = MenuBuilder.create_settings_menu(self)
                if target_widget:
                    global_pos = target_widget.mapToGlobal(QPoint(0, 0))
                    menu_hint = menu.sizeHint()
                    popup_pos = QPoint(
                        global_pos.x(),
                        max(10, global_pos.y() - menu_hint.height() - 4)
                    )
                    menu.exec(popup_pos, ani=True)
                else:
                    from PyQt6.QtGui import QCursor
                    menu.exec(QCursor.pos(), ani=True)
            except Exception:
                pass

    def menuBar(self):
        """Меню перенесено на кнопку-шестеренку в сайдбар, верхний MenuBar полностью отключен."""
        return None

    # --- Единый источник правды (SSOT): делегирование в self.ui_context ---
    @property
    def current_session(self) -> Optional[Dict[str, Any]]:
        return self.ui_context.current_session if hasattr(self, 'ui_context') else getattr(self, '_legacy_current_session', None)

    @current_session.setter
    def current_session(self, val: Optional[Dict[str, Any]]) -> None:
        if hasattr(self, 'ui_context'):
            self.ui_context.current_session = val
        else:
            self._legacy_current_session = val
        store = getattr(self, "telemetry_store", None)
        if store is not None:
            try:
                store.bind_session(val)
            except Exception as exc:
                logger.debug("[Telemetry] bind_session failed: %s", exc)
        process_manager = getattr(self, "process_manager", None)
        if process_manager is not None and hasattr(process_manager, "set_active_session_id"):
            try:
                sid = val.get("id") if isinstance(val, dict) else None
                process_manager.set_active_session_id(str(sid) if sid else None)
            except Exception as exc:
                logger.debug("[KV] bind active session failed: %s", exc)

    @property
    def _turn_bubble(self) -> Optional[Any]:
        return self.ui_context.turn_bubble if hasattr(self, 'ui_context') else getattr(self, '_legacy_turn_bubble', None)

    @_turn_bubble.setter
    def _turn_bubble(self, val: Optional[Any]) -> None:
        if hasattr(self, 'ui_context'):
            self.ui_context.turn_bubble = val
        else:
            self._legacy_turn_bubble = val

    def _setup_ui(self):
        from config import APP_ICON_PATH
        if APP_ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(APP_ICON_PATH)))

        # 0. Custom Fluent TitleBar with Windows 11 Snap Layouts
        title_bar = FluentTitleBar(self)
        title_bar.setFixedHeight(32)
        title_bar.setTitle("")
        if hasattr(title_bar, "titleLabel") and title_bar.titleLabel:
            title_bar.titleLabel.setVisible(False)
            title_bar.titleLabel.clear()
            try:
                self.windowTitleChanged.disconnect(title_bar.setTitle)
            except Exception:
                pass
        if not self.windowIcon().isNull():
            title_bar.setIcon(self.windowIcon())
        self.setTitleBar(title_bar)
        title_bar.raise_()

        # 0.1 Explicit window control buttons connection
        if hasattr(self.titleBar, "minBtn"):
            try:
                self.titleBar.minBtn.clicked.disconnect()
            except Exception:
                pass
            self.titleBar.minBtn.clicked.connect(self.showMinimized)

        if hasattr(self.titleBar, "maxBtn"):
            try:
                self.titleBar.maxBtn.clicked.disconnect()
            except Exception:
                pass
            self.titleBar.maxBtn.clicked.connect(
                lambda: self.showNormal() if self.isMaximized() else self.showMaximized()
            )

        if hasattr(self.titleBar, "closeBtn"):
            try:
                self.titleBar.closeBtn.clicked.disconnect()
            except Exception:
                pass
            self.titleBar.closeBtn.clicked.connect(self.close)

        # Hide title label completely for clean titlebar, keep labels transparent for mouse dragging
        if hasattr(self.titleBar, "titleLabel") and self.titleBar.titleLabel:
            self.titleBar.titleLabel.setVisible(False)
            self.titleBar.titleLabel.clear()
            self.titleBar.titleLabel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if hasattr(self.titleBar, "iconLabel") and self.titleBar.iconLabel:
            self.titleBar.iconLabel.setVisible(False)
            self.titleBar.iconLabel.clear()
            self.titleBar.iconLabel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        central_widget = QWidget(self)
        central_widget.setObjectName("CentralWidget")
        central_widget.setAutoFillBackground(False)
        central_widget.setStyleSheet("background: transparent;")
        self.setCentralWidget(central_widget)
        root_layout = QVBoxLayout(central_widget)
        root_layout.setContentsMargins(0, self.titleBar.height(), 0, 0)
        root_layout.setSpacing(0)
        self._root_layout = root_layout

        # 0.2 Меню перенесено на кнопку-шестеренку [FIF.SETTING] в нижнюю панель сайдбара
        self.setMenuBar(None)
        self._menu_bar = None
        MenuBuilder.setup_shortcuts(self)

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.main_splitter.setHandleWidth(1)
        root_layout.addWidget(self.main_splitter, 1)

        # Принудительно поднимаем заголовок над всеми слоями интерфейса
        self.titleBar.raise_()

        # 1. Left Sidebar Component
        self.sidebar = SidebarWidget(window=self)
        self.main_splitter.addWidget(self.sidebar)

        # Aliases for backward compatibility with mixins
        self.char_card_widget = self.sidebar.char_card_widget
        self.char_name_lbl = self.sidebar.char_name_lbl
        self.btn_campaign_info = self.sidebar.btn_campaign_info
        self.btn_load_character = self.sidebar.btn_load_character
        self.lm_combo = getattr(self.sidebar, "lm_combo", None)
        self.btn_refresh_models = getattr(self.sidebar, "btn_refresh_models", None)
        self.chat_list_widget = self.sidebar.chat_list_widget

        # Первичное быстрое наполнение lm_combo найденными .gguf моделями через ServerConfigResolver
        if self.lm_combo:
            try:
                from services.server_config import ServerConfigResolver
                discovered_models = ServerConfigResolver.discover_gguf_models()
                if discovered_models:
                    self.lm_combo.blockSignals(True)
                    self.lm_combo.clear()
                    self.lm_combo.addItems(list(discovered_models.keys()))
                    active_cfg_model = self.app_config.get("active_model", "")
                    if active_cfg_model and self.lm_combo.findText(active_cfg_model) >= 0:
                        self.lm_combo.setCurrentIndex(self.lm_combo.findText(active_cfg_model))
                    else:
                        first_model = list(discovered_models.keys())[0]
                        self.lm_combo.setCurrentIndex(0)
                        self.app_config["active_model"] = first_model
                        from utils.config_manager import ConfigManager
                        ConfigManager.update_setting("active_model", first_model)
                    self.lm_combo.blockSignals(False)
            except Exception as e:
                logger.debug(f"Initial GGUF discovery error: {e}")

        # 2. Main Central Work Area
        self.main_content = self._create_main_content()
        self.main_splitter.addWidget(self.main_content)

        # Третий элемент: инспектор песочницы для режима Инженер (ленивая инициализация)
        self._workspace_inspector: Optional["WorkspaceInspectorWidget"] = None
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        if self.main_splitter.count() >= 3:
            self.main_splitter.setSizes([280, 920, 0])
        else:
            self.main_splitter.setSizes([280, 920])

        # 3. Status Bar
        self._setup_status_bar()

        self.titleBar.resize(self.width(), self.titleBar.height())

    def _create_main_content(self) -> QWidget:
        container = QWidget(self)
        container.setObjectName("MainContentContainer")
        container.setAutoFillBackground(False)
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Chat Header Bar Component
        self.chat_header_bar = ChatHeaderWidget(window=self, parent=container)
        layout.addWidget(self.chat_header_bar)

        # Aliases for 100% backward compatibility
        self.header_avatar_lbl = self.chat_header_bar.avatar_lbl
        self.header_name_lbl = self.chat_header_bar.name_lbl
        self.header_status_lbl = self.chat_header_bar.status_lbl
        self.btn_scene_bg = self.chat_header_bar.btn_scene_bg
        self.btn_web_search = self.chat_header_bar.btn_web_search
        self.web_search_menu = self.chat_header_bar.web_search_menu
        self.web_search_panel = self.chat_header_bar.web_search_panel
        self.forge_combo = self.chat_header_bar.forge_combo
        self.btn_export = self.chat_header_bar.btn_export
        self.btn_audio = self.chat_header_bar.btn_audio
        self.btn_fullscreen = self.chat_header_bar.btn_fullscreen
        self.btn_toggle_inspector = self.chat_header_bar.btn_toggle_inspector
        self.btn_toggle_inspector.setVisible(False)

        # Search Bar Widget (Docked right below header)
        self.search_bar_widget = SearchBarWidget(container)
        self.search_bar_widget.setVisible(False)
        self.search_bar_widget.query_changed.connect(self._on_search_query_changed)
        self.search_bar_widget.find_next.connect(self._search_next)
        self.search_bar_widget.find_prev.connect(self._search_prev)
        self.search_bar_widget.closed.connect(self._close_search_bar)
        layout.addWidget(self.search_bar_widget)

        # Chat Stream Area Component
        self.chat_stream = ChatStreamWidget(window=self, parent=container)
        layout.addWidget(self.chat_stream, stretch=1)

        # Aliases for 100% backward compatibility with mixins
        self.scroll_area = self.chat_stream.scroll_area
        self.chat_viewport = self.chat_stream.chat_viewport
        self.chat_container = self.chat_stream.chat_container
        self.chat_layout = self.chat_stream.chat_layout

        # Интеллектуальная система скролла (Smart Sticky Bottom) и кнопка «Вниз»
        if hasattr(self, "scroll_area") and self.scroll_area:
            v_bar = self.scroll_area.verticalScrollBar()
            v_bar.rangeChanged.connect(self._on_chat_scroll_range_changed)
            v_bar.valueChanged.connect(self._on_chat_scroll_value_changed)

            # Синхронизация отслеживания со SmoothScrollBar делегата (при наличии)
            delegate = getattr(self.scroll_area, "delegate", None)
            delegate_vbar = getattr(delegate, "vScrollBar", None) if delegate else None
            if delegate_vbar:
                delegate_vbar.valueChanged.connect(self._on_chat_scroll_value_changed)

            # Плавающая кнопка «Вниз», смонтированная во viewport скролл-арены
            self.btn_scroll_down = FloatingScrollDownButton(parent=self.scroll_area.viewport())
            self.btn_scroll_down.clicked.connect(self._on_scroll_down_clicked)
            self.btn_scroll_down.hide()

            # Плавающий Fluent-индикатор статуса загрузки модели и генерации
            self.floating_status = FloatingChatStatusWidget(
                parent=self.scroll_area.viewport(),
                on_geometry_changed=self._reposition_floating_status,
            )

            # EventFilter для сохранения строгого центра при resize вьюпорта
            self.scroll_area.viewport().installEventFilter(self)

        # Bottom Input Capsule Component
        self.input_panel = ChatInputPanel(window=self, parent=container)
        layout.addWidget(self.input_panel)

        # Aliases for 100% backward compatibility
        self.btn_attach = self.input_panel.btn_attach
        self.btn_mic = self.input_panel.btn_mic
        self.btn_emoji = self.input_panel.btn_emoji
        self.input_box = self.input_panel.input_box
        self.model_selector_btn = self.input_panel.model_selector_btn
        self.btn_send = self.input_panel.input_box.action_btn
        self.btn_stop = self.input_panel.input_box.action_btn
        self.attachments_container = self.input_panel.attachments_container
        self.attachments_layout = self.input_panel.attachments_layout
        self.attached_files = self.input_panel.attached_files

        self.input_panel.chat_model_override_changed.connect(self._on_chat_model_override_selected)
        self.input_panel.chat_thinking_override_changed.connect(self._on_chat_thinking_override_selected)

        return container

    def _setup_status_bar(self):
        self.bottom_status_bar = BottomStatusBar(window=self)
        if hasattr(self, "_root_layout") and self._root_layout is not None:
            self._root_layout.addWidget(self.bottom_status_bar)
        self._status_bar_adapter = LegacyStatusBarAdapter(
            self.notification_presenter,
            self.bottom_status_bar,
        )

        # Aliases for backward compatibility with monitoring/process mixins.
        self.lbl_vram = self.bottom_status_bar.lbl_vram
        self.lbl_ram = self.bottom_status_bar.lbl_ram
        self.btn_lms_toggle = self.bottom_status_bar.btn_lms_toggle
        self.pill_lm = self.bottom_status_bar.pill_lm
        self.btn_forge_toggle = self.bottom_status_bar.btn_forge_toggle
        self.pill_forge = self.bottom_status_bar.pill_forge

    def statusBar(self):  # noqa: N802 (Qt compatibility)
        """Compatibility adapter for ~104 legacy showMessage() call sites."""
        return self._status_bar_adapter

    def _setup_shortcuts(self):
        MenuBuilder.setup_shortcuts(self)
        self.sc_toggle_inspector = QShortcut(QKeySequence("Ctrl+B"), self, self.toggle_workspace_inspector)

    def _setup_signals(self):
        # Task Queue Signals
        self.task_queue.task_started.connect(self._on_task_started)
        self.task_queue.task_finished.connect(self._on_task_finished)
        self.task_queue.task_failed.connect(self._on_task_failed)
        self.task_queue.task_aborted.connect(self._on_task_aborted)
        self.task_queue.queue_empty.connect(self._on_queue_empty)

        # Hardware Monitor
        self.system_monitor.stats_updated.connect(self._on_hardware_stats)

        # LM Studio Direct Signals
        self.lm_client.response_received.connect(self._on_llm_response_received)
        self.lm_client.token_streamed.connect(self._on_token_streamed)
        self.lm_client.error_occurred.connect(self._on_llm_error_occurred)
        if hasattr(self.lm_client, "generation_telemetry"):
            self.lm_client.generation_telemetry.connect(self.telemetry_store.record_turn_metrics)

        # Process Manager Signals
        self.process_manager.action_completed.connect(self._on_process_action_completed)
        self.process_manager.server_state_changed.connect(self._on_server_state_changed)
        if hasattr(self.process_manager, "kv_cache_invalidated"):
            self.process_manager.kv_cache_invalidated.connect(self._on_kv_cache_invalidated)
        if hasattr(self.process_manager, "custom_server_required"):
            self.process_manager.custom_server_required.connect(self._on_custom_server_required)
        pm_init_state = str(getattr(getattr(self.process_manager, "server_state", None), "value", "")).lower()
        if pm_init_state in ("starting", "restoring", "switching_model"):
            from utils.config_manager import is_cloud_api_enabled
            if not is_cloud_api_enabled(getattr(self, "app_config", None)):
                self._set_floating_model_loading(True, "Загрузка модели...")

        # Health Checker Background Worker (Non-blocking)
        self.health_worker.health_updated.connect(self._on_health_updated)

        # Model Selector Signal
        if hasattr(self, "lm_combo") and self.lm_combo:
            self.lm_combo.activated[int].connect(self._on_lms_model_activated)

        # Character Gallery signal from Sidebar
        if hasattr(self, "sidebar") and hasattr(self.sidebar, "character_gallery_requested"):
            self.sidebar.character_gallery_requested.connect(self._import_character)

    def _on_kv_cache_invalidated(self, reason: str = "slot_cache_cleared") -> None:
        """Смена модели/слота обнуляет показываемый cache rate (UI покажет «—»).

        ContextSnapshot описывает последний собранный контекст сессии и не
        зависит от жизни KV-слота сервера. Его сбрасывают только обработчики
        реальной смены модели/лимита/настроек сэмплинга.
        """
        if str(reason) == "session_switch":
            # Per-session context survives switching chats; target binding selects
            # the restored snapshot from its own cache/session metrics.
            return
        sess = getattr(self, "current_session", None)
        sid = sess.get("id") if isinstance(sess, dict) else None
        try:
            self.telemetry_store.invalidate_cache(
                session_id=str(sid) if sid else None,
                reason=str(reason or "slot_cache_cleared"),
            )
        except Exception as exc:
            logger.debug("[Telemetry] cache invalidation failed: %s", exc)

    def _load_initial_background(self, sync: Optional[bool] = None):
        """Отложенная фоновая загрузка/декодирование фона (QImage в фоне -> QPixmap в GUI-потоке)."""
        bg_path = getattr(self, "_active_bg_path", None)
        if not bg_path or not Path(bg_path).exists() or self.background_pixmap is not None:
            return

        if sync is None:
            sync = bool(os.environ.get("PYTEST_CURRENT_TEST"))

        if sync:
            from ui.common.image_utils import load_display_master_pixmap
            self.background_pixmap = load_display_master_pixmap(bg_path)
            self._update_background_cache()
            if hasattr(self, "_apply_chat_background"):
                self._apply_chat_background()
            elif hasattr(self, "chat_viewport") and self.chat_viewport:
                self.chat_viewport.set_background(None)
            self.update()
            return

        target_size = None
        try:
            screen = self.screen() or QApplication.primaryScreen()
            if screen is not None:
                target_size = screen.availableGeometry().size()
        except Exception:
            target_size = None
        if target_size is None or target_size.isEmpty():
            target_size = self.size() if not self.size().isEmpty() else None
        try:
            dpr = float(self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else self.devicePixelRatio())
        except Exception:
            dpr = 1.0

        def _worker():
            try:
                from ui.common.image_utils import load_display_master_image
                qimg = load_display_master_image(bg_path, target_size=target_size, dpr=dpr)
            except Exception as e:
                logger.debug(f"[MainWindow] Ошибка фоновой загрузки фона: {e}")
                qimg = None
            if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
                return
            try:
                from PyQt6 import sip
                if sip.isdeleted(self):
                    return
                self._sig_bg_image_loaded.emit(str(bg_path), qimg)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True, name="BgImageLoader").start()

    def _on_bg_image_loaded(self, bg_path: str, qimg: object):
        """Конвертирует QImage в QPixmap и применяет фон строго в главном GUI-потоке."""
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        try:
            from PyQt6 import sip
            if sip.isdeleted(self):
                return
        except Exception:
            pass
        if bg_path != getattr(self, "_active_bg_path", None) or self.background_pixmap is not None:
            return
        from PyQt6.QtGui import QImage, QPixmap
        if not isinstance(qimg, QImage) or qimg.isNull():
            return
        t_from_img = time.perf_counter()
        self.background_pixmap = QPixmap.fromImage(qimg)
        from_img_ms = (time.perf_counter() - t_from_img) * 1000.0
        t_cache = time.perf_counter()
        self._update_background_cache()
        cache_ms = (time.perf_counter() - t_cache) * 1000.0
        logger.info(
            f"[StartupPerf] _on_bg_image_loaded: QPixmap.fromImage={from_img_ms:.1f} ms, "
            f"_update_background_cache={cache_ms:.1f} ms"
        )
        if hasattr(self, "_apply_chat_background"):
            self._apply_chat_background()
        elif hasattr(self, "chat_viewport") and self.chat_viewport:
            self.chat_viewport.set_background(None)
        self.update()

    def _start_background_services(self):
        self.task_queue.start()
        self.system_monitor.start()
        self.health_worker.start()

        import threading
        def _background_services_worker():
            if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
                return
            llm_was_running = False
            try:
                from utils.config_manager import is_cloud_api_enabled
                if is_cloud_api_enabled(getattr(self, "app_config", None)):
                    llm_was_running = True
                    self._emit_service_state("llm_server", ServiceReadiness.READY, "Cloud API")
                    self._startup_milestone_done.emit("llm_server")
                else:
                    llm_was_running = bool(self.process_manager.is_lm_studio_running())
                    if llm_was_running:
                        self._emit_service_state("llm_server", ServiceReadiness.READY)
                        self._startup_milestone_done.emit("llm_server")
                    else:
                        self._emit_service_state("llm_server", ServiceReadiness.WARMING, "Запуск LLM...")
                        self.process_manager.start_lm_studio_async()
            except Exception as lms_err:
                logger.warning(f"[MainWindow] Ошибка фонового запуска LLM: {lms_err}")
                self._emit_service_state("llm_server", ServiceReadiness.ERROR, str(lms_err))
                self._startup_milestone_done.emit("llm_server")

            if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
                return
            try:
                from services.art_director.prompting import warmup_argos
                from services.memory_db import warmup_memory_engine
                self._emit_service_state("memory_warmup", ServiceReadiness.WARMING, "Прогрев памяти...")
                warmup_argos()
                if os.environ.get("PYTEST_CURRENT_TEST"):
                    warmup_delay = 0.2
                else:
                    from utils.concurrency import get_background_warmup_delay
                    warmup_delay = get_background_warmup_delay(
                        self,
                        llm_was_running=llm_was_running,
                    )
                warmup_memory_engine(
                    delay=warmup_delay,
                    on_finished=lambda: (
                        self._emit_service_state("memory_warmup", ServiceReadiness.READY),
                        self._startup_milestone_done.emit("memory_warmup"),
                    ),
                )
                logger.info(f"[MainWindow] Фоновый прогрев Argos и MemoryEngine запущен (delay={warmup_delay}s).")
            except Exception as warmup_err:
                logger.warning(f"[MainWindow] Ошибка фонового прогрева подсистем: {warmup_err}")
                self._emit_service_state("memory_warmup", ServiceReadiness.DEGRADED, str(warmup_err))
                self._startup_milestone_done.emit("memory_warmup")

        threading.Thread(target=_background_services_worker, daemon=True, name="BackgroundServicesWorker").start()

        def _finish_initialization():
            self._is_initializing = False
            logger.info("[NeonRoute] Холодная инициализация завершена. Очередь задач готова.")

        # Загружаем сохраненные сессии сразу, не блокируя их ожиданием сетевого опроса LMS/Forge
        self._load_saved_sessions()
        _finish_initialization()
        self._refresh_models()

        from utils.config_manager import ConfigManager
        cfg = ConfigManager.load_config()
        if not cfg.get("hardware_autotune_done", False):
            QTimer.singleShot(1200, self._perform_hardware_kv_autotune)

        # Фоновая синхронизация базы знаний Эларии (CPU, 0 МБ VRAM)
        try:
            from services.knowledge_manager import KnowledgeSyncWorker
            self._emit_service_state("knowledge_sync", ServiceReadiness.WARMING, "Синхронизация базы знаний...")
            self._knowledge_sync_worker = KnowledgeSyncWorker(parent=None)
            self._knowledge_sync_worker.sync_finished.connect(self._on_knowledge_sync_finished)
            self._knowledge_sync_worker.sync_error.connect(self._on_knowledge_sync_error)

            def _start_kb_sync_if_alive():
                if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
                    return
                if getattr(self, "_knowledge_sync_worker", None) and not self._knowledge_sync_worker.isRunning():
                    self._knowledge_sync_worker.start()

            if (os.cpu_count() or 4) <= 8 and not os.environ.get("PYTEST_CURRENT_TEST"):
                QTimer.singleShot(2500, _start_kb_sync_if_alive)
            else:
                _start_kb_sync_if_alive()
        except Exception as e:
            logger.warning(f"[NeonRoute] Не удалось запустить фоновую синхронизацию знаний: {e}", exc_info=True)
            self._emit_service_state("knowledge_sync", ServiceReadiness.DEGRADED, str(e))
            self._startup_milestone_done.emit("knowledge_sync")

        # Инвалидация базы знаний на лету (KnowledgeWatcher)
        try:
            from services.knowledge_watcher import KnowledgeWatcher
            self.knowledge_watcher = KnowledgeWatcher(parent=self)
            self.knowledge_watcher.start()
        except Exception as e:
            logger.warning(f"[NeonRoute] Не удалось запустить KnowledgeWatcher: {e}")

    def _on_startup_milestone_done(self, milestone: str):
        """Thread-safe handler for completed startup milestones."""
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        if milestone in self._pending_startup_milestones:
            self._pending_startup_milestones.discard(milestone)
            logger.info(f"[StartupBarrier] Milestone '{milestone}' done. Remaining: {self._pending_startup_milestones}")
            if not self._pending_startup_milestones:
                self._release_startup_barrier()

    def _force_release_startup_barrier(self):
        """Watchdog fallback triggering if any milestone times out."""
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        if not self._startup_barrier_released:
            logger.warning(
                f"[StartupBarrier] Watchdog timeout reached (18s). "
                f"Forcing barrier release. Remaining milestones: {self._pending_startup_milestones}"
            )
            self._pending_startup_milestones.clear()
            self._release_startup_barrier()

    def _release_startup_barrier(self):
        """Releases the startup barrier, emits startup_ready, and runs deferred modals."""
        if self._startup_barrier_released or getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        self._startup_barrier_released = True
        if getattr(self, "_startup_watchdog_timer", None) is not None and self._startup_watchdog_timer.isActive():
            self._startup_watchdog_timer.stop()

        logger.info("[StartupBarrier] All startup milestones verified. Emitting startup_ready signal.")
        self.startup_ready.emit()

        try:
            from services.vram_arbiter import VRAMArbiter
            VRAMArbiter.get_instance().schedule_idle_consolidation_if_dirty()
        except Exception as e:
            logger.debug(f"[MemoryConsolidator] Ошибка отложенного запуска при старте: {e}")

        try:
            from services.web_research_cache import cleanup_and_resume_on_startup
            cleanup_and_resume_on_startup()
        except Exception as e:
            logger.debug(f"[WebResearchCache] Ошибка восстановления очереди при старте: {e}")

        # Run deferred startup dialogs once MainWindow is visible
        from utils.config_manager import ConfigManager
        cfg = ConfigManager.load_config()
        if cfg.get("check_dependencies_on_startup", True):
            self._check_dependencies_async()

        from PyQt6.QtCore import QTimer
        QTimer.singleShot(1500, self._check_forge_onboarding)
        QTimer.singleShot(4000, self._start_background_update_check)
        QTimer.singleShot(5000, self._start_local_integrity_check)

    def _check_dependencies_async(self, sync: Optional[bool] = None):
        """Проверяет недостающие зависимости в фоновом потоке без блокировки GUI."""
        if sync is None:
            sync = bool(os.environ.get("PYTEST_CURRENT_TEST"))

        if sync:
            from services.environment_doctor import EnvironmentDoctor
            missing = EnvironmentDoctor.check_missing()
            self._on_deps_checked(missing)
            return

        def _worker():
            try:
                from services.environment_doctor import EnvironmentDoctor
                missing = EnvironmentDoctor.check_missing()
            except Exception as e:
                logger.debug(f"[EnvironmentDoctor] Ошибка фоновой проверки зависимостей: {e}")
                missing = []
            if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
                return
            try:
                from PyQt6 import sip
                if sip.isdeleted(self):
                    return
                self._sig_deps_checked.emit(list(missing or []))
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True, name="EnvDoctorWorker").start()

    def _on_deps_checked(self, missing: list):
        """Безопасно открывает диалог зависимостей на GUI-потоке, если окно не закрывается."""
        if not missing:
            return
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False) or getattr(self, "_shutdown_completed", False):
            return
        try:
            from PyQt6 import sip
            if sip.isdeleted(self):
                return
        except Exception:
            pass
        QTimer.singleShot(800, self._open_dependency_dialog_if_alive)

    def _open_dependency_dialog_if_alive(self):
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False) or getattr(self, "_shutdown_completed", False):
            return
        self.open_dependency_dialog()

    def _start_local_integrity_check(self):
        """Запускает фоновую warn-only проверку локальной целостности после startup_ready."""
        try:
            from config import BASE_DIR
            from ui.workers.integrity_worker import LocalIntegrityWorker
            if getattr(self, "_integrity_worker", None) and self._integrity_worker.isRunning():
                return
            self._integrity_worker = LocalIntegrityWorker(BASE_DIR)
            self._integrity_worker.start()
        except Exception as e:
            logger.debug(f"[Integrity] Не удалось запустить фоновую проверку целостности: {e}")

    def _is_auto_check_updates_enabled(self) -> bool:
        cfg = getattr(self, "app_config", None)
        if isinstance(cfg, dict):
            return bool(cfg.get("auto_check_updates", True))
        return True

    def _start_background_update_check(self) -> None:
        """Запускает неблокирующую фоновую проверку обновлений на GitHub Releases."""
        if (
            getattr(self, "_is_closing", False)
            or getattr(self, "_shutdown_started", False)
            or getattr(self, "_shutdown_completed", False)
            or not self._is_auto_check_updates_enabled()
        ):
            return
        existing = getattr(self, "_update_check_worker", None)
        if existing is not None:
            try:
                if existing.isRunning():
                    return
            except RuntimeError:
                self._update_check_worker = None
        try:
            from config import APP_VERSION, BASE_DIR
            from ui.workers.integrity_worker import RemoteUpdateCheckWorker
            gen = int(getattr(self, "_update_check_generation", 0)) + 1
            self._update_check_generation = gen
            worker = RemoteUpdateCheckWorker(BASE_DIR, APP_VERSION)
            worker.check_finished.connect(
                lambda r, m, e, g=gen: self._on_background_update_check_finished(r, m, e, g)
            )
            worker.finished.connect(lambda w=worker: self._on_update_worker_thread_finished(w))
            self._update_check_worker = worker
            worker.start()
        except Exception as e:
            logger.debug(f"[Updater] Не удалось запустить фоновую проверку обновлений: {e}")

    def _on_update_worker_thread_finished(self, worker) -> None:
        _DETACHED_UPDATE_WORKERS.discard(worker)
        if getattr(self, "_update_check_worker", None) is worker:
            self._update_check_worker = None
        try:
            worker.deleteLater()
        except Exception:
            pass

    def _cancel_and_detach_update_worker(self) -> None:
        """Отменяет и отцепляет фоновый воркер обновлений без блокировки UI-потока."""
        self._update_check_generation = int(getattr(self, "_update_check_generation", 0)) + 1
        worker = getattr(self, "_update_check_worker", None)
        self._update_check_worker = None
        if worker is None:
            return
        try:
            if hasattr(worker, "cancel"):
                worker.cancel()
        except Exception:
            pass
        try:
            worker.check_finished.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            worker.finished.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            if worker.isRunning():
                _DETACHED_UPDATE_WORKERS.add(worker)

                def _cleanup_detached(_w=worker) -> None:
                    _DETACHED_UPDATE_WORKERS.discard(_w)
                    try:
                        _w.deleteLater()
                    except Exception:
                        pass

                worker.finished.connect(_cleanup_detached)
                if not worker.isRunning():
                    _DETACHED_UPDATE_WORKERS.discard(worker)
            else:
                worker.deleteLater()
        except RuntimeError:
            _DETACHED_UPDATE_WORKERS.discard(worker)

    def _on_background_update_check_finished(self, report, meta, error, generation: int) -> None:
        if generation != getattr(self, "_update_check_generation", 0):
            return
        if (
            getattr(self, "_is_closing", False)
            or getattr(self, "_shutdown_started", False)
            or getattr(self, "_shutdown_completed", False)
            or not self._is_auto_check_updates_enabled()
        ):
            return
        try:
            from PyQt6 import sip
            if sip.isdeleted(self):
                return
        except Exception:
            pass
        if error or report is None:
            logger.debug(f"[Updater] Фоновая проверка обновлений завершена без результата: {error}")
            return

        self._cached_update_report = report
        self._cached_update_meta = dict(meta or {})
        available = not bool(getattr(report, "is_up_to_date", True))
        version = str(
            getattr(report, "remote_version", "") or getattr(report, "remote_tag", "") or ""
        ).strip()

        bar = getattr(self, "bottom_status_bar", None)
        if bar is not None and hasattr(bar, "set_update_available"):
            bar.set_update_available(available, version)

        if available:
            notify_key = str(getattr(report, "remote_tag", "") or version or "update")
            if getattr(self, "_notified_update_key", None) != notify_key:
                self._notified_update_key = notify_key
                self._show_update_available_banner(version)

    def _show_update_available_banner(self, version: str) -> None:
        """Показывает неблокирующую Fluent-плашку (InfoBar) внутри главного окна."""
        try:
            from qfluentwidgets import InfoBar, InfoBarIcon, InfoBarPosition, PushButton
            clean_ver = str(version or "").strip()
            if clean_ver and not clean_ver.lower().startswith("v"):
                clean_ver = f"v{clean_ver}"
            content = (
                f"Версия {clean_ver}"
                if clean_ver
                else "Доступна новая версия NeonRoute"
            )
            prev_bar = getattr(self, "_update_info_bar", None)
            if prev_bar is not None:
                try:
                    prev_bar.close()
                except Exception:
                    pass
                self._update_info_bar = None

            bar = InfoBar(
                icon=InfoBarIcon.INFORMATION,
                title="Доступно обновление",
                content=content,
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=12000,
                parent=self,
            )
            btn_open = PushButton("Обновить", bar)

            def _open_and_close() -> None:
                try:
                    bar.close()
                except Exception:
                    pass
                self._open_updates_dialog()

            btn_open.clicked.connect(_open_and_close)
            bar.addWidget(btn_open)
            bar.adjustSize()
            bar.show()
            self._update_info_bar = bar
        except Exception as e:
            logger.debug(f"[Updater] Не удалось показать плашку обновления: {e}")

    def _sync_update_state_from_dialog(self, report, meta: dict) -> None:
        """Синхронизирует результат ручной проверки из UpdatesDialog со статус-баром."""
        if report is None:
            return
        self._cached_update_report = report
        self._cached_update_meta = dict(meta or {})
        bar = getattr(self, "bottom_status_bar", None)
        if bar is None or not hasattr(bar, "set_update_available"):
            return
        if not self._is_auto_check_updates_enabled():
            bar.set_update_available(False)
            return
        available = not bool(getattr(report, "is_up_to_date", True))
        version = str(
            getattr(report, "remote_version", "") or getattr(report, "remote_tag", "") or ""
        ).strip()
        bar.set_update_available(available, version)

    def _on_auto_check_updates_changed(self, enabled: bool) -> None:
        """Реакция на переключение auto_check_updates в окне обновлений."""
        bar = getattr(self, "bottom_status_bar", None)
        if not enabled:
            self._cancel_and_detach_update_worker()
            prev_bar = getattr(self, "_update_info_bar", None)
            if prev_bar is not None:
                try:
                    prev_bar.close()
                except Exception:
                    pass
                self._update_info_bar = None
            if bar is not None and hasattr(bar, "set_update_available"):
                bar.set_update_available(False)
            return

        cached = getattr(self, "_cached_update_report", None)
        if cached is not None:
            available = not bool(getattr(cached, "is_up_to_date", True))
            version = str(
                getattr(cached, "remote_version", "") or getattr(cached, "remote_tag", "") or ""
            ).strip()
            if bar is not None and hasattr(bar, "set_update_available"):
                bar.set_update_available(available, version)
        else:
            self._start_background_update_check()

    def _emit_service_state(self, name: str, state: ServiceReadiness, message: str = ""):
        """Потокобезопасно обновляет состояние готовности сервиса в UIContext и уведомляет GUI-поток."""
        if hasattr(self, "ui_context") and self.ui_context:
            self.ui_context.set_service_state(name, state, message)
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        try:
            from PyQt6 import sip
            if sip.isdeleted(self):
                return
            self._sig_service_state_changed.emit(name, state.value, message)
        except RuntimeError:
            pass

    def _on_service_readiness_updated(self, name: str, state_val: str, message: str):
        """Обновляет статусбар на GUI-потоке при изменении готовности подсистем."""
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False) or getattr(self, "_shutdown_completed", False):
            return
        try:
            from PyQt6 import sip
            if sip.isdeleted(self):
                return
        except Exception:
            pass
        if getattr(self, "is_busy", False):
            return
        if hasattr(self, "statusBar") and callable(self.statusBar) and self.statusBar():
            if state_val == ServiceReadiness.ERROR.value and message:
                self.statusBar().showMessage(f"⚠️ {name}: {message}", 5000)
            elif state_val == ServiceReadiness.WARMING.value and message:
                self.statusBar().showMessage(f"⏳ {message}", 2500)

    def _on_process_action_completed(self, action_name: str, success: bool, message: str):
        if action_name == "lms_start":
            self._emit_service_state(
                "llm_server",
                ServiceReadiness.READY if success else ServiceReadiness.DEGRADED,
                "" if success else message,
            )
            self._startup_milestone_done.emit("llm_server")
        super()._on_process_action_completed(action_name, success, message)

    def _on_server_state_changed(self, old_state: str, new_state: str):
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        norm = resolve_server_state_name(old_state, new_state)
        if norm == "ready":
            self._emit_service_state("llm_server", ServiceReadiness.READY)
            self._startup_milestone_done.emit("llm_server")
        elif norm == "stopped":
            self._emit_service_state("llm_server", ServiceReadiness.DEGRADED, "Модель LLM не выбрана")
            self._startup_milestone_done.emit("llm_server")
        elif norm == "error":
            self._emit_service_state("llm_server", ServiceReadiness.ERROR, "Ошибка запуска LLM")
            self._startup_milestone_done.emit("llm_server")
        elif norm in ("starting", "restoring", "switching_model"):
            self._emit_service_state("llm_server", ServiceReadiness.WARMING, "Запуск сервера LLM...")
        super()._on_server_state_changed(old_state, new_state)

    def _on_knowledge_sync_finished(self, registry_data: dict):
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        total = registry_data.get("total_documents", len(registry_data.get("documents", {})))
        logger.info(f"[NeonRoute] Фоновая синхронизация базы знаний завершена: {total} документов.")
        self._emit_service_state("knowledge_sync", ServiceReadiness.READY)
        self._startup_milestone_done.emit("knowledge_sync")

    def _on_knowledge_sync_error(self, err: str):
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        self._emit_service_state("knowledge_sync", ServiceReadiness.DEGRADED, err)
        self._startup_milestone_done.emit("knowledge_sync")

    def _sync_splitter_layout(self, is_engineer: bool):
        """
        Динамический расчет геометрии сплиттера под реальную ширину окна.
        Предотвращает сжатие области чата и баги вёрстки.
        """
        if not hasattr(self, "main_splitter") or not self.main_splitter:
            return
        if self.isMinimized():
            return

        total_w = self.main_splitter.width()
        if total_w < 600:
            total_w = self.width()
        if total_w < 600:
            total_w = 1200

        sidebar_w = 270

        if is_engineer:
            try:
                from services.engineer_workspace import EngineerWorkspace
                EngineerWorkspace.get_workspace_dir(create=True)
            except Exception:
                pass
            self.workspace_inspector.setVisible(True)
            if hasattr(self.workspace_inspector, "refresh_files"):
                self.workspace_inspector.refresh_files()
            inspector_w = 380
            chat_w = max(450, total_w - sidebar_w - inspector_w)
            if self.main_splitter.count() >= 3:
                self.main_splitter.setSizes([sidebar_w, chat_w, inspector_w])
            else:
                self.main_splitter.setSizes([sidebar_w, chat_w])
        else:
            if getattr(self, "_workspace_inspector", None) is not None:
                self._workspace_inspector.setVisible(False)
            chat_w = max(500, total_w - sidebar_w)
            if self.main_splitter.count() >= 3:
                self.main_splitter.setSizes([sidebar_w, chat_w, 0])
            else:
                self.main_splitter.setSizes([sidebar_w, chat_w])

    @property
    def art_director(self) -> "ArtDirector":
        """Ленивая потокобезопасная инициализация ArtDirector при первом обращении."""
        if self._art_director is None:
            with self._lazy_service_lock:
                if self._art_director is None:
                    from services.art_director import ArtDirector
                    self._art_director = ArtDirector()
        return self._art_director

    @art_director.setter
    def art_director(self, val: Optional["ArtDirector"]) -> None:
        with self._lazy_service_lock:
            self._art_director = val

    @property
    def tts_service(self) -> "TTSService":
        """Ленивая потокобезопасная инициализация TTSService при первом обращении."""
        if self._tts_service is None:
            with self._lazy_service_lock:
                if self._tts_service is None:
                    from services.tts_service import TTSService
                    self._tts_service = TTSService(DEFAULT_TTS_URL)
        return self._tts_service

    @tts_service.setter
    def tts_service(self, val: Optional["TTSService"]) -> None:
        with self._lazy_service_lock:
            self._tts_service = val

    @property
    def stt_service(self) -> "AudioInputService":
        """Ленивая потокобезопасная инициализация AudioInputService с подключением сигналов UI."""
        if self._stt_service is None:
            with self._lazy_service_lock:
                if self._stt_service is None:
                    from services.stt_service import AudioInputService
                    svc = AudioInputService()
                    if hasattr(self, "btn_mic") and self.btn_mic is not None:
                        svc.recording_started.connect(lambda: self.btn_mic.setText("🔴"))
                        svc.recording_stopped.connect(lambda: self.btn_mic.setText("🎙️"))
                    if hasattr(self, "_on_transcription_ready"):
                        svc.transcription_ready.connect(self._on_transcription_ready)
                    try:
                        from ui.components.audio_player import AudioPlaybackCoordinator
                        AudioPlaybackCoordinator.get_instance().set_echo_guard_callback(svc.set_tts_playing)
                    except Exception:
                        pass
                    self._stt_service = svc
        return self._stt_service

    @stt_service.setter
    def stt_service(self, val: Optional["AudioInputService"]) -> None:
        with self._lazy_service_lock:
            self._stt_service = val

    @property
    def workspace_inspector(self) -> "WorkspaceInspectorWidget":
        """Ленивый геттер инспектора песочницы: инициализирует тяжелые виджеты только при реальной необходимости."""
        if getattr(self, "_workspace_inspector", None) is None:
            self._init_workspace_inspector()
        return self._workspace_inspector

    @workspace_inspector.setter
    def workspace_inspector(self, val):
        self._workspace_inspector = val

    def _init_workspace_inspector(self) -> "WorkspaceInspectorWidget":
        if getattr(self, "_workspace_inspector", None) is not None:
            return self._workspace_inspector

        from ui.components.workspace_inspector import WorkspaceInspectorWidget
        inspector = WorkspaceInspectorWidget(self)
        inspector.setVisible(False)
        inspector.rename_session_requested.connect(self._on_rename_session_requested)
        inspector.workspace_change_requested.connect(
            self._on_engineer_workspace_change_requested
        )
        if hasattr(self, "main_splitter") and self.main_splitter is not None:
            self.main_splitter.addWidget(inspector)
            self.main_splitter.setStretchFactor(2, 0)

        if getattr(self, "current_session", None) and isinstance(self.current_session, dict):
            sess_title = self.current_session.get("title", "Песочница")
            inspector.update_title(sess_title)

        self._workspace_inspector = inspector
        return self._workspace_inspector

    def toggle_workspace_inspector(self):
        if not self.is_engineer_mode_active():
            return
        is_visible = not self.workspace_inspector.isVisible()
        self._sync_splitter_layout(is_engineer=is_visible)

    def _update_mode_ui(self):
        is_eng = self.is_engineer_mode_active()
        is_rp = (self.current_mode == "roleplay" and not is_eng)

        # Делегируем сайдбару отображение состояния компаньона
        has_user_messages = False
        if self.current_session and self.current_session.get("messages"):
            has_user_messages = any(m.get("is_user") for m in self.current_session["messages"])

        if hasattr(self, "sidebar") and hasattr(self.sidebar, "update_companion_state"):
            self.sidebar.update_companion_state(
                is_roleplay=is_rp,
                active_character=getattr(self, "active_character", None),
                has_user_messages=has_user_messages
            )

        if is_eng:
            if hasattr(self, "btn_forge_toggle"):
                self.btn_forge_toggle.setVisible(False)
            from services.engineer_workspace import EngineerWorkspace, EngineerWorkspaceError
            try:
                workspace_path = EngineerWorkspace.get_workspace_dir(create=True)
                self.statusBar().showMessage(f"Режим: Инженер (Рабочая папка {workspace_path})")
            except EngineerWorkspaceError as exc:
                self.statusBar().showMessage(f"Режим: Инженер. {exc}")
        elif self.current_mode == "assistant":
            if hasattr(self, "btn_forge_toggle"):
                self.btn_forge_toggle.setVisible(True)
            self.statusBar().showMessage("Режим: 💬 Ассистент (Элария)")
        else:
            if hasattr(self, "btn_forge_toggle"):
                self.btn_forge_toggle.setVisible(True)
            self.statusBar().showMessage("Режим: Ролевой чат (Импорт Chub/Tavern JSON)")

        if hasattr(self, "btn_scene_bg"):
            self.btn_scene_bg.setVisible(is_rp)
        if hasattr(self, "btn_toggle_inspector"):
            self.btn_toggle_inspector.setVisible(is_eng)

        if hasattr(self, "_dsh_refresh_todo_panel"):
            self._dsh_refresh_todo_panel()
        self._update_header_for_current_state()
        # singleShot гарантирует, что sizeHint кнопок и visibility всех виджетов применились
        QTimer.singleShot(0, lambda: self._sync_splitter_layout(is_eng))

    # =========================================================================
    # Font Zoom & Preference Controls
    # =========================================================================
    def _change_chat_font_size(self, delta: int):
        self.chat_stream.change_font_size(delta)

    def _reset_chat_font_size(self):
        self.chat_stream.reset_font_size()

    def _apply_chat_font_size(self, size: int):
        self.chat_stream.apply_font_size(size)

    def _on_auto_translate_toggled(self, checked: bool):
        self.auto_translate = checked
        self.app_config["auto_translate"] = checked
        ConfigManager.save_config(self.app_config)
        state_str = "включен" if checked else "выключен"
        self.statusBar().showMessage(f"Автоперевод ответов {state_str}.", 3000)

    # =========================================================================
    # Translation, Regeneration, and Message Deletion
    # =========================================================================

    @pyqtSlot(str)
    def _on_engineer_plan_card(self, card_text: str):
        if hasattr(self, "_display_engineer_plan_card"):
            self._display_engineer_plan_card(card_text)

    @pyqtSlot(str, str, str)
    def _on_engineer_thought(self, phase: str, ev_type: str, ev_data: str):
        if hasattr(self, "_display_engineer_thought"):
            self._display_engineer_thought(phase, ev_type, ev_data)

    @pyqtSlot(str, str, int, str)
    def _on_inspector_status(self, status: str, filename: str, line_num: int, error_msg: str):
        inspector = getattr(self, "workspace_inspector", None)
        if not inspector:
            return
        if status == "running":
            inspector.mark_running()
        elif status == "success":
            inspector.mark_success()
        elif status == "error":
            inspector.show_error(filename, line_num, error_msg)

    def _on_llm_error_occurred(self, error: str):
        """Called directly when LMStudioClient emits error_occurred signal."""
        logger.error(f"LM Studio reported error: {error}")



    def eventFilter(self, watched, event: QEvent):
        """Слушает изменение размера вьюпорта скролл-зоны для идеального центрирования кнопки."""
        try:
            if hasattr(self, "scroll_area") and self.scroll_area:
                if watched is self.scroll_area.viewport():
                    if event.type() == QEvent.Type.Resize:
                        self._reposition_scroll_down_button()
                        self._reposition_floating_status()
        except RuntimeError:
            pass
        return super().eventFilter(watched, event)

    def _show_emoji_picker(self):
        from ui.components.emoji_picker import EmojiPickerMenu
        picker = EmojiPickerMenu(target_input=self.input_box, parent=self)
        anchor = self.btn_emoji
        if anchor is None or not anchor.isVisible():
            panel = getattr(self, "input_panel", None)
            if panel is not None and hasattr(panel, "btn_plus"):
                anchor = panel.btn_plus
        picker.show_above_widget(anchor)

    def _select_attachment(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Выберите файлы", "", "All Files (*.*);;Images (*.png *.jpg *.jpeg);;Docs (*.xlsx *.docx *.txt)"
        )
        if files:
            for f in files:
                self.input_panel.add_attachment(Path(f))

    def _on_image_pasted(self, image_path: Path):
        self.input_panel.add_attachment(image_path)
        self.statusBar().showMessage("Скриншот из буфера добавлен во вложения.")

    def _on_files_dropped(self, file_paths: List[Path]):
        for p in file_paths:
            self.input_panel.add_attachment(p)
        self.statusBar().showMessage(f"Прикреплено файлов: {len(file_paths)}", 3000)

    def _update_attachments_ui(self):
        self.input_panel.update_attachments_ui()

    def _remove_attachment(self, path: Path):
        self.input_panel.remove_attachment(path)

    def _toggle_voice_input(self):
        if self.stt_service.is_recording:
            self.stt_service.stop_recording_and_transcribe()
        else:
            # Barge-in: interrupt active TTS playback & CPU synthesis without aborting LLM
            try:
                from ui.components.audio_player import AudioPlaybackCoordinator
                AudioPlaybackCoordinator.get_instance().interrupt_all()
            except Exception:
                pass
            try:
                from services.voice_session_coordinator import VoiceSessionCoordinator
                sid = (self.current_session or {}).get("id", "default") if isinstance(getattr(self, "current_session", None), dict) else "default"
                VoiceSessionCoordinator.get_instance().interrupt_session(str(sid), reason="pc_barge_in")
            except Exception:
                pass
            self.stt_service.start_recording(force=True)

    def _on_transcription_ready(self, text: str):
        cur = self.input_box.toPlainText()
        self.input_box.setPlainText((cur + " " + text).strip())


    # =========================================================================
    # Header Bar & Character Personalization
    # =========================================================================



    def _apply_header_state(self, title: str, status_text: str, color_hex: str, avatar_path: Optional[Any]):
        """Пассивный рендеринг шапки чата от HeaderStateController."""
        if hasattr(self, "header_name_lbl"):
            self.header_name_lbl.setText(title)
        if hasattr(self, "header_status_lbl"):
            self.header_status_lbl.setText(status_text)
            self.header_status_lbl.setStyleSheet(f"color: {color_hex}; font-size: 11px;")
        if hasattr(self, "header_avatar_lbl"):
            effective_avatar = avatar_path
            if not effective_avatar or not Path(str(effective_avatar)).exists():
                effective_avatar = self._get_current_avatar_path() if hasattr(self, "_get_current_avatar_path") else None
            round_pix = render_circular_avatar(effective_avatar, title, size=48, is_user=False)
            self.header_avatar_lbl.setPixmap(round_pix)
            self.header_avatar_lbl.setText("")

    def _update_header_for_current_state(self):
        """Делегирует синхронизацию контекста в HeaderStateController."""
        if hasattr(self, "header_controller"):
            self.header_controller.sync_context(
                mode=self.current_mode,
                character=self.active_character,
                session=self.current_session
            )



    def closeEvent(self, event):
        self._is_closing = True
        self._shutdown_started = True
        header = getattr(self, "chat_header_bar", None)
        if header is not None and hasattr(header, "shutdown"):
            try:
                header.shutdown()
            except Exception:
                pass
        if getattr(self, "floating_status", None) is not None:
            try:
                self.floating_status.cleanup()
            except Exception:
                pass
        bg_timer = getattr(self, "_bg_resize_timer", None)
        if bg_timer is not None:
            try:
                bg_timer.stop()
            except Exception:
                pass
        if getattr(self, "_art_director", None) is not None and hasattr(self._art_director, "router"):
            try:
                self._art_director.router.cancel_deferred_warmup()
            except Exception:
                pass
        if getattr(self, "knowledge_watcher", None) is not None:
            try:
                self.knowledge_watcher.stop()
            except Exception:
                pass
        if getattr(self, "_shutdown_completed", False):
            event.accept()
            super().closeEvent(event)
            return

        # Ignore close event to keep GUI event loop spinning smoothly
        event.ignore()

        if getattr(self, "_shutdown_in_progress", False):
            return

        self._shutdown_in_progress = True

        # Clean up typing loader if active
        self._remove_typing_loader()

        # Release all QtMultimedia players and microphone stream in the GUI thread before exit
        try:
            from ui.components.audio_player import AudioPlaybackCoordinator
            AudioPlaybackCoordinator.get_instance().shutdown_all()
        except Exception:
            pass
        if getattr(self, "_stt_service", None) is not None and hasattr(self._stt_service, "cleanup"):
            try:
                self._stt_service.cleanup()
            except Exception:
                pass

        if hasattr(self, "reminder_controller") and self.reminder_controller:
            try:
                self.reminder_controller.cleanup()
            except Exception as e_tray:
                logger.debug(f"Error cleaning up reminder controller: {e_tray}")

        if hasattr(self, "_knowledge_sync_worker") and self._knowledge_sync_worker:
            try:
                if self._knowledge_sync_worker.isRunning():
                    self._knowledge_sync_worker.wait(400)
            except Exception:
                pass

        self._cancel_and_detach_update_worker()

        if hasattr(self, "_integrity_worker") and self._integrity_worker:
            try:
                if self._integrity_worker.isRunning():
                    self._integrity_worker.quit()
                    self._integrity_worker.wait(400)
            except Exception:
                pass

        if hasattr(self, "knowledge_watcher") and self.knowledge_watcher:
            try:
                self.knowledge_watcher.stop()
            except Exception:
                pass

        # Hide main window to give instant responsiveness
        self.hide()

        # Create and display compact glassmorphism progress dialog
        from ui.dialogs.shutdown_dialog import ShutdownProgressDialog
        self._shutdown_dialog = ShutdownProgressDialog()
        self._shutdown_dialog.show()

        # Run shutdown sequence in background worker thread
        active_session = getattr(self, "current_session", None)
        active_session_id = (
            str(active_session.get("id") or "")
            if isinstance(active_session, dict)
            else ""
        )
        from ui.workers.shutdown_worker import ShutdownWorker
        self._shutdown_worker = ShutdownWorker(self, session_id=active_session_id or None)
        self._shutdown_worker.finished.connect(self._on_shutdown_finished)
        self._shutdown_worker.start()

    def _on_shutdown_finished(self):
        logger.info("Graceful shutdown completed. Exiting application.")
        try:
            from ui.log_console import teardown_global_log_handler
            teardown_global_log_handler()
        except Exception:
            pass
        self._shutdown_completed = True
        if getattr(self, "_shutdown_worker", None) is not None:
            try:
                self._shutdown_worker.wait(2000)
            except Exception:
                pass
            self._shutdown_worker = None
        if getattr(self, "_shutdown_dialog", None) is not None:
            try:
                self._shutdown_dialog.close()
            except Exception:
                pass
            self._shutdown_dialog = None
        QApplication.quit()

    def _on_reminder_triggered(self, text: str):
        asst_name = "Элария" if self.current_mode != "roleplay" or not self.active_character else self.active_character.name
        reminder_bubble = f"🔔 **Напоминаю:** {text}"
        if not hasattr(self, "chat_history"):
            self.chat_history = []
        if self.chat_history and self.chat_history[-1].get("role") == "assistant":
            self.chat_history.append({"role": "user", "content": "[Системное напоминание по таймеру]"})
        self._append_message(asst_name, reminder_bubble, is_user=False)
        self.chat_history.append({"role": "assistant", "content": reminder_bubble})
        self._save_current_session()

    # -------------------------------------------------------------------------
    # Оконный менеджер: совместимость с WindowStateMixin и Windows 11 Fluent
    # -------------------------------------------------------------------------
    def paintEvent(self, event):
        # При наличии пользовательских обоев отрисовываем их через WindowStateMixin.
        # При отсутствии обоев используем полупрозрачную темную подложку,
        # чтобы аппаратный эффект размытия Mica/Acrylic под Windows 11 не перекрывался.
        if getattr(self, '_bg_render_cache', None) and not self._bg_render_cache.isNull():
            WindowStateMixin.paintEvent(self, event)
        else:
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(15, 19, 28, 160))
            painter.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "titleBar") and self.titleBar:
            self.titleBar.resize(self.width(), self.titleBar.height())
            self.titleBar.raise_()
        WindowStateMixin.resizeEvent(self, event)

    def changeEvent(self, event):
        super().changeEvent(event)
        WindowStateMixin.changeEvent(self, event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "titleBar"):
            if self.isFullScreen():
                self.titleBar.setVisible(False)
                if hasattr(self, "_menu_bar") and self._menu_bar:
                    self._menu_bar.setVisible(False)
                if self.centralWidget() and self.centralWidget().layout():
                    self.centralWidget().layout().setContentsMargins(0, 0, 0, 0)
            else:
                self.titleBar.setVisible(True)
                if hasattr(self, "_menu_bar") and self._menu_bar:
                    self._menu_bar.setVisible(True)
                if self.centralWidget() and self.centralWidget().layout():
                    self.centralWidget().layout().setContentsMargins(0, self.titleBar.height(), 0, 0)
                self.titleBar.resize(self.width(), self.titleBar.height())
                self.titleBar.raise_()

    def keyPressEvent(self, event):
        WindowStateMixin.keyPressEvent(self, event)
        if not event.isAccepted():
            super().keyPressEvent(event)

    def _toggle_fullscreen(self):
        WindowStateMixin._toggle_fullscreen(self)
        if hasattr(self, "titleBar"):
            if self.isFullScreen():
                self.titleBar.setVisible(False)
                if hasattr(self, "_menu_bar") and self._menu_bar:
                    self._menu_bar.setVisible(False)
                if self.centralWidget() and self.centralWidget().layout():
                    self.centralWidget().layout().setContentsMargins(0, 0, 0, 0)
            else:
                self.titleBar.setVisible(True)
                if hasattr(self, "_menu_bar") and self._menu_bar:
                    self._menu_bar.setVisible(True)
                if self.centralWidget() and self.centralWidget().layout():
                    self.centralWidget().layout().setContentsMargins(0, self.titleBar.height(), 0, 0)
                self.titleBar.resize(self.width(), self.titleBar.height())
                self.titleBar.raise_()

    def nativeEvent(self, eventType, message):
        """Поддержка Windows 11 Snap Layouts на кнопке разворачивания."""
        if sys.platform == "win32" and hasattr(self, "titleBar"):
            try:
                from ctypes.wintypes import MSG
                import win32con
                from qframelesswindow.titlebar.title_bar_buttons import TitleBarButtonState

                msg = MSG.from_address(message.__int__())
                if msg.hWnd:
                    if msg.message == win32con.WM_NCHITTEST and getattr(self, "_isResizeEnabled", True):
                        if self._is_hover_max_btn():
                            if hasattr(self.titleBar, "maxBtn"):
                                self.titleBar.maxBtn.setState(TitleBarButtonState.HOVER)
                            return True, win32con.HTMAXBUTTON

                    elif msg.message in [0x2A2, win32con.WM_MOUSELEAVE]:
                        if hasattr(self.titleBar, "maxBtn"):
                            self.titleBar.maxBtn.setState(TitleBarButtonState.NORMAL)

                    elif msg.message in [win32con.WM_NCLBUTTONDOWN, win32con.WM_NCLBUTTONDBLCLK] and self._is_hover_max_btn():
                        e = QMouseEvent(
                            QEvent.Type.MouseButtonPress,
                            QPointF(),
                            Qt.MouseButton.LeftButton,
                            Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier
                        )
                        QApplication.sendEvent(self.titleBar.maxBtn, e)
                        return True, 0

                    elif msg.message in [win32con.WM_NCLBUTTONUP, win32con.WM_NCRBUTTONUP] and self._is_hover_max_btn():
                        e = QMouseEvent(
                            QEvent.Type.MouseButtonRelease,
                            QPointF(),
                            Qt.MouseButton.LeftButton,
                            Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier
                        )
                        QApplication.sendEvent(self.titleBar.maxBtn, e)
                        return True, 0
            except Exception:
                pass

        if sys.platform == "win32":
            return WindowsFramelessWindow.nativeEvent(self, eventType, message)
        return False, 0

    def _is_hover_max_btn(self) -> bool:
        if not hasattr(self, "titleBar") or not hasattr(self.titleBar, "maxBtn"):
            return False
        return self.titleBar.childAt(self.titleBar.mapFromGlobal(QCursor.pos())) is self.titleBar.maxBtn

"""
Mode & Model Settings Dialog for NeonRoute.
Allows selecting and persisting dedicated LLM models for Assistant, Roleplay,
and autonomous Engineer Mode, with background hot-swap capabilities.
Redesigned to Windows 11 Fluent Design (FramelessDialog, FluentTitleBar, Adaptive Palette).
"""

import json
import logging
import os
from typing import Optional, List, Dict

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QWidget, QFrame
)
from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog
from qfluentwidgets import (
    FluentTitleBar,
    ComboBox,
    PushButton,
    PrimaryPushButton,
    FluentIcon as FIF,
    IconWidget,
)

from ui.common.palette_utils import extract_adaptive_palette
from utils.config_manager import ConfigManager

logger = logging.getLogger("NeonRoute.ModeModelSettingsDialog")


class EngineerSettingsDialog(IsolatedFramelessDialog):
    """
    Модальное окно выбора моделей по режимам в стиле Windows 11 Fluent Design.
    Позволяет настраивать постоянные GGUF-модели отдельно для:
    - 💬 Ассистент (Элария)
    - 🎭 Ролевой чат (Tavern / RP)
    - 🛠️ Инженер песочницы (Agentic Coding)
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent=parent)
        self._parent_ref = parent
        self.setWindowTitle("Выбор моделей по режимам — NeonRoute")
        self.setObjectName("ModeModelSettingsDialog")
        self.resize(580, 480)
        self.setMinimumSize(520, 420)
        self.setModal(True)

        # 1. Custom Fluent TitleBar с [X] в правом верхнем углу
        title_bar = FluentTitleBar(self)
        self.setTitleBar(title_bar)
        self.titleBar.setFixedHeight(46)
        if hasattr(self.titleBar, "minBtn") and self.titleBar.minBtn:
            self.titleBar.minBtn.hide()
        if hasattr(self.titleBar, "maxBtn") and self.titleBar.maxBtn:
            self.titleBar.maxBtn.hide()
        if hasattr(self.titleBar, "closeBtn") and self.titleBar.closeBtn:
            self.titleBar.closeBtn.setVisible(True)
            try:
                self.titleBar.closeBtn.clicked.disconnect()
            except Exception:
                pass
            self.titleBar.closeBtn.clicked.connect(self.reject)

        self._current_palette: Dict[str, str] = {}
        self._cloud_sync_worker: Optional[QThread] = None

        self._setup_ui()
        self.update_adaptive_palette()

        # Начальная загрузка настроек
        self._load_models_and_settings()
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            self._start_live_cloud_sync()

    def _resolve_pixmap(self) -> Optional[QPixmap]:
        """Ищет активные обои в иерархии родительских окон для адаптивной палитры."""
        parent_win = getattr(self, "_parent_ref", None) or self.parent()
        p = parent_win
        while p:
            if hasattr(p, "background_pixmap") and p.background_pixmap:
                return p.background_pixmap
            if hasattr(p, "window") and hasattr(p.window, "background_pixmap") and p.window.background_pixmap:
                return p.window.background_pixmap
            if hasattr(p, "_bg_render_cache") and p._bg_render_cache:
                return p._bg_render_cache
            p = getattr(p, "_parent_ref", None) or (p.parent() if hasattr(p, "parent") else None)
        return None

    def update_adaptive_palette(self):
        """Адаптирует цветовую палитру окна, карточек и кнопок под активные обои."""
        pixmap = self._resolve_pixmap()
        palette = extract_adaptive_palette(pixmap)
        self._current_palette = palette

        self.setStyleSheet(f"""
            EngineerSettingsDialog#ModeModelSettingsDialog,
            EngineerSettingsDialog {{
                background-color: {palette['bg']};
                border: 1px solid {palette['border']};
                border-radius: 14px;
            }}
            FluentTitleBar {{
                background-color: {palette['bg']};
                border-top-left-radius: 14px;
                border-top-right-radius: 14px;
            }}
            FluentTitleBar QLabel {{
                color: #F8FAFC;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-weight: 600;
                font-size: 13px;
            }}
            QWidget#ModeModelBodyWidget {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            #ModeModelBodyWidget QWidget {{
                background-color: transparent;
            }}
            QFrame.ModeCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QFrame.ModeCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            QLabel#header_title {{
                color: {palette['group_title']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 15px;
                font-weight: 700;
            }}
            QLabel#header_sub {{
                color: {palette['text_secondary']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 11px;
            }}
            QLabel.card_title {{
                color: {palette['text_primary']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 13px;
                font-weight: 600;
            }}
            QLabel.card_hint {{
                color: {palette['text_secondary']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 11px;
            }}
            ComboBox {{
                background-color: {palette['bg']};
                color: {palette['text_primary']};
                border: 1px solid {palette['card_border']};
                border-radius: 6px;
                padding: 5px 12px;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 12px;
                font-weight: 500;
                min-height: 28px;
            }}
            ComboBox:hover {{
                border-color: {palette['accent']};
                background-color: {palette['card_hover']};
            }}
            ComboBox:focus {{
                border-color: {palette['accent']};
            }}
            PushButton {{
                background-color: {palette['btn']};
                border: 1px solid {palette['btn_border']};
                border-radius: 6px;
                color: #F8FAFC;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-weight: 500;
                font-size: 12px;
                padding: 6px 16px;
                min-height: 20px;
            }}
            PushButton:hover {{
                background-color: {palette['btn_hover']};
                border-color: {palette['btn_hover']};
                color: {palette['btn_hover_text']};
                font-weight: 600;
            }}
            PushButton:pressed {{
                background-color: {palette['card_hover']};
                border-color: {palette['border']};
                color: #F8FAFC;
            }}
            PrimaryPushButton {{
                background-color: {palette['accent']};
                border: 1px solid {palette['accent']};
                border-radius: 6px;
                color: #0A0D14;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-weight: 600;
                font-size: 12px;
                padding: 6px 20px;
                min-height: 20px;
            }}
            PrimaryPushButton:hover {{
                background-color: {palette['group_title']};
                border-color: {palette['group_title']};
            }}
        """)

    def showEvent(self, event):
        super().showEvent(event)
        self.update_adaptive_palette()

    def done(self, result: int) -> None:
        self._stop_live_cloud_sync()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_live_cloud_sync()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
        else:
            super().keyPressEvent(event)

    def _setup_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, self.titleBar.height(), 0, 0)
        root_layout.setSpacing(0)

        self.body_widget = QWidget(self)
        self.body_widget.setObjectName("ModeModelBodyWidget")
        body_layout = QVBoxLayout(self.body_widget)
        body_layout.setContentsMargins(24, 12, 24, 20)
        body_layout.setSpacing(12)

        # Header Title & Subtitle
        header_box = QVBoxLayout()
        header_box.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        title_icon = IconWidget(FIF.SPEED_MEDIUM, self.body_widget)
        title_icon.setFixedSize(20, 20)
        title_row.addWidget(title_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.lbl_title = QLabel("ВЫБОР МОДЕЛЕЙ ДЛЯ РЕЖИМОВ", self.body_widget)
        self.lbl_title.setObjectName("header_title")
        title_row.addWidget(self.lbl_title, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        header_box.addLayout(title_row)

        self.lbl_desc = QLabel(
            "Назначьте постоянные модели для каждого рабочего контура",
            self.body_widget
        )
        self.lbl_desc.setObjectName("header_sub")
        self.lbl_desc.setWordWrap(True)
        header_box.addWidget(self.lbl_desc)
        body_layout.addLayout(header_box)

        # Разделитель
        sep = QFrame(self.body_widget)
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("background-color: rgba(255, 255, 255, 0.08);")
        sep.setFixedHeight(1)
        body_layout.addWidget(sep)

        self.lbl_cloud_banner = QLabel(
            "☁️ Включён глобальный режим API — все режимы работают через выбранную облачную модель. "
            "Переключение здесь также обновит активную облачную модель.",
            self.body_widget,
        )
        self.lbl_cloud_banner.setObjectName("lbl_cloud_banner")
        self.lbl_cloud_banner.setWordWrap(True)
        self.lbl_cloud_banner.setStyleSheet(
            "background-color: rgba(0, 240, 255, 0.08); "
            "border: 1px solid rgba(0, 240, 255, 0.30); "
            "border-radius: 8px; padding: 8px 12px; "
            "color: #E2E8F0; font-size: 11px; font-weight: 500;"
        )
        self.lbl_cloud_banner.setVisible(False)
        body_layout.addWidget(self.lbl_cloud_banner)

        # Селектор 1: Ассистент
        self.card_asst = QFrame(self.body_widget)
        self.card_asst.setProperty("class", "ModeCard")
        lay_asst = QVBoxLayout(self.card_asst)
        lay_asst.setContentsMargins(14, 10, 14, 10)
        lay_asst.setSpacing(6)

        hdr_asst = QHBoxLayout()
        hdr_asst.setSpacing(8)
        asst_icon = IconWidget(FIF.CHAT, self.card_asst)
        asst_icon.setFixedSize(18, 18)
        hdr_asst.addWidget(asst_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        lbl_asst_title = QLabel("Ассистент (Элария)", self.card_asst)
        lbl_asst_title.setProperty("class", "card_title")
        hdr_asst.addWidget(lbl_asst_title, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr_asst.addStretch()
        lay_asst.addLayout(hdr_asst)

        lbl_asst_hint = QLabel("Основной диалог, общие вопросы, анализ и рассуждения", self.card_asst)
        lbl_asst_hint.setProperty("class", "card_hint")
        lay_asst.addWidget(lbl_asst_hint)

        self.combo_assistant = ComboBox(self.card_asst)
        self.combo_assistant.setPlaceholderText("Выберите модель для Ассистента...")
        lay_asst.addWidget(self.combo_assistant)

        body_layout.addWidget(self.card_asst)

        # Селектор 2: РП Чат
        self.card_rp = QFrame(self.body_widget)
        self.card_rp.setProperty("class", "ModeCard")
        lay_rp = QVBoxLayout(self.card_rp)
        lay_rp.setContentsMargins(14, 10, 14, 10)
        lay_rp.setSpacing(6)

        hdr_rp = QHBoxLayout()
        hdr_rp.setSpacing(8)
        rp_icon = IconWidget(FIF.MESSAGE, self.card_rp)
        rp_icon.setFixedSize(18, 18)
        hdr_rp.addWidget(rp_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        lbl_rp_title = QLabel("Ролевой чат (Tavern / RP)", self.card_rp)
        lbl_rp_title.setProperty("class", "card_title")
        hdr_rp.addWidget(lbl_rp_title, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr_rp.addStretch()
        lay_rp.addLayout(hdr_rp)

        lbl_rp_hint = QLabel("Отыгрыш персонажей, креативный нарратив, симуляции и диалоги", self.card_rp)
        lbl_rp_hint.setProperty("class", "card_hint")
        lay_rp.addWidget(lbl_rp_hint)

        self.combo_rp = ComboBox(self.card_rp)
        self.combo_rp.setPlaceholderText("Выберите модель для Ролевого чата...")
        lay_rp.addWidget(self.combo_rp)

        body_layout.addWidget(self.card_rp)

        # Селектор 3: Инженер
        self.card_eng = QFrame(self.body_widget)
        self.card_eng.setProperty("class", "ModeCard")
        lay_eng = QVBoxLayout(self.card_eng)
        lay_eng.setContentsMargins(14, 10, 14, 10)
        lay_eng.setSpacing(6)

        hdr_eng = QHBoxLayout()
        hdr_eng.setSpacing(8)
        eng_icon = IconWidget(FIF.DEVELOPER_TOOLS, self.card_eng)
        eng_icon.setFixedSize(18, 18)
        hdr_eng.addWidget(eng_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        lbl_eng_title = QLabel("Инженер песочницы (Agentic Coding)", self.card_eng)
        lbl_eng_title.setProperty("class", "card_title")
        hdr_eng.addWidget(lbl_eng_title, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr_eng.addStretch()
        lay_eng.addLayout(hdr_eng)

        lbl_eng_hint = QLabel("Автономная разработка, запуск тестов, терминал и работа с кодом", self.card_eng)
        lbl_eng_hint.setProperty("class", "card_hint")
        lay_eng.addWidget(lbl_eng_hint)

        self.combo_engineer = ComboBox(self.card_eng)
        self.combo_engineer.setPlaceholderText("Выберите модель для Инженера...")
        lay_eng.addWidget(self.combo_engineer)

        # Алиас для обратной совместимости
        self.combo_models = self.combo_engineer

        body_layout.addWidget(self.card_eng)

        body_layout.addStretch()

        # Нижняя панель кнопок: Обновить (слева), Отмена и Применить (справа)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_open_catalog = PushButton(FIF.DOWNLOAD, "Скачать модели...", self.body_widget)
        self.btn_open_catalog.setObjectName("btn_open_catalog")
        self.btn_open_catalog.setToolTip("Открыть каталог моделей GGUF, подобранных под характеристики вашего ПК")
        self.btn_open_catalog.clicked.connect(self._open_model_catalog_dialog)
        btn_row.addWidget(self.btn_open_catalog)

        self.btn_refresh = PushButton(FIF.SYNC, "Обновить", self.body_widget)
        self.btn_refresh.setObjectName("btn_refresh")
        self.btn_refresh.setToolTip("Обновить список доступных моделей из каталогов и сервера")
        self.btn_refresh.clicked.connect(self._on_refresh_clicked)
        btn_row.addWidget(self.btn_refresh)

        btn_row.addStretch()

        self.btn_cancel = PushButton("Отмена", self.body_widget)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_save = PrimaryPushButton(FIF.ACCEPT, "Применить", self.body_widget)
        self.btn_save.setObjectName("btn_save")
        self.btn_save.clicked.connect(self._on_save_clicked)
        btn_row.addWidget(self.btn_save)

        body_layout.addLayout(btn_row)
        root_layout.addWidget(self.body_widget)

    def _get_available_models(self) -> List[str]:
        """Получает список доступных .gguf моделей и синхронизированных облачных моделей."""
        from utils.config_manager import (
            get_available_cloud_model_refs,
            is_cloud_api_enabled,
        )

        models: List[str] = []
        try:
            from services.server_config import ServerConfigResolver
            discovered = ServerConfigResolver.discover_gguf_models()
            if discovered:
                models.extend(list(discovered.keys()))
        except Exception as e:
            logger.debug(f"Ошибка ServerConfigResolver.discover_gguf_models: {e}")

        cfg = ConfigManager.load_config()
        cloud_enabled = is_cloud_api_enabled(cfg)

        parent_win = getattr(self, "_parent_ref", None) or self.parent()
        if not cloud_enabled and parent_win and hasattr(parent_win, "lm_client") and parent_win.lm_client:
            try:
                client_models = parent_win.lm_client.get_models() or []
                for m in client_models:
                    if m not in models:
                        models.append(m)
            except Exception as e:
                logger.debug(f"Ошибка получения моделей от lm_client: {e}")

        if not models and parent_win and hasattr(parent_win, "lm_combo"):
            combo = parent_win.lm_combo
            if hasattr(combo, "count"):
                for i in range(combo.count()):
                    data_i = combo.itemData(i) if hasattr(combo, "itemData") else None
                    txt = str(data_i).strip() if isinstance(data_i, str) and data_i.strip() else combo.itemText(i).strip()
                    if txt and not txt.startswith("default") and txt not in models:
                        models.append(txt)

        cloud_cfg = cfg.get("cloud_api") if isinstance(cfg, dict) else {}
        if isinstance(cloud_cfg, dict):
            tracked_keys = (
                "cloud_api",
                "active_model",
                "assistant_model_name",
                "rp_model_name",
                "roleplay_model_name",
                "engineer_model_name",
                "engineer_model",
            )
            before_snap = json.dumps({k: cfg.get(k) for k in tracked_keys}, sort_keys=True, ensure_ascii=False)
            cloud_refs = get_available_cloud_model_refs(cfg, prune=True)
            after_snap = json.dumps({k: cfg.get(k) for k in tracked_keys}, sort_keys=True, ensure_ascii=False)
            if after_snap != before_snap:
                try:
                    ConfigManager.save_config(cfg)
                except Exception as e:
                    logger.debug(f"Ошибка сохранения очищенного cloud_api: {e}")
                if parent_win and hasattr(parent_win, "app_config") and isinstance(parent_win.app_config, dict):
                    for k in tracked_keys:
                        if k in cfg:
                            parent_win.app_config[k] = cfg[k]
            for cref in cloud_refs:
                if cref not in models:
                    models.append(cref)

        return models

    @staticmethod
    def _format_model_display_label(model_val: str, cfg: Optional[Dict] = None) -> str:
        from utils.config_manager import get_cloud_model_display_name, is_cloud_model_ref
        if is_cloud_model_ref(model_val):
            disp = get_cloud_model_display_name(model_val, cfg)
            return f"☁️ [Cloud] {disp}"
        return model_val

    @staticmethod
    def _get_combo_model_value(combo: ComboBox) -> str:
        data = combo.currentData() if hasattr(combo, "currentData") else None
        if isinstance(data, str) and data.strip():
            return data.strip()
        return combo.currentText().strip()

    def _populate_combo(self, combo: ComboBox, current_val: str, models: List[str]) -> None:
        from utils.config_manager import is_cloud_model_ref

        cfg = ConfigManager.load_config()
        combo.blockSignals(True)
        combo.clear()
        for m in models:
            label = self._format_model_display_label(m, cfg)
            combo.addItem(label, userData=m)
        if current_val:
            idx = combo.findData(current_val)
            if idx < 0 and not is_cloud_model_ref(current_val):
                idx = combo.findText(current_val)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            elif not is_cloud_model_ref(current_val):
                label = self._format_model_display_label(current_val, cfg)
                combo.addItem(label, userData=current_val)
                combo.setCurrentIndex(combo.count() - 1)
            elif combo.count() > 0:
                combo.setCurrentIndex(0)
        elif combo.count() > 0:
            combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def _load_models_and_settings(self) -> None:
        """Считывает сохранённые модели из config.json и заполняет комбобоксы."""
        from utils.config_manager import is_cloud_api_enabled, make_cloud_model_ref

        models = self._get_available_models()
        cfg = ConfigManager.load_config()
        cloud_enabled = is_cloud_api_enabled(cfg)
        if hasattr(self, "lbl_cloud_banner"):
            self.lbl_cloud_banner.setVisible(cloud_enabled)

        asst_model = (cfg.get("assistant_model_name") or cfg.get("active_model", "")).strip()
        rp_model = (cfg.get("rp_model_name") or cfg.get("active_model", "")).strip()
        eng_model = (cfg.get("engineer_model_name") or cfg.get("engineer_model", "")).strip()

        if cloud_enabled:
            cloud_cfg = cfg.get("cloud_api") if isinstance(cfg, dict) else {}
            active_mid = str((cloud_cfg or {}).get("model_id") or "").strip()
            active_preset = str((cloud_cfg or {}).get("preset") or "openrouter").strip().lower()
            if active_mid:
                active_ref = make_cloud_model_ref(active_preset, active_mid)
                asst_model = active_ref
                rp_model = active_ref
                eng_model = active_ref

        self._populate_combo(self.combo_assistant, asst_model, models)
        self._populate_combo(self.combo_rp, rp_model, models)
        self._populate_combo(self.combo_engineer, eng_model, models)

    def _open_model_catalog_dialog(self) -> None:
        """Открывает стилизованное окно каталога и загрузки подходящих GGUF-моделей."""
        from ui.dialogs.gguf_catalog_dialog import GGUFCatalogDialog
        dlg = GGUFCatalogDialog(parent=self, on_models_changed=self._on_refresh_clicked)
        dlg.exec()
        self._on_refresh_clicked()

    def _stop_live_cloud_sync(self) -> None:
        worker = getattr(self, "_cloud_sync_worker", None)
        if worker is not None:
            try:
                if worker.isRunning():
                    worker.requestInterruption()
                    worker.wait(2000)
            except Exception:
                pass
            self._cloud_sync_worker = None

    def _start_live_cloud_sync(self) -> None:
        if getattr(self, "_cloud_sync_worker", None) and self._cloud_sync_worker.isRunning():
            return

        from utils.config_manager import sync_cloud_models_from_keys

        dlg_ref = self

        class _LiveSyncThread(QThread):
            synced = pyqtSignal(dict)

            def run(self_t):
                if self_t.isInterruptionRequested():
                    return
                try:
                    synced_cfg, _refs = sync_cloud_models_from_keys(verify_remote=True, timeout=6.0)
                    if not self_t.isInterruptionRequested():
                        self_t.synced.emit(synced_cfg)
                except Exception as exc:
                    logger.debug(f"[ModeModelSettingsDialog] Live cloud sync error: {exc}")

        worker = _LiveSyncThread(parent=None)
        worker.synced.connect(dlg_ref._on_live_cloud_synced)
        self._cloud_sync_worker = worker
        worker.start()

    def _on_live_cloud_synced(self, synced_cfg: Dict) -> None:
        worker = getattr(self, "_cloud_sync_worker", None)
        if worker is not None:
            try:
                worker.deleteLater()
            except Exception:
                pass
            self._cloud_sync_worker = None

        if not isinstance(synced_cfg, dict):
            return
        try:
            ConfigManager.save_config(synced_cfg)
        except Exception as e:
            logger.debug(f"Ошибка сохранения результатов живой синхронизации cloud_api: {e}")

        parent_win = getattr(self, "_parent_ref", None) or self.parent()
        if parent_win and hasattr(parent_win, "app_config") and isinstance(parent_win.app_config, dict):
            for k in (
                "cloud_api",
                "active_model",
                "assistant_model_name",
                "rp_model_name",
                "roleplay_model_name",
                "engineer_model_name",
                "engineer_model",
            ):
                if k in synced_cfg:
                    parent_win.app_config[k] = synced_cfg[k]

        asst_sel = self._get_combo_model_value(self.combo_assistant)
        rp_sel = self._get_combo_model_value(self.combo_rp)
        eng_sel = self._get_combo_model_value(self.combo_engineer)
        models = self._get_available_models()
        self._populate_combo(self.combo_assistant, asst_sel, models)
        self._populate_combo(self.combo_rp, rp_sel, models)
        self._populate_combo(self.combo_engineer, eng_sel, models)

    def _on_refresh_clicked(self) -> None:
        """Обновляет список моделей при нажатии на кнопку обновления."""
        asst_sel = self._get_combo_model_value(self.combo_assistant)
        rp_sel = self._get_combo_model_value(self.combo_rp)
        eng_sel = self._get_combo_model_value(self.combo_engineer)

        models = self._get_available_models()

        self._populate_combo(self.combo_assistant, asst_sel, models)
        self._populate_combo(self.combo_rp, rp_sel, models)
        self._populate_combo(self.combo_engineer, eng_sel, models)
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            self._start_live_cloud_sync()

    def _on_save_clicked(self) -> None:
        """
        Сохраняет выбранные модели для всех трех режимов в config.json.
        При необходимости инициирует фоновый hot-swap активной модели или синхронизирует cloud_api.
        """
        from utils.config_manager import (
            CLOUD_PRESET_BASE_URLS,
            get_cloud_model_display_name,
            is_cloud_api_enabled,
            is_cloud_model_ref,
            make_cloud_model_ref,
            parse_cloud_model_ref,
        )

        asst_model = self._get_combo_model_value(self.combo_assistant)
        rp_model = self._get_combo_model_value(self.combo_rp)
        eng_model = self._get_combo_model_value(self.combo_engineer)

        # Определение активного режима текущей сессии
        parent_win = getattr(self, "_parent_ref", None) or self.parent()
        current_sess = getattr(parent_win, "current_session", None) if parent_win else None
        active_mode = "assistant"
        if current_sess and isinstance(current_sess, dict):
            raw_mode = str(current_sess.get("mode") or "assistant").lower()
            raw_type = str(current_sess.get("type") or "").lower()
            if raw_type == "engineering" or raw_mode in ("engineer", "engineering"):
                active_mode = "engineer"
            elif raw_mode in ("rp", "roleplay"):
                active_mode = "rp"
        elif parent_win and hasattr(parent_win, "is_engineer_mode_active") and parent_win.is_engineer_mode_active():
            active_mode = "engineer"

        if active_mode == "engineer":
            target_model = eng_model
        elif active_mode == "rp":
            target_model = rp_model
        else:
            target_model = asst_model

        # 1. Запись в config.json
        cfg = ConfigManager.load_config()
        cloud_enabled = is_cloud_api_enabled(cfg)

        cfg["assistant_model_name"] = asst_model
        cfg["rp_model_name"] = rp_model
        cfg["roleplay_model_name"] = rp_model
        cfg["engineer_model_name"] = eng_model
        cfg["engineer_model"] = eng_model

        if cloud_enabled:
            from utils.config_manager import sync_cloud_active_model_to_modes
            cloud_cfg = dict(cfg.get("cloud_api") or {})
            old_ref = make_cloud_model_ref(
                str(cloud_cfg.get("preset") or "openrouter"),
                str(cloud_cfg.get("model_id") or ""),
            )
            chosen_cloud_ref = ""
            if is_cloud_model_ref(target_model) and target_model != old_ref:
                chosen_cloud_ref = target_model
            else:
                for cand in (asst_model, rp_model, eng_model):
                    if is_cloud_model_ref(cand) and cand != old_ref:
                        chosen_cloud_ref = cand
                        break
                if not chosen_cloud_ref and is_cloud_model_ref(target_model):
                    chosen_cloud_ref = target_model

            if chosen_cloud_ref:
                parsed = parse_cloud_model_ref(chosen_cloud_ref)
                if parsed:
                    from utils.config_manager import (
                        dpapi_encrypt,
                        get_cloud_key_for_preset,
                        infer_cloud_model_context,
                        upsert_saved_cloud_model,
                    )
                    c_preset, c_mid = parsed
                    if c_preset:
                        cloud_cfg["preset"] = c_preset
                    cloud_cfg["model_id"] = c_mid
                    cloud_cfg["model_display_name"] = get_cloud_model_display_name(chosen_cloud_ref, cfg)

                    # Автосинхронизация ключа, Base URL и контекста для выбранного провайдера/модели
                    preset_plain = get_cloud_key_for_preset(cloud_cfg, c_preset)
                    keys_map = cloud_cfg.get("api_keys_by_preset") if isinstance(cloud_cfg.get("api_keys_by_preset"), dict) else {}
                    if keys_map.get(c_preset):
                        cloud_cfg["api_key"] = str(keys_map[c_preset])
                    elif preset_plain:
                        cloud_cfg["api_key"] = dpapi_encrypt(preset_plain)

                    matched = False
                    for item in (cloud_cfg.get("saved_models") or []):
                        if isinstance(item, dict) and (
                            item.get("ref") == chosen_cloud_ref
                            or (item.get("model_id") == c_mid and item.get("preset") == c_preset)
                        ):
                            if item.get("base_url"):
                                cloud_cfg["base_url"] = str(item["base_url"]).strip().rstrip("/")
                            elif c_preset and CLOUD_PRESET_BASE_URLS.get(c_preset):
                                cloud_cfg["base_url"] = CLOUD_PRESET_BASE_URLS[c_preset]
                            if item.get("context_length"):
                                cloud_cfg["context_length"] = int(item["context_length"])
                            matched = True
                            break

                    if not matched:
                        models_by_preset = cloud_cfg.get("models_by_preset") if isinstance(cloud_cfg.get("models_by_preset"), dict) else {}
                        for item in (models_by_preset.get(c_preset) or []):
                            if isinstance(item, dict) and str(item.get("model_id") or "").strip() == c_mid:
                                if item.get("base_url"):
                                    cloud_cfg["base_url"] = str(item["base_url"]).strip().rstrip("/")
                                elif c_preset and CLOUD_PRESET_BASE_URLS.get(c_preset):
                                    cloud_cfg["base_url"] = CLOUD_PRESET_BASE_URLS[c_preset]
                                ctx_v = int(item.get("context_length") or 0) or infer_cloud_model_context(c_mid, fallback=65536)
                                cloud_cfg["context_length"] = ctx_v
                                upsert_saved_cloud_model(
                                    cloud_cfg,
                                    {
                                        "ref": chosen_cloud_ref,
                                        "model_id": c_mid,
                                        "display_name": cloud_cfg["model_display_name"],
                                        "preset": c_preset,
                                        "base_url": cloud_cfg.get("base_url", ""),
                                        "context_length": ctx_v,
                                    },
                                )
                                matched = True
                                break
                        if not matched:
                            if c_preset and CLOUD_PRESET_BASE_URLS.get(c_preset):
                                cloud_cfg["base_url"] = CLOUD_PRESET_BASE_URLS[c_preset]
                            cloud_cfg["context_length"] = infer_cloud_model_context(
                                c_mid, fallback=int(cloud_cfg.get("context_length") or 65536)
                            )
                    cfg["cloud_api"] = cloud_cfg
                    sync_cloud_active_model_to_modes(cfg, chosen_cloud_ref)
                    asst_model = cfg["assistant_model_name"]
                    rp_model = cfg["rp_model_name"]
                    eng_model = cfg["engineer_model_name"]
            elif target_model and not is_cloud_model_ref(target_model):
                try:
                    from ui.common.toast_helper import toast_warning
                    toast_warning(
                        parent_win or self,
                        "Глобальный режим API",
                        "Включён глобальный режим API — для возврата к локальным GGUF-моделям отключите его в «Настройка облачных моделей».",
                    )
                except Exception:
                    pass

        ConfigManager.save_config(cfg)

        if parent_win:
            if hasattr(parent_win, "app_config") and isinstance(parent_win.app_config, dict):
                parent_win.app_config["assistant_model_name"] = asst_model
                parent_win.app_config["rp_model_name"] = rp_model
                parent_win.app_config["roleplay_model_name"] = rp_model
                parent_win.app_config["engineer_model_name"] = eng_model
                parent_win.app_config["engineer_model"] = eng_model
                if "active_model" in cfg:
                    parent_win.app_config["active_model"] = cfg["active_model"]
                if "cloud_api" in cfg:
                    parent_win.app_config["cloud_api"] = dict(cfg["cloud_api"])

            if hasattr(parent_win, "statusBar") and callable(parent_win.statusBar):
                sb = parent_win.statusBar()
                if sb and hasattr(sb, "refresh_llm_cloud_status"):
                    sb.refresh_llm_cloud_status(cfg)

            current_loaded = getattr(getattr(parent_win, "lm_client", None), "_last_loaded_model_id", None) or getattr(parent_win, "active_lms_model", "")
            if target_model:
                parent_win.active_lms_model = target_model
                store = getattr(parent_win, "telemetry_store", None)
                if store is not None and hasattr(store, "invalidate_context"):
                    store.invalidate_context("model_changed")
                if current_sess and isinstance(current_sess, dict):
                    current_sess["model_id"] = target_model
                    if hasattr(parent_win, "_save_current_session"):
                        try:
                            parent_win._save_current_session()
                        except Exception as e:
                            logger.warning(f"Ошибка сохранения сессии при смене модели: {e}")

                if hasattr(parent_win, "lm_combo") and parent_win.lm_combo:
                    idx = parent_win.lm_combo.findText(target_model)
                    if idx >= 0:
                        parent_win.lm_combo.setCurrentIndex(idx)
                    else:
                        parent_win.lm_combo.addItem(target_model)
                        parent_win.lm_combo.setCurrentIndex(parent_win.lm_combo.count() - 1)

                if (
                    not cloud_enabled
                    and not is_cloud_model_ref(target_model)
                    and current_loaded != target_model
                    and hasattr(parent_win, "lm_client")
                    and hasattr(parent_win.lm_client, "ensure_model_loaded")
                ):
                    import threading
                    def _hot_swap():
                        try:
                            parent_win.lm_client.ensure_model_loaded(preferred_model=target_model)
                        except Exception as err:
                            logger.warning(f"[ModeModelSettingsDialog] Ошибка подгрузки модели: {err}")
                    threading.Thread(target=_hot_swap, daemon=True).start()

        self.accept()


ModeModelSettingsDialog = EngineerSettingsDialog

"""
ui/dialogs/llm_engine_settings_dialog.py
========================================
Диалог настройки движка LLM (llama-server.exe) в стиле Windows 11 Fluent Design
(FramelessDialog, FluentTitleBar, Dynamic Adaptive Palette).
Позволяет настраивать квантование KV-кэша (Q8_0 / Q4_0 / FP16) и Flash Attention (-fa on/off)
с реактивной карточкой подсказок и аппаратным аудитом GPU.
"""

import logging
from typing import Optional, Dict, Any
from pathlib import Path

from PyQt6.QtCore import Qt, QObject, pyqtSignal
from PyQt6 import sip
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QWidget,
    QFrame,
    QFileDialog,
    QScrollArea,
)
from qframelesswindow import FramelessDialog
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    SwitchButton,
    SegmentedWidget,
    PushButton,
    PrimaryPushButton,
    FluentIcon as FIF,
    IconWidget,
    FluentTitleBar,
    SmoothScrollDelegate,
)

import config
from services.layer_budgeter import LayerBudgeter
from services.server_config import ServerConfigResolver
from services.llama_downloader import is_llama_server_installed, get_llama_download_manager
from ui.common.palette_utils import extract_adaptive_palette
from ui.common.toast_helper import toast_success, toast_error, toast_info
from utils.config_manager import ConfigManager

logger = logging.getLogger("NeonRoute.LLMEngineSettingsDialog")


class _LlamaDownloadQtBridge(QObject):
    """Безопасный мост сигналов из фонового потока LlamaDownloadManager в UI-поток диалога."""
    progress_signal = pyqtSignal(str, int, int)
    finished_signal = pyqtSignal(str, bool, str)


class LLMEngineSettingsDialog(FramelessDialog):
    """
    Лаконичный модальный диалог на базе PyQt-Fluent-Widgets и FramelessDialog:
    - Аппаратный статус GPU и Compute Capability
    - Селектор типа KV-кэша с реактивной подсказкой
    - Переключатель Flash Attention
    - Сохранение и горячий перезапуск сервера
    - Динамическая адаптивная палитра под цвет активных обоев
    """

    KV_OPTIONS = [
        ("q8_0", "Q8_0 (Рекомендуется / Баланс)"),
        ("q8_0_q4_0", "Q8_0 / Q4_0 (Асимметричный • Умный баланс)"),
        ("q4_0", "Q4_0 (Экстремальная экономия VRAM)"),
        ("f16", "FP16 (Без сжатия / Эталонная точность)"),
    ]

    HINTS_DATA = {
        "q8_0": {
            "title": "Q8_0 — Оптимальный баланс (Рекомендуется)",
            "title_color": "#10B981",
            "border_color": "rgba(16, 185, 129, 0.35)",
            "bg_color": "rgba(16, 185, 129, 0.08)",
            "budget": "~64 КБ на токен | Экономия VRAM: 50%",
            "effect": "Сжимает контекст вдвое без потери качества (деградация <0.05%). Идеально для диалогов 24.5K на 8 ГБ VRAM.",
            "side_effect": "Побочные эффекты отсутствуют. Рекомендуется для всех видеокарт поколения Turing и новее.",
            "side_color": "#10B981",
        },
        "q8_0_q4_0": {
            "title": "Q8_0 / Q4_0 — Асимметричный баланс (Ключи Q8 / Значения Q4)",
            "title_color": "#06B6D4",
            "border_color": "rgba(6, 182, 212, 0.35)",
            "bg_color": "rgba(6, 182, 212, 0.08)",
            "budget": "~50 КБ на токен | Экономия VRAM: 62%",
            "effect": "Ключи внимания сохраняются в высоком качестве (Q8), а значения сжимаются (Q4). Идеально высвобождает VRAM под контекст 24K–32K без деградации рассуждений.",
            "side_effect": "Требует обязательного включения Flash Attention (поддерживается на GPU Turing и новее).",
            "side_color": "#06B6D4",
        },
        "q4_0": {
            "title": "Q4_0 — Экстремальная экономия памяти",
            "title_color": "#F59E0B",
            "border_color": "rgba(245, 158, 11, 0.35)",
            "bg_color": "rgba(245, 158, 11, 0.08)",
            "budget": "~36 КБ на токен | Экономия VRAM: 75%",
            "effect": "Буфер в 4 раза легче, высвобождает до 1.5 ГБ VRAM под веса тяжелых моделей.",
            "side_effect": "В сверхдлинных чатах (>15K токенов) возможна потеря связности и мелких деталей сюжета/кода.",
            "side_color": "#FB923C",
        },
        "f16": {
            "title": "FP16 — Без сжатия (Студийная точность)",
            "title_color": "#CBD5E1",
            "border_color": "rgba(148, 163, 184, 0.30)",
            "bg_color": "rgba(148, 163, 184, 0.06)",
            "budget": "~128 КБ на токен | Экономия VRAM: 0%",
            "effect": "Математически точный расчет внимания без квантования.",
            "side_effect": "На контексте 24K токенов кэш займет более 3.2 ГБ VRAM, что вызовет вытеснение слоев модели на медленный CPU.",
            "side_color": "#F87171",
        },
    }

    THINKING_HINTS = {
        "auto": "Включается в режиме Инженера для сложного кода; отключается в диалогах, RP и при генерации арт-промптов.",
        "on": "Модель всегда рассуждает перед ответом (кроме генерации SDXL-промптов).",
        "off": "Мгновенные ответы без блока мыслей <think> и лишнего расхода токенов.",
    }

    def __init__(self, parent: Optional[QWidget] = None):
        # Изолируем owner HWND от MainWindow/SettingsDialog, чтобы FramelessDialog
        # не вызывал DWM-рассинхрон главного окна при сворачивании/разворачивании.
        super().__init__(parent=None)
        self._parent_ref = parent
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowTitle("Настройки движка LLM (llama-server) — NeonRoute")
        self.setObjectName("LLMEngineSettingsDialog")
        self.resize(520, 660)
        self.setMinimumSize(460, 520)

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
        self._dl_bridge = _LlamaDownloadQtBridge(self)
        self._dl_bridge.progress_signal.connect(self._on_download_progress)
        self._dl_bridge.finished_signal.connect(self._on_download_finished)
        self._dl_attached: bool = False

        self._load_current_settings()
        self._init_ui()
        self.update_adaptive_palette()
        self._sync_with_current_config()
        self._refresh_engine_status()
        self._attach_download_manager()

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
            LLMEngineSettingsDialog#LLMEngineSettingsDialog,
            LLMEngineSettingsDialog {{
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
            QWidget#LLMEngineBodyWidget {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            #LLMEngineBodyWidget QWidget {{
                background-color: transparent;
            }}
            #LLMEngineSettingsDialog QScrollArea {{
                background-color: transparent;
                border: none;
            }}
            QLabel#dialogTitle {{
                color: {palette['group_title']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 15px;
                font-weight: 700;
            }}
            QLabel#dialogSubtitle {{
                color: {palette['text_secondary']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 11px;
            }}
            QFrame#hwCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QFrame#hwCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            QFrame#engineCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QFrame#engineCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            QFrame#faFrame {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QFrame#faFrame:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            QFrame#thinkingFrame {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QFrame#thinkingFrame:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            QFrame#mtpFrame {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QFrame#mtpFrame:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            QLabel.section_label {{
                color: {palette['text_primary']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-weight: 600;
                font-size: 12px;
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

        # Обновляем оформление карточки-подсказки с текущим KV
        if hasattr(self, "current_kv"):
            self._update_hint_card(self.current_kv)

    def _apply_theme(self):
        """Fluent Dark / Adaptive Palette стилизация (обратная совместимость)."""
        self.update_adaptive_palette()

    def showEvent(self, event):
        super().showEvent(event)
        self.update_adaptive_palette()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
        else:
            super().keyPressEvent(event)

    def _load_current_settings(self):
        """Загрузка профиля оборудования и сохраненной конфигурации."""
        self.hw_profile = LayerBudgeter.detect_hardware_kv_profile()
        self.app_cfg = ConfigManager.load_config()
        self.current_kv = self.app_cfg.get("kv_cache_type", "q8_0").lower()
        if self.current_kv in ("fp16", "f16"):
            self.current_kv = "f16"
        elif self.current_kv in ("q8_0_q4_0", "q8_0/q4_0", "q8_0-q4_0"):
            self.current_kv = "q8_0_q4_0"
        elif "q4" in self.current_kv:
            self.current_kv = "q4_0"
        else:
            self.current_kv = "q8_0"

        default_fa = bool(self.hw_profile.get("recommended_fa", False))
        self.current_fa = bool(self.app_cfg.get("flash_attention_enabled", default_fa))
        self._initial_kv = self.current_kv
        self._initial_fa = self.current_fa
        self.current_thinking = str(self.app_cfg.get("thinking_mode", "auto")).lower()
        if self.current_thinking not in ("auto", "on", "off"):
            self.current_thinking = "auto"
        self.current_mtp = bool(self.app_cfg.get("mtp_enabled", True))
        try:
            self.current_mtp_draft_max = max(1, min(8, int(self.app_cfg.get("mtp_draft_max", 3) or 3)))
        except (ValueError, TypeError):
            self.current_mtp_draft_max = 3
        self._initial_mtp = self.current_mtp
        self._initial_mtp_draft_max = self.current_mtp_draft_max

    def _init_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, self.titleBar.height(), 0, 0)
        root_layout.setSpacing(0)

        self.body_widget = QWidget(self)
        self.body_widget.setObjectName("LLMEngineBodyWidget")
        main_layout = QVBoxLayout(self.body_widget)
        main_layout.setContentsMargins(20, 14, 20, 16)
        main_layout.setSpacing(12)

        # 1. Заголовок диалога
        header_box = QVBoxLayout()
        header_box.setSpacing(3)

        header_layout = QHBoxLayout()
        header_layout.setSpacing(8)
        header_icon = IconWidget(FIF.DEVELOPER_TOOLS, self.body_widget)
        header_icon.setFixedSize(22, 22)
        header_layout.addWidget(header_icon)

        title_label = QLabel("НАСТРОЙКИ ДВИЖКА LLM", self.body_widget)
        title_label.setObjectName("dialogTitle")
        header_layout.addWidget(title_label)
        header_layout.addStretch()
        header_box.addLayout(header_layout)

        subtitle = CaptionLabel("Оптимизация распределения памяти и аппаратного ускорения контекста", self.body_widget)
        subtitle.setObjectName("dialogSubtitle")
        header_box.addWidget(subtitle)
        main_layout.addLayout(header_box)

        # Разделитель
        sep = QFrame(self.body_widget)
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("background-color: rgba(255, 255, 255, 0.08);")
        sep.setFixedHeight(1)
        main_layout.addWidget(sep)

        # Прокручиваемая область с карточками параметров
        self.scroll_area = QScrollArea(self.body_widget)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll_delegate = SmoothScrollDelegate(self.scroll_area)

        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(0, 4, 10, 4)
        scroll_layout.setSpacing(10)

        # 2. Карточка аппаратного статуса GPU
        self.hw_card = QFrame(scroll_content)
        self.hw_card.setObjectName("hwCard")
        hw_layout = QHBoxLayout(self.hw_card)
        hw_layout.setContentsMargins(16, 12, 16, 12)
        hw_layout.setSpacing(12)

        chip_icon = IconWidget(FIF.APPLICATION, self.hw_card)
        chip_icon.setFixedSize(28, 28)
        hw_layout.addWidget(chip_icon)

        hw_text_layout = QVBoxLayout()
        hw_text_layout.setSpacing(2)

        gpu_name = self.hw_profile.get("gpu_name", "Unknown GPU")
        vendor = str(self.hw_profile.get("vendor", "unknown")).lower()
        vram_mb = self.hw_profile.get("vram_total_mb", 0)
        cc_str = self.hw_profile.get("compute_cap", "N/A")
        fa_supported = self.hw_profile.get("supported", False)

        vram_display = f" ({vram_mb} МБ)" if vram_mb > 0 else ""
        if vendor == "nvidia":
            hw_title = BodyLabel(f"Видеокарта: {gpu_name}{vram_display}", self.hw_card)
            status_text = (
                f"NVIDIA Compute Capability {cc_str} • Аппаратный Flash Attention поддерживается (Turing+)"
                if fa_supported
                else f"NVIDIA Compute Capability {cc_str} • Flash Attention не поддерживается архитектурой"
            )
            status_color = "#10B981" if fa_supported else "#94A3B8"
        elif vendor == "amd":
            hw_title = BodyLabel(f"Видеокарта: {gpu_name}{vram_display}", self.hw_card)
            status_text = "Архитектура AMD Radeon • Ускорение через Vulkan / DirectML (Flash Attention недоступен)"
            status_color = "#38BDF8"
        elif vendor == "intel":
            hw_title = BodyLabel(f"Видеокарта: {gpu_name}{vram_display}", self.hw_card)
            status_text = "Архитектура Intel • Ускорение через Vulkan / OpenVINO (Flash Attention недоступен)"
            status_color = "#38BDF8"
        else:
            hw_title = BodyLabel("Видеокарта: Дискретный GPU не обнаружен (CPU-режим)", self.hw_card)
            status_text = "Вычисления выполняются на центральном процессоре (AVX2 / CPU)"
            status_color = "#94A3B8"

        if vendor != "nvidia":
            if not self.hw_profile.get("cpu_avx2", True):
                status_text += " • CPU без AVX2 (режим совместимости)"

        hw_title.setWordWrap(True)
        hw_title.setStyleSheet("font-weight: bold; color: #E2E8F0;")
        hw_text_layout.addWidget(hw_title)

        hw_desc = CaptionLabel(status_text, self.hw_card)
        hw_desc.setWordWrap(True)
        hw_desc.setStyleSheet(f"color: {status_color};")
        hw_text_layout.addWidget(hw_desc)

        hw_layout.addLayout(hw_text_layout, 1)
        scroll_layout.addWidget(self.hw_card)

        # 3. Карточка «Движок llama-server и папка моделей»
        self.engine_card = QFrame(scroll_content)
        self.engine_card.setObjectName("engineCard")
        engine_layout = QVBoxLayout(self.engine_card)
        engine_layout.setContentsMargins(16, 12, 16, 12)
        engine_layout.setSpacing(10)

        # Ряд 1: статус llama-server и кнопка загрузки
        row_server = QHBoxLayout()
        row_server.setSpacing(10)
        server_icon = IconWidget(FIF.DEVELOPER_TOOLS, self.engine_card)
        server_icon.setFixedSize(22, 22)
        row_server.addWidget(server_icon)

        self.lbl_server_status = BodyLabel("", self.engine_card)
        self.lbl_server_status.setWordWrap(True)
        self.lbl_server_status.setStyleSheet("font-weight: 600;")
        row_server.addWidget(self.lbl_server_status, 1)

        self.btn_download_server = PushButton(FIF.DOWNLOAD, "Скачать / обновить", self.engine_card)
        self.btn_download_server.clicked.connect(self._on_download_server_clicked)
        row_server.addWidget(self.btn_download_server)
        engine_layout.addLayout(row_server)

        # Ряд 1.5: статус кастомного PrismML llama-server (для PTQ1_0 / Ternary-Bonsai)
        row_prism = QHBoxLayout()
        row_prism.setSpacing(10)
        prism_icon = IconWidget(FIF.DEVELOPER_TOOLS, self.engine_card)
        prism_icon.setFixedSize(20, 20)
        row_prism.addWidget(prism_icon)

        self.lbl_prism_status = BodyLabel("", self.engine_card)
        self.lbl_prism_status.setWordWrap(True)
        self.lbl_prism_status.setStyleSheet("font-weight: 600;")
        row_prism.addWidget(self.lbl_prism_status, 1)

        self.btn_download_prism_server = PushButton(FIF.DOWNLOAD, "Скачать / обновить", self.engine_card)
        self.btn_download_prism_server.clicked.connect(self._on_download_prism_server_clicked)
        row_prism.addWidget(self.btn_download_prism_server)
        engine_layout.addLayout(row_prism)

        # Разделитель внутри карточки
        sub_sep = QFrame(self.engine_card)
        sub_sep.setFrameShape(QFrame.Shape.HLine)
        sub_sep.setStyleSheet("background-color: rgba(255, 255, 255, 0.05);")
        sub_sep.setFixedHeight(1)
        engine_layout.addWidget(sub_sep)

        # Ряд 2: папка моделей и кнопка Обзор
        row_models = QHBoxLayout()
        row_models.setSpacing(10)
        models_icon = IconWidget(FIF.FOLDER, self.engine_card)
        models_icon.setFixedSize(22, 22)
        row_models.addWidget(models_icon)

        models_vbox = QVBoxLayout()
        models_vbox.setSpacing(2)
        models_title = CaptionLabel("Папка .gguf моделей:", self.engine_card)
        models_title.setStyleSheet("color: #94A3B8; font-size: 11px;")
        models_vbox.addWidget(models_title)

        self.lbl_models_path = CaptionLabel("", self.engine_card)
        self.lbl_models_path.setWordWrap(True)
        self.lbl_models_path.setStyleSheet("color: #CBD5E1; font-weight: 500; font-size: 11px;")
        models_vbox.addWidget(self.lbl_models_path)
        row_models.addLayout(models_vbox, 1)

        self.btn_browse_models = PushButton(FIF.FOLDER, "Обзор...", self.engine_card)
        self.btn_browse_models.clicked.connect(self._on_browse_models_clicked)
        row_models.addWidget(self.btn_browse_models)
        engine_layout.addLayout(row_models)

        scroll_layout.addWidget(self.engine_card)

        # 3. Блок выбора квантования KV-кэша
        kv_section_label = BodyLabel("Тип буфера KV-кэша (контекста):", scroll_content)
        kv_section_label.setProperty("class", "section_label")
        kv_section_label.setStyleSheet("font-weight: 600; color: #CBD5E1;")
        scroll_layout.addWidget(kv_section_label)

        self.kv_combo = ComboBox(scroll_content)
        for _, label in self.KV_OPTIONS:
            self.kv_combo.addItem(label)
        self.kv_combo.currentIndexChanged.connect(self._on_kv_selection_changed)
        scroll_layout.addWidget(self.kv_combo)

        # 4. Реактивная карточка-подсказка
        self.hint_card = QFrame(scroll_content)
        self.hint_card.setObjectName("hintCard")
        hint_layout = QVBoxLayout(self.hint_card)
        hint_layout.setContentsMargins(16, 14, 16, 14)
        hint_layout.setSpacing(8)

        hint_title_row = QHBoxLayout()
        hint_title_row.setContentsMargins(0, 0, 0, 0)
        hint_title_row.setSpacing(8)
        self.hint_icon_widget = IconWidget(FIF.SETTING, self.hint_card)
        self.hint_icon_widget.setFixedSize(18, 18)
        hint_title_row.addWidget(self.hint_icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hint_title_lbl = BodyLabel("", self.hint_card)
        self.hint_title_lbl.setStyleSheet("font-weight: bold; font-size: 13px;")
        hint_title_row.addWidget(self.hint_title_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        hint_title_row.addStretch(1)
        hint_layout.addLayout(hint_title_row)

        self.hint_budget_lbl = CaptionLabel("", self.hint_card)
        self.hint_budget_lbl.setStyleSheet("color: #00F0FF; font-weight: 600; font-size: 11px;")
        hint_layout.addWidget(self.hint_budget_lbl)

        self.hint_effect_lbl = CaptionLabel("", self.hint_card)
        self.hint_effect_lbl.setWordWrap(True)
        self.hint_effect_lbl.setStyleSheet("color: #CBD5E1; font-size: 11px; line-height: 1.4;")
        hint_layout.addWidget(self.hint_effect_lbl)

        self.hint_side_lbl = CaptionLabel("", self.hint_card)
        self.hint_side_lbl.setWordWrap(True)
        self.hint_side_lbl.setStyleSheet("font-size: 11px; line-height: 1.4;")
        hint_layout.addWidget(self.hint_side_lbl)

        scroll_layout.addWidget(self.hint_card)

        # 5. Переключатель Flash Attention
        self.fa_frame = QFrame(scroll_content)
        self.fa_frame.setObjectName("faFrame")
        fa_layout = QHBoxLayout(self.fa_frame)
        fa_layout.setContentsMargins(14, 10, 14, 10)
        fa_layout.setSpacing(12)

        fa_text_layout = QVBoxLayout()
        fa_text_layout.setSpacing(2)
        fa_title = BodyLabel("Аппаратное ускорение Flash Attention (-fa on)", self.fa_frame)
        fa_title.setWordWrap(True)
        fa_title.setStyleSheet("font-weight: 600; color: #E2E8F0;")
        fa_text_layout.addWidget(fa_title)

        fa_desc = CaptionLabel("Выполняет расчет внимания через быстрые SRAM-тензорные ядра чипа.", self.fa_frame)
        fa_desc.setWordWrap(True)
        fa_desc.setStyleSheet("color: #94A3B8; font-size: 11px;")
        fa_text_layout.addWidget(fa_desc)
        fa_layout.addLayout(fa_text_layout, 1)

        self.switch_fa = SwitchButton(self.fa_frame)
        self.switch_fa.setOnText("ВКЛ")
        self.switch_fa.setOffText("ВЫКЛ")
        self.switch_fa.setToolTip(
            "Выполняет расчет внимания через быстрые SRAM-тензорные ядра. "
            "Ускоряет генерацию длинных ответов в 2–3 раза. Требует GPU Turing+ (CC >= 7.5)."
        )
        self.switch_fa.checkedChanged.connect(self._on_fa_checked_changed)
        fa_layout.addWidget(self.switch_fa)
        scroll_layout.addWidget(self.fa_frame)

        # 6. Карточка «Режим размышлений (Thinking)»
        self.thinking_frame = QFrame(scroll_content)
        self.thinking_frame.setObjectName("thinkingFrame")
        th_layout = QVBoxLayout(self.thinking_frame)
        th_layout.setContentsMargins(14, 10, 14, 10)
        th_layout.setSpacing(6)

        th_header = QHBoxLayout()
        th_header.setSpacing(12)

        th_title = BodyLabel("Режим размышлений (Thinking / Reasoning)", self.thinking_frame)
        th_title.setWordWrap(True)
        th_title.setStyleSheet("font-weight: 600; color: #E2E8F0;")
        th_header.addWidget(th_title, 1)

        self.segmented_thinking = SegmentedWidget(self.thinking_frame)
        self.segmented_thinking.addItem("auto", "Авто")
        self.segmented_thinking.addItem("on", "Вкл")
        self.segmented_thinking.addItem("off", "Выкл")
        self.segmented_thinking.currentItemChanged.connect(self._on_thinking_selection_changed)
        th_header.addWidget(self.segmented_thinking)
        th_layout.addLayout(th_header)

        self.lbl_thinking_hint = CaptionLabel("", self.thinking_frame)
        self.lbl_thinking_hint.setWordWrap(True)
        self.lbl_thinking_hint.setStyleSheet("color: #94A3B8; font-size: 11px; line-height: 1.3;")
        th_layout.addWidget(self.lbl_thinking_hint)

        scroll_layout.addWidget(self.thinking_frame)

        # 6.5 Карточка «Multi-Token Prediction (MTP)»
        self.mtp_frame = QFrame(scroll_content)
        self.mtp_frame.setObjectName("mtpFrame")
        mtp_layout = QVBoxLayout(self.mtp_frame)
        mtp_layout.setContentsMargins(14, 10, 14, 10)
        mtp_layout.setSpacing(6)

        mtp_header = QHBoxLayout()
        mtp_header.setSpacing(12)

        mtp_text_layout = QVBoxLayout()
        mtp_text_layout.setSpacing(2)
        mtp_title = BodyLabel("Ускорение генерации MTP (draft-mtp)", self.mtp_frame)
        mtp_title.setWordWrap(True)
        mtp_title.setStyleSheet("font-weight: 600; color: #E2E8F0;")
        mtp_text_layout.addWidget(mtp_title)

        mtp_desc = CaptionLabel(
            "Включает головы предсказания (--spec-type draft-mtp) для совместимых GGUF и внешних mtp-*.gguf. "
            "В RP при высокой температуре и DRY/XTC ускорение минимально.",
            self.mtp_frame,
        )
        mtp_desc.setWordWrap(True)
        mtp_desc.setStyleSheet("color: #94A3B8; font-size: 11px;")
        mtp_text_layout.addWidget(mtp_desc)
        mtp_header.addLayout(mtp_text_layout, 1)

        self.combo_mtp_draft = ComboBox(self.mtp_frame)
        for n_val in (2, 3, 4):
            self.combo_mtp_draft.addItem(f"Шаг {n_val}", userData=n_val)
        self.combo_mtp_draft.setFixedWidth(96)
        self.combo_mtp_draft.setToolTip("Максимальное число draft-токенов за шаг (--spec-draft-n-max)")
        mtp_header.addWidget(self.combo_mtp_draft)

        self.switch_mtp = SwitchButton(self.mtp_frame)
        self.switch_mtp.setOnText("ВКЛ")
        self.switch_mtp.setOffText("ВЫКЛ")
        self.switch_mtp.checkedChanged.connect(self._on_mtp_checked_changed)
        mtp_header.addWidget(self.switch_mtp)

        mtp_layout.addLayout(mtp_header)
        scroll_layout.addWidget(self.mtp_frame)

        scroll_layout.addStretch()
        self.scroll_area.setWidget(scroll_content)
        main_layout.addWidget(self.scroll_area, 1)

        # 7. Кнопки управления (Сохранить и перезапустить / Отмена)
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)
        btn_layout.addStretch()

        self.btn_cancel = PushButton("Отмена", self.body_widget)
        self.btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_cancel)

        self.btn_save = PrimaryPushButton(FIF.ACCEPT, "Сохранить и перезапустить", self.body_widget)
        self.btn_save.clicked.connect(self._on_save_clicked)
        btn_layout.addWidget(self.btn_save)

        main_layout.addLayout(btn_layout)
        root_layout.addWidget(self.body_widget)

    def _sync_with_current_config(self):
        """Устанавливает текущие значения из конфига в элементы управления."""
        self._is_syncing = True
        try:
            # KV Combo
            matched_idx = 0
            for i, (k, _) in enumerate(self.KV_OPTIONS):
                if k == self.current_kv:
                    matched_idx = i
                    break
            self.kv_combo.setCurrentIndex(matched_idx)
            self._update_hint_card(self.current_kv)

            # Flash Attention Switch
            self.switch_fa.setChecked(self.current_fa)

            # Thinking Mode Segmented
            self.segmented_thinking.setCurrentItem(self.current_thinking)
            self._on_thinking_selection_changed(self.current_thinking)

            # MTP Switch & Draft Depth
            self.switch_mtp.setChecked(self.current_mtp)
            draft_idx = 1  # default 3
            for i in range(self.combo_mtp_draft.count()):
                if self.combo_mtp_draft.itemData(i) == self.current_mtp_draft_max:
                    draft_idx = i
                    break
            self.combo_mtp_draft.setCurrentIndex(draft_idx)
            self.combo_mtp_draft.setEnabled(self.current_mtp)
        finally:
            self._is_syncing = False

    def _on_mtp_checked_changed(self, is_checked: bool):
        """Слот переключения MTP."""
        self.combo_mtp_draft.setEnabled(bool(is_checked))

    def _on_thinking_selection_changed(self, route_key: str):
        """Слот изменения выбранного режима размышлений."""
        if route_key in self.THINKING_HINTS:
            self.current_thinking = route_key
            self.lbl_thinking_hint.setText(self.THINKING_HINTS[route_key])

    def _on_kv_selection_changed(self, index: int):
        """Слот изменения выбранного типа KV-кэша."""
        if getattr(self, "_is_syncing", False):
            return
        if 0 <= index < len(self.KV_OPTIONS):
            kv_key = self.KV_OPTIONS[index][0]
            self.current_kv = kv_key
            self._update_hint_card(kv_key)
            if kv_key in ("q8_0", "q8_0_q4_0", "q4_0"):
                if not self.switch_fa.isChecked():
                    self.switch_fa.setChecked(True)

    def _on_fa_checked_changed(self, is_checked: bool):
        """Слот переключения Flash Attention."""
        if getattr(self, "_is_syncing", False):
            return
        if not is_checked:
            selected_idx = self.kv_combo.currentIndex()
            selected_kv = self.KV_OPTIONS[selected_idx][0] if 0 <= selected_idx < len(self.KV_OPTIONS) else "q8_0"
            if selected_kv in ("q8_0", "q8_0_q4_0", "q4_0"):
                f16_idx = next((i for i, (k, _) in enumerate(self.KV_OPTIONS) if k == "f16"), -1)
                if f16_idx >= 0:
                    self.kv_combo.setCurrentIndex(f16_idx)
                    try:
                        toast_info(
                            self,
                            "Flash Attention",
                            "Квантованный KV-кэш требует включенного Flash Attention. Тип кэша автоматически переведен в FP16."
                        )
                    except Exception as e:
                        logger.debug(f"Failed to show toast_info: {e}")

    def _update_hint_card(self, kv_key: str):
        """Реактивное обновление текстов и цветов карточки-подсказки."""
        data = self.HINTS_DATA.get(kv_key, self.HINTS_DATA["q8_0"])

        hint_icons = {
            "q8_0": FIF.ACCEPT,
            "q8_0_q4_0": FIF.SPEED_HIGH,
            "q4_0": FIF.SAVE,
            "f16": FIF.FONT,
        }
        self.hint_icon_widget.setIcon(hint_icons.get(kv_key, FIF.SETTING))
        self.hint_title_lbl.setText(data["title"])
        self.hint_title_lbl.setStyleSheet(f"font-weight: bold; font-size: 13px; color: {data['title_color']};")

        self.hint_budget_lbl.setText(data["budget"])

        self.hint_effect_lbl.setText(data["effect"])

        self.hint_side_lbl.setText(data["side_effect"])
        self.hint_side_lbl.setStyleSheet(f"font-size: 11px; line-height: 1.4; color: {data['side_color']};")

        # Плавное обновление карточки с акцентными границами и фоном
        self.hint_card.setStyleSheet(f"""
            QFrame#hintCard {{
                background-color: {data['bg_color']};
                border: 1px solid {data['border_color']};
                border-radius: 10px;
            }}
        """)

    def _on_save_clicked(self):
        """Сохранение выбранных параметров и мягкий перезапуск llama-server при необходимости."""
        selected_idx = self.kv_combo.currentIndex()
        selected_kv = self.KV_OPTIONS[selected_idx][0] if 0 <= selected_idx < len(self.KV_OPTIONS) else "q8_0"
        fa_enabled = self.switch_fa.isChecked()
        selected_thinking = self.segmented_thinking.currentRouteKey() or self.current_thinking
        mtp_enabled = self.switch_mtp.isChecked()
        mtp_draft_max = self.combo_mtp_draft.currentData() or 3

        kv_changed = (selected_kv != getattr(self, "_initial_kv", self.current_kv))
        fa_changed = (fa_enabled != getattr(self, "_initial_fa", self.current_fa))
        mtp_changed = (
            mtp_enabled != getattr(self, "_initial_mtp", self.current_mtp)
            or (mtp_enabled and mtp_draft_max != getattr(self, "_initial_mtp_draft_max", self.current_mtp_draft_max))
        )

        try:
            cfg = ConfigManager.load_config()
            cfg["kv_cache_type"] = selected_kv
            cfg["flash_attention_enabled"] = fa_enabled
            cfg["thinking_mode"] = selected_thinking
            cfg["mtp_enabled"] = mtp_enabled
            cfg["mtp_draft_max"] = int(mtp_draft_max)
            ConfigManager.save_config(cfg)
            self.app_cfg = cfg
            self.current_kv = selected_kv
            self.current_fa = fa_enabled
            self._initial_kv = selected_kv
            self._initial_fa = fa_enabled
            self.current_thinking = selected_thinking
            self.current_mtp = mtp_enabled
            self.current_mtp_draft_max = int(mtp_draft_max)
            self._initial_mtp = mtp_enabled
            self._initial_mtp_draft_max = int(mtp_draft_max)

            parent_win = self._parent_ref or self.parent()
            top_win = parent_win.window() if (parent_win and hasattr(parent_win, "window")) else None
            for win in (parent_win, top_win):
                if win is not None and isinstance(getattr(win, "app_config", None), dict):
                    win.app_config["kv_cache_type"] = selected_kv
                    win.app_config["flash_attention_enabled"] = fa_enabled
                    win.app_config["thinking_mode"] = selected_thinking
                    win.app_config["mtp_enabled"] = mtp_enabled
                    win.app_config["mtp_draft_max"] = int(mtp_draft_max)

            logger.info(
                f"[LLMEngineSettingsDialog] Сохранено: kv_cache_type={selected_kv}, "
                f"flash_attention={fa_enabled}, thinking_mode={selected_thinking}, "
                f"mtp_enabled={mtp_enabled}, mtp_draft_max={mtp_draft_max}"
            )

            # Перезапуск llama-server ТОЛЬКО если изменились аппаратные параметры KV, FA или MTP
            if kv_changed or fa_changed or mtp_changed:
                parent_win = self._parent_ref or self.parent()
                pm = getattr(parent_win, "process_manager", None)
                if pm and mtp_changed and hasattr(pm, "_mtp_disabled_fallback_model"):
                    pm._mtp_disabled_fallback_model = None
                if pm and hasattr(pm, "restart_llama_server_async"):
                    if pm.is_lm_studio_running():
                        pm.restart_llama_server_async()
                        logger.info("[LLMEngineSettingsDialog] Отправлена команда перезапуска llama-server (изменились KV/FA/MTP).")
            else:
                logger.info("[LLMEngineSettingsDialog] Перезапуск llama-server не требуется (изменился только thinking_mode).")

            self.accept()
        except Exception as e:
            logger.error(f"[LLMEngineSettingsDialog] Ошибка сохранения параметров: {e}")
            self.reject()

    def _refresh_engine_status(self):
        """Обновляет индикатор статуса llama-server.exe и путь к папке моделей."""
        installed = is_llama_server_installed(profile="standard")
        if installed:
            self.lbl_server_status.setText("🟢 Движок llama-server установлен в bin/")
            self.lbl_server_status.setStyleSheet("color: #10B981; font-weight: 600;")
        else:
            self.lbl_server_status.setText("🟡 Движок llama-server отсутствует в bin/")
            self.lbl_server_status.setStyleSheet("color: #F59E0B; font-weight: 600;")

        prism_installed = is_llama_server_installed(profile="prismml")
        if prism_installed:
            self.lbl_prism_status.setText("🟢 Кастомный PrismML (PTQ1_0) установлен в bin/prismml/")
            self.lbl_prism_status.setStyleSheet("color: #10B981; font-weight: 600;")
        else:
            self.lbl_prism_status.setText("⚪ Кастомный PrismML (PTQ1_0) не установлен")
            self.lbl_prism_status.setStyleSheet("color: #94A3B8; font-weight: 600;")

        ini_cfg = ServerConfigResolver.load_ini()
        custom_dir = ini_cfg.get("models_dir", "").strip()
        if custom_dir:
            self.lbl_models_path.setText(f"{custom_dir} (пользовательская)")
        else:
            self.lbl_models_path.setText(f"{config.LOCAL_MODELS_DIR} (стандартная)")

    def _on_browse_models_clicked(self):
        """Открывает диалог выбора внешней папки для .gguf моделей."""
        ini_cfg = ServerConfigResolver.load_ini()
        cur_dir = ini_cfg.get("models_dir", "").strip() or str(config.LOCAL_MODELS_DIR)
        selected_dir = QFileDialog.getExistingDirectory(self, "Выберите папку с .gguf моделями", cur_dir)
        if selected_dir:
            ok = ServerConfigResolver.update_server_config_models_dir(selected_dir)
            if ok:
                self._refresh_engine_status()
                toast_success(self, "Папка моделей", f"Внешняя папка моделей обновлена:\n{selected_dir}")
                parent_win = self._parent_ref or self.parent()
                if parent_win and hasattr(parent_win, "_refresh_models"):
                    parent_win._refresh_models()

    def _on_bg_download_progress(self, msg: str, cur: int, tot: int):
        if sip.isdeleted(self) or sip.isdeleted(self._dl_bridge):
            return
        self._dl_bridge.progress_signal.emit(msg, cur, tot)

    def _on_bg_download_finished(self, profile: str, success: bool, msg: str):
        if sip.isdeleted(self) or sip.isdeleted(self._dl_bridge):
            return
        self._dl_bridge.finished_signal.emit(profile, success, msg)

    def _apply_downloading_ui(self, profile: str, status_text: str = "", cur: int = 0, tot: int = 0):
        self._active_dl_profile = profile
        self.btn_download_server.setEnabled(False)
        self.btn_download_prism_server.setEnabled(False)
        target_btn = self.btn_download_prism_server if profile == "prismml" else self.btn_download_server
        target_lbl = self.lbl_prism_status if profile == "prismml" else self.lbl_server_status
        target_btn.setText("Скачивание...")
        target_lbl.setStyleSheet("color: #38BDF8; font-weight: 600;")
        if status_text:
            self._on_download_progress(status_text, cur, tot)
        else:
            target_lbl.setText(f"⏳ Загрузка {profile} с GitHub...")

    def _attach_download_manager(self):
        mgr = get_llama_download_manager()
        if not self._dl_attached:
            mgr.subscribe(
                on_progress=self._on_bg_download_progress,
                on_finished=self._on_bg_download_finished,
            )
            self._dl_attached = True

        state = mgr.get_state()
        if state.get("is_running"):
            prof = state.get("profile") or "standard"
            cur = int(state.get("current_bytes") or 0)
            tot = int(state.get("total_bytes") or 0)
            pct = (cur / tot * 100.0) if tot > 0 else 0.0
            logger.info(f"[LLMEngineDialog] ATTACH_ACTIVE_DOWNLOAD profile={prof} progress={pct:.0f}%")
            self._apply_downloading_ui(prof, state.get("status_text") or "", cur, tot)
        elif state.get("last_success") is False and state.get("last_message"):
            prof = state.get("profile") or "standard"
            target_lbl = self.lbl_prism_status if prof == "prismml" else self.lbl_server_status
            target_lbl.setText(f"❌ {state['last_message']}")
            target_lbl.setStyleSheet("color: #F87171; font-weight: 600;")

    def _detach_download_manager(self):
        if getattr(self, "_dl_attached", False):
            get_llama_download_manager().unsubscribe(
                on_progress=self._on_bg_download_progress,
                on_finished=self._on_bg_download_finished,
            )
            self._dl_attached = False
            logger.info("[LLMEngineDialog] DETACH_ON_CLOSE")

    def _start_server_download(self, profile: str):
        """Запускает фоновое скачивание и распаковку llama-server через LlamaDownloadManager."""
        mgr = get_llama_download_manager()
        if mgr.get_state().get("is_running"):
            return

        self._attach_download_manager()
        started = mgr.start_download(profile=profile)
        if started:
            self._apply_downloading_ui(profile)

            # Уведомление в главном окне, если диалог закроют до завершения загрузки
            parent_win = getattr(self, "_parent_ref", None) or self.parent()
            if parent_win is not None and isinstance(parent_win, QObject):
                toast_bridge = _LlamaDownloadQtBridge(parent_win)

                def _bg_notify(_prof: str, ok: bool, msg: str):
                    mgr.unsubscribe(on_finished=_bg_notify)
                    if not sip.isdeleted(toast_bridge):
                        toast_bridge.finished_signal.emit(_prof, ok, msg)

                def _ui_notify(_prof: str, ok: bool, msg: str):
                    try:
                        if not sip.isdeleted(self) and self.isVisible():
                            return
                    except Exception:
                        pass
                    if not sip.isdeleted(parent_win):
                        if ok:
                            toast_success(parent_win, "llama-server", msg)
                        else:
                            toast_error(parent_win, "Ошибка загрузки llama-server", msg)
                    toast_bridge.deleteLater()

                toast_bridge.finished_signal.connect(_ui_notify)
                mgr.subscribe(on_finished=_bg_notify)

    def _on_download_server_clicked(self):
        """Запускает фоновое скачивание и распаковку основного llama-server."""
        self._start_server_download("standard")

    def _on_download_prism_server_clicked(self):
        """Запускает фоновое скачивание и распаковку кастомного PrismML llama-server."""
        self._start_server_download("prismml")

    def _on_download_progress(self, msg: str, cur: int, tot: int):
        if sip.isdeleted(self):
            return
        profile = getattr(self, "_active_dl_profile", "standard")
        target_lbl = self.lbl_prism_status if profile == "prismml" else self.lbl_server_status
        if tot > 0:
            pct = (cur / tot) * 100
            target_lbl.setText(f"⏳ {msg} ({pct:.0f}%)")
        else:
            target_lbl.setText(f"⏳ {msg}")

    def _on_download_finished(self, profile: str, success: bool, msg: str):
        if sip.isdeleted(self):
            return
        self.btn_download_server.setEnabled(True)
        self.btn_download_prism_server.setEnabled(True)
        self.btn_download_server.setText("Скачать / обновить")
        self.btn_download_prism_server.setText("Скачать / обновить")
        self._refresh_engine_status()
        if success:
            toast_success(self, "llama-server", msg)
        else:
            target_lbl = self.lbl_prism_status if profile == "prismml" else self.lbl_server_status
            target_lbl.setText(f"❌ {msg}")
            target_lbl.setStyleSheet("color: #F87171; font-weight: 600;")
            toast_error(self, "Ошибка загрузки", msg)

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_shown_once", False):
            self._shown_once = True
            ref = getattr(self, "_parent_ref", None)
            if ref is not None and hasattr(ref, "geometry"):
                try:
                    pg = ref.geometry()
                    x = pg.x() + (pg.width() - self.width()) // 2
                    y = pg.y() + (pg.height() - self.height()) // 2
                    self.move(max(20, x), max(20, y))
                    return
                except Exception:
                    pass
            from PyQt6.QtWidgets import QApplication
            screen = self.screen() or QApplication.primaryScreen()
            if screen:
                avail = screen.availableGeometry()
                geo = self.frameGeometry()
                geo.moveCenter(avail.center())
                self.move(geo.topLeft())

    def closeEvent(self, event):
        self._detach_download_manager()
        super().closeEvent(event)

    def reject(self):
        self._detach_download_manager()
        from PyQt6.QtWidgets import QApplication
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        super().reject()

    def accept(self):
        self._detach_download_manager()
        from PyQt6.QtWidgets import QApplication
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        super().accept()

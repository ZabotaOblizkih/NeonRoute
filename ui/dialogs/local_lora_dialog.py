"""
Local LoRA Picker Dialog for NeonRoute.
Scans SD WebUI Forge models/Lora directory, provides quick filtering,
weight tuning, and trigger tags injection.
"""

import json
import logging
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QDoubleSpinBox,
    QFileDialog,
)
from qfluentwidgets import FluentTitleBar, FluentIcon as FIF, IconWidget

from config import FORGE_LORA_DIRS, DEFAULT_FORGE_LORA_DIR, LORA_REGISTRY_PATH
from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog
from ui.common.palette_utils import extract_adaptive_palette

logger = logging.getLogger("NeonRoute.LocalLoraDialog")


def get_forge_lora_dirs() -> List[Path]:
    """Возвращает список существующих путей поиска моделей LoRA в Forge."""
    existing = [p.resolve() for p in FORGE_LORA_DIRS if p.exists() and p.is_dir()]
    if not existing:
        DEFAULT_FORGE_LORA_DIR.mkdir(parents=True, exist_ok=True)
        existing.append(DEFAULT_FORGE_LORA_DIR.resolve())
    return existing


class LocalLoraDialog(IsolatedFramelessDialog):
    def __init__(self, character_name: str = "", parent=None, palette: Optional[Dict[str, str]] = None):
        super().__init__(parent=parent)
        self.setObjectName("LocalLoraDialog")
        self.setWindowTitle("Выбор локальной LoRA — NeonRoute")
        self.resize(600, 520)
        self.character_name = character_name.strip()
        self.selected_lora_stem: Optional[str] = None
        self.selected_triggers: List[str] = []

        title_bar = FluentTitleBar(self)
        self.setTitleBar(title_bar)
        self.titleBar.setFixedHeight(46)
        if hasattr(self.titleBar, "minBtn") and self.titleBar.minBtn:
            self.titleBar.minBtn.hide()
        if hasattr(self.titleBar, "maxBtn") and self.titleBar.maxBtn:
            self.titleBar.maxBtn.hide()
        if hasattr(self.titleBar, "closeBtn") and self.titleBar.closeBtn:
            self.titleBar.closeBtn.setVisible(True)
            self.titleBar.closeBtn.setNormalColor(QColor("#E2E8F0"))
            self.titleBar.closeBtn.setHoverColor(QColor("#FFFFFF"))
            try:
                self.titleBar.closeBtn.clicked.disconnect()
            except Exception:
                pass
            self.titleBar.closeBtn.clicked.connect(self.reject)

        self._lora_registry = self._load_registry()
        self._all_lora_files: List[Path] = []
        self._current_palette: Dict[str, str] = dict(palette) if isinstance(palette, dict) and palette else {}

        self._setup_ui()
        self.update_adaptive_palette(palette)
        self._scan_loras()

    def _resolve_pixmap(self) -> Optional[QPixmap]:
        """Ищет активные обои в иерархии логических родителей для адаптивной палитры."""
        try:
            p = self.logical_parent()
            while p:
                for attr in ("_session_bg_pixmap", "background_pixmap"):
                    pix = getattr(p, attr, None)
                    if pix and not pix.isNull():
                        return pix
                win = getattr(p, "window", None)
                if win is not None:
                    for attr in ("_session_bg_pixmap", "background_pixmap"):
                        pix = getattr(win, attr, None)
                        if pix and not pix.isNull():
                            return pix
                cache = getattr(p, "_bg_render_cache", None)
                if cache and not cache.isNull():
                    return cache
                p = p.logical_parent() if hasattr(p, "logical_parent") else (p.parent() if callable(getattr(p, "parent", None)) else None)
            from config import DEFAULT_BACKGROUND_PATH
            if DEFAULT_BACKGROUND_PATH.exists():
                pix = QPixmap(str(DEFAULT_BACKGROUND_PATH))
                if not pix.isNull():
                    return pix
        except Exception:
            pass
        return None

    def update_adaptive_palette(self, explicit_palette: Optional[Dict[str, str]] = None):
        """Применяет динамическую палитру интерфейса и единый скроллбар."""
        if isinstance(explicit_palette, dict) and explicit_palette:
            palette = dict(explicit_palette)
        else:
            parent_pal = getattr(self.logical_parent(), "_current_palette", None) if self.logical_parent() else None
            if isinstance(parent_pal, dict) and parent_pal:
                palette = dict(parent_pal)
            else:
                palette = extract_adaptive_palette(self._resolve_pixmap()) or extract_adaptive_palette(None)
        self._current_palette = palette

        bg = palette.get("bg", "#161B26")
        border = palette.get("border", "#2D3748")
        card = palette.get("card", "#21293B")
        card_border = palette.get("card_border", "#334155")
        card_hover = palette.get("card_hover", "#273144")
        terminal_bg = palette.get("terminal_bg", "#0B0E14")
        text_primary = palette.get("text_primary", "#F8FAFC")
        text_secondary = palette.get("text_secondary", "#94A3B8")
        btn_bg = palette.get("btn", "#2D3748")
        btn_border = palette.get("btn_border", "#475569")
        accent = palette.get("accent", "#6366F1")
        btn_hover_text = palette.get("btn_hover_text", "#FFFFFF")
        group_title = palette.get("group_title", accent)

        self.setStyleSheet(f"""
            LocalLoraDialog#LocalLoraDialog {{
                background-color: {bg};
                color: {text_primary};
                border: 1px solid {border};
                border-radius: 12px;
            }}
            FluentTitleBar {{
                background-color: transparent;
            }}
            FluentTitleBar > QLabel {{
                color: {text_primary};
                font-size: 13px;
                font-weight: 600;
                padding-left: 8px;
            }}
            QLabel {{
                color: {text_secondary};
                font-size: 12px;
                font-weight: 600;
                background: transparent;
            }}
            QLineEdit, QDoubleSpinBox {{
                background-color: {terminal_bg};
                color: {text_primary};
                border: 1px solid {border};
                border-radius: 6px;
                padding: 6px 10px;
                font-size: 12px;
            }}
            QLineEdit:focus, QDoubleSpinBox:focus {{
                border: 1px solid {accent};
            }}
            QListWidget {{
                background-color: {terminal_bg};
                border: 1px solid {border};
                border-radius: 8px;
                padding: 6px;
                color: {text_primary};
                outline: none;
            }}
            QListWidget::item {{
                background-color: {card};
                color: {text_primary};
                border: 1px solid {card_border};
                border-radius: 6px;
                padding: 8px 10px;
                margin-bottom: 4px;
            }}
            QListWidget::item:hover {{
                border-color: {accent};
                background-color: {card_hover};
            }}
            QListWidget::item:selected {{
                background-color: {card_hover};
                border: 1px solid {accent};
                color: {accent};
                font-weight: bold;
            }}
            QPushButton {{
                background-color: {btn_bg};
                color: {text_primary};
                border: 1px solid {btn_border};
                border-radius: 6px;
                padding: 6px 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {accent};
                border-color: {accent};
                color: {btn_hover_text};
            }}
            QPushButton#btn_primary {{
                background-color: {accent};
                border: 1px solid {accent};
                color: {btn_hover_text};
            }}
            QPushButton#btn_primary:hover {{
                background-color: {group_title};
                border-color: {group_title};
                color: {btn_hover_text};
            }}
            QPushButton#btn_primary:disabled {{
                background-color: {btn_bg};
                border-color: {border};
                color: {text_secondary};
            }}
            QScrollBar:vertical {{
                border: none;
                background: transparent;
                width: 6px;
                margin: 0px;
            }}
            QScrollBar::handle:vertical {{
                background-color: {border};
                min-height: 24px;
                border-radius: 3px;
            }}
            QScrollBar::handle:vertical:hover {{
                background-color: {accent};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
                background: none;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: none;
            }}
            QScrollBar:horizontal {{
                border: none;
                background: transparent;
                height: 6px;
                margin: 0px;
            }}
            QScrollBar::handle:horizontal {{
                background-color: {border};
                min-width: 24px;
                border-radius: 3px;
            }}
            QScrollBar::handle:horizontal:hover {{
                background-color: {accent};
            }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
                width: 0px;
                background: none;
            }}
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
                background: none;
            }}
        """)

        if hasattr(self, "lbl_header") and self.lbl_header:
            self.lbl_header.setStyleSheet(f"color: {group_title}; font-size: 14px; font-weight: bold; background: transparent;")
        if hasattr(self, "lbl_triggers") and self.lbl_triggers:
            self.lbl_triggers.setStyleSheet(f"color: {group_title}; font-size: 11px; background: transparent;")
        if hasattr(self, "search_input") and self.search_input:
            pal = self.search_input.palette()
            pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(text_secondary))
            self.search_input.setPalette(pal)

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 54, 16, 16)
        layout.setSpacing(10)

        # Header
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)
        header_icon = IconWidget(FIF.FOLDER, self)
        header_icon.setFixedSize(18, 18)
        header_row.addWidget(header_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.lbl_header = QLabel("ЛОКАЛЬНЫЕ LoRA ФАЙЛЫ (SD WebUI Forge)")
        header_row.addWidget(self.lbl_header, 0, Qt.AlignmentFlag.AlignVCenter)
        header_row.addStretch(1)
        layout.addLayout(header_row)

        # Search bar
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("🔍 Быстрый поиск по имени файла...")
        self.search_input.textChanged.connect(self._filter_list)
        layout.addWidget(self.search_input)

        # List
        self.list_widget = QListWidget()
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.list_widget.currentItemChanged.connect(self._on_item_changed)
        layout.addWidget(self.list_widget, stretch=1)

        # Triggers Preview
        self.lbl_triggers = QLabel("Активационные слова: (не заданы)")
        layout.addWidget(self.lbl_triggers)

        # Weight Controls & Custom File
        row_controls = QHBoxLayout()
        row_controls.addWidget(QLabel("Сила LoRA (вес):"))

        self.spin_weight = QDoubleSpinBox()
        self.spin_weight.setRange(0.10, 1.50)
        self.spin_weight.setSingleStep(0.05)
        self.spin_weight.setValue(0.85)
        row_controls.addWidget(self.spin_weight)

        btn_browse = QPushButton("📂 Выбрать другой файл...")
        btn_browse.clicked.connect(self._browse_custom_file)
        row_controls.addWidget(btn_browse)

        row_controls.addStretch()
        layout.addLayout(row_controls)

        # Buttons
        btn_box = QHBoxLayout()
        btn_box.addStretch()

        self.btn_apply = QPushButton("Привязать LoRA")
        self.btn_apply.setObjectName("btn_primary")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self.accept)
        btn_box.addWidget(self.btn_apply)

        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(btn_cancel)

        layout.addLayout(btn_box)

    def _load_registry(self) -> Dict[str, Any]:
        reg_path = LORA_REGISTRY_PATH
        if reg_path.exists():
            try:
                with open(reg_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.debug(f"Failed to read lora_registry: {e}")
        return {}

    def _scan_loras(self):
        self._all_lora_files.clear()
        dirs = get_forge_lora_dirs()
        for d in dirs:
            for f in d.rglob("*.safetensors"):
                if f.is_file() and f not in self._all_lora_files:
                    self._all_lora_files.append(f)

        # Сортировка: подходящие под имя персонажа — наверх
        name_clean = "".join(c for c in self.character_name.lower() if c.isalnum())
        def _sort_key(p: Path):
            stem = p.stem.lower()
            is_match = bool(name_clean and name_clean in "".join(c for c in stem if c.isalnum()))
            return (0 if is_match else 1, stem)

        self._all_lora_files.sort(key=_sort_key)
        self._filter_list(self.search_input.text())

    def _filter_list(self, query: str):
        self.list_widget.clear()
        q = query.strip().lower()
        name_clean = "".join(c for c in self.character_name.lower() if c.isalnum())

        for p in self._all_lora_files:
            stem = p.stem
            if q and q not in stem.lower():
                continue

            size_mb = p.stat().st_size / (1024 * 1024)
            is_match = bool(name_clean and name_clean in "".join(c for c in stem.lower() if c.isalnum()))

            prefix = "⭐ [Рекомендуется] " if is_match else "📦 "
            item = QListWidgetItem(f"{prefix}{stem}  ({size_mb:.1f} MB)")
            item.setData(Qt.ItemDataRole.UserRole, str(p))
            if is_match:
                accent_hex = getattr(self, "_current_palette", {}).get("accent", "#6366F1")
                item.setForeground(QColor(accent_hex))
            self.list_widget.addItem(item)

        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def _on_item_changed(self, current: Optional[QListWidgetItem], previous=None):
        if not current:
            self.btn_apply.setEnabled(False)
            self.lbl_triggers.setText("Активационные слова: (не заданы)")
            return

        p_str = current.data(Qt.ItemDataRole.UserRole)
        p = Path(p_str)
        self.selected_lora_stem = p.stem
        self.btn_apply.setEnabled(True)

        # Поиск триггеров в реестре
        reg_info = self._lora_registry.get(p.stem, {})
        triggers = reg_info.get("trained_words", []) or reg_info.get("activation_tags", [])
        self.selected_triggers = list(triggers)

        if triggers:
            self.lbl_triggers.setText(f"Активационные слова: {', '.join(triggers[:5])}")
        else:
            self.lbl_triggers.setText("Активационные слова: (в реестре не найдены)")

    def _on_item_double_clicked(self, item: QListWidgetItem):
        self._on_item_changed(item)
        if self.selected_lora_stem:
            self.accept()

    def _browse_custom_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Выберите файл LoRA", "", "LoRA (*.safetensors *.pt *.ckpt)"
        )
        if not file_path:
            return
        p = Path(file_path)
        self.selected_lora_stem = p.stem
        self.selected_triggers = []
        self.accept()

    def get_result(self) -> Tuple[str, List[str]]:
        """Возвращает строку инъекции тега LoRA и список триггеров."""
        stem = self.selected_lora_stem or ""
        weight = self.spin_weight.value()
        lora_tag = f"<lora:{stem}:{weight:.2f}>"
        return lora_tag, self.selected_triggers

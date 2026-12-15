"""
Auxiliary dialogs for Campaign Info:
EntityConditionDialog, CastEditDialog, SelectLorebookDialog, TextPromptDialog.
Modernized with IsolatedFramelessDialog, FluentTitleBar, QFluentWidgets, and Adaptive Palette.
"""

import os
import json
import shutil
from pathlib import Path
from typing import Optional, Dict, Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QWidget,
    QListWidgetItem,
    QFileDialog,
)
from qfluentwidgets import (
    FluentTitleBar,
    ComboBox,
    LineEdit,
    TextEdit,
    ListWidget,
    PushButton,
    PrimaryPushButton,
    ToolTipFilter,
    ToolTipPosition,
    FluentIcon as FIF,
)

from config import CHARACTERS_DIR
from ui.common.icon_utils import SafeFIF
from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog, ConfirmDialog
from ui.common.palette_utils import extract_adaptive_palette
from ui.common.toast_helper import toast_error, toast_warning

try:
    from config import LOREBOOKS_DIR
except ImportError:
    LOREBOOKS_DIR = CHARACTERS_DIR.parent / "lorebooks"
LOREBOOKS_DIR.mkdir(parents=True, exist_ok=True)

__all__ = [
    "EntityConditionDialog",
    "CastEditDialog",
    "SelectLorebookDialog",
    "TextPromptDialog",
    "init_campaign_titlebar",
    "resolve_campaign_pixmap",
    "build_campaign_dialog_qss",
]


def init_campaign_titlebar(dialog: IsolatedFramelessDialog) -> None:
    """Настраивает единый FluentTitleBar с кнопкой закрытия."""
    title_bar = FluentTitleBar(dialog)
    dialog.setTitleBar(title_bar)
    dialog.titleBar.setFixedHeight(46)
    if hasattr(dialog.titleBar, "minBtn") and dialog.titleBar.minBtn:
        dialog.titleBar.minBtn.hide()
    if hasattr(dialog.titleBar, "maxBtn") and dialog.titleBar.maxBtn:
        dialog.titleBar.maxBtn.hide()
    if hasattr(dialog.titleBar, "closeBtn") and dialog.titleBar.closeBtn:
        dialog.titleBar.closeBtn.setVisible(True)
        try:
            dialog.titleBar.closeBtn.clicked.disconnect()
        except Exception:
            pass
        dialog.titleBar.closeBtn.clicked.connect(dialog.reject)


def resolve_campaign_pixmap(dialog: IsolatedFramelessDialog) -> Optional[QPixmap]:
    """Ищет активные обои в иерархии логических родителей для адаптивной палитры."""
    p = dialog.logical_parent() if hasattr(dialog, "logical_parent") else dialog.parent()
    while p:
        if hasattr(p, "background_pixmap") and p.background_pixmap and not p.background_pixmap.isNull():
            return p.background_pixmap
        if hasattr(p, "window") and hasattr(p.window, "background_pixmap") and p.window.background_pixmap:
            return p.window.background_pixmap
        if hasattr(p, "_bg_render_cache") and p._bg_render_cache:
            return p._bg_render_cache
        p = p.logical_parent() if hasattr(p, "logical_parent") else (p.parent() if hasattr(p, "parent") else None)
    return None


def build_campaign_dialog_qss(
    class_name: str,
    object_name: str,
    body_name: str,
    palette: Dict[str, str],
) -> str:
    """Генерирует унифицированную Fluent QSS-тему с адаптивной палитрой для диалогов кампании."""
    return f"""
        {class_name}#{object_name},
        {class_name} {{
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
        QWidget#{body_name} {{
            background-color: {palette['bg']};
            border-bottom-left-radius: 14px;
            border-bottom-right-radius: 14px;
        }}
        #{body_name} QWidget {{
            background-color: transparent;
            color: {palette['text_primary']};
        }}
        QLabel.field_label {{
            color: {palette['text_secondary']};
            font-size: 11px;
            font-weight: 700;
            letter-spacing: 0.4px;
        }}
        QLabel.section_title {{
            color: {palette['group_title']};
            font-size: 11px;
            font-weight: 700;
            letter-spacing: 0.5px;
        }}
        QLabel.card_title {{
            color: {palette['text_primary']};
            font-size: 12px;
            font-weight: 700;
        }}
        QLabel.hint_sub {{
            color: {palette['text_secondary']};
            font-size: 11px;
            font-weight: normal;
        }}
        QFrame.CampaignCard {{
            background-color: {palette['card']};
            border: 1px solid {palette['card_border']};
            border-radius: 10px;
        }}
        QFrame.CampaignCard:hover {{
            background-color: {palette['card_hover']};
            border-color: {palette['accent']};
        }}
        LineEdit, TextEdit {{
            background-color: {palette['bg']};
            color: {palette['text_primary']};
            border: 1px solid {palette['card_border']};
            border-radius: 6px;
            padding: 6px 10px;
            font-size: 12px;
        }}
        LineEdit:focus, TextEdit:focus {{
            border: 1px solid {palette['accent']};
            background-color: {palette['card_hover']};
        }}
        ComboBox {{
            background-color: {palette['bg']};
            color: {palette['text_primary']};
            border: 1px solid {palette['card_border']};
            border-radius: 6px;
            padding: 5px 12px;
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
        ListWidget, QListWidget {{
            background-color: {palette['card']};
            color: {palette['text_primary']};
            border: 1px solid {palette['card_border']};
            border-radius: 8px;
            padding: 4px;
            outline: none;
        }}
        ListWidget::item, QListWidget::item {{
            padding: 6px 10px;
            border-radius: 6px;
            margin-bottom: 2px;
            border: 1px solid transparent;
            color: {palette['text_primary']};
        }}
        ListWidget::item:hover, QListWidget::item:hover {{
            background-color: {palette['card_hover']};
            border-color: {palette['accent']};
        }}
        ListWidget::item:selected, QListWidget::item:selected {{
            background-color: {palette['card_hover']};
            border: 1px solid {palette['accent']};
            color: {palette['accent']};
            font-weight: 600;
        }}
        QTextBrowser {{
            background-color: {palette['card']};
            color: {palette['text_primary']};
            border: 1px solid {palette['card_border']};
            border-radius: 8px;
            padding: 10px;
            font-family: 'Segoe UI', -apple-system, sans-serif;
            font-size: 12px;
            line-height: 1.45;
        }}
        QScrollArea {{
            background: transparent;
            border: none;
        }}
        PushButton {{
            background-color: {palette['btn']};
            border: 1px solid {palette['btn_border']};
            border-radius: 6px;
            color: #F8FAFC;
            font-family: 'Segoe UI', -apple-system, sans-serif;
            font-weight: 500;
            font-size: 12px;
            padding: 6px 14px;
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
        PushButton[active="true"] {{
            background-color: {palette['card_hover']};
            border: 1px solid {palette['accent']};
            color: {palette['accent']};
            font-weight: 600;
        }}
        PrimaryPushButton {{
            background-color: {palette['accent']};
            border: 1px solid {palette['accent']};
            border-radius: 6px;
            color: #0A0D14;
            font-family: 'Segoe UI', -apple-system, sans-serif;
            font-weight: 600;
            font-size: 12px;
            padding: 6px 18px;
            min-height: 20px;
        }}
        PrimaryPushButton:hover {{
            background-color: {palette['group_title']};
            border-color: {palette['group_title']};
        }}
    """


class TextPromptDialog(IsolatedFramelessDialog):
    """Унифицированный Fluent-диалог ввода одной строки (замена системного QInputDialog)."""

    def __init__(
        self,
        title: str,
        label: str,
        text: str = "",
        placeholder: str = "",
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent=parent)
        self.setObjectName("CampaignTextPromptDialog")
        self.setWindowTitle(title)
        self.setFixedWidth(440)
        init_campaign_titlebar(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, self.titleBar.height(), 0, 0)
        root.setSpacing(0)

        self.body_widget = QWidget(self)
        self.body_widget.setObjectName("CampaignPromptBody")
        body = QVBoxLayout(self.body_widget)
        body.setContentsMargins(20, 14, 20, 18)
        body.setSpacing(10)

        lbl = QLabel(label, self.body_widget)
        lbl.setProperty("class", "field_label")
        lbl.setWordWrap(True)
        body.addWidget(lbl)

        self.input_edit = LineEdit(self.body_widget)
        self.input_edit.setText(text)
        if placeholder:
            self.input_edit.setPlaceholderText(placeholder)
        self.input_edit.setClearButtonEnabled(True)
        self.input_edit.returnPressed.connect(self.accept)
        body.addWidget(self.input_edit)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        btn_cancel = PushButton("Отмена", self.body_widget)
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_ok = PrimaryPushButton("Сохранить", self.body_widget, icon=FIF.ACCEPT)
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_ok)
        body.addLayout(btn_row)

        root.addWidget(self.body_widget)
        self.update_adaptive_palette()
        self.adjustSize()

    def update_adaptive_palette(self):
        palette = extract_adaptive_palette(resolve_campaign_pixmap(self))
        self.setStyleSheet(
            build_campaign_dialog_qss(
                "TextPromptDialog",
                "CampaignTextPromptDialog",
                "CampaignPromptBody",
                palette,
            )
        )

    def showEvent(self, event):
        super().showEvent(event)
        self.update_adaptive_palette()
        self.input_edit.setFocus()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
        else:
            super().keyPressEvent(event)

    def value(self) -> str:
        return self.input_edit.text()


class EntityConditionDialog(IsolatedFramelessDialog):
    """Editor for Player or Companion condition, mutations, visual DNA and vital status."""

    def __init__(self, name: str, state: Dict[str, Any], parent=None):
        super().__init__(parent=parent)
        self.setObjectName("EntityConditionDialog")
        self.setWindowTitle(f"Состояние: {name}")
        self.resize(480, 440)
        self.setMinimumSize(440, 410)
        init_campaign_titlebar(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, self.titleBar.height(), 0, 0)
        root.setSpacing(0)

        self.body_widget = QWidget(self)
        self.body_widget.setObjectName("EntityConditionBody")
        layout = QVBoxLayout(self.body_widget)
        layout.setContentsMargins(20, 14, 20, 18)
        layout.setSpacing(10)

        lbl_vital = QLabel("ЖИЗНЕННЫЙ СТАТУС:", self.body_widget)
        lbl_vital.setProperty("class", "field_label")
        layout.addWidget(lbl_vital)

        self.combo_vital = ComboBox(self.body_widget)
        self.combo_vital.addItem("Жив(а)", userData="alive")
        self.combo_vital.addItem("Тяжело ранен / При смерти", userData="critical")
        self.combo_vital.addItem("Погиб(ла) (Мёртв)", userData="dead")
        cur_v = state.get("vital_status", "alive")
        idx = 0 if cur_v == "alive" else (1 if cur_v == "critical" else 2)
        self.combo_vital.setCurrentIndex(idx)
        layout.addWidget(self.combo_vital)

        lbl_muts = QLabel("ФИЗИЧЕСКИЕ МУТАЦИИ / ШРАМЫ / СЛЕДЫ (ЧЕРЕЗ ЗАПЯТУЮ):", self.body_widget)
        lbl_muts.setProperty("class", "field_label")
        layout.addWidget(lbl_muts)

        self.muts_input = LineEdit(self.body_widget)
        muts = state.get("mutations", [])
        self.muts_input.setText(", ".join(muts) if isinstance(muts, list) else str(muts or ""))
        self.muts_input.setPlaceholderText("шрам через левый глаз, ожог на плече, порез")
        layout.addWidget(self.muts_input)

        lbl_dna = QLabel("ВИЗУАЛЬНАЯ ДНК ДЛЯ АРТА / SD FORGE (АНГЛ.):", self.body_widget)
        lbl_dna.setProperty("class", "field_label")
        layout.addWidget(lbl_dna)

        self.dna_input = LineEdit(self.body_widget)
        self.dna_input.setText(state.get("visual_dna", ""))
        self.dna_input.setPlaceholderText("silver hair, violet eyes, athletic build, scar on cheek")
        layout.addWidget(self.dna_input)

        lbl_outfit = QLabel("ТЕКУЩИЙ НАРЯД / ОДЕЖДА (АНГЛ. SD-ТЕГИ):", self.body_widget)
        lbl_outfit.setProperty("class", "field_label")
        layout.addWidget(lbl_outfit)

        self.outfit_input = LineEdit(self.body_widget)
        self.outfit_input.setText(state.get("current_outfit", ""))
        self.outfit_input.setPlaceholderText("heavy plate armor, dark blue tunic, fur cloak")
        layout.addWidget(self.outfit_input)

        layout.addStretch()

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        btn_cancel = PushButton("Отмена", self.body_widget)
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_save = PrimaryPushButton("Сохранить", self.body_widget, icon=FIF.SAVE)
        btn_save.clicked.connect(self.accept)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

        root.addWidget(self.body_widget)
        self.update_adaptive_palette()

    def update_adaptive_palette(self):
        palette = extract_adaptive_palette(resolve_campaign_pixmap(self))
        self.setStyleSheet(
            build_campaign_dialog_qss(
                "EntityConditionDialog",
                "EntityConditionDialog",
                "EntityConditionBody",
                palette,
            )
        )

    def showEvent(self, event):
        super().showEvent(event)
        self.update_adaptive_palette()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
        else:
            super().keyPressEvent(event)

    def get_data(self) -> Dict[str, Any]:
        muts = [m.strip() for m in self.muts_input.text().split(",") if m.strip()]
        return {
            "vital_status": self.combo_vital.currentData(),
            "mutations": muts,
            "visual_dna": self.dna_input.text().strip(),
            "current_outfit": self.outfit_input.text().strip(),
        }


class CastEditDialog(IsolatedFramelessDialog):
    """Editor for NPC details, vital status, presence and facts."""

    def __init__(self, npc_id: str = "", npc: Optional[Dict[str, Any]] = None, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("CastEditDialog")
        self.setWindowTitle("Редактирование NPC" if npc else "Новый персонаж (NPC)")
        self.resize(520, 520)
        self.setMinimumSize(460, 480)
        init_campaign_titlebar(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, self.titleBar.height(), 0, 0)
        root.setSpacing(0)

        self.body_widget = QWidget(self)
        self.body_widget.setObjectName("CastEditBody")
        layout = QVBoxLayout(self.body_widget)
        layout.setContentsMargins(20, 14, 20, 18)
        layout.setSpacing(8)

        lbl_name = QLabel("ИМЯ ПЕРСОНАЖА (КАНОНИЧЕСКОЕ):", self.body_widget)
        lbl_name.setProperty("class", "field_label")
        layout.addWidget(lbl_name)

        self.name_input = LineEdit(self.body_widget)
        self.name_input.setText(npc.get("canonical_name", npc_id) if npc else "")
        self.name_input.setPlaceholderText("Имя персонажа...")
        layout.addWidget(self.name_input)

        row_status = QHBoxLayout()
        row_status.setSpacing(12)
        v_pres = QVBoxLayout()
        lbl_pres = QLabel("ПРИСУТСТВИЕ:", self.body_widget)
        lbl_pres.setProperty("class", "field_label")
        v_pres.addWidget(lbl_pres)

        self.combo_presence = ComboBox(self.body_widget)
        self.combo_presence.addItem("В сцене (физически рядом)", userData="physical")
        self.combo_presence.addItem("В воспоминаниях / упоминание", userData="memory")
        cur_pres = npc.get("presence", "physical") if npc else "physical"
        self.combo_presence.setCurrentIndex(0 if cur_pres == "physical" else 1)
        v_pres.addWidget(self.combo_presence)
        row_status.addLayout(v_pres)

        v_vital = QVBoxLayout()
        lbl_vital = QLabel("ЖИЗНЕННЫЙ СТАТУС:", self.body_widget)
        lbl_vital.setProperty("class", "field_label")
        v_vital.addWidget(lbl_vital)

        self.combo_vital = ComboBox(self.body_widget)
        self.combo_vital.addItem("Жив", userData="alive")
        self.combo_vital.addItem("Тяжело ранен", userData="critical")
        self.combo_vital.addItem("Погиб", userData="dead")
        cur_vital = npc.get("vital_status", "alive") if npc else "alive"
        self.combo_vital.setCurrentIndex(0 if cur_vital == "alive" else (1 if cur_vital == "critical" else 2))
        v_vital.addWidget(self.combo_vital)
        row_status.addLayout(v_vital)
        layout.addLayout(row_status)

        lbl_dna = QLabel("ТЕГИ ВНЕШНОСТИ ДЛЯ АРТА / SD FORGE (VISUAL DNA):", self.body_widget)
        lbl_dna.setProperty("class", "field_label")
        layout.addWidget(lbl_dna)

        self.dna_input = LineEdit(self.body_widget)
        self.dna_input.setText(npc.get("visual_dna", "") if npc else "")
        self.dna_input.setPlaceholderText("old merchant, gray beard, scar on forehead, leather apron")
        layout.addWidget(self.dna_input)

        lbl_facts = QLabel("ФАКТЫ И ИСТОРИЯ (ПО ОДНОМУ НА СТРОКУ ИЛИ ЧЕРЕЗ ';'):", self.body_widget)
        lbl_facts.setProperty("class", "field_label")
        layout.addWidget(lbl_facts)

        self.facts_input = TextEdit(self.body_widget)
        self.facts_input.setFixedHeight(88)
        self.facts_input.setPlaceholderText("Ключевые факты, биография, отношение к игроку...")
        cur_facts = npc.get("facts", []) if npc else []
        self.facts_input.setPlainText("\n".join(cur_facts) if isinstance(cur_facts, list) else str(cur_facts or ""))
        layout.addWidget(self.facts_input)

        lbl_aliases = QLabel("ПСЕВДОНИМЫ / АЛИАСЫ (ЧЕРЕЗ ЗАПЯТУЮ):", self.body_widget)
        lbl_aliases.setProperty("class", "field_label")
        layout.addWidget(lbl_aliases)

        self.aliases_input = LineEdit(self.body_widget)
        aliases = npc.get("aliases", []) if npc else []
        self.aliases_input.setText(", ".join(aliases) if isinstance(aliases, list) else str(aliases or ""))
        self.aliases_input.setPlaceholderText("алиасы, прозвища...")
        layout.addWidget(self.aliases_input)

        layout.addStretch()

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        btn_cancel = PushButton("Отмена", self.body_widget)
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_save = PrimaryPushButton("Сохранить", self.body_widget, icon=FIF.SAVE)
        btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

        root.addWidget(self.body_widget)
        self.update_adaptive_palette()

    def update_adaptive_palette(self):
        palette = extract_adaptive_palette(resolve_campaign_pixmap(self))
        self.setStyleSheet(
            build_campaign_dialog_qss(
                "CastEditDialog",
                "CastEditDialog",
                "CastEditBody",
                palette,
            )
        )

    def showEvent(self, event):
        super().showEvent(event)
        self.update_adaptive_palette()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
        else:
            super().keyPressEvent(event)

    def _on_save(self):
        if not self.name_input.text().strip():
            toast_warning(self, "Ошибка", "Укажите имя персонажа.")
            return
        self.accept()

    def get_data(self) -> Dict[str, Any]:
        raw_facts = self.facts_input.toPlainText()
        facts = [f.strip() for line in raw_facts.split("\n") for f in line.split(";") if f.strip()]
        aliases = [a.strip().lower() for a in self.aliases_input.text().split(",") if a.strip()]
        c_name = self.name_input.text().strip()
        if c_name.lower() not in aliases:
            aliases.insert(0, c_name.lower())
        return {
            "canonical_name": c_name,
            "aliases": aliases,
            "presence": self.combo_presence.currentData(),
            "vital_status": self.combo_vital.currentData(),
            "visual_dna": self.dna_input.text().strip(),
            "facts": facts,
            "ttl": 3 if self.combo_presence.currentData() == "physical" else 0,
        }


class SelectLorebookDialog(IsolatedFramelessDialog):
    """Dialog for choosing or importing a standalone world info / lorebook module."""

    def __init__(self, current_lorebook: Optional[str] = None, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("SelectLorebookDialog")
        self.setWindowTitle("Выбор модуля правил / Лорбука")
        self.resize(560, 500)
        self.setMinimumSize(480, 420)
        self.selected_lorebook: Optional[str] = current_lorebook
        init_campaign_titlebar(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, self.titleBar.height(), 0, 0)
        root.setSpacing(0)

        self.body_widget = QWidget(self)
        self.body_widget.setObjectName("SelectLorebookBody")
        layout = QVBoxLayout(self.body_widget)
        layout.setContentsMargins(20, 14, 20, 18)
        layout.setSpacing(12)

        lbl_hdr = QLabel("ДОСТУПНЫЕ МОДУЛИ ПРАВИЛ И ЛОРБУКИ (lorebooks/):", self.body_widget)
        lbl_hdr.setProperty("class", "section_title")
        layout.addWidget(lbl_hdr)

        self.list_widget = ListWidget(self.body_widget)
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)
        layout.addWidget(self.list_widget, 1)

        bar_actions = QHBoxLayout()
        bar_actions.setSpacing(8)
        btn_import = PushButton("Импорт .json", self.body_widget, icon=FIF.DOWNLOAD)
        btn_import.setToolTip("Импортировать файл лорбука в каталог")
        btn_import.installEventFilter(ToolTipFilter(btn_import, showDelay=300, position=ToolTipPosition.TOP))
        btn_import.clicked.connect(self._import_lorebook)
        bar_actions.addWidget(btn_import)

        btn_folder = PushButton("Папка", self.body_widget, icon=FIF.FOLDER)
        btn_folder.setToolTip("Открыть системную папку лорбуков")
        btn_folder.installEventFilter(ToolTipFilter(btn_folder, showDelay=300, position=ToolTipPosition.TOP))
        btn_folder.clicked.connect(lambda: os.startfile(str(LOREBOOKS_DIR)) if hasattr(os, "startfile") else None)
        bar_actions.addWidget(btn_folder)

        btn_delete = PushButton("Удалить", self.body_widget, icon=FIF.DELETE)
        btn_delete.setToolTip("Удалить выбранный файл лорбука с диска")
        btn_delete.installEventFilter(ToolTipFilter(btn_delete, showDelay=300, position=ToolTipPosition.TOP))
        btn_delete.setStyleSheet("PushButton:hover { border-color: #EF4444; color: #EF4444; }")
        btn_delete.clicked.connect(self._delete_lorebook)
        bar_actions.addWidget(btn_delete)

        bar_actions.addStretch()
        layout.addLayout(bar_actions)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        btn_cancel = PushButton("Отмена", self.body_widget)
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_apply = PrimaryPushButton("Выбрать", self.body_widget, icon=FIF.ACCEPT)
        btn_apply.clicked.connect(self._apply_selection)
        btn_row.addWidget(btn_apply)
        layout.addLayout(btn_row)

        root.addWidget(self.body_widget)
        self.update_adaptive_palette()
        self._refresh_list()

    def update_adaptive_palette(self):
        palette = extract_adaptive_palette(resolve_campaign_pixmap(self))
        self.setStyleSheet(
            build_campaign_dialog_qss(
                "SelectLorebookDialog",
                "SelectLorebookDialog",
                "SelectLorebookBody",
                palette,
            )
        )

    def showEvent(self, event):
        super().showEvent(event)
        self.update_adaptive_palette()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
        else:
            super().keyPressEvent(event)

    def _refresh_list(self):
        self.list_widget.clear()

        # Option 0: Disable
        it_none = QListWidgetItem(FIF.CANCEL.icon(), "Без лорбука (отключить модуль)")
        it_none.setData(Qt.ItemDataRole.UserRole, None)
        self.list_widget.addItem(it_none)

        sel_row = 0
        json_files = sorted(LOREBOOKS_DIR.glob("*.json"), key=lambda p: p.name.lower())
        for idx, p in enumerate(json_files, start=1):
            count = 0
            title = p.stem
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                title = data.get("name") or p.stem
                raw_entries = data.get("entries", {})
                count = len(raw_entries) if isinstance(raw_entries, (dict, list)) else 0
            except Exception:
                pass

            is_cur = self.selected_lorebook == p.name
            item_icon = FIF.ACCEPT.icon() if is_cur else SafeFIF.BOOK_SHELF.icon()
            suffix = f" ({count} статей)" if count else ""
            item = QListWidgetItem(item_icon, f"{title}{suffix}")
            item.setData(Qt.ItemDataRole.UserRole, p.name)
            self.list_widget.addItem(item)
            if is_cur:
                sel_row = idx

        self.list_widget.setCurrentRow(sel_row)

    def _import_lorebook(self):
        f, _ = QFileDialog.getOpenFileName(self, "Импорт файла лорбука", "", "JSON Files (*.json)")
        if f:
            src = Path(f)
            dest = LOREBOOKS_DIR / src.name
            try:
                shutil.copy2(src, dest)
                self.selected_lorebook = dest.name
                self._refresh_list()
            except Exception as e:
                toast_error(self, "Ошибка импорта", f"Не удалось скопировать файл: {e}")

    def _delete_lorebook(self):
        item = self.list_widget.currentItem()
        if not item:
            return
        lb_filename = item.data(Qt.ItemDataRole.UserRole)
        if not lb_filename:
            return  # Option 0 (None)

        confirm = ConfirmDialog(
            title="Удаление лорбука",
            content=f"Вы действительно хотите удалить файл лорбука '{lb_filename}' с диска?",
            parent=self,
            yes_text="Удалить",
            cancel_text="Отмена",
        )
        if confirm.exec():
            lb_file = LOREBOOKS_DIR / lb_filename
            try:
                if lb_file.exists():
                    lb_file.unlink(missing_ok=True)
                if self.selected_lorebook == lb_filename:
                    self.selected_lorebook = None
                self._refresh_list()
            except Exception as e:
                toast_error(self, "Ошибка удаления", f"Не удалось удалить файл: {e}")

    def _on_item_double_clicked(self, item):
        self._apply_selection()

    def _apply_selection(self):
        item = self.list_widget.currentItem()
        if item:
            self.selected_lorebook = item.data(Qt.ItemDataRole.UserRole)
        self.accept()

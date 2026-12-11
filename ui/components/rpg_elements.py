"""
Modular RPG UI Elements Component for NeonRoute.
Parses roleplay markup (<stats>, <thought>, <choices>, <meters>, <check>, <terminal>, <sms>)
and renders glassmorphic Cyberpunk widgets and formatted HTML blocks.
"""

import re
import html
from typing import Dict, Any, Optional, Tuple, List
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QLabel,
    QPushButton, QTextBrowser
)

from services.rpg_parser import RPGBundle, RPGContentParser


class RPGThoughtWidget(QFrame):
    def __init__(self, thought_text: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.thought_text = thought_text
        self.is_expanded = True
        self._setup_ui()

    def _setup_ui(self):
        self.setObjectName("RPGThoughtFrame")
        self.setStyleSheet("""
            QFrame#RPGThoughtFrame {
                background-color: rgba(25, 20, 42, 0.65);
                border: 1px solid rgba(167, 139, 250, 0.25);
                border-radius: 10px;
                margin-top: 3px;
                margin-bottom: 4px;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)

        self.toggle_btn = QPushButton(self)
        self.toggle_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._update_header()
        self.toggle_btn.clicked.connect(self._toggle_collapse)
        layout.addWidget(self.toggle_btn)

        self.text_browser = QTextBrowser(self)
        self.text_browser.setReadOnly(True)
        self.text_browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.text_browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.text_browser.setStyleSheet("""
            QTextBrowser {
                background: transparent;
                border: none;
                color: #E9D5FF;
                font-family: 'Inter', 'Segoe UI', sans-serif;
                font-style: italic;
                font-size: 11px;
                line-height: 1.35;
                padding: 0px;
            }
        """)
        esc_t = html.escape(self.thought_text).replace('\n', '<br>')
        self.text_browser.setHtml(f"<div>{esc_t}</div>")
        doc = self.text_browser.document()
        doc.setTextWidth(600.0)
        h = max(26, min(int(doc.size().height()) + 8, 220))
        self.text_browser.setFixedHeight(h)
        layout.addWidget(self.text_browser)

    def _update_header(self):
        arr = "▼" if self.is_expanded else "▶"
        self.toggle_btn.setText(f"{arr}  💭 Внутренние мысли")
        self.toggle_btn.setStyleSheet("""
            QPushButton {
                background: transparent;
                color: #A78BFA;
                text-align: left;
                font-size: 11px;
                font-weight: bold;
                border: none;
                padding: 2px 4px;
            }
            QPushButton:hover { color: #C4B5FD; }
        """)

    def _toggle_collapse(self):
        self.is_expanded = not self.is_expanded
        self.text_browser.setVisible(self.is_expanded)
        self._update_header()


class RPGChoicesWidget(QFrame):
    choice_selected = pyqtSignal(str)

    def __init__(self, choices: List[str], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.choices = choices or []
        self._setup_ui()

    def _setup_ui(self):
        self.setObjectName("RPGChoicesFrame")
        self.setStyleSheet("""
            QFrame#RPGChoicesFrame {
                background-color: rgba(15, 23, 42, 0.75);
                border: 1px solid rgba(0, 240, 255, 0.20);
                border-radius: 10px;
                margin-top: 6px;
                margin-bottom: 4px;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        hdr = QLabel("🧭 ВАРИАНТЫ ДЕЙСТВИЙ (нажмите для выбора):", self)
        hdr.setStyleSheet("color: #38BDF8; font-size: 11px; font-weight: bold; background: transparent;")
        layout.addWidget(hdr)

        for raw_choice in self.choices:
            btn = QPushButton(raw_choice, self)
            btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            btn.setStyleSheet("""
                QPushButton {
                    background-color: rgba(22, 32, 50, 0.65);
                    color: #F1F5F9;
                    border: 1px solid rgba(56, 189, 248, 0.25);
                    border-radius: 8px;
                    padding: 6px 12px;
                    text-align: left;
                    font-size: 11px;
                    font-weight: 500;
                }
                QPushButton:hover {
                    background-color: rgba(0, 240, 255, 0.18);
                    border-color: #00F0FF;
                    color: #00F0FF;
                }
                QPushButton:pressed {
                    background-color: rgba(0, 240, 255, 0.30);
                }
                QPushButton:disabled {
                    background-color: rgba(15, 23, 42, 0.40);
                    border-color: rgba(148, 163, 184, 0.15);
                    color: #64748B;
                }
            """)
            btn.clicked.connect(lambda _, ch=raw_choice: self._on_btn_clicked(ch))
            layout.addWidget(btn)

    def _on_btn_clicked(self, choice_text: str):
        for btn in self.findChildren(QPushButton):
            btn.setEnabled(False)
        clean_choice = re.sub(r'^\s*[\d]+[.)\-]\s*', '', choice_text).strip()
        self.choice_selected.emit(clean_choice)


class RPGStatusWidget(QFrame):
    KEY_ICONS = {
        "class": "👤", "класс": "👤", "level": "⭐", "уровень": "⭐",
        "gold": "💰", "золото": "💰", "exp": "📈", "опыт": "📈",
        "bp": "⚡", "location": "📍", "локация": "📍",
        "threat level": "⚠️", "угроза": "⚠️", "reputation": "👑",
        "inventory": "🎒", "инвентарь": "🎒", "equipment": "🛡️",
        "снаряжение": "🛡️", "abilities": "🐾", "способности": "🐾",
        "skill": "🎯", "skills": "🎯", "spells": "🔮", "relationships": "🤝", "objectives": "📜"
    }

    def __init__(self, stats_data: Any, meters_data: Optional[Dict[str, Any]] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        if isinstance(stats_data, str):
            self.stats_data = RPGContentParser._parse_key_values(stats_data)
            if not self.stats_data:
                self.stats_data = {"Status": stats_data}
        else:
            self.stats_data = stats_data or {}
        self.meters_data = meters_data or {}
        self.is_expanded = True
        self._setup_ui()

    def _setup_ui(self):
        self.setObjectName("RPGStatusHUD")
        self.setStyleSheet("""
            QFrame#RPGStatusHUD {
                background-color: rgba(15, 23, 42, 0.80);
                border: 1px solid rgba(0, 240, 255, 0.25);
                border-radius: 10px;
                margin-top: 6px;
                margin-bottom: 4px;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)

        self.toggle_btn = QPushButton(self)
        self.toggle_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._update_header()
        self.toggle_btn.clicked.connect(self._toggle_collapse)
        layout.addWidget(self.toggle_btn)

        self.content_browser = QTextBrowser(self)
        self.content_browser.setReadOnly(True)
        self.content_browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content_browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content_browser.setStyleSheet("""
            QTextBrowser {
                background: transparent;
                border: none;
                color: #CBD5E1;
                font-family: 'Inter', 'Segoe UI', sans-serif;
                font-size: 11px;
                padding: 0px;
            }
        """)
        self._render_content()
        layout.addWidget(self.content_browser)

    def _update_header(self):
        arr = "▼" if self.is_expanded else "▶"
        lvl = self.stats_data.get("Level") or self.stats_data.get("level") or ""
        cls_ = self.stats_data.get("Class") or self.stats_data.get("class") or ""
        badge = f" • {cls_} (Lvl {lvl})" if (cls_ and lvl) else ""
        self.toggle_btn.setText(f"{arr}  ⚔️ СТАТУС & ИНВЕНТАРЬ{badge}")
        self.toggle_btn.setStyleSheet("""
            QPushButton {
                background: transparent;
                color: #00F0FF;
                text-align: left;
                font-size: 11px;
                font-weight: bold;
                border: none;
                padding: 2px 4px;
            }
            QPushButton:hover { color: #38BDF8; }
        """)

    def _toggle_collapse(self):
        self.is_expanded = not self.is_expanded
        self.content_browser.setVisible(self.is_expanded)
        self._update_header()

    def update_data(self, stats: Any, meters: Optional[Dict[str, Any]] = None):
        if isinstance(stats, str):
            self.stats_data = RPGContentParser._parse_key_values(stats)
            if not self.stats_data:
                self.stats_data = {"Status": stats}
        else:
            self.stats_data = stats or {}
        if meters:
            self.meters_data = meters
        self._update_header()
        self._render_content()

    def update_status(self, stats: Any, meters: Optional[Dict[str, Any]] = None):
        """Backward compatibility alias for update_data."""
        self.update_data(stats, meters)

    def _render_content(self):
        blocks = []
        scalars, lists = [], []

        for k, v in self.stats_data.items():
            if isinstance(v, list):
                lists.append((k, v))
            else:
                scalars.append((k, str(v)))

        # 1. Grid of Scalar Stats
        if scalars:
            cells = []
            for k, val in scalars:
                icon = self.KEY_ICONS.get(k.lower(), "🔹")
                cells.append(
                    f"<div style='display:inline-block; margin-right:12px; margin-bottom:4px;'>"
                    f"<span style='color:#64748B;'>{icon} {html.escape(k)}:</span> "
                    f"<strong style='color:#38BDF8;'>{html.escape(val)}</strong></div>"
                )
            blocks.append(f"<div style='margin-bottom:6px;'>{''.join(cells)}</div>")

        # 2. Graphical Progress Bars for Meters / Affection
        if self.meters_data:
            meter_rows = []
            for m_name, m_info in self.meters_data.items():
                pct = m_info.get("pct", 50)
                note = html.escape(m_info.get("note", ""))
                note_str = f" <span style='color:#34D399; font-size:10px;'>({note})</span>" if note else ""
                bar_color = "#EC4899" if any(w in m_name.lower() for w in ("любовь", "привяз", "влеч", "love")) else "#00F0FF"
                meter_rows.append(
                    f"<table width='100%' cellpadding='0' cellspacing='0' style='margin-bottom:5px;'>"
                    f"<tr><td style='color:#E2E8F0; font-size:11px; font-weight:600;'>📊 {html.escape(m_name)}</td>"
                    f"<td align='right' style='color:{bar_color}; font-size:11px; font-weight:bold;'>{pct}%{note_str}</td></tr>"
                    f"<tr><td colspan='2' style='padding-top:2px;'>"
                    f"<table width='100%' cellpadding='0' cellspacing='0' style='background-color:#1E293B; height:6px; border-radius:3px;'>"
                    f"<tr><td width='{pct}%' style='background-color:{bar_color}; height:6px; border-radius:3px;'></td>"
                    f"<td width='{100 - pct}%'></td></tr></table></td></tr></table>"
                )
            blocks.append(f"<div style='margin-top:4px; margin-bottom:6px;'>{''.join(meter_rows)}</div>")

        # 3. Lists & Chips
        if lists:
            list_rows = []
            for k, items in lists:
                icon = self.KEY_ICONS.get(k.lower(), "📦")
                if not items:
                    chips = "<span style='color:#475569; font-style:italic;'>пусто</span>"
                else:
                    chip_tags = [
                        f"<span style='background:rgba(0, 240, 255, 0.12); color:#00F0FF; "
                        f"border:1px solid rgba(0, 240, 255, 0.35); border-radius:4px; "
                        f"padding:1px 6px; margin-right:4px; font-weight:500; font-size:11px;'>{html.escape(str(itm))}</span>"
                        for itm in items
                    ]
                    chips = " ".join(chip_tags)
                list_rows.append(
                    f"<div style='margin-top:3px; margin-bottom:4px;'>"
                    f"<span style='color:#94A3B8; font-weight:600;'>{icon} {html.escape(k)}:</span> {chips}</div>"
                )
            blocks.append("".join(list_rows))

        full_html = f"<div style='font-family:\"Inter\",\"Segoe UI\",sans-serif; line-height:1.35;'>{''.join(blocks)}</div>"
        self.content_browser.setHtml(full_html)
        doc = self.content_browser.document()
        doc.setTextWidth(600.0)
        h = int(doc.size().height()) + 8
        self.content_browser.setFixedHeight(max(30, min(h, 280)))


def extract_rpg_status(text: str) -> Tuple[str, Optional[Any]]:
    bundle = RPGContentParser.parse(text)
    return bundle.clean_text, bundle.stats


# Backward compatibility alias
RPGStatusParser = RPGContentParser
RPGStatusParser.extract = staticmethod(extract_rpg_status)

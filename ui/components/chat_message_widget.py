"""
Knowledge HUD and Chat Message Widget Components for NeonRoute.
Provides:
1. KnowledgeSourceChip: compact neon micro-chip / badge with icon, filename, chunk number, and citation tooltip.
2. KnowledgeHUDWidget: Glassmorphism container displaying chips above assistant response bubble.
3. Re-exports ChatMessageWidget and AssistantChatMessageWidget for unified access.
"""

from pathlib import Path
from typing import List, Dict, Any, Optional, Union

from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import (
    QPainter, QPainterPath, QColor, QLinearGradient, QBrush, QPen, QImage
)
from PyQt6.QtWidgets import (
    QWidget, QFrame, QHBoxLayout, QLabel, QLayout, QSizePolicy
)
from qfluentwidgets import (
    FluentIcon as FIF,
    FlowLayout,
    IconWidget,
    ToolTipFilter,
    ToolTipPosition,
)

# Re-exports for clean API and tests
from ui.common.icon_utils import SafeFIF
from ui.components.chat_bubble import ChatMessageWidget
from ui.components.assistant_chat_bubble import AssistantChatMessageWidget
from ui.components.thought_spoiler_widget import ThoughtSpoilerWidget


class KnowledgeSourceChip(QFrame):
    """
    Микро-чип / бейдж источника знаний для HUD-индикатора.
    - Иконка: SafeFIF.INFO для памяти, FIF.DOCUMENT или SafeFIF.BOOK_SHELF для файлов.
    - Текст бейджа: компактное имя файла и номер чанка (#4), либо 🧠 Память #N.
    - Tooltip: всплывающая подсказка с цитатой и релевантностью.
    """
    def __init__(
        self,
        filename: str,
        chunk_id: Any = 0,
        snippet: str = "",
        score: float = 0.0,
        is_memory: bool = False,
        parent: Optional[QWidget] = None
    ):
        super().__init__(parent)
        self.setObjectName("KnowledgeSourceChip")
        self.filename = filename or "Документ"
        self.chunk_id = chunk_id
        self.snippet = snippet or ""
        self.score = float(score)
        self.is_memory = is_memory
        self._hovered = False
        self._base_rgb = (168, 85, 247) if self.is_memory else (0, 240, 255)

        # Вычисление номера чанка
        cid_str = str(chunk_id) if chunk_id is not None else "0"
        if "#c" in cid_str:
            c_num = cid_str.split("#c")[-1]
        elif cid_str.startswith("#"):
            c_num = cid_str[1:]
        else:
            c_num = cid_str

        c_display = f"#{c_num}" if c_num not in ("", "None", "0") else ""

        if self.is_memory:
            icon = None
            badge_text = f"🧠 Память {c_display}".strip() if c_display else "🧠 Память"
            text_color = "#C084FC"
            chip_style = """
                #KnowledgeSourceChip {
                    background-color: rgba(168, 85, 247, 0.0);
                    border: none;
                    border-radius: 10px;
                }
            """
        else:
            compact_name = Path(self.filename).name
            badge_text = f"{compact_name} {c_display}".strip() if c_display else compact_name
            ext = Path(self.filename).suffix.lower()
            if ext in (".csv", ".tsv", ".xlsx"):
                icon = FIF.DOCUMENT
            elif ext in (".pdf", ".fb2", ".epub", ".docx"):
                icon = SafeFIF.BOOK_SHELF
            else:
                icon = FIF.DOCUMENT
            text_color = "#38BDF8"
            chip_style = """
                #KnowledgeSourceChip {
                    background-color: rgba(0, 240, 255, 0.0);
                    border: none;
                    border-radius: 10px;
                }
            """

        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 3, 10, 3)
        layout.setSpacing(5)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        if icon is not None:
            icon_w = IconWidget(icon, self)
            icon_w.setFixedSize(12, 12)
            layout.addWidget(icon_w)

        lbl = QLabel(badge_text, self)
        lbl.setStyleSheet(
            f"color: {text_color}; font-size: 11px; font-weight: 600; "
            "font-family: 'Segoe UI', 'Inter', sans-serif; background: transparent; border: none;"
        )
        layout.addWidget(lbl)

        self.setStyleSheet(chip_style)

        # Формирование тултипа с цитатой
        clean_snip = self.snippet.strip()
        if len(clean_snip) > 350:
            clean_snip = clean_snip[:350] + "..."
        elif clean_snip and not clean_snip.endswith("..."):
            clean_snip += "..."

        if self.is_memory:
            self.tooltip_text = (
                f"🧠 Долговременная память\n"
                f"Извлечённые факты о вас:\n"
                f"---\n"
                f"{clean_snip}"
            )
        else:
            frag_str = f"Фрагмент #{c_num}" if c_num not in ("", "None") else "Фрагмент #0"
            self.tooltip_text = (
                f"Источник: {self.filename}\n"
                f"{frag_str} (релевантность: {self.score:.0%})\n"
                f"---\n"
                f"{clean_snip}"
            )
        self.setToolTip(self.tooltip_text)
        self.installEventFilter(ToolTipFilter(self, showDelay=150, position=ToolTipPosition.TOP))

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        """Рисует мягкую капсулу с плавным растворением краёв в фон бабла (Edge Feathering)."""
        w = self.width()
        h = self.height()
        if w <= 2 or h <= 2:
            return

        r, g, b = self._base_rgb
        fill_alpha = 56 if self._hovered else 36

        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)

        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        radius = min(11.0, h / 2.0)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), radius, radius)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(r, g, b, fill_alpha)))
        p.drawPath(path)

        if self._hovered:
            p.setPen(QPen(QColor(r, g, b, 85), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

        # Плавное затухание краёв по горизонтали и вертикали
        feather_x = min(12.0, w * 0.18)
        feather_y = min(6.0, h * 0.28)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        p.setPen(Qt.PenStyle.NoPen)
        transparent = QColor(0, 0, 0, 0)
        mid_alpha = QColor(0, 0, 0, 155)
        opaque = QColor(0, 0, 0, 255)

        for end_x, end_y, dim, feather in ((float(w), 0.0, float(w), feather_x), (0.0, float(h), float(h), feather_y)):
            if feather > 1.0 and dim > 0:
                t = min(0.45, feather / dim)
                grad = QLinearGradient(0.0, 0.0, end_x, end_y)
                grad.setColorAt(0.0, transparent)
                grad.setColorAt(t * 0.5, mid_alpha)
                grad.setColorAt(t, opaque)
                grad.setColorAt(1.0 - t, opaque)
                grad.setColorAt(1.0 - t * 0.5, mid_alpha)
                grad.setColorAt(1.0, transparent)
                p.fillRect(0, 0, w, h, QBrush(grad))
        p.end()

        painter = QPainter(self)
        painter.drawImage(0, 0, img)
        painter.end()

    def mousePressEvent(self, event):
        """Безопасная обработка клика по чипу: показывает тултип/цитату без попытки открыть несуществующий файл."""
        try:
            from PyQt6.QtWidgets import QToolTip
            from PyQt6.QtGui import QCursor
            QToolTip.showText(QCursor.pos(), self.tooltip_text, self)
        except Exception:
            pass
        super().mousePressEvent(event)


class KnowledgeHUDWidget(QFrame):
    """
    Компактный HUD-контейнер использованных источников базы знаний и памяти.
    Прозрачный контейнер без внешней рамки: капсулы источников располагаются
    аккуратным переносимым рядом (FlowLayout) внутри бабла сообщения.
    """
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("KnowledgeHUDContainer")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        self.hud_layout = FlowLayout(self, needAni=False)
        self.hud_layout.setContentsMargins(0, 2, 0, 2)
        self.hud_layout.setHorizontalSpacing(6)
        self.hud_layout.setVerticalSpacing(5)

        self.setStyleSheet("""
            #KnowledgeHUDContainer {
                background-color: transparent;
                border: none;
            }
        """)
        self.chips: List[KnowledgeSourceChip] = []
        self.setVisible(False)

    def set_sources(self, sources: List[Dict[str, Any]]):
        """Монтирует чипы для переданных источников либо скрывает контейнер при их отсутствии."""
        while self.hud_layout.count():
            item = self.hud_layout.takeAt(0)
            w = item.widget() if hasattr(item, "widget") else item
            if w is not None:
                w.deleteLater()
        self.chips.clear()

        if not sources:
            self.setVisible(False)
            self.hide()
            return

        seen = set()
        for s in sources:
            fn = s.get("filename", "")
            cid = s.get("chunk_id", 0)
            is_mem = bool(s.get("is_memory", False)) or ("память" in str(fn).lower())
            key = (fn, str(cid))
            if key in seen:
                continue
            seen.add(key)

            chip = KnowledgeSourceChip(
                filename=fn,
                chunk_id=cid,
                snippet=s.get("snippet", ""),
                score=float(s.get("score", 0.0)),
                is_memory=is_mem,
                parent=self
            )
            self.chips.append(chip)
            self.hud_layout.addWidget(chip)

        self.setVisible(True)
        self.show()

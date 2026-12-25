"""
Knowledge HUD and Chat Message Widget Components for NeonRoute.
Provides:
1. KnowledgeSourceChip: compact neon micro-chip / badge with icon, filename, chunk number, and citation tooltip.
2. KnowledgeHUDWidget: Glassmorphism container displaying chips above assistant response bubble.
3. Re-exports ChatMessageWidget and AssistantChatMessageWidget for unified access.
"""

import os
import subprocess
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple, Union

from urllib.parse import urlparse

from PyQt6.QtCore import Qt, QRectF, QUrl
from PyQt6.QtGui import (
    QPainter, QPainterPath, QColor, QLinearGradient, QBrush, QPen, QImage, QDesktopServices
)
from PyQt6.QtWidgets import (
    QWidget, QFrame, QHBoxLayout, QVBoxLayout, QLabel, QLayout, QSizePolicy
)
from qfluentwidgets import (
    FluentIcon as FIF,
    FlowLayout,
    IconWidget,
    InfoBar,
    InfoBarPosition,
    PushButton,
    ToolTipPosition,
)

# Re-exports for clean API and tests
from ui.common.icon_utils import SafeFIF, safe_fif
from ui.common.tooltip_utils import StatusToolTipFilter
from ui.components.chat_bubble import ChatMessageWidget
from ui.components.assistant_chat_bubble import AssistantChatMessageWidget
from ui.components.thought_spoiler_widget import ThoughtSpoilerWidget


_PC_SCOPE_DISPLAY_NAMES = {
    "docs": "Документы",
    "documents": "Документы",
    "downloads": "Загрузки",
    "desktop": "Рабочий стол",
    "workspace": "Рабочая папка",
}


def format_pc_human_path(scope: str, rel_path: str = "") -> str:
    """Returns a human-readable relative path like 'Документы\\Рабочий чат.txt'."""
    scope_name = _PC_SCOPE_DISPLAY_NAMES.get(str(scope or "").strip().lower(), str(scope or "ПК").strip())
    clean_rel = str(rel_path or "").strip().replace("/", "\\").lstrip("\\")
    if not clean_rel or clean_rel == ".":
        return scope_name
    return f"{scope_name}\\{clean_rel}"


def _reveal_file_via_shell_api(target: Path) -> bool:
    """Reveals and selects a file in Windows Explorer via SHOpenFolderAndSelectItems."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        shell32 = ctypes.windll.shell32
        shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.SHOpenFolderAndSelectItems.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_ulong,
        ]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        shell32.ILFree.restype = None

        norm_path = os.path.normpath(str(target))
        pidl = shell32.ILCreateFromPathW(norm_path)
        if not pidl:
            return False
        try:
            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
            return int(hr) == 0
        finally:
            shell32.ILFree(pidl)
    except Exception:
        return False


def open_pc_source_location(scope: str, rel_path: str = "") -> Tuple[bool, str]:
    """Safely validates scope/path via SandboxManager and reveals the file or folder."""
    from services.sandbox_manager import SandboxManager

    scope_norm = str(scope or "").strip().lower()
    if not scope_norm:
        return False, "Не указана область расположения файла."

    clean_rel = str(rel_path or "").strip().replace("\\", "/")
    if clean_rel == ".":
        clean_rel = ""

    try:
        root, target = SandboxManager.validate_assistant_scope_path(scope_norm, clean_rel)
    except PermissionError:
        return False, "Путь недоступен или выходит за пределы разрешённой области."
    except FileNotFoundError:
        return False, "Файл или папка не найдены на диске."
    except Exception as exc:
        return False, f"Не удалось открыть путь: {exc}"

    if not target.exists():
        return False, "Файл или папка не найдены на диске."

    if target.is_file() and os.name == "nt":
        if _reveal_file_via_shell_api(target):
            return True, ""
        try:
            norm_path = os.path.normpath(str(target))
            subprocess.Popen(f'explorer.exe /select,"{norm_path}"')
            return True, ""
        except Exception as exc:
            return False, f"Не удалось открыть Проводник: {exc}"

    folder = target if target.is_dir() else target.parent
    try:
        if folder.exists():
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
            if opened:
                return True, ""
    except Exception as exc:
        return False, f"Не удалось открыть папку: {exc}"
    return False, f"Не удалось открыть папку: {root.name}"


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
        kind: str = "",
        label: str = "",
        url: str = "",
        title: str = "",
        scope: str = "",
        path: str = "",
        parent: Optional[QWidget] = None
    ):
        super().__init__(parent)
        self.setObjectName("KnowledgeSourceChip")
        self.filename = filename or "Документ"
        self.chunk_id = chunk_id
        self.snippet = snippet or ""
        self.score = float(score)
        self.is_memory = is_memory
        self.title = str(title or "").strip()
        self.url = self._validate_http_url(url)
        self.scope = str(scope or "").strip().lower()
        clean_pc_path = str(path or "").strip().replace("\\", "/")
        self.pc_path = "" if clean_pc_path in ("", ".") else clean_pc_path
        self._pc_popup: Optional[QFrame] = None
        normalized_kind = str(kind or "").strip().lower()
        if normalized_kind in (
            "memory",
            "knowledge",
            "web",
            "web_status",
            "pc",
            "weather",
            "reminder",
            "tool_status",
        ):
            self.kind = normalized_kind
        else:
            self.kind = "memory" if self.is_memory else "knowledge"
        if self.kind == "memory":
            self.is_memory = True
        self._hovered = False

        # Вычисление номера чанка
        cid_str = str(chunk_id) if chunk_id is not None else "0"
        if "#c" in cid_str:
            c_num = cid_str.split("#c")[-1]
        elif cid_str.startswith("#"):
            c_num = cid_str[1:]
        else:
            c_num = cid_str

        c_display = f"#{c_num}" if c_num not in ("", "None", "0") else ""

        if self.kind == "memory":
            self._base_rgb = (168, 85, 247)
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
        elif self.kind == "web":
            self._base_rgb = (20, 184, 166)
            icon = safe_fif("GLOBE", FIF.INFO)
            badge_text = str(label or self.filename or "Интернет").strip()
            text_color = "#5EEAD4"
            chip_style = """
                #KnowledgeSourceChip {
                    background-color: rgba(20, 184, 166, 0.0);
                    border: none;
                    border-radius: 10px;
                }
            """
        elif self.kind == "web_status":
            self._base_rgb = (100, 116, 139)
            icon = safe_fif("GLOBE", FIF.INFO)
            badge_text = str(label or "Ошибка поиска").strip()
            text_color = "#CBD5E1"
            chip_style = """
                #KnowledgeSourceChip {
                    background-color: rgba(100, 116, 139, 0.0);
                    border: none;
                    border-radius: 10px;
                }
            """
        elif self.kind == "pc":
            self._base_rgb = (59, 130, 246)
            icon = safe_fif("FOLDER", FIF.DOCUMENT)
            badge_text = str(label or "Проверка ПК").strip()
            text_color = "#93C5FD"
            chip_style = """
                #KnowledgeSourceChip {
                    background-color: rgba(59, 130, 246, 0.0);
                    border: none;
                    border-radius: 10px;
                }
            """
        elif self.kind == "weather":
            self._base_rgb = (56, 189, 248)
            icon = safe_fif("CLOUD", FIF.INFO)
            badge_text = str(label or "Погода").strip()
            text_color = "#7DD3FC"
            chip_style = """
                #KnowledgeSourceChip {
                    background-color: rgba(56, 189, 248, 0.0);
                    border: none;
                    border-radius: 10px;
                }
            """
        elif self.kind == "reminder":
            self._base_rgb = (245, 158, 11)
            icon = safe_fif("CALENDAR", FIF.INFO)
            badge_text = str(label or "Напоминание").strip()
            text_color = "#FCD34D"
            chip_style = """
                #KnowledgeSourceChip {
                    background-color: rgba(245, 158, 11, 0.0);
                    border: none;
                    border-radius: 10px;
                }
            """
        elif self.kind == "tool_status":
            self._base_rgb = (148, 163, 184)
            icon = safe_fif("INFO", FIF.INFO)
            badge_text = str(label or "Ответ без инструментов").strip()
            text_color = "#CBD5E1"
            chip_style = """
                #KnowledgeSourceChip {
                    background-color: rgba(148, 163, 184, 0.0);
                    border: none;
                    border-radius: 10px;
                }
            """
        else:
            self._base_rgb = (0, 240, 255)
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

        if self.kind == "memory":
            self.tooltip_text = (
                f"🧠 Долговременная память\n"
                f"Извлечённые факты о вас:\n"
                f"---\n"
                f"{clean_snip}"
            )
        elif self.kind == "web":
            if self.url:
                lines = ["Источник из интернета"]
                if self.title:
                    lines.append(self.title)
                lines.append(self.url)
                if clean_snip:
                    lines.extend(["---", clean_snip])
                self.tooltip_text = "\n".join(lines)
            else:
                lines = ["Дополнительные источники"]
                if clean_snip:
                    lines.extend(["---", clean_snip])
                self.tooltip_text = "\n".join(lines)
        elif self.kind == "web_status":
            self.tooltip_text = f"{badge_text}\n---\n{clean_snip}" if clean_snip else badge_text
        elif self.kind == "pc":
            if self.scope:
                human_path = format_pc_human_path(self.scope, self.pc_path)
                self.tooltip_text = f"{human_path}\n---\n{clean_snip}" if clean_snip else human_path
            else:
                self.tooltip_text = f"{badge_text}\n---\n{clean_snip}" if clean_snip else badge_text
        elif self.kind == "weather":
            self.tooltip_text = f"{badge_text}\n---\n{clean_snip}" if clean_snip else badge_text
        elif self.kind == "reminder":
            self.tooltip_text = f"{badge_text}\n---\n{clean_snip}" if clean_snip else badge_text
        elif self.kind == "tool_status":
            self.tooltip_text = f"{badge_text}\n---\n{clean_snip}" if clean_snip else badge_text
        else:
            frag_str = f"Фрагмент #{c_num}" if c_num not in ("", "None") else "Фрагмент #0"
            self.tooltip_text = (
                f"Источник: {self.filename}\n"
                f"{frag_str} (релевантность: {self.score:.0%})\n"
                f"---\n"
                f"{clean_snip}"
            )
        self.setToolTip(self.tooltip_text)
        self.installEventFilter(StatusToolTipFilter(self, showDelay=150, position=ToolTipPosition.TOP))

    @staticmethod
    def _validate_http_url(raw_url: str) -> str:
        value = str(raw_url or "").strip()
        if not value:
            return ""
        try:
            parsed = urlparse(value)
        except Exception:
            return ""
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return ""
        return value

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

    def _show_pc_popover(self) -> None:
        """Shows a compact popup with the human-readable path and an 'Открыть папку' button."""
        if self._pc_popup is not None:
            try:
                self._pc_popup.close()
                self._pc_popup.deleteLater()
            except RuntimeError:
                pass
            self._pc_popup = None

        popup = QFrame(self.window() if self.window() is not None else None, Qt.WindowType.Popup)
        popup.setObjectName("PCSourcePopover")
        popup.setStyleSheet("""
            #PCSourcePopover {
                background-color: #1F2430;
                border: 1px solid rgba(147, 197, 253, 0.35);
                border-radius: 10px;
            }
        """)
        vbox = QVBoxLayout(popup)
        vbox.setContentsMargins(12, 10, 12, 10)
        vbox.setSpacing(6)

        human_path = format_pc_human_path(self.scope, self.pc_path)
        path_lbl = QLabel(human_path, popup)
        path_lbl.setWordWrap(True)
        path_lbl.setMaximumWidth(320)
        path_lbl.setStyleSheet(
            "color: #E2E8F0; font-size: 12px; font-weight: 600; "
            "font-family: 'Segoe UI', 'Inter', sans-serif; background: transparent; border: none;"
        )
        vbox.addWidget(path_lbl)

        clean_snip = self.snippet.strip()
        if clean_snip:
            snip_lbl = QLabel(clean_snip, popup)
            snip_lbl.setWordWrap(True)
            snip_lbl.setMaximumWidth(320)
            snip_lbl.setStyleSheet(
                "color: #94A3B8; font-size: 11px; "
                "font-family: 'Segoe UI', 'Inter', sans-serif; background: transparent; border: none;"
            )
            vbox.addWidget(snip_lbl)

        btn_open = PushButton(safe_fif("FOLDER", FIF.DOCUMENT), "Открыть папку", popup)

        def _on_open() -> None:
            popup.close()
            ok, err = open_pc_source_location(self.scope, self.pc_path)
            if not ok and err:
                try:
                    InfoBar.warning(
                        title="Не удалось открыть",
                        content=err,
                        orient=Qt.Orientation.Horizontal,
                        isClosable=True,
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=4000,
                        parent=self.window(),
                    )
                except Exception:
                    pass

        btn_open.clicked.connect(_on_open)
        vbox.addWidget(btn_open)

        popup.adjustSize()
        pos = self.mapToGlobal(self.rect().bottomLeft())
        popup.move(pos.x(), pos.y() + 4)
        self._pc_popup = popup
        popup.show()

    def mousePressEvent(self, event):
        """Для web-чипа открывает ссылку; для pc-чипа со scope — поповер с кнопкой «Открыть папку»."""
        if self.kind == "web" and self.url and event is not None and event.button() == Qt.MouseButton.LeftButton:
            try:
                QDesktopServices.openUrl(QUrl(self.url))
                super().mousePressEvent(event)
                return
            except Exception:
                pass
        if self.kind == "pc" and self.scope and event is not None and event.button() == Qt.MouseButton.LeftButton:
            try:
                self._show_pc_popover()
                super().mousePressEvent(event)
                return
            except Exception:
                pass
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
            if not isinstance(s, dict):
                continue
            fn = s.get("filename", "")
            cid = s.get("chunk_id", 0)
            kind = str(s.get("kind") or "").strip().lower()
            is_mem = (kind == "memory") or (
                not kind and (bool(s.get("is_memory", False)) or ("память" in str(fn).lower()))
            )
            effective_kind = kind or ("memory" if is_mem else "knowledge")
            url = str(s.get("url") or "").strip()
            scope = str(s.get("scope") or "").strip().lower()
            pc_path = str(s.get("path") or "").strip()
            key = (effective_kind, url or fn, str(cid), scope, pc_path)
            if key in seen:
                continue
            seen.add(key)

            chip = KnowledgeSourceChip(
                filename=fn,
                chunk_id=cid,
                snippet=s.get("snippet", ""),
                score=float(s.get("score", 0.0)),
                is_memory=is_mem,
                kind=effective_kind,
                label=str(s.get("label") or ""),
                url=url,
                title=str(s.get("title") or ""),
                scope=scope,
                path=pc_path,
                parent=self
            )
            self.chips.append(chip)
            self.hud_layout.addWidget(chip)

        self.setVisible(True)
        self.show()

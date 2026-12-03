"""
Code Block Widget and Markdown Code Segmenter for NeonRoute.
Renders fenced code blocks (Python, PowerShell, Bash, JSON, etc.) as native
dark rounded cards with syntax highlighting and a top-right copy icon.
"""

import re
import html
import logging
from typing import List, Tuple, Optional

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer, QSize
from PyQt6.QtGui import QFont, QColor, QTextOption
from PyQt6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QLabel, QTextBrowser,
    QApplication, QSizePolicy, QWidget
)
from qfluentwidgets import TransparentToolButton, FluentIcon as FIF, ToolTipFilter, ToolTipPosition

logger = logging.getLogger("NeonRoute.CodeBlockWidget")

# Отображаемые названия языков
_LANG_DISPLAY_NAMES = {
    "": "Code",
    "py": "Python",
    "python": "Python",
    "ps": "PowerShell",
    "ps1": "PowerShell",
    "powershell": "PowerShell",
    "pwsh": "PowerShell",
    "sh": "Bash",
    "bash": "Bash",
    "zsh": "Zsh",
    "cmd": "CMD",
    "bat": "Batch",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "json": "JSON",
    "yaml": "YAML",
    "yml": "YAML",
    "sql": "SQL",
    "html": "HTML",
    "xml": "XML",
    "css": "CSS",
    "cpp": "C++",
    "c++": "C++",
    "c": "C",
    "cs": "C#",
    "csharp": "C#",
    "rs": "Rust",
    "rust": "Rust",
    "go": "Go",
    "md": "Markdown",
    "markdown": "Markdown",
    "txt": "Text",
    "text": "Text",
    "prompt": "Prompt",
    "negative prompt": "Negative Prompt",
}

_FENCE_OPEN_RE = re.compile(r'^[ \t]*```([a-zA-Z0-9_+#.-]*)[ \t]*$')
_FENCE_CLOSE_RE = re.compile(r'^[ \t]*```[ \t]*$')


def format_code_language_label(lang: str) -> str:
    """Возвращает аккуратное отображаемое название языка программирования."""
    key = (lang or "").strip().lower()
    if key in _LANG_DISPLAY_NAMES:
        return _LANG_DISPLAY_NAMES[key]
    return lang.strip().capitalize() if lang and lang.strip() else "Code"


def split_markdown_code_segments(text: str) -> List[Tuple[str, str, str]]:
    """
    Разбивает Markdown-текст на последовательность сегментов:
    ("text", "", text_content) и ("code", lang, code_content).
    Поддерживает незакрытый блок ``` в конце во время потоковой генерации.
    """
    if not text:
        return []
    if "```" not in text:
        return [("text", "", text)]

    normalized = text.replace("\r\n", "\n")
    lines = normalized.split("\n")

    segments: List[Tuple[str, str, str]] = []
    text_buf: List[str] = []
    code_buf: List[str] = []
    in_code = False
    current_lang = ""

    def _flush_text():
        if text_buf:
            joined = "\n".join(text_buf)
            # Убираем лишние пустые переводы строк на стыке с блоком кода
            cleaned = joined.strip("\n")
            if cleaned:
                segments.append(("text", "", cleaned))
            text_buf.clear()

    def _flush_code():
        code_str = "\n".join(code_buf)
        segments.append(("code", current_lang, code_str))
        code_buf.clear()

    for line in lines:
        if not in_code:
            m_open = _FENCE_OPEN_RE.match(line)
            if m_open:
                _flush_text()
                in_code = True
                current_lang = m_open.group(1) or ""
            else:
                text_buf.append(line)
        else:
            if _FENCE_CLOSE_RE.match(line):
                _flush_code()
                in_code = False
                current_lang = ""
            else:
                code_buf.append(line)

    if in_code:
        # Незакрытый блок во время стриминга
        _flush_code()
    else:
        _flush_text()

    return segments


# Лёгкая токенизация для подсветки синтаксиса в HTML
_SYNTAX_TOKEN_RE = re.compile(
    r'(?P<comment>#[^\n]*|//[^\n]*)'
    r'|(?P<dstr>"(?:\\.|[^"\\])*")'
    r"|(?P<sstr>'(?:\\.|[^'\\])*')"
    r'|(?P<var>\$[a-zA-Z_][a-zA-Z0-9_:]*)'
    r'|(?P<kw>\b(?:def|class|return|if|elif|else|for|while|in|not|and|or|is|None|True|False|import|from|as|try|except|finally|with|async|await|yield|lambda|pass|break|continue|raise|function|param|begin|process|end|foreach|switch|try|catch|throw|const|let|var|export|default|SELECT|FROM|WHERE|INSERT|UPDATE|DELETE|JOIN|ON|GROUP|ORDER|BY|LIMIT|CREATE|TABLE|DROP|ALTER|echo|cd|ls|dir|git|pip|pytest|python)\b)'
    r'|(?P<flag>(?<=\s)-[a-zA-Z][a-zA-Z0-9_-]*)'
    r'|(?P<num>\b\d+(?:\.\d+)?\b)'
    r'|(?P<func>\b[a-zA-Z_][a-zA-Z0-9_]*(?=\())',
    re.MULTILINE,
)


def highlight_code_to_html(code: str) -> str:
    """Подсвечивает исходный код в безопасный HTML для QTextBrowser."""
    if not code:
        return ""

    parts: List[str] = []
    last_idx = 0
    for m in _SYNTAX_TOKEN_RE.finditer(code):
        start, end = m.span()
        if start > last_idx:
            parts.append(html.escape(code[last_idx:start]))

        raw_tok = m.group(0)
        esc_tok = html.escape(raw_tok)
        kind = m.lastgroup
        if kind == "comment":
            parts.append(f"<span style='color:#64748B; font-style:italic;'>{esc_tok}</span>")
        elif kind in ("dstr", "sstr"):
            parts.append(f"<span style='color:#4ADE80;'>{esc_tok}</span>")
        elif kind == "kw":
            parts.append(f"<span style='color:#C084FC; font-weight:600;'>{esc_tok}</span>")
        elif kind == "var":
            parts.append(f"<span style='color:#38BDF8;'>{esc_tok}</span>")
        elif kind == "flag":
            parts.append(f"<span style='color:#FBBF24;'>{esc_tok}</span>")
        elif kind == "num":
            parts.append(f"<span style='color:#F472B6;'>{esc_tok}</span>")
        elif kind == "func":
            parts.append(f"<span style='color:#60A5FA;'>{esc_tok}</span>")
        else:
            parts.append(esc_tok)
        last_idx = end

    if last_idx < len(code):
        parts.append(html.escape(code[last_idx:]))

    body = "".join(parts).replace("\n", "<br>").replace("  ", "&nbsp;&nbsp;")
    return (
        "<div style=\"font-family:'Cascadia Code','Consolas','JetBrains Mono',monospace; "
        "line-height:1.42; color:#E2E8F0; white-space:pre-wrap; margin:0; padding:0;\">"
        f"{body}</div>"
    )


class CodeBlockWidget(QFrame):
    """
    Нативный виджет блока кода в стиле NeonRoute:
    тёмный фон, плавные скруглённые углы, заголовок языка и аккуратная иконка копирования.
    """

    def __init__(
        self,
        code: str = "",
        lang: str = "",
        font_size: int = 13,
        parent: Optional[QWidget] = None,
        highlight: bool = True,
        max_browser_height: Optional[int] = None,
    ):
        super().__init__(parent)
        self.setObjectName("CodeBlockWidget")
        self._code = ""
        self._lang = ""
        self._highlight = bool(highlight)
        self._max_browser_height = max_browser_height
        self._font_size = max(10, int(font_size) - 1)

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet("""
            QFrame#CodeBlockWidget {
                background-color: #080B11;
                border: 1px solid rgba(56, 189, 248, 0.16);
                border-radius: 12px;
            }
        """)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 6)
        main_layout.setSpacing(0)

        # Верхняя панель: язык слева, иконка копирования справа
        header = QWidget(self)
        header.setObjectName("CodeBlockHeader")
        header.setStyleSheet("background: transparent; border: none;")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(14, 7, 8, 2)
        header_layout.setSpacing(6)

        self.lang_label = QLabel("Code", header)
        self.lang_label.setStyleSheet(
            "color: #94A3B8; font-family: 'Inter', 'Segoe UI', sans-serif; "
            "font-size: 11px; font-weight: 600; background: transparent; border: none;"
        )
        header_layout.addWidget(self.lang_label)
        header_layout.addStretch()

        self.copy_btn = TransparentToolButton(FIF.COPY, header)
        self.copy_btn.setObjectName("CodeBlockCopyBtn")
        self.copy_btn.setFixedSize(26, 26)
        self.copy_btn.setIconSize(QSize(13, 13))
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setToolTip("Копировать код")
        self.copy_btn.installEventFilter(ToolTipFilter(self.copy_btn, 250, ToolTipPosition.TOP))
        self.copy_btn.setStyleSheet("""
            QToolButton#CodeBlockCopyBtn {
                background-color: transparent;
                border: none;
                border-radius: 6px;
                color: #94A3B8;
            }
            QToolButton#CodeBlockCopyBtn:hover {
                background-color: rgba(0, 240, 255, 0.14);
                color: #00F0FF;
            }
        """)
        self.copy_btn.clicked.connect(self._on_copy_clicked)
        header_layout.addWidget(self.copy_btn)
        main_layout.addWidget(header)

        # Тело кода
        self.code_browser = QTextBrowser(self)
        self.code_browser.setObjectName("CodeBlockBrowser")
        self.code_browser.setReadOnly(True)
        self.code_browser.setOpenExternalLinks(False)
        self.code_browser.setOpenLinks(False)
        self.code_browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.code_browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.code_browser.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.code_browser.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._apply_browser_font()
        main_layout.addWidget(self.code_browser)

        self.set_code(code, lang)

    def _apply_browser_font(self):
        font = QFont("Cascadia Code", self._font_size)
        font.setFamilies(["Cascadia Code", "Consolas", "JetBrains Mono", "monospace"])
        self.code_browser.setFont(font)
        if self.code_browser.document():
            self.code_browser.document().setDefaultFont(font)
        self.code_browser.setStyleSheet(f"""
            QTextBrowser#CodeBlockBrowser {{
                background-color: transparent;
                color: #E2E8F0;
                border: none;
                padding: 2px 10px 4px 10px;
                font-family: 'Cascadia Code', 'Consolas', 'JetBrains Mono', monospace;
                font-size: {self._font_size}px;
                selection-background-color: #00F0FF;
                selection-color: #000000;
            }}
            QTextBrowser#CodeBlockBrowser QScrollBar:vertical {{
                border: none;
                background: transparent;
                width: 6px;
                margin: 2px 0px;
            }}
            QTextBrowser#CodeBlockBrowser QScrollBar::handle:vertical {{
                background-color: #334155;
                min-height: 20px;
                border-radius: 3px;
            }}
            QTextBrowser#CodeBlockBrowser QScrollBar::handle:vertical:hover {{
                background-color: #00F0FF;
            }}
            QTextBrowser#CodeBlockBrowser QScrollBar::add-line:vertical,
            QTextBrowser#CodeBlockBrowser QScrollBar::sub-line:vertical {{
                height: 0px;
                background: none;
            }}
            QTextBrowser#CodeBlockBrowser QScrollBar::add-page:vertical,
            QTextBrowser#CodeBlockBrowser QScrollBar::sub-page:vertical {{
                background: none;
            }}
        """)

    def set_font_size(self, bubble_font_size: int):
        new_sz = max(10, int(bubble_font_size) - 1)
        if new_sz != self._font_size:
            self._font_size = new_sz
            self._apply_browser_font()
            self.adjust_height()

    def set_code(self, code: str, lang: Optional[str] = None):
        norm_code = (code or "").strip("\n")
        norm_lang = (lang if lang is not None else self._lang) or ""
        if norm_code == self._code and norm_lang == self._lang and self.code_browser.toPlainText():
            return
        self._code = norm_code
        self._lang = norm_lang
        self.lang_label.setText(format_code_language_label(norm_lang))
        if self._highlight:
            self.code_browser.setHtml(highlight_code_to_html(norm_code))
        else:
            escaped = html.escape(norm_code)
            self.code_browser.setHtml(
                "<div style=\"font-family:'Cascadia Code','Consolas','JetBrains Mono',monospace; "
                "line-height:1.42; color:#E2E8F0; white-space:pre-wrap; margin:0; padding:0;\">"
                f"{escaped}</div>"
            )
        self.adjust_height()

    def adjust_height(self, target_width: Optional[int] = None):
        doc = self.code_browser.document()
        if not doc:
            return
        doc.setDocumentMargin(4)
        w = target_width
        if not w or w <= 80:
            w = self.width() - 20 if self.width() > 100 else 560
        doc.setTextWidth(max(120, w))
        ideal_h = int(doc.documentLayout().documentSize().height())
        final_h = max(ideal_h + 10, 28)
        if self._max_browser_height is not None and final_h > self._max_browser_height:
            final_h = self._max_browser_height
            self.code_browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            self.code_browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if abs(self.code_browser.height() - final_h) > 2:
            self.code_browser.setFixedHeight(final_h)
        self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.adjust_height()

    def _on_copy_clicked(self):
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._code)
        try:
            self.copy_btn.setIcon(FIF.ACCEPT)
            self.copy_btn.setToolTip("Скопировано")
        except Exception:
            pass
        QTimer.singleShot(1500, self._restore_copy_icon)

    def _restore_copy_icon(self):
        if sip.isdeleted(self) or sip.isdeleted(self.copy_btn):
            return
        try:
            self.copy_btn.setIcon(FIF.COPY)
            self.copy_btn.setToolTip("Копировать код")
        except Exception:
            pass

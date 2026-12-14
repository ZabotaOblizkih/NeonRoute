"""
Help Dialog (Руководство пользователя) for NeonRoute.
Dynamically renders README.md as styled Fluent cards with collapsible <details> sections,
adaptive wallpaper palette, live search, and safe fallback when README.md is absent.
"""

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Optional, Dict, List, Tuple
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPixmap, QCursor
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QFrame,
    QScrollArea,
    QPushButton,
    QTextBrowser,
    QSizePolicy,
)
from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog
from qfluentwidgets import (
    FluentTitleBar,
    PushButton,
    SearchLineEdit,
    CaptionLabel,
    FluentIcon as FIF,
    IconWidget,
)

from config import APP_VERSION, BASE_DIR, WORKSPACE_DIR
from ui.common.palette_utils import extract_adaptive_palette


@dataclass
class ReadmeSection:
    """Представление одной карточки руководства из README.md или резервного справочника."""
    title: str
    markdown: str
    plain_text: str
    collapsible: bool = False


_RE_H2 = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_RE_DETAILS = re.compile(
    r"<details>\s*<summary>(.*?)</summary>(.*?)</details>",
    re.IGNORECASE | re.DOTALL,
)
_RE_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_RE_HTML_P_IMG = re.compile(r"<p[^>]*>\s*(?:<img[^>]*>\s*)+</p>", re.IGNORECASE | re.DOTALL)
_RE_HTML_IMG = re.compile(r"<img[^>]*>", re.IGNORECASE)
_RE_NAV_LINE = re.compile(r"^\*\*Навигация:\*\*.*$", re.MULTILINE)
_RE_HTML_TAG = re.compile(r"<[^>]+>")


def _strip_markdown_to_plain(md_text: str) -> str:
    """Извлекает чистый текст для быстрого поиска по карточкам."""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", md_text)
    text = re.sub(r"[`*_>#~|]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _clean_markdown_block(raw: str) -> str:
    """Очищает блок Markdown от неподдерживаемых в QTextBrowser медиа-тегов и пустых таблиц."""
    text = _RE_HTML_P_IMG.sub("", raw)
    text = _RE_HTML_IMG.sub("", text)
    text = _RE_NAV_LINE.sub("", text)
    text = _RE_MD_IMAGE.sub("", text)

    cleaned_lines: List[str] = []
    table_buf: List[str] = []

    def _flush_table():
        if not table_buf:
            return
        non_sep_rows = []
        for row in table_buf:
            cells = [c.strip() for c in row.strip("|").split("|")]
            if all(not c or set(c) <= set(":- ") for c in cells):
                continue
            if any(cells):
                non_sep_rows.append(row)
        # Если от таблицы осталась только шапка (<= 1 непустой строки без разделителя), не выводим её
        if len(non_sep_rows) >= 2:
            cleaned_lines.extend(table_buf)
        table_buf.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            is_sep = all(not c or set(c) <= set(":- ") for c in cells)
            if is_sep or any(cells):
                table_buf.append(line)
            continue
        _flush_table()
        cleaned_lines.append(line)
    _flush_table()

    result = "\n".join(cleaned_lines)
    result = re.sub(r"\n{3,}", "\n\n", result).strip()
    return result


def parse_readme_sections(md_text: str) -> List[ReadmeSection]:
    """
    Разбирает README.md на структурированные карточки:
    - Введение (до первого ##) -> карточка «🚀 О проекте NeonRoute»
    - Разделы ## -> отдельные карточки
    - Блоки <details><summary>...</summary>...</details> -> сворачиваемые карточки
    """
    if not md_text or not md_text.strip():
        return []

    # Убираем заголовок # NeonRoute в самом начале, так как он уже есть в шапке окна
    body = re.sub(r"^#\s+NeonRoute\s*\n+", "", md_text.lstrip(), count=1)

    sections: List[ReadmeSection] = []
    matches = list(_RE_H2.finditer(body))

    chunks: List[Tuple[str, str]] = []
    if not matches:
        chunks.append(("Руководство пользователя", body))
    else:
        intro = body[:matches[0].start()].strip()
        if intro:
            chunks.append(("О проекте NeonRoute", intro))
        for idx, m in enumerate(matches):
            title = m.group(1).strip()
            start = m.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
            chunks.append((title, body[start:end].strip()))

    for sec_title, sec_body in chunks:
        details_blocks = list(_RE_DETAILS.finditer(sec_body))
        main_part = _RE_DETAILS.sub("", sec_body)
        main_md = _clean_markdown_block(main_part)

        # Пропускаем пустые секции (например, «Скриншоты интерфейса» без текста)
        if main_md and _strip_markdown_to_plain(main_md):
            sections.append(
                ReadmeSection(
                    title=sec_title,
                    markdown=main_md,
                    plain_text=_strip_markdown_to_plain(main_md),
                    collapsible=False,
                )
            )

        for d_match in details_blocks:
            raw_summary = _RE_HTML_TAG.sub("", d_match.group(1)).strip()
            detail_md = _clean_markdown_block(d_match.group(2))
            if raw_summary and detail_md and _strip_markdown_to_plain(detail_md):
                sections.append(
                    ReadmeSection(
                        title=raw_summary,
                        markdown=detail_md,
                        plain_text=_strip_markdown_to_plain(detail_md),
                        collapsible=True,
                    )
                )

    return sections


def _get_fallback_sections() -> List[ReadmeSection]:
    """Резервный встроенный справочник на случай отсутствия или недоступности README.md."""
    raw_items = [
        (
            "Полный справочник горячих клавиш (Шорткаты)",
            "- **Ctrl + N** — создать новый диалог с выбором режима.\n"
            "- **Ctrl + F** — быстрый поиск по сообщениям диалога с навигацией (`Enter` / `Shift+Enter`).\n"
            "- **Ctrl + B** — открыть / скрыть правую панель Инспектора песочницы.\n"
            "- **Ctrl + Q** — безопасный выход из программы с выгрузкой моделей из VRAM.\n"
            "- **F5 / Ctrl + Enter** — запуск и верификация кода в песочнице.\n"
            "- **Ctrl + S** — сохранение текущего файла кода с авто-коммитом в Git.\n"
            "- **F11 / Esc** — полноэкранный режим / выход из полноэкранного режима или закрытие окон.\n"
            "- **Ctrl + = / Ctrl + +** — увеличение масштаба текста сообщений чата (`+1 pt`).\n"
            "- **Ctrl + -** — уменьшение масштаба текста сообщений чата (`-1 pt`).\n"
            "- **Ctrl + 0** — сброс шрифта чата к эталонным `13 pt`.\n"
            "- **Ctrl + Колесо мыши** — плавное интерактивное масштабирование текста.",
        ),
        (
            "Режимы работы: «Ассистент», «Ролевой чат» и «Инженер»",
            "- **«Ассистент»** — свободное общение, поиск идей, генерация текстов и арта, RAG-база знаний и микро-скиллы.\n"
            "- **«Ролевой чат»** — сюжетная сессия с компаньоном, выбор персоны протагониста, генерация сцен, лорбук и память мира.\n"
            "- **«Инженер»** — строгий режим разработки с песочницей и авто-верификацией; SD Forge мгновенно выгружает чекпоинт, освобождая VRAM под код и Vision.",
        ),
        (
            f"Песочница {WORKSPACE_DIR} и инспектор кода",
            "- **Создание и правка кода:** файлы создаются и обновляются строго внутри песочницы.\n"
            "- **Запуск скриптов:** кнопка «Запустить» на карточке задачи или `F5` в инспекторе кода.\n"
            "- **Безопасность (Path Guard):** доступ к системным папкам и чувствительным файлам заблокирован.",
        ),
        (
            "Генерация изображений и префикс !art",
            "- **Прямой рендер `!art`:** команды `!art`, `!арт`, `!img` обходят текстовую LLM и направляют задачу напрямую в SD WebUI Forge.\n"
            "- **Поддерживаемые CLI-флаги:** `--model`, `--ar`, `--size`, `--steps`, `--cfg`, `--denoise`, `--hires`, `--adetailer`, `--seed`, `--neg`.\n"
            "- **Защита VRAM:** взаимное исключение LLM и Forge через `VRAMArbiter` и адаптивный `Hires.fix`.",
        ),
        (
            "Локальные напоминания и долговременная память",
            "- **Напоминания:** «Напомни сделать бэкап через 15 минут» — перехватывается локально без вызова LLM.\n"
            "- **Векторная память (CPU RAG):** работает на CPU через ONNX Runtime (`0 МБ VRAM`), команды «Запомни: ...», «Что ты обо мне знаешь?», «Забудь ...».",
        ),
    ]
    return [
        ReadmeSection(title=t, markdown=m, plain_text=_strip_markdown_to_plain(m), collapsible=False)
        for t, m in raw_items
    ]


class _ReadmeCardWidget(QFrame):
    """Карточка раздела руководства с поддержкой сворачивания (<details>) и адаптивного Markdown."""

    def __init__(self, section: ReadmeSection, parent=None):
        super().__init__(parent)
        self.section = section
        self._expanded = not section.collapsible
        self.setProperty("class", "HelpCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setSpacing(8)

        if section.collapsible:
            self.header_btn = QPushButton(self)
            self.header_btn.setObjectName("CollapsibleHeaderBtn")
            self.header_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            self.header_btn.clicked.connect(self.toggle_expanded)
            self._update_header_text()
            layout.addWidget(self.header_btn)
        else:
            self.header_btn = None
            title_lbl = QLabel(section.title, self)
            title_lbl.setProperty("class", "CardTitle")
            title_lbl.setWordWrap(True)
            layout.addWidget(title_lbl)

        self.browser = QTextBrowser(self)
        self.browser.setObjectName("HelpCardBrowser")
        self.browser.setReadOnly(True)
        self.browser.setOpenExternalLinks(True)
        self.browser.setFrameShape(QFrame.Shape.NoFrame)
        self.browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.browser.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.browser.setMarkdown(section.markdown)
        self.browser.setVisible(self._expanded)
        layout.addWidget(self.browser)

    def _update_header_text(self) -> None:
        if self.header_btn is not None:
            arrow = "▾" if self._expanded else "▸"
            self.header_btn.setText(f"{arrow}  {self.section.title}")

    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        if self._expanded == expanded:
            return
        self._expanded = expanded
        self._update_header_text()
        self.browser.setVisible(expanded)
        if expanded:
            self.sync_height()

    def apply_document_style(self, palette: Dict[str, str]) -> None:
        accent = palette.get("accent", "#00F0FF")
        group_title = palette.get("group_title", "#38BDF8")
        self.browser.document().setDefaultStyleSheet(
            f"""
            body, p, li, td, th {{
                color: #E2E8F0;
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 13px;
                line-height: 1.5;
            }}
            h1, h2, h3, h4 {{
                color: {group_title};
                font-weight: 700;
                margin-top: 8px;
                margin-bottom: 4px;
            }}
            a {{
                color: {accent};
                text-decoration: none;
            }}
            code {{
                background-color: rgba(15, 23, 42, 0.78);
                color: #7DD3FC;
                padding: 1px 4px;
                border-radius: 4px;
                font-family: 'Cascadia Code', 'Consolas', monospace;
                font-size: 12px;
            }}
            pre {{
                background-color: rgba(15, 23, 42, 0.85);
                color: #E2E8F0;
                padding: 8px 10px;
                border-radius: 6px;
                font-family: 'Cascadia Code', 'Consolas', monospace;
                font-size: 12px;
            }}
            blockquote {{
                border-left: 3px solid {accent};
                margin-left: 4px;
                padding-left: 10px;
                color: #CBD5E1;
            }}
            """
        )
        # Re-apply markdown after stylesheet update so Qt recalculates block formats cleanly
        self.browser.setMarkdown(self.section.markdown)
        if self._expanded:
            self.sync_height()

    def sync_height(self) -> None:
        if not self._expanded:
            return
        avail_w = self.browser.viewport().width()
        if avail_w <= 20:
            avail_w = max(240, self.width() - 36)
        self.browser.document().setTextWidth(float(avail_w))
        doc_h = int(self.browser.document().size().height())
        self.browser.setFixedHeight(max(24, doc_h + 6))


class HelpDialog(IsolatedFramelessDialog):
    """
    Диалоговое окно «Руководство пользователя» NeonRoute в стиле Windows 11 Fluent Design.
    Отображает актуальный README.md в виде карточек с поиском и адаптивной палитрой.
    """

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.window = parent
        self.setWindowTitle(f"Руководство пользователя — NeonRoute (v{APP_VERSION})")
        self.resize(820, 680)
        self.setMinimumSize(640, 500)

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
            self.titleBar.closeBtn.clicked.connect(self.close)

        self.setObjectName("HelpDialog")
        self._current_palette: Dict[str, str] = {}
        self._cards: List[_ReadmeCardWidget] = []
        self._sections: List[ReadmeSection] = []
        self._loaded_readme_sig: Optional[Tuple[int, int]] = (-1, -1)

        self._setup_ui()
        self._load_sections_if_needed()
        self.update_adaptive_palette()

    def _get_readme_path(self) -> Path:
        return BASE_DIR / "README.md"

    def _resolve_pixmap(self) -> Optional[QPixmap]:
        """Ищет активные обои в иерархии родительских окон для адаптивной палитры."""
        p = self.logical_parent()
        while p:
            if hasattr(p, "background_pixmap") and p.background_pixmap:
                return p.background_pixmap
            if hasattr(p, "window") and hasattr(p.window, "background_pixmap") and p.window.background_pixmap:
                return p.window.background_pixmap
            if hasattr(p, "_bg_render_cache") and p._bg_render_cache:
                return p._bg_render_cache
            p = p.parent()
        return None

    def update_adaptive_palette(self):
        """
        Адаптирует цветовую палитру окна, карточек и кнопок под активные обои.
        """
        pixmap = self._resolve_pixmap()
        palette = extract_adaptive_palette(pixmap)
        self._current_palette = palette

        self.setStyleSheet(f"""
            HelpDialog#HelpDialog {{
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
            QWidget#HelpBodyWidget {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            #HelpDialog QWidget {{
                background-color: transparent;
                color: #CBD5E1;
            }}
            #HelpDialog QScrollArea {{
                background-color: transparent;
                border: none;
            }}
            QFrame.HelpCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QFrame.HelpCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            QLabel.CardTitle {{
                color: {palette['group_title']};
                font-size: 15px;
                font-weight: 700;
                font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
            }}
            QPushButton#CollapsibleHeaderBtn {{
                background-color: transparent;
                border: none;
                color: {palette['group_title']};
                font-size: 14px;
                font-weight: 700;
                font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
                text-align: left;
                padding: 2px 0px;
            }}
            QPushButton#CollapsibleHeaderBtn:hover {{
                color: {palette['accent']};
            }}
            QTextBrowser#HelpCardBrowser {{
                background-color: transparent;
                border: none;
                color: #E2E8F0;
            }}
            SearchLineEdit {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 6px;
                color: #F8FAFC;
                padding-left: 8px;
            }}
            SearchLineEdit:focus {{
                border-color: {palette['accent']};
            }}
            PushButton {{
                background-color: {palette['btn']};
                border: 1px solid {palette['btn_border']};
                border-radius: 6px;
                color: #F8FAFC;
                font-weight: 500;
                font-size: 13px;
                padding: 6px 26px;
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
            #HelpDialog QScrollBar:vertical {{
                background: transparent;
                width: 8px;
                margin: 0px;
            }}
            #HelpDialog QScrollBar::handle:vertical {{
                background: {palette['border']};
                min-height: 24px;
                border-radius: 4px;
            }}
            #HelpDialog QScrollBar::handle:vertical:hover {{
                background: {palette['accent']};
            }}
        """)

        for card in self._cards:
            card.apply_document_style(palette)

    def _setup_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        body_widget = QWidget(self)
        body_widget.setObjectName("HelpBodyWidget")
        body_layout = QVBoxLayout(body_widget)
        body_layout.setContentsMargins(22, 14, 22, 18)
        body_layout.setSpacing(12)

        # 1. Верхняя панель: Заголовок и поиск
        top_layout = QHBoxLayout()
        top_layout.setSpacing(12)

        header_info = QVBoxLayout()
        header_info.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        title_icon = IconWidget(FIF.LIBRARY, body_widget)
        title_icon.setFixedSize(20, 20)
        title_row.addWidget(title_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        title_lbl = QLabel(f"Руководство пользователя (v{APP_VERSION})", body_widget)
        title_lbl.setStyleSheet("font-size: 18px; font-weight: 700; color: #F8FAFC;")
        title_row.addWidget(title_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        header_info.addLayout(title_row)

        sub_lbl = CaptionLabel("Документация, быстрый старт, настройка моделей и режимы работы", body_widget)
        sub_lbl.setStyleSheet("color: #94A3B8; font-size: 12px;")
        header_info.addWidget(sub_lbl)
        top_layout.addLayout(header_info, stretch=1)

        # Быстрый поиск по руководству
        self.search_box = SearchLineEdit(body_widget)
        self.search_box.setPlaceholderText("Поиск по руководству...")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.setFixedWidth(240)
        self.search_box.textChanged.connect(self._on_search_changed)
        top_layout.addWidget(self.search_box)

        body_layout.addLayout(top_layout)

        # 2. Область прокрутки с карточками тем
        scroll = QScrollArea(body_widget)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._content_widget = QWidget()
        self._content_layout = QVBoxLayout(self._content_widget)
        self._content_layout.setContentsMargins(0, 4, 10, 4)
        self._content_layout.setSpacing(12)

        scroll.setWidget(self._content_widget)
        body_layout.addWidget(scroll, stretch=1)

        # 3. Нижняя панель действий
        btn_layout = QHBoxLayout()
        btn_layout.addStretch(1)
        self.btn_close = PushButton("Понятно", body_widget)
        self.btn_close.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_close.clicked.connect(self.accept)
        btn_layout.addWidget(self.btn_close)
        btn_layout.addStretch(1)

        body_layout.addLayout(btn_layout)

        root_layout.addWidget(self.titleBar)
        root_layout.addWidget(body_widget, 1)

    def _load_sections_if_needed(self) -> None:
        """Загружает README.md только если файл изменился (или переходит на резервный справочник)."""
        readme_path = self._get_readme_path()
        sig: Optional[Tuple[int, int]] = None
        raw_text: Optional[str] = None

        try:
            if readme_path.is_file():
                st = readme_path.stat()
                sig = (st.st_mtime_ns, st.st_size)
                if sig == self._loaded_readme_sig and self._cards:
                    return
                raw_text = readme_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            sig = None
            raw_text = None

        if sig is None and self._loaded_readme_sig is None and self._cards:
            return

        sections = parse_readme_sections(raw_text) if raw_text else []
        if not sections:
            sections = _get_fallback_sections()

        self._loaded_readme_sig = sig
        self._rebuild_cards(sections)

    def _rebuild_cards(self, sections: List[ReadmeSection]) -> None:
        for old_card in self._cards:
            self._content_layout.removeWidget(old_card)
            old_card.deleteLater()
        self._cards.clear()
        self._sections = sections

        for sec in sections:
            card = _ReadmeCardWidget(sec, self._content_widget)
            if self._current_palette:
                card.apply_document_style(self._current_palette)
            self._cards.append(card)
            self._content_layout.addWidget(card)

        if hasattr(self, "search_box") and self.search_box.text().strip():
            self._on_search_changed(self.search_box.text())

    def _sync_visible_card_heights(self) -> None:
        for card in self._cards:
            if not card.isHidden():
                card.sync_height()

    def _on_search_changed(self, text: str):
        """Фильтрует карточки по совпадению с поисковым запросом (раскрывая найденные <details>)."""
        query = text.lower().strip()
        for card in self._cards:
            sec = card.section
            if not query:
                card.show()
                if sec.collapsible:
                    card.set_expanded(False)
                else:
                    card.sync_height()
            elif query in sec.title.lower() or query in sec.plain_text.lower():
                card.show()
                if sec.collapsible:
                    card.set_expanded(True)
                else:
                    card.sync_height()
            else:
                card.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_visible_card_heights()

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "titleBar") and self.titleBar:
            if hasattr(self.titleBar, "minBtn") and self.titleBar.minBtn:
                self.titleBar.minBtn.hide()
            if hasattr(self.titleBar, "maxBtn") and self.titleBar.maxBtn:
                self.titleBar.maxBtn.hide()
            if hasattr(self.titleBar, "closeBtn") and self.titleBar.closeBtn:
                self.titleBar.closeBtn.setVisible(True)

        self._load_sections_if_needed()
        self.update_adaptive_palette()
        QTimer.singleShot(0, self._sync_visible_card_heights)

        if self.logical_parent():
            try:
                parent_geom = self.logical_parent().geometry()
                x = parent_geom.x() + (parent_geom.width() - self.width()) // 2
                y = parent_geom.y() + (parent_geom.height() - self.height()) // 2
                self.move(max(20, x), max(20, y))
            except Exception:
                pass

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
        else:
            super().keyPressEvent(event)

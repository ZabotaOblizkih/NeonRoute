"""
About Dialog for NeonRoute.
Presents project information, version, developer, community links, architecture cards,
and dynamic hardware telemetry in Windows 11 Fluent Design (FramelessDialog, FluentTitleBar).
"""

from typing import Dict, Optional

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QCursor, QDesktopServices, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog
from qfluentwidgets import (
    FluentIcon as FIF,
    FluentTitleBar,
    PushButton,
)

from config import APP_NAME, APP_VERSION
from ui.common.palette_utils import extract_adaptive_palette
from ui.common.toast_helper import toast_success

GITHUB_REPO_URL = "https://github.com/ZabotaOblizkih/NeonRoute"
FOURPDA_TOPIC_URL = "https://4pda.to/forum/index.php?showtopic=1129680#entry146037107"
HARDWARE_FALLBACK_TEXT = "Оптимизация под бюджет 8 ГБ VRAM • Mutual Exclusion"


class _ClickableLinkLabel(QLabel):
    """Кликабельная ссылка в стиле Fluent/Neon, открывающая URL через QDesktopServices."""

    def __init__(self, text: str, url: str, parent: Optional[QWidget] = None):
        super().__init__(text, parent)
        self._url = url
        self.setObjectName("LinkLabel")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setToolTip(url)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            QDesktopServices.openUrl(QUrl(self._url))
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _resolve_hardware_profile_text() -> str:
    """
    Динамически определяет текущую видеокарту и объём VRAM через LayerBudgeter
    (или utils.system_monitor) с безопасным fallback.
    """
    try:
        from services.layer_budgeter import LayerBudgeter

        prof = LayerBudgeter.detect_hardware_kv_profile() or {}
        gpu_name = str(prof.get("gpu_name") or "").strip()
        vram_mb = int(prof.get("vram_total_mb") or 0)
        if gpu_name and gpu_name != "Unknown GPU":
            if vram_mb > 0:
                vram_gb = vram_mb / 1024.0
                vram_str = f"{int(round(vram_gb))} ГБ VRAM" if abs(vram_gb - round(vram_gb)) < 0.15 else f"{vram_gb:.1f} ГБ VRAM"
                return f"{gpu_name} ({vram_str}) • Арбитраж VRAM (Mutual Exclusion)"
            return f"{gpu_name} • Арбитраж VRAM (Mutual Exclusion)"
    except Exception:
        pass

    try:
        from utils.system_monitor import _detect_windows_gpu_via_registry

        info = _detect_windows_gpu_via_registry() or {}
        gpu_name = str(info.get("gpu_name") or "").strip()
        vram_mb = int(info.get("vram_total_mb") or 0)
        if gpu_name and gpu_name != "Unknown GPU":
            if vram_mb > 0:
                return f"{gpu_name} ({vram_mb} МБ VRAM) • Арбитраж VRAM (Mutual Exclusion)"
            return f"{gpu_name} • Арбитраж VRAM (Mutual Exclusion)"
    except Exception:
        pass

    return HARDWARE_FALLBACK_TEXT


def _format_environment_summary_text(summary: Dict) -> str:
    """Форматирует словарь окружения из collect_environment_summary() для буфера обмена."""
    lines = [
        f"App Version: {summary.get('app_version', 'N/A')}",
        f"Build Hash: {summary.get('build_hash', 'N/A')}",
        f"Integrity: {summary.get('integrity', 'N/A')}",
        f"OS: {summary.get('os', 'N/A')}",
        f"Python: {summary.get('python', 'N/A')}",
        f"GPU: {summary.get('gpu', 'N/A')}",
        f"RAM: {summary.get('ram', 'N/A')}",
        f"Missing Deps: {summary.get('missing_deps', [])}",
        f"Packages: {summary.get('packages', {})}",
    ]
    return "\n".join(lines)


class AboutDialog(IsolatedFramelessDialog):
    """
    Диалоговое окно «О программе» NeonRoute в стиле Windows 11 Fluent Design.
    """

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.window = parent
        self.setWindowTitle(f"О программе — {APP_NAME}")
        self.resize(680, 660)
        self.setMinimumSize(580, 580)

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

        self.setObjectName("AboutDialog")
        self._current_palette: Dict[str, str] = {}
        self._setup_ui()
        self.update_adaptive_palette()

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
        """Адаптирует цветовую палитру окна, карточек и кнопок под активные обои (NEON_THEME_QSS)."""
        pixmap = self._resolve_pixmap()
        palette = extract_adaptive_palette(pixmap)
        self._current_palette = palette

        self.setStyleSheet(f"""
            AboutDialog#AboutDialog {{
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
            QWidget#AboutBodyWidget {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            #AboutDialog QWidget {{
                background-color: transparent;
                color: #CBD5E1;
            }}
            QFrame#CardFrame {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 12px;
            }}
            QFrame#BadgeFrame {{
                background-color: {palette['terminal_bg']};
                border: 1px solid {palette['terminal_border']};
                border-radius: 8px;
            }}
            QLabel#AppTitleLabel {{
                color: {palette['accent']};
                font-size: 22px;
                font-weight: 700;
                font-family: 'Segoe UI', -apple-system, sans-serif;
            }}
            QLabel#SubtitleLabel {{
                color: #94A3B8;
                font-size: 13px;
            }}
            QLabel#SectionHeader {{
                color: {palette['group_title']};
                font-weight: 600;
                font-size: 11px;
                text-transform: uppercase;
                letter-spacing: 0.6px;
            }}
            QLabel#CardBodyLabel {{
                color: #E2E8F0;
                font-size: 12px;
                line-height: 1.4;
            }}
            QLabel#CodeLabel {{
                color: #CBD5E1;
                font-family: 'Consolas', 'Cascadia Code', 'Courier New', monospace;
                font-size: 12px;
            }}
            QLabel#HwLabel {{
                color: #38BDF8;
                font-family: 'Consolas', 'Cascadia Code', 'Courier New', monospace;
                font-size: 12px;
            }}
            QLabel#LinkLabel {{
                color: #38BDF8;
                font-weight: 600;
                font-size: 13px;
            }}
            QLabel#LinkLabel:hover {{
                color: #7DD3FC;
                text-decoration: underline;
            }}
            PushButton {{
                background-color: {palette['btn']};
                border: 1px solid {palette['btn_border']};
                border-radius: 6px;
                color: #F8FAFC;
                font-weight: 500;
                font-size: 13px;
                padding: 6px 16px;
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
        """)

    def _create_badge_card(self, parent: QWidget, title: str, text: str, body_object_name: str) -> QLabel:
        badge = QFrame(parent)
        badge.setObjectName("BadgeFrame")
        badge_layout = QVBoxLayout(badge)
        badge_layout.setSpacing(4)
        badge_layout.setContentsMargins(10, 8, 10, 8)

        hdr = QLabel(title, badge)
        hdr.setObjectName("SectionHeader")
        val = QLabel(text, badge)
        val.setObjectName(body_object_name)
        val.setWordWrap(True)

        badge_layout.addWidget(hdr)
        badge_layout.addWidget(val)
        parent.layout().addWidget(badge)
        return val

    def _setup_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        body_widget = QWidget(self)
        body_widget.setObjectName("AboutBodyWidget")
        body_layout = QVBoxLayout(body_widget)
        body_layout.setContentsMargins(24, 14, 24, 18)
        body_layout.setSpacing(12)

        # Заголовок и подзаголовок
        header_layout = QVBoxLayout()
        header_layout.setSpacing(6)

        self.title_lbl = QLabel(f"{APP_NAME} v{APP_VERSION}", body_widget)
        self.title_lbl.setObjectName("AppTitleLabel")
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        header_layout.addWidget(self.title_lbl)

        self.sub_lbl = QLabel(
            "Локальный мультимодальный ИИ-оркестратор • LLM, Diffusion, RAG и Voice",
            body_widget,
        )
        self.sub_lbl.setObjectName("SubtitleLabel")
        self.sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sub_lbl.setWordWrap(True)
        self.sub_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.sub_lbl.setMinimumHeight(24)
        header_layout.addWidget(self.sub_lbl)

        body_layout.addLayout(header_layout)

        # Основная карточка
        card = QFrame(body_widget)
        card.setObjectName("CardFrame")
        card_layout = QVBoxLayout(card)
        card_layout.setSpacing(10)
        card_layout.setContentsMargins(14, 14, 14, 14)

        # Разработчик
        dev_row = QHBoxLayout()
        dev_title = QLabel("Разработчик:", card)
        dev_title.setStyleSheet("font-weight: 600; color: #CBD5E1; min-width: 170px;")
        self.dev_link = _ClickableLinkLabel("ZabotaOblizkih", GITHUB_REPO_URL, card)
        dev_row.addWidget(dev_title)
        dev_row.addWidget(self.dev_link, stretch=1)
        card_layout.addLayout(dev_row)

        # Сообщество и поддержка
        comm_row = QHBoxLayout()
        comm_title = QLabel("Сообщество и поддержка:", card)
        comm_title.setStyleSheet("font-weight: 600; color: #CBD5E1; min-width: 170px;")
        self.community_link = _ClickableLinkLabel("Тема проекта на 4PDA", FOURPDA_TOPIC_URL, card)
        comm_row.addWidget(comm_title)
        comm_row.addWidget(self.community_link, stretch=1)
        card_layout.addLayout(comm_row)

        # Партнер разработки
        partner_row = QHBoxLayout()
        partner_title = QLabel("Партнер разработки:", card)
        partner_title.setStyleSheet("font-weight: 600; color: #CBD5E1; min-width: 170px;")
        self.partner_val = QLabel("Разработано совместно с Google Antigravity (Gemini, Hydrogen)", card)
        self.partner_val.setStyleSheet("color: #F8FAFC;")
        self.partner_val.setWordWrap(True)
        partner_row.addWidget(partner_title)
        partner_row.addWidget(self.partner_val, stretch=1)
        card_layout.addLayout(partner_row)

        # Карточка 1: АРХИТЕКТУРА И ДВИЖКИ
        self.arch_val = self._create_badge_card(
            card,
            "АРХИТЕКТУРА И ДВИЖКИ",
            "• Режимы: Ассистент «Элария» • Ролевой чат (Tavern/Chub) • Субагент «Инженер» (TDD)\n"
            "• Инференс: llama-server (GGUF) • SD WebUI Forge (FP8 / ADetailer) • F5-TTS\n"
            "• Память: Гибридный CPU-RAG (FastEmbed ONNX + BM25) • SQLite WAL + LanceDB",
            "CardBodyLabel",
        )

        # Карточка 2: ТЕХНОЛОГИЧЕСКИЙ СТЕК
        self.stack_val = self._create_badge_card(
            card,
            "ТЕХНОЛОГИЧЕСКИЙ СТЕК",
            "Python 3.10+ • PyQt6 & QFluentWidgets • FastAPI (Mobile BFF) • Win32 Job Objects",
            "CodeLabel",
        )

        # Карточка 3: АППАРАТНЫЙ ПРОФИЛЬ И АРБИТРАЖ VRAM
        self.hw_val = self._create_badge_card(
            card,
            "АППАРАТНЫЙ ПРОФИЛЬ И АРБИТРАЖ VRAM",
            _resolve_hardware_profile_text(),
            "HwLabel",
        )

        body_layout.addWidget(card)
        body_layout.addStretch(1)

        # Нижняя панель кнопок
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)
        btn_layout.addStretch(1)

        self.btn_copy_sysinfo = PushButton(FIF.COPY, "Скопировать инфо о системе", body_widget)
        self.btn_copy_sysinfo.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_copy_sysinfo.clicked.connect(self._on_copy_sysinfo_clicked)
        btn_layout.addWidget(self.btn_copy_sysinfo)

        self.btn_close = PushButton("Закрыть", body_widget)
        self.btn_close.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_close.clicked.connect(self.accept)
        btn_layout.addWidget(self.btn_close)

        btn_layout.addStretch(1)
        body_layout.addLayout(btn_layout)

        root_layout.addWidget(self.titleBar)
        root_layout.addWidget(body_widget, 1)

    def _on_copy_sysinfo_clicked(self) -> None:
        """Собирает срез окружения и копирует его в буфер обмена с toast_success."""
        try:
            from services.bug_report_service import collect_environment_summary

            summary = collect_environment_summary()
            text = _format_environment_summary_text(summary)
        except Exception as e:
            text = f"App Version: {APP_VERSION}\nError collecting summary: {e}"

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        toast_success(
            self,
            "Скопировано",
            "Информация о системе скопирована в буфер обмена.",
        )

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "titleBar") and self.titleBar:
            if hasattr(self.titleBar, "minBtn") and self.titleBar.minBtn:
                self.titleBar.minBtn.hide()
            if hasattr(self.titleBar, "maxBtn") and self.titleBar.maxBtn:
                self.titleBar.maxBtn.hide()
            if hasattr(self.titleBar, "closeBtn") and self.titleBar.closeBtn:
                self.titleBar.closeBtn.setVisible(True)

        self.update_adaptive_palette()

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

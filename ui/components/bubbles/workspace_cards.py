"""
Interactive file cards, console output spoilers, and generation info accordions.
"""

import os
import subprocess
import logging
from pathlib import Path
from typing import Optional, Callable, Dict, Any

from config import WORKSPACE_DIR
from PyQt6.QtCore import Qt, pyqtSignal, QTimer, QSize
from PyQt6.QtGui import QColor, QCursor
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QApplication, QSizePolicy
)
from qfluentwidgets import (
    FluentIcon as FIF,
    IconWidget,
    SimpleCardWidget,
    SmoothScrollDelegate,
    TransparentPushButton,
    isDarkTheme,
)
from ui.components.code_block_widget import CodeBlockWidget
from ui.common.elided_label import ElidedCaptionLabel
from ui.common.tool_icons import get_tool_qicon

def _get_selectable_text_browser():
    from ui.components.chat_bubble import SelectableTextBrowser
    return SelectableTextBrowser

logger = logging.getLogger("NeonRoute.WorkspaceCards")

CONSOLE_DISPLAY_MAX_LINES = 200
CONSOLE_DISPLAY_MAX_CHARS = 20_000


class WorkspaceFileCardWidget(QFrame):
    run_script_requested = pyqtSignal(str)

    def __init__(self, file_path: Path | str, on_run: Optional[Callable] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.file_path = Path(file_path)
        self.on_run = on_run
        if on_run:
            self.run_script_requested.connect(on_run)
        self._init_ui()

    def _init_ui(self):
        self.setObjectName("WorkspaceFileCard")
        self.setStyleSheet("""
            QFrame#WorkspaceFileCard {
                background-color: rgba(15, 23, 42, 0.85);
                border: 1px solid rgba(0, 240, 255, 0.35);
                border-radius: 8px;
                padding: 6px 10px;
                margin-top: 4px;
                margin-bottom: 4px;
            }
            QFrame#WorkspaceFileCard:hover {
                border-color: #00F0FF;
            }
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(10)

        icon_lbl = QLabel(self)
        is_py = self.file_path.suffix.lower() == ".py"
        icon_lbl.setText("🐍" if is_py else "📄")
        icon_lbl.setStyleSheet("font-size: 20px; background: transparent; border: none;")
        layout.addWidget(icon_lbl)

        info_layout = QVBoxLayout()
        info_layout.setContentsMargins(0, 0, 0, 0)
        info_layout.setSpacing(2)

        name_lbl = QLabel(self.file_path.name, self)
        name_lbl.setStyleSheet("color: #00F0FF; font-weight: bold; font-size: 12px; background: transparent; border: none;")
        info_layout.addWidget(name_lbl)

        try:
            rel_path = self.file_path.relative_to(WORKSPACE_DIR)
            display_path = f"workspace / {rel_path}"
        except Exception:
            display_path = str(self.file_path)
            if len(display_path) > 40:
                display_path = "..." + display_path[-37:]

        path_lbl = QLabel(display_path, self)
        path_lbl.setStyleSheet("color: #94A3B8; font-size: 11px; background: transparent; border: none;")
        path_lbl.setToolTip(str(self.file_path))
        info_layout.addWidget(path_lbl)

        layout.addLayout(info_layout, stretch=1)

        btn_open = QPushButton("📂 В проводник", self)
        btn_open.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        btn_open.setStyleSheet("""
            QPushButton {
                background-color: rgba(30, 41, 59, 0.8);
                color: #E2E8F0;
                border: 1px solid rgba(148, 163, 184, 0.3);
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 11px;
            }
            QPushButton:hover {
                border-color: #00F0FF;
                color: #00F0FF;
            }
        """)
        btn_open.clicked.connect(self._open_in_explorer)
        layout.addWidget(btn_open)

        if not is_py:
            btn_view = QPushButton("📄 Открыть", self)
            btn_view.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            btn_view.setStyleSheet("""
                QPushButton {
                    background-color: rgba(6, 78, 59, 0.7);
                    color: #34D399;
                    border: 1px solid #10B981;
                    border-radius: 4px;
                    padding: 4px 8px;
                    font-size: 11px;
                    font-weight: bold;
                }
                QPushButton:hover {
                    background-color: #10B981;
                    color: #022C22;
                }
            """)
            btn_view.clicked.connect(lambda: os.startfile(str(self.file_path.resolve())))
            layout.addWidget(btn_view)

        if is_py:
            self.btn_run = QPushButton("▶ Запустить", self)
            self.btn_run.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            self.btn_run.setStyleSheet("""
                QPushButton {
                    background-color: rgba(6, 78, 59, 0.7);
                    color: #34D399;
                    border: 1px solid #10B981;
                    border-radius: 4px;
                    padding: 4px 8px;
                    font-size: 11px;
                    font-weight: bold;
                }
                QPushButton:hover {
                    background-color: #10B981;
                    color: #022C22;
                }
            """)
            try:
                self.btn_run.clicked.disconnect()
            except Exception:
                pass
            self.btn_run.clicked.connect(lambda: self.run_script_requested.emit(str(self.file_path)))
            layout.addWidget(self.btn_run)

    def _open_in_explorer(self):
        try:
            if self.file_path.exists():
                subprocess.Popen(f'explorer.exe /select,"{self.file_path.resolve()}"')
            else:
                parent_dir = self.file_path.parent
                if parent_dir.exists():
                    subprocess.Popen(f'explorer.exe "{parent_dir.resolve()}"')
        except Exception as e:
            logger.error(f"Failed to open explorer for {self.file_path}: {e}")


class ConsoleOutputSpoilerWidget(SimpleCardWidget):
    def __init__(
        self,
        title: str = "Консоль вывода",
        output: str = "",
        is_error: bool = False,
        return_code: int = 0,
        parent: Optional[QWidget] = None
    ):
        super().__init__(parent)
        self.title = title
        self.output = output.strip() if output else "(нет вывода)"
        self.full_output = self.output
        self.is_error = is_error or (return_code != 0)
        self.return_code = return_code
        self.is_expanded = True
        self._showing_full = False
        self.preview_output, self.is_truncated = self._build_display_text(self.output)
        self._displayed_text = self.preview_output
        self.setBorderRadius(6)
        self._init_ui()

    def _init_ui(self):
        self.setObjectName("ConsoleSpoilerFrame")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(6)

        self.toggle_btn = TransparentPushButton(self)
        self.toggle_btn.setText(self.title)
        self.toggle_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._update_header_text()
        self.toggle_btn.clicked.connect(self._toggle_collapse)
        header_layout.addWidget(self.toggle_btn)

        self.status_icon = IconWidget(FIF.INFO, self)
        self.status_icon.setFixedSize(14, 14)
        header_layout.addWidget(self.status_icon)

        self.status_lbl = ElidedCaptionLabel("", self)
        self.status_lbl.setTextColor(QColor(95, 95, 95), QColor(165, 165, 165))
        header_layout.addWidget(self.status_lbl)
        header_layout.addStretch(1)
        layout.addLayout(header_layout)
        self._update_header_text()

        self.controls_widget = QWidget(self)
        controls_layout = QHBoxLayout(self.controls_widget)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(6)
        self.full_output_btn = TransparentPushButton(self.controls_widget)
        self.full_output_btn.setText("Показать полностью")
        self.full_output_btn.setIcon(get_tool_qicon("VIEW", alpha=160))
        self.full_output_btn.setIconSize(QSize(14, 14))
        self.copy_full_btn = TransparentPushButton(self.controls_widget)
        self.copy_full_btn.setText("Копировать полный вывод")
        self.copy_full_btn.setIcon(get_tool_qicon("COPY", alpha=160))
        self.copy_full_btn.setIconSize(QSize(14, 14))
        for button in (self.full_output_btn, self.copy_full_btn):
            button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.full_output_btn.clicked.connect(self._toggle_full_output)
        self.copy_full_btn.clicked.connect(self._copy_full_output)
        controls_layout.addWidget(self.full_output_btn)
        controls_layout.addWidget(self.copy_full_btn)
        controls_layout.addStretch(1)
        self.controls_widget.setVisible(self.is_truncated and self.is_expanded)
        layout.addWidget(self.controls_widget)

        browser_cls = _get_selectable_text_browser()
        self.console_browser = browser_cls(self)
        self.console_browser.setReadOnly(True)
        self.console_browser.setOpenExternalLinks(False)
        self.console_browser.setPlainText(self._displayed_text)
        dark = isDarkTheme()
        console_bg = "#111111" if dark else "#FAFAFA"
        console_fg = (
            "#FFD0D0" if self.is_error else "#E6E6E6"
        ) if dark else (
            "#7A1F1F" if self.is_error else "#202020"
        )
        console_border = (
            "#573333" if self.is_error else "#333333"
        ) if dark else (
            "#D6B4B4" if self.is_error else "#D2D2D2"
        )
        self.console_browser.setStyleSheet("""
            QTextBrowser {
                background-color: %s;
                color: %s;
                font-family: Consolas, 'Courier New', monospace;
                font-size: 11px;
                line-height: 1.4;
                border: 1px solid %s;
                border-radius: 4px;
                padding: 6px;
            }
        """ % (console_bg, console_fg, console_border))

        line_count = max(len(self._displayed_text.splitlines()), 1)
        target_height = min(max(line_count * 18 + 16, 40), 220)
        self.console_browser.setFixedHeight(target_height)

        layout.addWidget(self.console_browser)
        self.console_browser.setVisible(self.is_expanded)

    def _update_header_text(self):
        self.toggle_btn.setIcon(
            get_tool_qicon(
                "CHEVRON_DOWN_MED" if self.is_expanded else "CHEVRON_RIGHT",
                alpha=170,
            )
        )
        self.toggle_btn.setText(self.title)
        status_text = (
            f"Ошибка (код {self.return_code})"
            if self.is_error
            else f"Код: {self.return_code}"
        )
        if hasattr(self, "status_lbl"):
            self.status_lbl.setText(status_text)
        if hasattr(self, "status_icon"):
            self.status_icon.setIcon(
                get_tool_qicon(
                    "CANCEL" if self.is_error else "ACCEPT",
                    alpha=170,
                )
            )

    def _toggle_collapse(self):
        self.is_expanded = not self.is_expanded
        self.console_browser.setVisible(self.is_expanded)
        self.controls_widget.setVisible(self.is_truncated and self.is_expanded)
        self._update_header_text()

    @staticmethod
    def _build_display_text(text: str):
        if (
            len(text) <= CONSOLE_DISPLAY_MAX_CHARS
            and len(text.splitlines()) <= CONSOLE_DISPLAY_MAX_LINES
        ):
            return text, False

        lines = text.splitlines()
        preview_lines = []
        used_chars = 0
        for line in lines[:CONSOLE_DISPLAY_MAX_LINES]:
            addition = len(line) + (1 if preview_lines else 0)
            if used_chars + addition > CONSOLE_DISPLAY_MAX_CHARS:
                remaining = CONSOLE_DISPLAY_MAX_CHARS - used_chars
                if remaining > 1:
                    preview_lines.append(line[: max(0, remaining - 1)] + "…")
                break
            preview_lines.append(line)
            used_chars += addition

        preview = "\n".join(preview_lines)
        note = (
            f"\n\n… Вывод усечён: показано {len(preview_lines)} из {len(lines)} строк, "
            f"{len(preview)} из {len(text)} символов. Полный текст сохранён — "
            "используйте «Показать полностью» или «Копировать полный вывод»."
        )
        return preview + note, True

    def _apply_displayed_text(self):
        if not hasattr(self, "console_browser"):
            return
        self._displayed_text = self.output if self._showing_full else self.preview_output
        self.console_browser.setPlainText(self._displayed_text)
        line_count = max(len(self._displayed_text.splitlines()), 1)
        target_height = min(max(line_count * 18 + 16, 40), 220)
        self.console_browser.setFixedHeight(target_height)

    def _toggle_full_output(self):
        self._showing_full = not self._showing_full
        if hasattr(self, "full_output_btn"):
            self.full_output_btn.setText(
                "Свернуть до предпросмотра"
                if self._showing_full
                else "Показать полностью"
            )
        self._apply_displayed_text()

    def _copy_full_output(self):
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.output)
        if hasattr(self, "copy_full_btn"):
            self.copy_full_btn.setText("Скопировано")

    def set_output(
        self,
        output: str,
        *,
        title: Optional[str] = None,
        is_error: Optional[bool] = None,
        return_code: Optional[int] = None,
    ) -> None:
        if title is not None:
            self.title = title
        if return_code is not None:
            self.return_code = int(return_code)
        if is_error is not None or return_code is not None:
            self.is_error = bool(is_error) or self.return_code != 0
        self.output = output.strip() if output else "(нет вывода)"
        self.full_output = self.output
        self.preview_output, self.is_truncated = self._build_display_text(self.output)
        self._showing_full = False
        if hasattr(self, "full_output_btn"):
            self.full_output_btn.setText("Показать полностью")
        if hasattr(self, "copy_full_btn"):
            self.copy_full_btn.setText("Копировать полный вывод")
        if hasattr(self, "controls_widget"):
            self.controls_widget.setVisible(self.is_truncated and self.is_expanded)
        if hasattr(self, "console_browser"):
            self._apply_displayed_text()
        self._update_header_text()


class GenerationInfoAccordionWidget(QWidget):
    toggled = pyqtSignal(bool)

    def __init__(self, params: dict, max_width: Optional[int] = None, parent=None):
        super().__init__(parent)
        self.params = params or {}
        self.max_width = max_width
        self.is_expanded = False
        self._setup_ui()

    def _setup_ui(self):
        self.setStyleSheet("background: transparent; border: none;")
        self.setMinimumWidth(320)
        if self.max_width:
            self.setMaximumWidth(self.max_width)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(4)
        layout.setAlignment(Qt.AlignmentFlag.AlignLeft)

        self.toggle_btn = QPushButton("Инфо генерации ▸", self)
        self.toggle_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.toggle_btn.setStyleSheet("""
            QPushButton {
                background-color: rgba(18, 24, 38, 0.72);
                color: #CBD5E1;
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 10px;
                padding: 5px 12px;
                font-size: 11px;
                font-weight: 600;
                text-align: left;
            }
            QPushButton:hover {
                background-color: rgba(56, 189, 248, 0.14);
                color: #00F0FF;
                border-color: rgba(0, 240, 255, 0.35);
            }
        """)
        self.toggle_btn.clicked.connect(self._toggle_collapse)
        layout.addWidget(self.toggle_btn)

        self.content_frame = QFrame(self)
        self.content_frame.setObjectName("GenInfoContent")
        self.content_frame.setStyleSheet("""
            QFrame#GenInfoContent {
                background-color: #0B0F17;
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 12px;
                padding: 6px;
            }
            QLabel {
                color: #94A3B8;
                font-size: 11px;
                background: transparent;
                border: none;
            }
        """)
        cf_layout = QVBoxLayout(self.content_frame)
        cf_layout.setContentsMargins(10, 8, 10, 10)
        cf_layout.setSpacing(6)

        ckpt = self.params.get("checkpoint", "SD Forge")
        seed = self.params.get("seed", -1)
        is_cloud = bool(self.params.get("is_cloud")) or str(ckpt or "").startswith("cloud::")
        if is_cloud:
            sampler = self.params.get("sampler_name") or ""
            steps = self.params.get("steps")
            denoise = self.params.get("denoising_strength")
            cfg = self.params.get("cfg_scale")
        else:
            sampler = self.params.get("sampler_name", "DPM++ 2M")
            steps = self.params.get("steps", 28)
            denoise = self.params.get("denoising_strength", 0.35)
            cfg = None
        prompt = (self.params.get("positive_prompt") or "").strip()

        lbl_ckpt = QLabel(f"<span style='color:#94A3B8;'>Модель:</span> <b style='color:#38BDF8;'>{ckpt}</b>", self.content_frame)
        lbl_ckpt.setWordWrap(True)
        cf_layout.addWidget(lbl_ckpt)

        if not is_cloud or (seed is not None and str(seed) != "-1"):
            lbl_seed = QLabel(f"<span style='color:#94A3B8;'>Сид:</span> <span style='color:#E2E8F0;'>{seed}</span>", self.content_frame)
            lbl_seed.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            cf_layout.addWidget(lbl_seed)

        if is_cloud:
            cloud_parts = []
            if sampler:
                cloud_parts.append(str(sampler))
            if steps is not None and int(steps) > 0:
                cloud_parts.append(f"{int(steps)} steps")
            if cfg is not None and float(cfg) > 0:
                cloud_parts.append(f"CFG {cfg}")
            if denoise is not None and float(denoise) > 0:
                cloud_parts.append(f"Denoise {denoise}")
            if cloud_parts:
                lbl_settings = QLabel(
                    f"<span style='color:#94A3B8;'>Параметры:</span> "
                    f"<span style='color:#E2E8F0;'>{' • '.join(cloud_parts)}</span>",
                    self.content_frame
                )
                lbl_settings.setWordWrap(True)
                cf_layout.addWidget(lbl_settings)
        else:
            lbl_settings = QLabel(
                f"<span style='color:#94A3B8;'>Сэмплер:</span> "
                f"<span style='color:#E2E8F0;'>{sampler} • {steps} steps • Denoise {denoise}</span>",
                self.content_frame
            )
            lbl_settings.setWordWrap(True)
            cf_layout.addWidget(lbl_settings)

        if prompt:
            self.prompt_card = CodeBlockWidget(
                code=prompt,
                lang="Prompt",
                font_size=12,
                parent=self.content_frame,
                highlight=False,
                max_browser_height=96,
            )
            self.prompt_browser = self.prompt_card.code_browser
            cf_layout.addWidget(self.prompt_card)

        neg_prompt = (self.params.get("negative_prompt") or "").strip()
        if neg_prompt:
            self.neg_card = CodeBlockWidget(
                code=neg_prompt,
                lang="Negative Prompt",
                font_size=12,
                parent=self.content_frame,
                highlight=False,
                max_browser_height=76,
            )
            self.neg_browser = self.neg_card.code_browser
            cf_layout.addWidget(self.neg_card)

        layout.addWidget(self.content_frame)
        self.content_frame.setVisible(False)

    def _toggle_collapse(self):
        self.is_expanded = not self.is_expanded
        self.content_frame.setVisible(self.is_expanded)
        if self.is_expanded:
            target_w = max(280, self.width() - 40)
            if hasattr(self, "prompt_card") and self.prompt_card:
                self.prompt_card.adjust_height(target_w)
            if hasattr(self, "neg_card") and self.neg_card:
                self.neg_card.adjust_height(target_w)
        arrow = "▾" if self.is_expanded else "▸"
        self.toggle_btn.setText(f"Инфо генерации {arrow}")
        self.updateGeometry()
        self.toggled.emit(self.is_expanded)

    def update_adaptive_palette(self, palette: dict):
        if not palette:
            return
        card_bg = palette.get("card", "#1E293B")
        card_hover = palette.get("card_hover", "#334155")
        accent = palette.get("accent", "#00F0FF")
        card_border = palette.get("card_border", "#334155")
        text_sec = palette.get("text_secondary", "#94A3B8")
        term_bg = palette.get("terminal_bg", "#0B0F17")

        self.toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {card_bg};
                color: {accent};
                border: 1px solid {card_border};
                border-radius: 10px;
                padding: 5px 12px;
                font-size: 11px;
                font-weight: 600;
                text-align: left;
            }}
            QPushButton:hover {{
                background-color: {card_hover};
                border-color: {accent};
            }}
        """)
        self.content_frame.setStyleSheet(f"""
            QFrame#GenInfoContent {{
                background-color: {term_bg};
                border: 1px solid {card_border};
                border-radius: 12px;
                padding: 6px;
            }}
            QLabel {{
                color: {text_sec};
                font-size: 11px;
                background: transparent;
                border: none;
            }}
        """)

    def _copy_prompt(self):
        if hasattr(self, "prompt_card") and self.prompt_card:
            self.prompt_card._on_copy_clicked()

    def _copy_negative_prompt(self):
        if hasattr(self, "neg_card") and self.neg_card:
            self.neg_card._on_copy_clicked()

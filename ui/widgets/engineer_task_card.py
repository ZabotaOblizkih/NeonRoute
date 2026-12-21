"""
Engineer Task Card Widget for NeonRoute.
Monolithic Agent Activity Stream (Cursor Composer / Devin style canvas) for autonomous Engineering Mode.
Features:
- Fluent UI task canvas with a theme-aware card surface
- Russian, emoji-free phase labels and tool-step badges
- FluentIcon-based step/status/action icons with plain-text elided labels
- Collapsible architecture spoiler with QPropertyAnimation & QEasingCurve
- Strict Qt Use-After-Free guard (sip.isdeleted checks) and cross-session race condition safety
"""

import re
import html
import time
import uuid
import logging
from pathlib import Path
from dataclasses import replace
from typing import Optional, List, Dict, Any, Callable

try:
    from PyQt6 import sip
except ImportError:
    import sip

from PyQt6.QtCore import (
    Qt, pyqtSignal, QSize, QTimer,
    QPropertyAnimation, QEasingCurve
)
from PyQt6.QtGui import (
    QColor, QCursor
)
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout,
    QSizePolicy, QApplication
)
from qfluentwidgets import (
    SimpleCardWidget,
    TransparentToolButton,
    TransparentPushButton,
    PillPushButton,
    IconWidget,
    IndeterminateProgressBar,
    FluentIcon as FIF,
    isDarkTheme,
    ToolTipFilter,
    ToolTipPosition
)

from services.tool_presentation import (
    ToolStepView,
    get_status_icon_key,
    get_status_label,
    normalize_tool_status,
    resolve_legacy_step_view,
    resolve_tool_view,
)
from ui.components.chat_bubble import (
    SelectableTextBrowser,
    ConsoleOutputSpoilerWidget
)
from ui.components.thought_spoiler_widget import ThoughtSpoilerWidget
from ui.common.elided_label import ElidedCaptionLabel, ElidedStrongBodyLabel
from ui.common.tool_icons import get_tool_qicon

logger = logging.getLogger("NeonRoute.EngineerTaskCard")


class EngineerGlassCard(SimpleCardWidget):
    """
    Theme-aware Fluent card hosting the monolithic task canvas.

    Background, border and hover behavior are delegated to SimpleCardWidget so
    the Engineer surface follows the active light/dark theme without a local
    cyan stylesheet.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("EngineerGlassCard")
        self.setBorderRadius(10)


class CompactWorkspaceFileBadge(SimpleCardWidget):
    """Fluent step row driven exclusively by a ToolStepView."""

    def __init__(
        self,
        view: ToolStepView,
        on_run: Optional[Callable] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.on_run = on_run
        self.view = view
        self.status = normalize_tool_status(view.status)
        self.tool_name = view.tool_name
        self.line_number = view.line_number
        initial_path = view.inspect_path or view.file_path
        self.file_path = Path(initial_path) if initial_path else None
        self.affected_paths = [self.file_path] if self.file_path else []
        self.action_text = view.label
        self.setObjectName("CompactWorkspaceFileBadge")
        self.setBorderRadius(6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._init_ui()
        self.set_view(view)

    def _init_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 5)
        layout.setSpacing(8)

        self.status_icon = IconWidget(FIF.INFO, self)
        self.status_icon.setFixedSize(QSize(14, 14))
        layout.addWidget(self.status_icon)

        self.tool_icon = IconWidget(FIF.DEVELOPER_TOOLS, self)
        self.tool_icon.setFixedSize(QSize(16, 16))
        layout.addWidget(self.tool_icon)

        self.name_lbl = ElidedStrongBodyLabel("", self)
        self.name_lbl.pixelFontSize = 13
        self.name_lbl.setTextColor(QColor(36, 36, 36), QColor(242, 242, 242))
        self.title_lbl = self.name_lbl
        layout.addWidget(self.name_lbl, stretch=1)

        self.btn_inspect = TransparentPushButton(self)
        self.btn_inspect.setText("В инспектор")
        self.btn_inspect.setIcon(get_tool_qicon("VIEW", alpha=170))
        self.btn_inspect.setIconSize(QSize(14, 14))
        self.btn_inspect.setFixedHeight(24)
        self.btn_inspect.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_inspect.clicked.connect(self._on_inspect_clicked)
        layout.addWidget(self.btn_inspect)
        self._refresh_inspect_button()

    def _apply_status(self) -> None:
        canonical = normalize_tool_status(self.view.status)
        self.status = canonical
        self.status_icon.setIcon(
            get_tool_qicon(get_status_icon_key(canonical), alpha=175)
        )
        self.status_icon.setToolTip(get_status_label(canonical))

    def set_view(self, view: ToolStepView) -> None:
        self.view = view
        self.tool_name = view.tool_name
        self.line_number = view.line_number
        current_path = view.inspect_path or view.file_path
        self.file_path = Path(current_path) if current_path else None
        self.affected_paths = [self.file_path] if self.file_path else []
        self.action_text = view.label
        self.name_lbl.setText(view.label)
        self.name_lbl.setToolTip(view.tooltip)
        self.tool_icon.setIcon(get_tool_qicon(view.icon_key, alpha=160))
        self.tool_icon.setToolTip(view.title)
        self.setToolTip(view.tooltip)
        self._apply_status()
        self._refresh_inspect_button()

    def set_status(self, status: str):
        canonical = normalize_tool_status(status)
        view = replace(
            self.view,
            status=canonical,
            status_label=get_status_label(canonical),
            show_inspector=(
                self.view.show_inspector if canonical == "completed" else False
            ),
        )
        self.set_view(view)

    def _refresh_inspect_button(self) -> None:
        available = bool(self.view.show_inspector and self.view.inspect_path)
        self.btn_inspect.setEnabled(available)
        self.btn_inspect.setVisible(available)
        if available:
            tooltip = str(self.view.inspect_path)
            if self.line_number:
                tooltip += f" · строка {self.line_number}"
            self.btn_inspect.setToolTip(tooltip)
        else:
            self.btn_inspect.setToolTip("Нет файла для инспектора")

    def _on_inspect_clicked(self):
        if sip.isdeleted(self):
            return
        if not (self.view.show_inspector and self.view.inspect_path):
            return
        target = Path(self.view.inspect_path)
        win = self.window()
        inspector = getattr(win, "workspace_inspector", None)
        if not inspector:
            return
        inspector.setVisible(True)
        if hasattr(inspector, "open_file"):
            try:
                if self.view.line_number and self.view.line_number > 0:
                    try:
                        inspector.open_file(target, line=self.view.line_number)
                    except TypeError:
                        inspector.open_file(target)
                else:
                    inspector.open_file(target)
            except Exception:
                pass
        elif hasattr(inspector, "refresh_files"):
            inspector.refresh_files()




class DeliverableFilesWidget(SimpleCardWidget):
    """Компактная строка файлов результата с Fluent-иконками и переходом в инспектор."""

    MAX_VISIBLE_BUTTONS = 4

    def __init__(
        self,
        paths: Optional[List[Path | str]] = None,
        *,
        title: str = "Файлы результата",
        label: Optional[str] = None,
        descriptions: Optional[List[str]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.paths: List[Path] = []
        seen = set()
        for raw_path in paths or []:
            if raw_path is None:
                continue
            try:
                path = Path(raw_path)
            except (TypeError, ValueError, OSError):
                continue
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            self.paths.append(path)
        self.label = str(label or "")
        self.descriptions = [
            str(item) if isinstance(item, str) else ""
            for item in (descriptions or [])
        ]
        self.title = str(title or "Файлы результата")
        self.file_buttons: List[TransparentPushButton] = []
        self.setObjectName("DeliverableFilesWidget")
        self.setBorderRadius(6)
        self._init_ui()

    def _init_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)

        self.icon_widget = IconWidget(FIF.FOLDER, self)
        self.icon_widget.setFixedSize(QSize(16, 16))
        layout.addWidget(self.icon_widget)

        self.title_lbl = ElidedCaptionLabel(self.title, self)
        self.title_lbl.setTextColor(QColor(95, 95, 95), QColor(165, 165, 165))
        if self.label:
            self.title_lbl.setToolTip(self.label)
        layout.addWidget(self.title_lbl)

        for index, path in enumerate(self.paths[: self.MAX_VISIBLE_BUTTONS]):
            button = TransparentPushButton(self)
            button.setText(path.name or str(path))
            button.setIcon(get_tool_qicon("DOCUMENT", alpha=160))
            button.setIconSize(QSize(14, 14))
            button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            description = (
                self.descriptions[index]
                if index < len(self.descriptions)
                else ""
            )
            tooltip = str(path)
            if description:
                tooltip += f"\n{description[:200]}"
            button.setToolTip(tooltip)
            button.clicked.connect(
                lambda _checked=False, target_path=path: self._open_path(target_path)
            )
            layout.addWidget(button)
            self.file_buttons.append(button)

        hidden_count = len(self.paths) - len(self.file_buttons)
        if hidden_count > 0:
            more_lbl = ElidedCaptionLabel(f"+{hidden_count}", self)
            more_lbl.setTextColor(QColor(95, 95, 95), QColor(165, 165, 165))
            more_lbl.setToolTip(
                "\n".join(str(path) for path in self.paths[self.MAX_VISIBLE_BUTTONS :])
            )
            layout.addWidget(more_lbl)

        layout.addStretch(1)

    def _open_path(self, path: Path) -> None:
        try:
            win = self.window()
            inspector = getattr(win, "workspace_inspector", None)
            if not inspector:
                return
            inspector.setVisible(True)
            if hasattr(inspector, "open_file"):
                inspector.open_file(Path(path))
            elif hasattr(inspector, "refresh_files"):
                inspector.refresh_files()
        except Exception:
            pass


class EngineerSpoilerWidget(SimpleCardWidget):
    """
    Компактный спойлер архитектуры и анализа в стиле Cursor / Devin.
    Выполнен в виде тонкой горизонтальной плашки-разделителя с плавной анимацией.
    """
    toggled = pyqtSignal(bool)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("EngineerSpoilerFrame")
        self.setBorderRadius(6)
        self._is_collapsed: bool = True
        self._is_animating: bool = False
        self._plan_text: str = ""
        self._target_height: int = 140

        self._init_ui()

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(4, 2, 4, 2)
        main_layout.setSpacing(2)

        # 1. Тонкая плашка заголовка спойлера
        self.header_widget = QWidget(self)
        self.header_widget.setObjectName("EngineerSpoilerHeader")
        self.header_widget.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        header_layout = QHBoxLayout(self.header_widget)
        header_layout.setContentsMargins(6, 4, 6, 4)
        header_layout.setSpacing(6)

        self.chevron_btn = TransparentToolButton(self.header_widget)
        self.chevron_btn.setIcon(get_tool_qicon("CHEVRON_RIGHT", alpha=170))
        self.chevron_btn.setFixedSize(20, 20)
        self.chevron_btn.clicked.connect(self.toggle)
        header_layout.addWidget(self.chevron_btn)

        self.title_lbl = ElidedStrongBodyLabel("Архитектура и анализ", self.header_widget)
        self.title_lbl.setTextColor(QColor(36, 36, 36), QColor(242, 242, 242))
        header_layout.addWidget(self.title_lbl)

        self.status_lbl = ElidedCaptionLabel("Формирование плана...", self.header_widget)
        self.status_lbl.setTextColor(QColor(95, 95, 95), QColor(165, 165, 165))
        header_layout.addWidget(self.status_lbl)

        header_layout.addStretch()

        self.toggle_chip = TransparentPushButton(self.header_widget)
        self.toggle_chip.setText("Развернуть")
        self.toggle_chip.setIcon(get_tool_qicon("CHEVRON_RIGHT", alpha=170))
        self.toggle_chip.setIconSize(QSize(14, 14))
        self.toggle_chip.setFixedHeight(24)
        self.toggle_chip.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.toggle_chip.clicked.connect(self.toggle)
        header_layout.addWidget(self.toggle_chip)

        self.header_widget.mousePressEvent = lambda e: self.toggle() if (not hasattr(e, "button") or e.button() == Qt.MouseButton.LeftButton) else None
        main_layout.addWidget(self.header_widget)

        # 2. Область содержимого плана
        self.content_area = QFrame(self)
        self.content_area.setObjectName("EngineerSpoilerContent")
        self.content_area.setStyleSheet("background: transparent; border: none;")
        content_layout = QVBoxLayout(self.content_area)
        content_layout.setContentsMargins(6, 2, 6, 4)
        content_layout.setSpacing(0)

        self.text_browser = SelectableTextBrowser(self.content_area)
        self.text_browser.setReadOnly(True)
        self.text_browser.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.text_browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.text_browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.text_browser.setMaximumHeight(260)
        self.text_browser.setMinimumHeight(40)
        self.text_browser.setStyleSheet("""
            QTextBrowser {
                background: transparent;
                border: none;
                color: %s;
                font-family: 'Consolas', 'Fira Code', 'Cascadia Code', monospace;
                font-size: 11px;
                line-height: 1.45;
                padding: 2px;
            }
        """ % ("#D6D6D6" if isDarkTheme() else "#3D3D3D"))
        content_layout.addWidget(self.text_browser)
        main_layout.addWidget(self.content_area)

        # Анимация сворачивания/разворачивания
        self.anim = QPropertyAnimation(self.content_area, b"maximumHeight", self)
        self.anim.setDuration(220)
        self.anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.anim.finished.connect(self._on_anim_finished)

        # По умолчанию свёрнуто
        self.content_area.setMaximumHeight(0)
        self.content_area.setVisible(False)
        self._update_header_visuals(is_collapsed=True)

    def _update_header_visuals(self, is_collapsed: bool):
        if is_collapsed:
            self.chevron_btn.setIcon(get_tool_qicon("CHEVRON_RIGHT", alpha=170))
            self.toggle_chip.setIcon(get_tool_qicon("CHEVRON_RIGHT", alpha=170))
            self.toggle_chip.setText("Развернуть")
        else:
            self.chevron_btn.setIcon(get_tool_qicon("CHEVRON_DOWN_MED", alpha=170))
            self.toggle_chip.setIcon(get_tool_qicon("CHEVRON_DOWN_MED", alpha=170))
            self.toggle_chip.setText("Свернуть")

    @property
    def is_collapsed(self) -> bool:
        return self._is_collapsed

    def get_plan_text(self) -> str:
        return self._plan_text

    def set_plan_title(self, title: str):
        self.title_lbl.setText(title)

    def set_status_text(self, status: str, is_active: bool = False):
        self.status_lbl.setText(status)
        if is_active:
            self.status_lbl.setTextColor(QColor(70, 70, 70), QColor(195, 195, 195))
        else:
            self.status_lbl.setTextColor(QColor(105, 105, 105), QColor(150, 150, 150))

    def set_plan_text(self, text: str, title: Optional[str] = None):
        self._plan_text = text or ""
        if title:
            self.set_plan_title(title)
        self.text_browser.setPlainText(self._plan_text)

        line_count = len(self._plan_text.splitlines()) if self._plan_text else 0
        if line_count > 0 and self._is_collapsed:
            self.set_status_text(f"(свернуто, клик для раскрытия) · {line_count} строк", is_active=False)

        doc = self.text_browser.document()
        doc_h = int(doc.documentLayout().documentSize().height()) if doc else 60
        self._target_height = max(50, min(doc_h + 20, 260))

    def append_plan_chunk(self, chunk: str):
        if not chunk:
            return
        self._plan_text += chunk
        self.text_browser.setPlainText(self._plan_text)
        sb = self.text_browser.verticalScrollBar()
        if sb:
            sb.setValue(sb.maximum())
        self.set_status_text("Формирование плана...", is_active=True)

        if self._is_collapsed:
            self.set_collapsed(False, animated=False)

    def toggle(self):
        self.set_collapsed(not self._is_collapsed, animated=True)

    def set_collapsed(self, collapsed: bool, animated: bool = True, status: Optional[str] = None):
        if status:
            self.set_status_text(status, is_active=(not collapsed and "Формирование" in status))

        if self._is_collapsed == collapsed and self.content_area.isVisible() != collapsed:
            return

        self._is_collapsed = collapsed
        self._update_header_visuals(collapsed)

        doc = self.text_browser.document()
        doc_h = int(doc.documentLayout().documentSize().height()) if doc else 60
        target_h = max(50, min(doc_h + 20, 260))
        self._target_height = target_h

        if not animated:
            if collapsed:
                self.content_area.setMaximumHeight(0)
                self.content_area.setVisible(False)
            else:
                self.content_area.setVisible(True)
                self.content_area.setMaximumHeight(target_h)
            self._notify_parent_geometry()
            self.toggled.emit(self._is_collapsed)
            return

        self._is_animating = True
        self.anim.stop()

        if collapsed:
            start_val = self.content_area.height()
            self.anim.setStartValue(start_val)
            self.anim.setEndValue(0)
        else:
            self.content_area.setVisible(True)
            self.anim.setStartValue(0)
            self.anim.setEndValue(target_h)

        self.anim.start()
        self.toggled.emit(self._is_collapsed)

    def _on_anim_finished(self):
        self._is_animating = False
        if self._is_collapsed:
            self.content_area.setVisible(False)
        else:
            self.content_area.setMaximumHeight(self._target_height)
        self._notify_parent_geometry()

    def _notify_parent_geometry(self):
        p = self.parentWidget()
        while p:
            if hasattr(p, "_update_bubble_geometry"):
                p._update_bubble_geometry()
                break
            if hasattr(p, "layout") and p.layout():
                p.layout().activate()
            p = p.parentWidget()


class EngineerTaskCardWidget(QWidget):
    """
    Монолитная агентская карточка выполнения задачи инженера (Task Execution Canvas).
    Полностью устраняет аватарку и асимметрию баблов, занимая всю ширину рабочей области.
    """
    tts_requested = pyqtSignal(str)
    translate_requested = pyqtSignal(str, object)
    regenerate_requested = pyqtSignal(object)
    delete_requested = pyqtSignal(object)
    scene_art_requested = pyqtSignal(str, object)
    run_script_requested = pyqtSignal(str)
    choice_selected = pyqtSignal(str)

    def __init__(
        self,
        sender: str,
        text: str = "",
        avatar_path: Optional[Path] = None,
        session_id: Optional[str] = None,
        parent=None,
        is_active: bool = True,
        **kwargs
    ):
        super().__init__(parent)
        self.setObjectName("EngineerTaskCardWidget")
        self.session_id: Optional[str] = session_id
        self.sender: str = sender
        self.avatar_path: Optional[Path] = None  # Аватарка демонтирована из UI инженера
        self.avatar_lbl = None  # Для совместимости без аватарного контейнера
        self.raw_text: str = text or ""
        self.original_text: str = text or ""
        self.translated_text: Optional[str] = kwargs.get("translated_text")
        self.is_showing_translation: bool = kwargs.get("is_showing_translation", False)
        self.is_user: bool = kwargs.get("is_user", False)
        self.is_error: bool = kwargs.get("is_error", False)
        self.message_id: str = kwargs.get("message_id") or str(uuid.uuid4())
        self.font_size: int = kwargs.get("font_size", 13)
        self.timestamp: str = kwargs.get("timestamp") or ""
        self.audio_path: Optional[Path] = Path(kwargs["audio_path"]) if kwargs.get("audio_path") else None
        self.image_path: Optional[Path] = Path(kwargs["image_path"]) if kwargs.get("image_path") else None
        self.visual_intent: Any = kwargs.get("visual_intent")
        self.generation_params: Optional[dict] = kwargs.get("generation_params")

        raw_files = kwargs.get("file_paths") or []
        self.file_paths: List[Path] = [Path(p) for p in raw_files]
        self._file_badges: Dict[str, CompactWorkspaceFileBadge] = {}
        self._step_output_widgets: Dict[str, List[QWidget]] = {}

        self._captured_plan: str = ""
        self._start_time: float = time.time()
        self._is_active_task: bool = is_active
        self._saved_elapsed_time: str = str(kwargs.get("elapsed_time") or "").strip()

        self._init_ui()

        # Настройка активного скилла
        skill_cand = kwargs.get("skill_name") or kwargs.get("active_skill")
        if skill_cand:
            self.set_skill(str(skill_cand))
        elif self.raw_text:
            self._detect_skill_from_text(self.raw_text)

        if self.raw_text:
            self.set_text(self.raw_text)

        for fp in self.file_paths:
            if fp.exists():
                self.add_workspace_file_card(fp)

        # Финализация архивного сообщения из истории
        if not self._is_active_task:
            self.mark_completed()
            if self._saved_elapsed_time:
                self.timer_lbl.setText(self._saved_elapsed_time)

    def _init_ui(self):
        self.setStyleSheet("background: transparent;")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        # Монолитная компоновка: без горизонтального сдвига и без аватарки
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(16, 6, 16, 6)
        outer_layout.setSpacing(0)

        # Монолитная полупрозрачная консоль задачи (Agent Task Canvas)
        self.card = EngineerGlassCard(self)
        self.card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.bubble_container = self.card

        self.card_layout = QVBoxLayout(self.card)
        self.card_layout.setContentsMargins(14, 12, 14, 12)
        self.card_layout.setSpacing(10)
        self._thought_spoilers: Dict[str, Any] = {}

        # ---------------------------------------------------------------------
        # 1. Верхний статус-бар задачи (Activity Header)
        # ---------------------------------------------------------------------
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)

        # Индикатор фазы задачи
        self.phase_icon = IconWidget(FIF.SYNC, self.card)
        self.phase_icon.setFixedSize(QSize(14, 14))
        header_row.addWidget(self.phase_icon)

        self.phase_indicator = ElidedCaptionLabel("Выполняется", self.card)
        self.phase_indicator.setTextColor(QColor(45, 45, 45), QColor(235, 235, 235))
        header_row.addWidget(self.phase_indicator)

        self.dot_separator = ElidedCaptionLabel("·", self.card)
        self.dot_separator.setTextColor(QColor(145, 145, 145), QColor(145, 145, 145))
        header_row.addWidget(self.dot_separator)

        self.timer_lbl = ElidedCaptionLabel("0.0s", self.card)
        self.timer_lbl.setTextColor(QColor(95, 95, 95), QColor(165, 165, 165))
        header_row.addWidget(self.timer_lbl)

        # Таймер реального времени выполнения
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._on_timer_tick)
        if self._is_active_task:
            self._timer.start()

        header_row.addStretch()

        # Бейдж активного скилла
        self.skill_badge = PillPushButton("Инженер", self.card)
        self.skill_badge.setIcon(get_tool_qicon("DEVELOPER_TOOLS", alpha=155))
        self.skill_badge.setIconSize(QSize(13, 13))
        self.skill_badge.setFixedHeight(22)
        self.skill_badge.setEnabled(False)
        header_row.addWidget(self.skill_badge)

        # Кнопка копирования
        self.copy_btn = TransparentToolButton(FIF.COPY, self.card)
        self.copy_btn.setFixedSize(22, 22)
        self.copy_btn.setIconSize(QSize(13, 13))
        self.copy_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.copy_btn.setToolTip("Копировать ответ")
        self.copy_btn.installEventFilter(ToolTipFilter(self.copy_btn, 250, ToolTipPosition.BOTTOM))
        self.copy_btn.clicked.connect(self.copy_text)
        header_row.addWidget(self.copy_btn)

        # Кнопка остановки / удаления
        self.del_btn = TransparentToolButton(FIF.DELETE, self.card)
        self.del_btn.setFixedSize(22, 22)
        self.del_btn.setIconSize(QSize(13, 13))
        self.del_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.del_btn.setToolTip("Удалить сообщение")
        self.del_btn.installEventFilter(ToolTipFilter(self.del_btn, 250, ToolTipPosition.BOTTOM))
        self.del_btn.clicked.connect(lambda: self.delete_requested.emit(self))
        header_row.addWidget(self.del_btn)

        self.card_layout.addLayout(header_row)
        self._set_phase("running")

        # Тонкая Fluent-анимация активного хода: создаётся всегда, независимо
        # от наличия tool/call, todo-списка или раскрытых мыслей.
        self.steps_activity_bar = IndeterminateProgressBar(self.card, start=False)
        self.steps_activity_bar.setObjectName("EngineerStepsActivityBar")
        self.steps_activity_bar.setFixedHeight(3)
        self.steps_activity_bar.setCustomBarColor(
            QColor(105, 105, 105),
            QColor(170, 170, 170),
        )
        self.steps_activity_bar.hide()
        self.card_layout.addWidget(self.steps_activity_bar)
        self.destroyed.connect(self.stop_steps_activity)

        # ---------------------------------------------------------------------
        # 2. Спойлер мыслей/плана (SmoothSpoiler)
        # ---------------------------------------------------------------------
        self.spoiler = EngineerSpoilerWidget(self.card)
        self.card_layout.addWidget(self.spoiler)
        self.spoiler.setVisible(False)

        # ---------------------------------------------------------------------
        # 3. Степпер действий и файлов (Execution Stepper)
        # ---------------------------------------------------------------------
        self.files_container = QFrame(self.card)
        self.files_container.setObjectName("EngineerFilesContainer")
        self.files_container.setStyleSheet("background: transparent; border: none;")
        self.files_layout = QVBoxLayout(self.files_container)
        self.files_layout.setContentsMargins(0, 0, 0, 0)
        self.files_layout.setSpacing(4)

        # Независимый контейнер мыслей: сворачивание шагов его не скрывает.
        self.thoughts_container = QFrame(self.files_container)
        self.thoughts_container.setObjectName("EngineerThoughtsContainer")
        self.thoughts_container.setStyleSheet("background: transparent; border: none;")
        self.thoughts_layout = QVBoxLayout(self.thoughts_container)
        self.thoughts_layout.setContentsMargins(0, 0, 0, 0)
        self.thoughts_layout.setSpacing(4)
        self.thoughts_container.setVisible(False)
        self.files_layout.addWidget(self.thoughts_container)

        # Спойлер для свертывания списка шагов/команд (по умолчанию свёрнут)
        self._steps_collapsed = True
        stepper_header = QHBoxLayout()
        stepper_header.setContentsMargins(0, 0, 0, 0)
        stepper_header.setSpacing(6)

        self.stepper_title = ElidedCaptionLabel("Выполнение шагов:", self.files_container)
        self.stepper_title.setTextColor(QColor(95, 95, 95), QColor(165, 165, 165))
        stepper_header.addWidget(self.stepper_title)

        self.steps_count_label = ElidedCaptionLabel("", self.files_container)
        self.steps_count_label.setTextColor(QColor(125, 125, 125), QColor(140, 140, 140))
        stepper_header.addWidget(self.steps_count_label)

        stepper_header.addStretch()

        self.steps_toggle_btn = TransparentPushButton(self.files_container)
        self.steps_toggle_btn.setText("Развернуть")
        self.steps_toggle_btn.setIcon(get_tool_qicon("CHEVRON_RIGHT", alpha=170))
        self.steps_toggle_btn.setIconSize(QSize(14, 14))
        self.steps_toggle_btn.setFixedHeight(24)
        self.steps_toggle_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.steps_toggle_btn.clicked.connect(self.toggle_steps_spoiler)
        stepper_header.addWidget(self.steps_toggle_btn)

        self.files_layout.addLayout(stepper_header)

        self.steps_body_widget = QFrame(self.files_container)
        self.steps_body_widget.setObjectName("EngineerStepsSpoilerBody")
        self.steps_body_widget.setStyleSheet("background: transparent; border: none;")
        self.steps_body_layout = QVBoxLayout(self.steps_body_widget)
        self.steps_body_layout.setContentsMargins(0, 0, 0, 0)
        self.steps_body_layout.setSpacing(4)
        self.steps_body_widget.setVisible(False)
        self.files_layout.addWidget(self.steps_body_widget)

        self.card_layout.addWidget(self.files_container)
        self.files_container.setVisible(False)

        # Файлы результата без привязки к шагу: отдельная компактная строка над summary.
        self.result_files_container = QFrame(self.card)
        self.result_files_container.setObjectName("EngineerResultFilesContainer")
        self.result_files_container.setStyleSheet("background: transparent; border: none;")
        self.result_files_layout = QVBoxLayout(self.result_files_container)
        self.result_files_layout.setContentsMargins(0, 0, 0, 0)
        self.result_files_layout.setSpacing(4)
        self.result_files_container.setVisible(False)
        self.card_layout.addWidget(self.result_files_container)

        # ---------------------------------------------------------------------
        # 4. Финальное резюме (Summary Box)
        # ---------------------------------------------------------------------
        self.summary_browser = SelectableTextBrowser(self.card)
        self.summary_browser.setReadOnly(True)
        self.summary_browser.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.summary_browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.summary_browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.summary_browser.setOpenExternalLinks(False)
        self.summary_browser.setOpenLinks(False)
        summary_text_color = "#F0F0F0" if isDarkTheme() else "#222222"
        summary_selection_bg = "#4A4A4A" if isDarkTheme() else "#C8C8C8"
        summary_selection_fg = "#FFFFFF" if isDarkTheme() else "#000000"
        self.summary_browser.setStyleSheet(f"""
            QTextBrowser {{
                background-color: transparent;
                color: {summary_text_color};
                border: none;
                font-family: 'Inter', 'Segoe UI', sans-serif;
                font-size: {self.font_size}px;
                line-height: 1.30;
                selection-background-color: {summary_selection_bg};
                selection-color: {summary_selection_fg};
            }}
        """)
        self.text_browser = self.summary_browser
        self.card_layout.addWidget(self.summary_browser)
        self.summary_browser.setVisible(False)

        self._summary_segments_container = QWidget(self.card)
        self._summary_segments_layout = QVBoxLayout(self._summary_segments_container)
        self._summary_segments_layout.setContentsMargins(0, 0, 0, 0)
        self._summary_segments_layout.setSpacing(6)
        self._summary_segments_container.setVisible(False)
        self.card_layout.addWidget(self._summary_segments_container)
        self._summary_segment_widgets = []

        outer_layout.addWidget(self.card)

    def _on_timer_tick(self):
        if sip.isdeleted(self):
            return
        elapsed = time.time() - self._start_time
        self.timer_lbl.setText(f"{elapsed:.1f}s")

    def _set_phase(self, status: str) -> None:
        canonical = normalize_tool_status(status)
        self.phase_indicator.setText(get_status_label(canonical))
        self.phase_icon.setIcon(
            get_tool_qicon(get_status_icon_key(canonical), alpha=180)
        )
        if canonical == "completed":
            self.phase_indicator.setTextColor(QColor(35, 95, 55), QColor(145, 205, 160))
        elif canonical == "error":
            self.phase_indicator.setTextColor(QColor(135, 40, 40), QColor(230, 145, 145))
        else:
            self.phase_indicator.setTextColor(QColor(45, 45, 45), QColor(235, 235, 235))

    def start_steps_activity(self) -> None:
        """Запустить тонкий Fluent-индикатор хода; повторный вызов идемпотентен."""
        if sip.isdeleted(self):
            return
        bar = getattr(self, "steps_activity_bar", None)
        if bar is None or sip.isdeleted(bar):
            return
        try:
            bar.show()
            if not bar.isStarted():
                bar.start()
        except (RuntimeError, AttributeError):
            pass

    def stop_steps_activity(self) -> None:
        """Явно остановить и скрыть Fluent-индикатор; безопасно при удалении."""
        bar = getattr(self, "steps_activity_bar", None)
        if bar is None:
            return
        try:
            if not sip.isdeleted(bar):
                bar.stop()
        except (RuntimeError, AttributeError):
            pass
        finally:
            try:
                if not sip.isdeleted(bar):
                    bar.hide()
            except (RuntimeError, AttributeError):
                pass

    def set_skill(self, skill_name: str):
        """Устанавливает отображение активного скилла в бейдже заголовка."""
        if sip.isdeleted(self):
            return
        if not skill_name:
            return
        clean_name = skill_name.strip().strip("[]").strip()
        self.skill_badge.setText(clean_name or "Инженер")

    def _detect_skill_from_text(self, text: str):
        low = text.lower()
        if any(k in low for k in ("pygame", "gui", "игра", "интерфейс", "окно", "тетрис", "змейка")):
            self.set_skill("Игры и GUI")
        elif any(k in low for k in ("test", "pytest", "тест", "tdd", "assert")):
            self.set_skill("TDD и тесты")
        elif any(k in low for k in ("excel", "xlsx", "docx", "word", "таблиц", "отчет")):
            self.set_skill("Документы и анализ")
        elif any(k in low for k in ("fastapi", "flask", "web", "веб", "api", "сервер")):
            self.set_skill("Web и API")
        elif any(k in low for k in ("refactor", "рефакторинг", "архитектур")):
            self.set_skill("Архитектура")
        else:
            self.set_skill("Инженер")

    # -------------------------------------------------------------------------
    # Публичные методы со строгой защитой от Use-After-Free (sip.isdeleted)
    # -------------------------------------------------------------------------

    def set_text(self, text: str):
        """
        Разбор плана, мыслей и итогового текста без legacy-протокола инструментов.
        """
        if sip.isdeleted(self):
            return

        raw_in = text or ""
        self.raw_text = raw_in
        self.original_text = raw_in

        self._detect_skill_from_text(raw_in)

        # Сценарий 0: Архитектурный план инженера
        if re.search(r"###\s*\W*Архитектурный план", raw_in) or re.search(
            r"###\s*\W*Инспекция проекта", raw_in
        ):
            m_body = re.search(
                r"> \*\*Техническое задание:\*\*\s*\n(.*?)(?=\n\n[\u2300-\u27BF]|\n\n###|$)",
                raw_in,
                flags=re.DOTALL,
            )
            if not m_body:
                m_body = re.search(
                    r"> \*\*Цель запроса:\*\*\s*\n(.*?)(?=\n\n[\u2300-\u27BF]|\n\n###|$)",
                    raw_in,
                    flags=re.DOTALL,
                )
            plan_body = m_body.group(1).strip() if m_body else ""
            if plan_body:
                clean_plan = "\n".join(re.sub(r'^\s*>\s?', '', line) for line in plan_body.splitlines())
            else:
                clean_plan = raw_in

            self._captured_plan = clean_plan
            self.spoiler.setVisible(True)
            self.spoiler.set_plan_text(clean_plan, title="Архитектура и анализ")
            self.spoiler.set_collapsed(True, status="Архитектурный план утверждён")

            m_status = re.search(r"([\u2300-\u27BF]\s*\*.*?\*)", raw_in)
            status_text = m_status.group(1) if m_status else "Приступаю к автономной реализации кода..."
            status_text = re.sub(r"^\s*[\u2300-\u27BF]\s*", "", status_text)
            self._set_summary_text(status_text)
            if not self._is_active_task:
                self.mark_completed()
            self._update_bubble_geometry()
            return


        # Сценарий 1: Есть теги <think>
        if "<think>" in raw_in:
            m_think = re.search(r'<think>(.*?)(?:</think>|$)', raw_in, flags=re.DOTALL)
            think_body = m_think.group(1).strip() if m_think else ""
            summary_body = re.sub(r'<think>.*?</think>', '', raw_in, flags=re.DOTALL).strip()

            if think_body:
                self.spoiler.setVisible(True)
                self.spoiler.set_plan_text(think_body, title="Архитектура и анализ")
                if "</think>" in raw_in:
                    self.spoiler.set_collapsed(True, status="Анализ завершён")
                    self.mark_completed()
                else:
                    self.spoiler.set_collapsed(False, status="Формирование плана...")
            else:
                self.spoiler.setVisible(False)

            self._set_summary_text(summary_body)
            self._update_bubble_geometry()
            return

        # Сценарий 2: Чистый текст без <think>
        if not self._captured_plan:
            self.spoiler.setVisible(False)
        self._set_summary_text(raw_in.strip())
        if not self._is_active_task:
            self.mark_completed()
        self._update_bubble_geometry()

    def append_stream_chunk(self, chunk: str):
        """Потоковое добавление токенов с немедленной авто-маршрутизацией плана и резюме."""
        if sip.isdeleted(self):
            return
        if not chunk:
            return

        self.raw_text += chunk
        self.original_text = self.raw_text

        # Если в потоке есть <think>
        if "<think>" in self.raw_text:
            m_think = re.search(r'<think>(.*?)(?:</think>|$)', self.raw_text, flags=re.DOTALL)
            if m_think:
                think_body = m_think.group(1).strip()
                self.spoiler.setVisible(True)
                self.spoiler.set_plan_text(think_body, title="Архитектура и анализ")
                if "</think>" in self.raw_text:
                    self.spoiler.set_collapsed(True, status="Анализ завершён")
                    after_think = self.raw_text.split("</think>", 1)[1].strip()
                    self._set_summary_text(after_think)
                else:
                    self.spoiler.set_collapsed(False, status="Формирование плана...")
            return

        # До финализации потоковый текст остаётся в спойлере плана.
        self.spoiler.setVisible(True)
        self.spoiler.set_plan_title("Архитектура и анализ")
        self.spoiler.set_status_text("Формирование плана...", is_active=True)
        self.spoiler.append_plan_chunk(chunk)
        self.summary_browser.setVisible(False)
        self._update_bubble_geometry()

    def get_or_create_thought_spoiler(self, phase: str = "architect"):
        """Совместимость с контроллерами диалога и поддержка раздельных спойлеров Архитектор/Инженер."""
        if sip.isdeleted(self):
            return None
        phase_key = str(phase or "architect").lower().strip()
        if not hasattr(self, "_thought_spoilers"):
            self._thought_spoilers = {}
        thoughts_container = getattr(self, "thoughts_container", None)
        thoughts_layout = getattr(self, "thoughts_layout", None)

        if phase_key not in self._thought_spoilers:
            if thoughts_layout is not None and thoughts_container is not None:
                parent_box = thoughts_container
            else:
                parent_box = getattr(self, "steps_body_widget", None) or self.card
            spoiler = ThoughtSpoilerWidget(parent_box)
            if phase_key == "architect":
                spoiler.title_lbl.setText("Ход мыслей · Архитектор")
            else:
                spoiler.title_lbl.setText("Ход мыслей · Инженер")

            if thoughts_layout is not None:
                if phase_key == "architect":
                    insert_idx = 0
                else:
                    insert_idx = thoughts_layout.count()
                    if "architect" in self._thought_spoilers:
                        arch_idx = thoughts_layout.indexOf(self._thought_spoilers["architect"])
                        if arch_idx >= 0:
                            insert_idx = arch_idx + 1
                thoughts_layout.insertWidget(insert_idx, spoiler)
            elif hasattr(self, "steps_body_layout") and self.steps_body_layout is not None:
                insert_idx = 0
                if phase_key == "worker" and "architect" in self._thought_spoilers:
                    arch_idx = self.steps_body_layout.indexOf(self._thought_spoilers["architect"])
                    if arch_idx >= 0:
                        insert_idx = arch_idx + 1
                self.steps_body_layout.insertWidget(insert_idx, spoiler)
            else:
                idx = self.card_layout.indexOf(self.files_container)
                if idx >= 0:
                    self.card_layout.insertWidget(idx, spoiler)
                else:
                    self.card_layout.addWidget(spoiler)
            self._thought_spoilers[phase_key] = spoiler
        else:
            spoiler = self._thought_spoilers[phase_key]
            spoiler._is_streaming = True
            if hasattr(spoiler, "metrics_label"):
                spoiler.metrics_label.setText("Анализ данных...")
                spoiler.metrics_label.setTextColor(QColor(70, 70, 70), QColor(195, 195, 195))
            if spoiler.is_collapsed:
                spoiler.set_collapsed(False)

        if thoughts_container is not None:
            thoughts_container.setVisible(True)
        spoiler.setVisible(True)
        if hasattr(self, "steps_body_widget") and self.steps_body_widget is not None:
            self.steps_body_widget.setVisible(not getattr(self, "_steps_collapsed", False))
        if hasattr(self, "_refresh_steps_spoiler_meta"):
            self._refresh_steps_spoiler_meta()
        if hasattr(self, "files_container") and self.files_container is not None:
            self.files_container.setVisible(True)
        return spoiler

    def append_thought_chunk(self, chunk: str, phase: str = "architect"):
        """Интеграция с ThoughtStreamParser."""
        if sip.isdeleted(self):
            return
        if not chunk:
            return
        spoiler = self.get_or_create_thought_spoiler(phase=phase)
        if spoiler and hasattr(spoiler, "append_thought_chunk"):
            spoiler.append_thought_chunk(chunk)
        self._update_bubble_geometry()

    def finalize_thought(self, duration_sec: float = 0.0, token_count: int = 0, phase: str = "architect"):
        """Завершение фазы мыслей с фиксацией метрик и плавным сворачиванием."""
        if sip.isdeleted(self):
            return
        phase_key = str(phase or "architect").lower().strip()
        if hasattr(self, "_thought_spoilers") and phase_key in self._thought_spoilers:
            spoiler = self._thought_spoilers[phase_key]
            if hasattr(spoiler, "finalize_thought"):
                spoiler.finalize_thought(duration_sec, token_count)
        elif hasattr(self, "spoiler") and self.spoiler.isVisible():
            dur_text = f"{max(0.0, float(duration_sec)):.1f}".replace(",", ".")
            status_msg = f"{token_count} токенов • {dur_text} сек"
            self.spoiler.set_collapsed(True, status=status_msg)
        self._update_bubble_geometry()

    def set_thought_data(self, text: str, duration: float = 0.0, token_count: int = 0, phase: str = "architect"):
        """Восстановление хода мыслей из сохраненной истории сессии."""
        if sip.isdeleted(self):
            return
        clean_t = str(text or "").strip()
        if not clean_t:
            return
        spoiler = self.get_or_create_thought_spoiler(phase=phase)
        if spoiler and hasattr(spoiler, "set_thought_data"):
            spoiler.set_thought_data(clean_t, duration, token_count)
        self.mark_completed()
        self._update_bubble_geometry()

    def restore_thought_text(self, text: str, phase: str = "worker") -> None:
        """Откатить только текст live-мыслей, сохранив состояние спойлера/таймеров."""
        if sip.isdeleted(self):
            return
        key = str(phase or "worker").lower().strip()
        spoiler = (getattr(self, "_thought_spoilers", {}) or {}).get(key)
        clean_t = str(text or "")
        if spoiler is None:
            if clean_t.strip():
                spoiler = self.get_or_create_thought_spoiler(phase=key)
            if spoiler is None:
                return
        if hasattr(spoiler, "restore_thought_text"):
            spoiler.restore_thought_text(clean_t)
        if not clean_t.strip():
            spoiler.setVisible(False)
        self._update_bubble_geometry()

    def add_workspace_file_card(self, file_path: Path | str, on_run: Optional[Callable] = None) -> CompactWorkspaceFileBadge:
        """Add a completed file result to the legacy file-card area."""
        if sip.isdeleted(self):
            return None

        p = Path(file_path).resolve()
        key = str(p).lower()

        if key in self._file_badges:
            badge = self._file_badges[key]
            badge.set_status("completed")
            return badge

        view = resolve_tool_view(
            "present",
            {"files": [{"path": str(p)}]},
            [str(p)],
            "completed",
            "",
            False,
        )
        badge = CompactWorkspaceFileBadge(
            view,
            on_run=on_run,
            parent=self.files_container
        )
        self._file_badges[key] = badge

        if p not in self.file_paths:
            self.file_paths.append(p)

        self.files_layout.addWidget(badge)
        self.files_container.setVisible(True)
        self._update_bubble_geometry()
        return badge

    def add_step(
        self,
        view: ToolStepView | str,
        status: Optional[str] = None,
        file_path: Optional[Path] = None,
        on_run: Optional[Callable] = None,
        step_key: Optional[str] = None,
        *,
        tool_name: Optional[str] = None,
        affected_paths: Optional[List[Path | str]] = None,
        line_number: Optional[int] = None,
        is_test_run: bool = False,
    ) -> CompactWorkspaceFileBadge:
        """Добавляет произвольный шаг выполнения в степпер (чтение, патч, запуск тестов)."""
        if sip.isdeleted(self):
            return None

        if not isinstance(view, ToolStepView):
            action_text = str(view or "")
            legacy_paths: List[str] = []
            if file_path is not None:
                legacy_paths.append(str(file_path))
            for item in affected_paths or []:
                if item is not None:
                    legacy_paths.append(str(item))
            view = resolve_legacy_step_view(
                action_text,
                tool_name=tool_name or "",
                paths=legacy_paths,
                status=status or "completed",
                line_number=line_number,
                is_test_run=is_test_run,
            )

        key = str(step_key or view.tool_name or view.label).lower()
        if key in self._file_badges:
            badge = self._file_badges[key]
            badge.set_view(view)
            return badge

        badge = CompactWorkspaceFileBadge(
            view,
            on_run=on_run,
            parent=self.steps_body_widget
        )
        self._file_badges[key] = badge
        self.steps_body_layout.addWidget(badge)
        self.steps_body_widget.setVisible(not getattr(self, "_steps_collapsed", False))
        self._refresh_steps_spoiler_meta()
        self.files_container.setVisible(True)
        self._update_bubble_geometry()
        return badge

    def update_step(
        self,
        step_key: str,
        view: ToolStepView,
    ) -> Optional[CompactWorkspaceFileBadge]:
        """Replace the view of an existing step without replacing its widget."""
        if sip.isdeleted(self):
            return None
        key = str(step_key).lower()
        badge = self._file_badges.get(key)
        if badge is None:
            return None
        badge.set_view(view)
        return badge

    def add_deliverable_block(
        self,
        paths: List[Path | str],
        *,
        step_key: Optional[str] = None,
        title: str = "Файлы результата",
        label: Optional[str] = None,
        descriptions: Optional[List[str]] = None,
    ) -> Optional[DeliverableFilesWidget]:
        """Добавляет компактный блок файлов результата под шагом или над summary."""
        if sip.isdeleted(self):
            return None

        clean_paths: List[Path] = []
        seen = set()
        for raw_path in paths or []:
            if raw_path is None:
                continue
            try:
                path = Path(raw_path)
            except (TypeError, ValueError, OSError):
                continue
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            clean_paths.append(path)
        if not clean_paths:
            return None

        key = str(step_key).lower() if step_key else ""
        badge = self._file_badges.get(key) if key else None
        parent = self.steps_body_widget if badge is not None else self.result_files_container
        widget = DeliverableFilesWidget(
            clean_paths,
            title=title,
            label=label,
            descriptions=descriptions,
            parent=parent,
        )
        if badge is not None:
            self._attach_step_block(widget, key)
            self.files_container.setVisible(True)
        else:
            self.result_files_layout.addWidget(widget)
            self.result_files_container.setVisible(True)
        self._update_bubble_geometry()
        return widget

    def _attach_step_block(self, widget: QWidget, step_key: Optional[str]) -> None:
        if sip.isdeleted(self):
            return
        key = str(step_key).lower() if step_key else ""
        badge = self._file_badges.get(key) if key else None
        if badge is None:
            self.steps_body_layout.addWidget(widget)
        else:
            attached = self._step_output_widgets.setdefault(key, [])
            anchor = (
                attached[-1]
                if attached and self.steps_body_layout.indexOf(attached[-1]) >= 0
                else badge
            )
            anchor_index = self.steps_body_layout.indexOf(anchor)
            if anchor_index >= 0:
                self.steps_body_layout.insertWidget(anchor_index + 1, widget)
            else:
                self.steps_body_layout.addWidget(widget)
            attached.append(widget)
        if hasattr(self, "steps_body_widget") and self.steps_body_widget is not None:
            self.steps_body_widget.setVisible(not getattr(self, "_steps_collapsed", False))

    def _refresh_steps_spoiler_meta(self):
        if sip.isdeleted(self):
            return
        total = len(getattr(self, "_file_badges", {}))
        if hasattr(self, "steps_count_label") and self.steps_count_label is not None:
            self.steps_count_label.setText(f"({total})" if total > 0 else "")
        if hasattr(self, "steps_toggle_btn") and self.steps_toggle_btn is not None:
            collapsed = bool(getattr(self, "_steps_collapsed", True))
            self.steps_toggle_btn.setText("Развернуть" if collapsed else "Свернуть")
            self.steps_toggle_btn.setIcon(
                get_tool_qicon(
                    "CHEVRON_RIGHT" if collapsed else "CHEVRON_DOWN_MED",
                    alpha=170,
                )
            )

    def toggle_steps_spoiler(self):
        if sip.isdeleted(self):
            return
        collapsed = not getattr(self, "_steps_collapsed", True)
        self._steps_collapsed = collapsed
        if hasattr(self, "steps_body_widget") and self.steps_body_widget is not None:
            self.steps_body_widget.setVisible(not collapsed)
        self._refresh_steps_spoiler_meta()
        self._update_bubble_geometry()

    def add_console_spoiler(
        self,
        title: str = "Консольный вывод",
        output: str = "",
        is_error: bool = False,
        return_code: int = 0,
        step_key: Optional[str] = None,
    ) -> ConsoleOutputSpoilerWidget:
        """Добавляет сворачиваемый спойлер вывода консоли скрипта."""
        if sip.isdeleted(self):
            return None

        spoiler = ConsoleOutputSpoilerWidget(
            title=title,
            output=output,
            is_error=is_error,
            return_code=return_code,
            parent=self.steps_body_widget or self.card
        )
        self._attach_step_block(spoiler, step_key)
        self.files_container.setVisible(True)
        self._update_bubble_geometry()
        return spoiler

    def update_avatar(self, avatar_path=None):
        """Безопасный no-op: аватарка полностью демонтирована в режиме инженера."""
        if sip.isdeleted(self):
            return

    def set_final_summary(self, text: str):
        """Обновляет итоговое резюме задачи и скрывает спойлер плана (summary_browser)."""
        if sip.isdeleted(self):
            return
        clean_t = (text or "").strip()
        self.raw_text = clean_t
        self.original_text = clean_t
        if hasattr(self, "spoiler") and self.spoiler is not None:
            try:
                if hasattr(self.spoiler, "is_collapsed") and not self.spoiler.is_collapsed:
                    self.spoiler.set_collapsed(True, status="Готово")
            except Exception:
                pass
        self._set_summary_text(clean_t)
        self._update_bubble_geometry()

    def mark_completed(self):
        """Переводит карточку задачи в статус успешного завершения."""
        if sip.isdeleted(self):
            return
        self.stop_steps_activity()
        self._is_active_task = False
        if self._timer.isActive():
            self._timer.stop()
        self._set_phase("completed")
        if hasattr(self, "spoiler") and self.spoiler and hasattr(self.spoiler, "get_plan_text") and self.spoiler.get_plan_text():
            self.spoiler.setVisible(True)

    def mark_failed(self, error_text: str = ""):
        """Переводит карточку задачи в статус сбоя."""
        if sip.isdeleted(self):
            return
        self.stop_steps_activity()
        self._is_active_task = False
        if self._timer.isActive():
            self._timer.stop()
        self._set_phase("error")
        if error_text:
            self._set_summary_text(error_text)

    def set_knowledge_sources(self, sources: list):
        """Заглушка совместимости с базой знаний."""
        if sip.isdeleted(self):
            return

    def toggle_spoiler(self):
        """Ручное переключение состояния спойлера."""
        if sip.isdeleted(self):
            return
        self.spoiler.toggle()

    def set_spoiler_collapsed(self, collapsed: bool, status: Optional[str] = None):
        """Управление свернутостью спойлера."""
        if sip.isdeleted(self):
            return
        self.spoiler.set_collapsed(collapsed, animated=True, status=status)

    def get_text(self) -> str:
        """Возвращает актуальный текст сообщения."""
        if sip.isdeleted(self):
            return ""
        return self.raw_text

    def copy_text(self):
        """Копирует текст сообщения в системный буфер обмена."""
        if sip.isdeleted(self):
            return
        txt = self.summary_browser.toPlainText() or self.raw_text
        if txt:
            cb = QApplication.clipboard()
            if cb:
                cb.setText(txt)

    # -------------------------------------------------------------------------
    # Вспомогательные методы
    # -------------------------------------------------------------------------

    def _clear_summary_segments(self):
        widgets = getattr(self, "_summary_segment_widgets", None) or []
        for _, w in widgets:
            try:
                w.setParent(None)
                w.deleteLater()
            except Exception:
                pass
        self._summary_segment_widgets = []

    def _make_summary_text_segment(self) -> SelectableTextBrowser:
        browser = SelectableTextBrowser(self._summary_segments_container)
        browser.setReadOnly(True)
        browser.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        browser.setOpenExternalLinks(False)
        browser.setOpenLinks(False)
        text_color = "#F0F0F0" if isDarkTheme() else "#222222"
        selection_bg = "#4A4A4A" if isDarkTheme() else "#C8C8C8"
        selection_fg = "#FFFFFF" if isDarkTheme() else "#000000"
        browser.setStyleSheet(f"""
            QTextBrowser {{
                background-color: transparent;
                color: {text_color};
                border: none;
                font-family: 'Inter', 'Segoe UI', sans-serif;
                font-size: {self.font_size}px;
                line-height: 1.30;
                selection-background-color: {selection_bg};
                selection-color: {selection_fg};
            }}
        """)
        return browser

    def _set_summary_text(self, text: str):
        clean_t = (text or "").strip()
        if not clean_t:
            self._clear_summary_segments()
            if hasattr(self, "_summary_segments_container"):
                self._summary_segments_container.setFixedHeight(0)
                self._summary_segments_container.setVisible(False)
            self.summary_browser.setFixedHeight(0)
            self.summary_browser.setVisible(False)
            return

        from ui.components.code_block_widget import CodeBlockWidget, split_markdown_code_segments

        segments = split_markdown_code_segments(clean_t)
        has_code = any(kind == "code" for kind, _, _ in segments)

        if not has_code and len(segments) <= 1:
            self._clear_summary_segments()
            if hasattr(self, "_summary_segments_container"):
                self._summary_segments_container.setFixedHeight(0)
                self._summary_segments_container.setVisible(False)
            self.summary_browser.setVisible(True)
            html_content = self._markdown_to_html(clean_t)
            self.summary_browser.setHtml(html_content)
            self._adjust_summary_height()
            return

        self.summary_browser.setFixedHeight(0)
        self.summary_browser.setVisible(False)
        self._summary_segments_container.setVisible(True)

        existing_kinds = [k for k, _ in self._summary_segment_widgets]
        new_kinds = [k for k, _, _ in segments]

        if len(segments) >= len(self._summary_segment_widgets) and existing_kinds == new_kinds[: len(existing_kinds)]:
            for idx in range(len(self._summary_segment_widgets)):
                prev_kind, prev_w = self._summary_segment_widgets[idx]
                _, seg_lang, seg_body = segments[idx]
                if prev_kind == "text":
                    prev_w.setHtml(self._markdown_to_html(seg_body))
                elif hasattr(prev_w, "set_code"):
                    prev_w.set_code(seg_body, seg_lang)

            for idx in range(len(self._summary_segment_widgets), len(segments)):
                seg_kind, seg_lang, seg_body = segments[idx]
                if seg_kind == "text":
                    w = self._make_summary_text_segment()
                    w.setHtml(self._markdown_to_html(seg_body))
                else:
                    w = CodeBlockWidget(
                        seg_body,
                        seg_lang,
                        font_size=self.font_size,
                        parent=self._summary_segments_container,
                    )
                self._summary_segments_layout.addWidget(w)
                self._summary_segment_widgets.append((seg_kind, w))
        else:
            self._clear_summary_segments()
            for seg_kind, seg_lang, seg_body in segments:
                if seg_kind == "text":
                    w = self._make_summary_text_segment()
                    w.setHtml(self._markdown_to_html(seg_body))
                else:
                    w = CodeBlockWidget(
                        seg_body,
                        seg_lang,
                        font_size=self.font_size,
                        parent=self._summary_segments_container,
                    )
                self._summary_segments_layout.addWidget(w)
                self._summary_segment_widgets.append((seg_kind, w))

        self._adjust_summary_height()

    def _adjust_summary_height(self):
        card_w = self.card.width() if hasattr(self, "card") and self.card is not None and not sip.isdeleted(self.card) else 0
        target_w = max(180, card_w - 32)
        self._last_summary_card_w = card_w
        if getattr(self, "_summary_segments_container", None) and self._summary_segments_container.isVisible():
            total_h = 0
            spacing = self._summary_segments_layout.spacing()
            visible_count = 0
            for kind, w in self._summary_segment_widgets:
                if sip.isdeleted(w):
                    continue
                if kind == "text":
                    doc = w.document()
                    if doc:
                        doc.setDocumentMargin(4)
                        doc.setTextWidth(target_w)
                        ideal_h = int(doc.documentLayout().documentSize().height())
                        w.setFixedHeight(max(ideal_h + 10, 24))
                    total_h += w.height()
                else:
                    w.setFixedWidth(target_w)
                    if hasattr(w, "_adjust_height"):
                        try:
                            w._adjust_height()
                        except Exception:
                            w.adjustSize()
                    else:
                        w.adjustSize()
                    total_h += max(w.sizeHint().height(), w.height())
                visible_count += 1
            if visible_count > 1:
                total_h += spacing * (visible_count - 1)
            self._summary_segments_container.setFixedHeight(max(total_h + 8, 24))
            return

        doc = self.summary_browser.document()
        if not doc:
            return
        doc.setDocumentMargin(4)
        doc.setTextWidth(target_w)
        ideal_h = int(doc.documentLayout().documentSize().height())
        self.summary_browser.setFixedHeight(max(ideal_h + 10, 24))

    def _update_bubble_geometry(self):
        self._adjust_summary_height()
        if hasattr(self, "card_layout") and self.card_layout is not None:
            self.card_layout.activate()
        self.updateGeometry()
        p = self.parentWidget()
        if p and hasattr(p, "layout") and p.layout():
            p.layout().activate()

    def resizeEvent(self, event):  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        if sip.isdeleted(self):
            return
        card = getattr(self, "card", None)
        if card is None or sip.isdeleted(card):
            return
        card_w = card.width()
        if card_w > 0 and card_w != getattr(self, "_last_summary_card_w", -1):
            self._adjust_summary_height()
            if hasattr(self, "card_layout") and self.card_layout is not None:
                self.card_layout.activate()
            self.updateGeometry()

    def showEvent(self, event):  # noqa: N802 (Qt API)
        super().showEvent(event)
        if sip.isdeleted(self):
            return
        if not getattr(self, "_initial_geometry_synced", False):
            self._initial_geometry_synced = True
            QTimer.singleShot(0, self._safe_update_geometry_after_show)

    def _safe_update_geometry_after_show(self):
        if sip.isdeleted(self):
            return
        self._update_bubble_geometry()

    @staticmethod
    def _format_http_link(url: str) -> str:
        clean_url = url.strip()
        color = "#8AB4F8" if isDarkTheme() else "#2F5FBF"
        return (
            '<a href="' + clean_url + '" style="color:' + color + '; text-decoration:underline;" '
            'title="Открыть ссылку">' + clean_url + '</a>'
        )

    @classmethod
    def _markdown_to_html(cls, text: str) -> str:
        if not text:
            return ""
        normalized_text = (
            text.replace(chr(8232), "\n")
            .replace(chr(8233), "\n")
            .replace("\r\n", "\n")
        )
        escaped = html.escape(normalized_text)
        dark = isDarkTheme()
        code_bg = "#1E1E1E" if dark else "#F3F3F3"
        code_border = "#3A3A3A" if dark else "#D2D2D2"
        code_fg = "#E6E6E6" if dark else "#1F1F1F"
        inline_bg = "#2A2A2A" if dark else "#ECECEC"
        heading_color = "#F0F0F0" if dark else "#1F1F1F"
        link_color = "#8AB4F8" if dark else "#2F5FBF"

        def code_block_sub(match):
            code = match.group(1)
            return (
                f"<pre style='background-color:{code_bg}; border:1px solid {code_border}; "
                f"border-radius:6px; padding:8px; color:{code_fg}; "
                "font-family:Consolas, monospace; white-space:pre-wrap; "
                "word-break:break-word;'>" + code + "</pre>"
            )

        escaped = re.sub(
            r"```(?:[a-zA-Z0-9_-]+)?\n(.*?)```",
            code_block_sub,
            escaped,
            flags=re.DOTALL,
        )

        from utils.markdown_table_parser import parse_markdown_tables_to_qt_html
        escaped = parse_markdown_tables_to_qt_html(escaped)

        def inline_code_sub(match):
            inner = match.group(1)
            if re.fullmatch(r"https?://[^\s<>\[\]\"\'\)]+", inner.strip()):
                return cls._format_http_link(inner.strip())
            return (
                f"<code style='background-color:{inline_bg}; color:{code_fg}; font-size:0.92em; "
                "font-family:\"Cascadia Code\",\"JetBrains Mono\",Consolas,monospace;\'>"
                "&#8239;" + inner + "&#8239;</code>"
            )

        escaped = re.sub(r"`([^`]+)`", inline_code_sub, escaped)

        def path_link_sub(match):
            raw_path = match.group(1)
            raw_path = re.sub(r"(&(?:#x27|#39|quot|amp|lt|gt);|[,.;:!?\"\'])*$", "", raw_path)
            norm_path = raw_path.replace("\\", "/")
            return (
                '<a href="file:///' + norm_path + '" style="color:' + link_color + '; text-decoration:none;" '
                'title="Открыть файл в инспекторе">' + raw_path + '</a>'
            )

        escaped = re.sub(
            r"<a\b[^>]*>.*?</a>|(?<![a-zA-Z0-9_])((?:[a-zA-Z]:[\\/]|(?:workspace[\\/]))[^\s<>\[\]\"\'\)\(&;]+)",
            lambda m: m.group(0) if m.group(1) is None else path_link_sub(m),
            escaped,
        )
        escaped = re.sub(
            r"<a\b[^>]*>.*?</a>|(https?://[^\s<>\[\]\"\'\)]+)",
            lambda m: m.group(0) if m.group(1) is None else cls._format_http_link(m.group(1)),
            escaped,
        )

        escaped = re.sub(r"\*\*(.*?)\*\*", lambda m: "<strong>" + m.group(1) + "</strong>", escaped)
        escaped = re.sub(r"\*([^*]+)\*", lambda m: "<em>*" + m.group(1) + "*</em>", escaped)

        escaped = re.sub(
            r"^### (.*)$",
            lambda m: f"<h3 style='color:{heading_color}; font-size:1.03em; font-weight:600; margin-top:4px; margin-bottom:2px;'>" + m.group(1) + "</h3>",
            escaped,
            flags=re.MULTILINE,
        )
        escaped = re.sub(
            r"^## (.*)$",
            lambda m: f"<h2 style='color:{heading_color}; font-size:1.1em; font-weight:600; margin-top:6px; margin-bottom:2px;'>" + m.group(1) + "</h2>",
            escaped,
            flags=re.MULTILINE,
        )
        escaped = re.sub(
            r"^# (.*)$",
            lambda m: f"<h1 style='color:{heading_color}; font-size:1.2em; font-weight:700; margin-top:6px; margin-bottom:3px;'>" + m.group(1) + "</h1>",
            escaped,
            flags=re.MULTILINE,
        )

        escaped = re.sub(r"</h([123])>\n+", lambda m: "</h" + m.group(1) + ">", escaped)
        escaped = escaped.replace("\n", "<br>")
        return (
            '<div style="font-family: \'Segoe UI Variable Text\', \'Segoe UI\', sans-serif; '
            'line-height: 1.2; letter-spacing: -0.01em; overflow-wrap: break-word; '
            'word-break: break-word; margin: 0; padding: 0;">' + escaped + "</div>"
        )

"""
ui/components/chat_model_selector.py
====================================
Компактный визуальный каркас выбора модели и режима рассуждений
строго для текущего чата (кнопка-пилл в нижней панели + всплывающий поповер).

На этапе каркаса работает поверх локального ChatModelViewState без изменения
логики отправки запросов, маршрутизации моделей, config.json или сохранения сессий.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
import weakref

from PyQt6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QFontMetrics, QKeyEvent, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import ToolTipFilter, ToolTipPosition

import config
from ui.common.palette_utils import extract_adaptive_palette


def is_chat_model_thinking_capable(model_name: str) -> bool:
    """Определяет, поддерживает ли модель режим рассуждений по эвристике проекта."""
    clean = str(model_name or "").strip()
    if not clean:
        return False
    try:
        from ui.dialogs.gguf_catalog_dialog import is_thinking_model_name
        return bool(is_thinking_model_name(clean))
    except Exception:
        low = clean.lower()
        keywords = getattr(
            config,
            "THINKING_MODEL_KEYWORDS",
            ("r1", "qwq", "qwen3", "gemma-4", "gemma4", "think", "reasoning"),
        )
        return any(k in low for k in keywords)


def format_short_model_name(model_id: str, fallback: str = "Модель режима") -> str:
    """Форматирует компактное отображаемое имя модели для пилла и строк поповера."""
    raw = str(model_id or "").strip()
    if not raw:
        return fallback
    if raw.startswith("cloud::"):
        parts = raw.split("::", 2)
        raw = parts[2] if len(parts) == 3 else raw
    if "/" in raw:
        raw = raw.rsplit("/", 1)[-1]
    if raw.lower().endswith(".gguf"):
        raw = raw[:-5]
    return raw.strip() or fallback


def _hex_to_rgba(hex_color: str, alpha: float) -> str:
    """Конвертирует '#RRGGBB' в 'rgba(r, g, b, a)' для плавных полупрозрачных поверхностей."""
    c = QColor(hex_color)
    if not c.isValid():
        c = QColor("#161B26")
    a = max(0, min(255, int(round(alpha * 255))))
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {a})"


@dataclass
class ChatModelOption:
    """Элемент списка моделей для локального UI-состояния чата."""

    model_id: str
    display_name: str
    is_cloud: bool = False
    is_thinking: bool = False


@dataclass
class ChatModelViewState:
    """
    Локальное UI-состояние пилла и поповера для текущего чата.
    Не изменяет config.json и не пишет в сессию на уровне каркаса.
    """

    default_model_id: str = ""
    default_model_label: str = "По умолчанию режима"
    selected_model_id: str = ""  # "" означает использование дефолта режима
    thinking_mode: str = "auto"  # "auto" | "on" | "off"
    available_models: List[ChatModelOption] = field(default_factory=list)

    def effective_model_id(self) -> str:
        return (self.selected_model_id or self.default_model_id or "").strip()

    def effective_display_name(self) -> str:
        eff_id = self.effective_model_id()
        if not eff_id:
            return self.default_model_label
        for opt in self.available_models:
            if opt.model_id == eff_id and opt.display_name:
                return opt.display_name
        return format_short_model_name(eff_id, fallback=self.default_model_label)

    def is_effective_thinking_model(self) -> bool:
        eff_id = self.effective_model_id()
        for opt in self.available_models:
            if opt.model_id == eff_id:
                return bool(opt.is_thinking or is_chat_model_thinking_capable(eff_id))
        return is_chat_model_thinking_capable(eff_id)

    def thinking_label(self) -> str:
        mode = (self.thinking_mode or "auto").strip().lower()
        if mode == "on":
            return "Включены"
        if mode == "off":
            return "Выключены"
        return "Авто"

    def thinking_pill_badge(self) -> str:
        if not self.is_effective_thinking_model():
            return ""
        mode = (self.thinking_mode or "auto").strip().lower()
        if mode == "on":
            return "Вкл."
        if mode == "off":
            return "Выкл."
        return ""

    @classmethod
    def build_preview_state(cls, window: Optional[Any] = None) -> "ChatModelViewState":
        """
        Собирает начальное read-only состояние из текущей конфигурации/диска
        с безопасным fallback на демо-список моделей для автономной проверки UI.
        """
        cfg: Dict[str, Any] = {}
        try:
            app_cfg = getattr(window, "app_config", None) if window is not None else None
            if isinstance(app_cfg, dict) and app_cfg:
                cfg = dict(app_cfg)
            else:
                from utils.config_manager import ConfigManager
                loaded = ConfigManager.load_config()
                if isinstance(loaded, dict):
                    cfg = loaded
        except Exception:
            cfg = {}

        mode = str(getattr(window, "current_mode", "assistant") or "assistant").strip().lower()
        default_id = ""
        try:
            from utils.config_manager import get_mode_model_from_config
            default_id = str(get_mode_model_from_config(cfg, mode) or "").strip()
        except Exception:
            default_id = ""

        if not default_id and window is not None:
            default_id = str(getattr(window, "active_lms_model", "") or "").strip()

        options: List[ChatModelOption] = []
        seen_ids = set()

        def _append_opt(mid: str, disp: Optional[str] = None, is_cloud: bool = False) -> None:
            clean_id = str(mid or "").strip()
            if not clean_id or clean_id in seen_ids:
                return
            seen_ids.add(clean_id)
            label = (disp or "").strip() or format_short_model_name(clean_id)
            options.append(
                ChatModelOption(
                    model_id=clean_id,
                    display_name=label,
                    is_cloud=is_cloud,
                    is_thinking=is_chat_model_thinking_capable(clean_id),
                )
            )

        # Read-only сбор доступных локальных и облачных моделей (без записи в конфиг)
        try:
            from utils.config_manager import (
                get_available_cloud_model_refs,
                get_cloud_model_display_name,
            )
            for cref in get_available_cloud_model_refs(cfg, prune=False):
                _append_opt(cref, get_cloud_model_display_name(cref, cfg), is_cloud=True)
        except Exception:
            pass

        try:
            from services.server_config import ServerConfigResolver
            discovered = ServerConfigResolver.discover_gguf_models()
            if isinstance(discovered, dict):
                for m_key in discovered.keys():
                    _append_opt(str(m_key), format_short_model_name(str(m_key)), is_cloud=False)
        except Exception:
            pass

        if default_id and default_id not in seen_ids:
            is_cl = default_id.startswith("cloud::")
            _append_opt(default_id, format_short_model_name(default_id), is_cloud=is_cl)

        # Fallback-заглушки, если на машине нет скачанных GGUF и облачных ключей
        if not options:
            demo_models = (
                "Qwen3-8B-Instruct-Q4_K_M.gguf",
                "DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf",
                "Gemma-4-E4B-it-Q4_K_M.gguf",
                "Llama-3.1-8B-Instruct-Q4_K_M.gguf",
            )
            for dm in demo_models:
                _append_opt(dm, format_short_model_name(dm), is_cloud=False)
            if not default_id:
                default_id = demo_models[0]

        default_label = (
            format_short_model_name(default_id)
            if default_id
            else "По умолчанию режима"
        )
        return cls(
            default_model_id=default_id,
            default_model_label=default_label,
            selected_model_id="",
            thinking_mode="auto",
            available_models=options,
        )


class ChatModelPillButton(QFrame):
    """
    Компактная кнопка-пилл внутри контейнера ввода слева от кнопки отправки:
    отображает короткое имя модели, индикатор рассуждений и шеврон ⌃.
    """

    clicked = pyqtSignal()
    size_changed = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("ChatModelPillButton")
        self.setFixedHeight(30)
        self.setMinimumWidth(84)
        self.setMaximumWidth(205)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._is_open: bool = False
        self._is_busy: bool = False
        self._base_tooltip: str = ""
        self._full_model_name: str = "Модель режима"
        self._state: ChatModelViewState = ChatModelViewState()
        self._accent_color: str = "#6366F1"
        self._text_primary: str = "#F8FAFC"
        self._text_secondary: str = "#94A3B8"

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(9, 0, 7, 0)
        self._layout.setSpacing(4)

        self._model_lbl = QLabel(self)
        self._model_lbl.setObjectName("ChatModelPillLabel")
        self._model_lbl.setMinimumWidth(0)
        self._model_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._layout.addWidget(self._model_lbl, stretch=1)

        self._thinking_badge = QLabel(self)
        self._thinking_badge.setObjectName("ChatModelThinkingBadge")
        self._thinking_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._thinking_badge.setVisible(False)
        self._layout.addWidget(self._thinking_badge, stretch=0)

        self._chevron_lbl = QLabel("⌄", self)
        self._chevron_lbl.setObjectName("ChatModelPillChevron")
        self._chevron_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._layout.addWidget(self._chevron_lbl, stretch=0)

        self.installEventFilter(ToolTipFilter(self, showDelay=300, position=ToolTipPosition.TOP))
        self._apply_style()
        self.set_state(self._state)

    def apply_palette(self, palette: dict) -> None:
        self._accent_color = str(palette.get("accent", "#6366F1"))
        self._text_primary = str(palette.get("text_primary", "#F8FAFC"))
        self._text_secondary = str(palette.get("text_secondary", "#94A3B8"))
        self._apply_style()

    def set_open(self, is_open: bool) -> None:
        self._is_open = bool(is_open)
        self._chevron_lbl.setText("⌃" if self._is_open else "⌄")
        self._apply_style()

    def set_busy(self, is_busy: bool) -> None:
        self._is_busy = bool(is_busy)
        self.setEnabled(not self._is_busy)
        self.setCursor(
            QCursor(Qt.CursorShape.ArrowCursor if self._is_busy else Qt.CursorShape.PointingHandCursor)
        )
        if self._is_busy:
            self.set_open(False)
            self.setToolTip("Смена модели недоступна во время генерации")
        else:
            self.setToolTip(self._base_tooltip)
            self._apply_style()

    def set_state(self, state: ChatModelViewState) -> None:
        self._state = state
        self._full_model_name = state.effective_display_name()
        badge = state.thinking_pill_badge()

        if badge:
            self._thinking_badge.setText(badge)
            if state.thinking_mode == "on":
                self._thinking_badge.setStyleSheet(
                    "background-color: rgba(0, 240, 255, 0.14); "
                    "color: #00F0FF; "
                    "border: none; "
                    "border-radius: 5px; "
                    "padding: 1px 5px; "
                    "font-family: 'Segoe UI', sans-serif; "
                    "font-size: 10px; "
                    "font-weight: 600;"
                )
            else:
                self._thinking_badge.setStyleSheet(
                    "background-color: rgba(255, 255, 255, 0.06); "
                    "color: #94A3B8; "
                    "border: none; "
                    "border-radius: 5px; "
                    "padding: 1px 5px; "
                    "font-family: 'Segoe UI', sans-serif; "
                    "font-size: 10px; "
                    "font-weight: 500;"
                )
            self._thinking_badge.adjustSize()
            self._thinking_badge.setFixedWidth(self._thinking_badge.sizeHint().width())
            self._thinking_badge.setVisible(True)
        else:
            self._thinking_badge.clear()
            self._thinking_badge.setMinimumWidth(0)
            self._thinking_badge.setMaximumWidth(16777215)
            self._thinking_badge.setVisible(False)

        eff_id = state.effective_model_id() or self._full_model_name
        think_tip = (
            f"\nРассуждения: {state.thinking_label()}"
            if state.is_effective_thinking_model()
            else ""
        )
        self._base_tooltip = f"Модель для этого чата: {eff_id}{think_tip}"
        self.setToolTip(
            "Смена модели недоступна во время генерации"
            if self._is_busy
            else self._base_tooltip
        )

        self._update_elided_text()
        self.updateGeometry()
        self.size_changed.emit()

    def sizeHint(self) -> QSize:
        margins = self._layout.contentsMargins()
        fm = QFontMetrics(self._model_lbl.font())
        text_w = fm.horizontalAdvance(self._full_model_name)
        extra = margins.left() + margins.right() + self._chevron_lbl.sizeHint().width() + self._layout.spacing()
        if not self._thinking_badge.isHidden():
            extra += self._thinking_badge.sizeHint().width() + self._layout.spacing()
        total = max(self.minimumWidth(), min(self.maximumWidth(), text_w + extra + 4))
        return QSize(total, self.height())

    def _update_elided_text(self) -> None:
        margins = self._layout.contentsMargins()
        reserved = margins.left() + margins.right() + self._chevron_lbl.sizeHint().width() + self._layout.spacing()
        if not self._thinking_badge.isHidden():
            reserved += self._thinking_badge.sizeHint().width() + self._layout.spacing()

        avail_max = max(38, self.maximumWidth() - reserved)
        avail_cur = max(38, (self.width() if self.width() > 0 else self.maximumWidth()) - reserved)
        avail_w = min(avail_max, avail_cur)

        fm = QFontMetrics(self._model_lbl.font())
        elided = fm.elidedText(self._full_model_name, Qt.TextElideMode.ElideRight, avail_w)
        self._model_lbl.setText(elided)

    def _apply_style(self) -> None:
        if self._is_busy:
            bg = "transparent"
            bg_hover = "transparent"
            text_color = _hex_to_rgba(self._text_secondary, 0.55)
            chevron_color = _hex_to_rgba(self._text_secondary, 0.50)
        elif self._is_open:
            bg = _hex_to_rgba(self._accent_color, 0.16)
            bg_hover = _hex_to_rgba(self._accent_color, 0.22)
            text_color = self._text_primary
            chevron_color = self._accent_color
        else:
            bg = "transparent"
            bg_hover = _hex_to_rgba(self._text_primary, 0.08)
            text_color = self._text_secondary
            chevron_color = _hex_to_rgba(self._text_secondary, 0.85)

        self.setStyleSheet(f"""
            QFrame#ChatModelPillButton {{
                background-color: {bg};
                border: none;
                border-radius: 9px;
            }}
            QFrame#ChatModelPillButton:hover {{
                background-color: {bg_hover};
                border: none;
            }}
            QLabel#ChatModelPillLabel {{
                background: transparent;
                border: none;
                color: {text_color};
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 11.5px;
                font-weight: 500;
            }}
            QLabel#ChatModelPillChevron {{
                background: transparent;
                border: none;
                color: {chevron_color};
                font-family: 'Segoe UI', sans-serif;
                font-size: 11px;
                font-weight: 600;
                padding-top: 1px;
            }}
        """)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_elided_text()

    def mouseReleaseEvent(self, event) -> None:
        if self._is_busy or not self.isEnabled():
            event.ignore()
            return
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _AutoFitStackedWidget(QStackedWidget):
    """QStackedWidget, подстраивающий размер поповера строго под текущий активный экран."""

    def sizeHint(self) -> QSize:
        cur = self.currentWidget()
        return cur.sizeHint() if cur is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        cur = self.currentWidget()
        return cur.minimumSizeHint() if cur is not None else super().minimumSizeHint()


class _PopoverOptionRow(QFrame):
    """Интерактивная строка меню поповера без жёсткой рамки и с плавной подсветкой."""

    clicked = pyqtSignal()

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        right_text: str = "",
        right_accent: bool = False,
        is_selected: bool = False,
        show_chevron: bool = False,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setProperty("class", "PopoverOptionRow")
        self.setProperty("selected", bool(is_selected))
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setMinimumHeight(46 if subtitle else 34)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(8)

        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(2)

        self.lbl_title = QLabel(title, self)
        self.lbl_title.setProperty("role", "row_title")
        self.lbl_title.setMinimumWidth(0)
        left_col.addWidget(self.lbl_title)

        self.lbl_subtitle = QLabel(subtitle, self)
        self.lbl_subtitle.setProperty("role", "row_sub")
        self.lbl_subtitle.setWordWrap(True)
        self.lbl_subtitle.setVisible(bool(subtitle))
        left_col.addWidget(self.lbl_subtitle)

        lay.addLayout(left_col, stretch=1)

        self.lbl_right = QLabel(right_text, self)
        self.lbl_right.setProperty("role", "row_right_accent" if right_accent else "row_right")
        self.lbl_right.setVisible(bool(right_text))
        self.lbl_right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.lbl_right, stretch=0)

        self.lbl_check = QLabel("✓" if is_selected else "", self)
        self.lbl_check.setProperty("role", "row_check")
        self.lbl_check.setVisible(bool(is_selected))
        lay.addWidget(self.lbl_check, stretch=0)

        self.lbl_chevron = QLabel("›" if show_chevron else "", self)
        self.lbl_chevron.setProperty("role", "row_chevron")
        self.lbl_chevron.setVisible(bool(show_chevron))
        lay.addWidget(self.lbl_chevron, stretch=0)

        self._raw_title = title
        self._max_title_px = 145 if right_text else 205

    def click(self) -> None:
        self.clicked.emit()

    def mouseReleaseEvent(self, event) -> None:
        if not self.isEnabled():
            event.ignore()
            return
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def set_title_elided(self, max_px: Optional[int] = None) -> None:
        limit = max_px or self._max_title_px
        fm = QFontMetrics(self.lbl_title.font())
        self.lbl_title.setText(fm.elidedText(self._raw_title, Qt.TextElideMode.ElideRight, limit))


class ChatModelPopover(QFrame):
    """
    Всплывающий поповер переключения модели и режима рассуждений строго для текущего чата.
    Оформлен в адаптивной палитре окна «Настройки» с мягким полупрозрачным фоном и тенью.
    """

    model_selected = pyqtSignal(str)
    thinking_mode_selected = pyqtSignal(str)
    closed = pyqtSignal()

    PAGE_MAIN = 0
    PAGE_MODELS = 1
    PAGE_THINKING = 2

    SOURCE_FILTER_ALL = "all"
    SOURCE_FILTER_LOCAL = "local"
    SOURCE_FILTER_CLOUD = "cloud"

    def __init__(
        self,
        window: Optional[QWidget] = None,
        target_input: Optional[QWidget] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._window_ref = window
        self._target_input = target_input
        self._state: ChatModelViewState = ChatModelViewState()
        self._source_filter: str = self.SOURCE_FILTER_ALL
        self._filter_buttons: Dict[str, QPushButton] = {}
        self._current_palette: Dict[str, str] = {}
        self._should_restore_focus: bool = True

        self.setObjectName("ChatModelPopover")
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(266)

        self._setup_ui()
        self.update_adaptive_palette()

    def _resolve_wallpaper_pixmap(self) -> Optional[QPixmap]:
        win = self._window_ref or self.parent()
        while win is not None:
            pix = getattr(win, "background_pixmap", None)
            if pix is not None and not pix.isNull():
                return pix
            cache_pix = getattr(win, "_bg_render_cache", None)
            if cache_pix is not None and not cache_pix.isNull():
                return cache_pix
            win = getattr(win, "window", None) or (win.parent() if hasattr(win, "parent") else None)
        return None

    def update_adaptive_palette(self) -> None:
        """Пересчитывает адаптивную палитру под текущие обои и переводит цвета в мягкие rgba."""
        pixmap = self._resolve_wallpaper_pixmap()
        palette = extract_adaptive_palette(pixmap)
        self._current_palette = palette

        surface_bg = _hex_to_rgba(palette["bg"], 0.78)
        row_bg = _hex_to_rgba(palette["card"], 0.34)
        row_hover = _hex_to_rgba(palette["card_hover"], 0.66)
        row_selected = _hex_to_rgba(palette["accent"], 0.20)
        row_selected_hover = _hex_to_rgba(palette["accent"], 0.30)
        filter_bar_bg = _hex_to_rgba(palette["card"], 0.38)
        filter_hover_bg = _hex_to_rgba(palette["card_hover"], 0.50)
        filter_active_bg = _hex_to_rgba(palette["accent"], 0.26)
        filter_active_hover_bg = _hex_to_rgba(palette["accent"], 0.34)
        back_hover = _hex_to_rgba(palette["card_hover"], 0.55)
        text_primary = palette["text_primary"]
        text_secondary = palette["text_secondary"]
        accent = palette["accent"]

        self.setStyleSheet(f"""
            QFrame#ChatModelPopover {{
                background: transparent;
                border: none;
            }}
            QFrame#ChatModelPopoverSurface {{
                background-color: {surface_bg};
                border: none;
                border-radius: 12px;
            }}
            QLabel#PopoverScopeLabel {{
                background: transparent;
                border: none;
                color: {text_secondary};
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 11px;
                font-weight: 600;
            }}
            QLabel#PopoverSubTitleLabel {{
                background: transparent;
                border: none;
                color: {text_primary};
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#PopoverBackBtn {{
                background-color: transparent;
                border: none;
                border-radius: 6px;
                color: {text_secondary};
                font-family: 'Segoe UI', sans-serif;
                font-size: 12px;
                font-weight: 600;
                padding: 3px 8px;
                text-align: left;
            }}
            QPushButton#PopoverBackBtn:hover {{
                background-color: {back_hover};
                color: {text_primary};
            }}
            QScrollArea#PopoverModelsScroll,
            QStackedWidget#PopoverStack,
            QWidget#PopoverPage {{
                background: transparent;
                border: none;
            }}
            QFrame#PopoverSourceFilterBar {{
                background-color: {filter_bar_bg};
                border: none;
                border-radius: 9px;
            }}
            QPushButton.PopoverFilterBtn {{
                background-color: transparent;
                border: none;
                border-radius: 7px;
                color: {text_secondary};
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 11px;
                font-weight: 500;
                padding: 4px 8px;
            }}
            QPushButton.PopoverFilterBtn:hover {{
                background-color: {filter_hover_bg};
                color: {text_primary};
            }}
            QPushButton.PopoverFilterBtn[active="true"] {{
                background-color: {filter_active_bg};
                color: {text_primary};
                font-weight: 600;
            }}
            QPushButton.PopoverFilterBtn[active="true"]:hover {{
                background-color: {filter_active_hover_bg};
                color: {text_primary};
            }}
            QLabel#PopoverEmptyLabel {{
                background-color: {row_bg};
                border: none;
                border-radius: 8px;
                color: {text_secondary};
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 11.5px;
                padding: 12px 10px;
            }}
            QWidget#PopoverModelsViewport,
            QWidget#PopoverModelsList {{
                background: transparent;
                border: none;
            }}
            QFrame.PopoverOptionRow {{
                background-color: {row_bg};
                border: none;
                border-radius: 8px;
            }}
            QFrame.PopoverOptionRow:hover {{
                background-color: {row_hover};
                border: none;
            }}
            QFrame.PopoverOptionRow[selected="true"] {{
                background-color: {row_selected};
                border: none;
            }}
            QFrame.PopoverOptionRow[selected="true"]:hover {{
                background-color: {row_selected_hover};
                border: none;
            }}
            QLabel[role="row_title"] {{
                background: transparent;
                color: {text_primary};
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 12px;
                font-weight: 600;
            }}
            QLabel[role="row_sub"] {{
                background: transparent;
                color: {text_secondary};
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 11px;
            }}
            QLabel[role="row_right"] {{
                background: transparent;
                color: {text_secondary};
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 11px;
                font-weight: 500;
            }}
            QLabel[role="row_right_accent"] {{
                background: transparent;
                color: #00F0FF;
                font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
                font-size: 11px;
                font-weight: 600;
            }}
            QLabel[role="row_check"] {{
                background: transparent;
                color: {accent};
                font-size: 12px;
                font-weight: 700;
            }}
            QLabel[role="row_chevron"] {{
                background: transparent;
                color: {text_secondary};
                font-size: 14px;
                font-weight: 600;
                padding-bottom: 1px;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 5px;
                margin: 2px 0px;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(148, 163, 184, 0.35);
                border-radius: 2px;
                min-height: 20px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
                border: none;
                height: 0px;
            }}
        """)

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._surface = QFrame(self)
        self._surface.setObjectName("ChatModelPopoverSurface")

        surf_lay = QVBoxLayout(self._surface)
        surf_lay.setContentsMargins(8, 8, 8, 8)
        surf_lay.setSpacing(5)

        # Верхняя строка: метка области действия / навигация подэкранов
        header_row = QHBoxLayout()
        header_row.setContentsMargins(2, 0, 2, 0)
        header_row.setSpacing(6)

        self._btn_back = QPushButton("‹ Назад", self._surface)
        self._btn_back.setObjectName("PopoverBackBtn")
        self._btn_back.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._btn_back.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_back.setVisible(False)
        self._btn_back.clicked.connect(lambda: self._switch_page(self.PAGE_MAIN))
        header_row.addWidget(self._btn_back, stretch=0)

        self._lbl_header_sub = QLabel("", self._surface)
        self._lbl_header_sub.setObjectName("PopoverSubTitleLabel")
        self._lbl_header_sub.setVisible(False)
        header_row.addWidget(self._lbl_header_sub, stretch=0)

        self._lbl_scope = QLabel("Только для этого чата", self._surface)
        self._lbl_scope.setObjectName("PopoverScopeLabel")
        header_row.addWidget(self._lbl_scope, stretch=1)
        surf_lay.addLayout(header_row)

        # Стек экранов (0: Главный, 1: Выбор модели, 2: Режим рассуждений)
        self._stack = _AutoFitStackedWidget(self._surface)
        self._stack.setObjectName("PopoverStack")
        surf_lay.addWidget(self._stack)

        # --- Экран 0: Главный ---
        self._page_main = QWidget(self._stack)
        self._page_main.setObjectName("PopoverPage")
        self._main_lay = QVBoxLayout(self._page_main)
        self._main_lay.setContentsMargins(0, 0, 0, 0)
        self._main_lay.setSpacing(4)
        self._stack.addWidget(self._page_main)

        # --- Экран 1: Выбор модели ---
        self._page_models = QWidget(self._stack)
        self._page_models.setObjectName("PopoverPage")
        models_lay = QVBoxLayout(self._page_models)
        models_lay.setContentsMargins(0, 0, 0, 0)
        models_lay.setSpacing(5)

        self._filter_bar = QFrame(self._page_models)
        self._filter_bar.setObjectName("PopoverSourceFilterBar")
        filter_lay = QHBoxLayout(self._filter_bar)
        filter_lay.setContentsMargins(3, 3, 3, 3)
        filter_lay.setSpacing(3)

        filter_defs = (
            (self.SOURCE_FILTER_ALL, "Все", "Показать все доступные модели"),
            (self.SOURCE_FILTER_LOCAL, "Локальные", "Показать только локальные модели на ПК"),
            (self.SOURCE_FILTER_CLOUD, "Облачные", "Показать только облачные API-модели"),
        )
        for key, label, tip in filter_defs:
            btn = QPushButton(label, self._filter_bar)
            btn.setProperty("class", "PopoverFilterBtn")
            btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, k=key: self.set_source_filter(k))
            filter_lay.addWidget(btn, stretch=1)
            self._filter_buttons[key] = btn

        self._update_filter_buttons_style()
        models_lay.addWidget(self._filter_bar, stretch=0)

        self._models_scroll = QScrollArea(self._page_models)
        self._models_scroll.setObjectName("PopoverModelsScroll")
        self._models_scroll.setWidgetResizable(True)
        self._models_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._models_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._models_scroll.setMaximumHeight(290)
        self._models_scroll.viewport().setObjectName("PopoverModelsViewport")

        self._models_list_w = QWidget(self._models_scroll)
        self._models_list_w.setObjectName("PopoverModelsList")
        self._models_list_lay = QVBoxLayout(self._models_list_w)
        self._models_list_lay.setContentsMargins(0, 0, 0, 0)
        self._models_list_lay.setSpacing(4)
        self._models_scroll.setWidget(self._models_list_w)
        models_lay.addWidget(self._models_scroll)
        self._stack.addWidget(self._page_models)

        # --- Экран 2: Режим рассуждений ---
        self._page_thinking = QWidget(self._stack)
        self._page_thinking.setObjectName("PopoverPage")
        self._thinking_lay = QVBoxLayout(self._page_thinking)
        self._thinking_lay.setContentsMargins(0, 0, 0, 0)
        self._thinking_lay.setSpacing(4)
        self._stack.addWidget(self._page_thinking)

        root.addWidget(self._surface)

    def set_state(self, state: ChatModelViewState) -> None:
        self._state = state
        self._rebuild_main_page()
        self._rebuild_models_page()
        self._rebuild_thinking_page()
        self._adjust_popover_height()

    def _clear_layout(self, lay: QVBoxLayout) -> None:
        while lay.count() > 0:
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def _rebuild_main_page(self) -> None:
        self._clear_layout(self._main_lay)

        eff_name = self._state.effective_display_name()
        self._row_model = _PopoverOptionRow(
            title="Модель",
            subtitle="",
            right_text=eff_name,
            show_chevron=True,
            parent=self._page_main,
        )
        fm = QFontMetrics(self._row_model.lbl_right.font())
        self._row_model.lbl_right.setText(fm.elidedText(eff_name, Qt.TextElideMode.ElideRight, 138))
        self._row_model.clicked.connect(lambda: self._switch_page(self.PAGE_MODELS))
        self._main_lay.addWidget(self._row_model)

        is_thinking = self._state.is_effective_thinking_model()
        self._row_thinking = _PopoverOptionRow(
            title="Рассуждения",
            subtitle="",
            right_text=self._state.thinking_label(),
            right_accent=(self._state.thinking_mode == "on"),
            show_chevron=True,
            parent=self._page_main,
        )
        self._row_thinking.setVisible(is_thinking)
        self._row_thinking.clicked.connect(lambda: self._switch_page(self.PAGE_THINKING))
        self._main_lay.addWidget(self._row_thinking)

    def source_filter(self) -> str:
        return self._source_filter

    def set_source_filter(self, source_filter: str) -> None:
        norm = str(source_filter or self.SOURCE_FILTER_ALL).strip().lower()
        if norm not in (self.SOURCE_FILTER_ALL, self.SOURCE_FILTER_LOCAL, self.SOURCE_FILTER_CLOUD):
            norm = self.SOURCE_FILTER_ALL
        if norm == self._source_filter:
            return
        self._source_filter = norm
        self._update_filter_buttons_style()
        self._rebuild_models_page()
        self._adjust_popover_height()
        if self.isVisible():
            self._reposition_to_anchor()

    def _update_filter_buttons_style(self) -> None:
        for key, btn in self._filter_buttons.items():
            is_active = (key == self._source_filter)
            btn.setProperty("active", is_active)
            style = btn.style()
            if style is not None:
                style.unpolish(btn)
                style.polish(btn)
            btn.update()

    def _rebuild_models_page(self) -> None:
        self._clear_layout(self._models_list_lay)

        default_id = str(self._state.default_model_id or "").strip()
        default_is_cloud = (
            any(opt.model_id == default_id and opt.is_cloud for opt in self._state.available_models)
            or default_id.startswith("cloud::")
        )
        show_default_row = (
            self._source_filter == self.SOURCE_FILTER_ALL
            or (self._source_filter == self.SOURCE_FILTER_CLOUD and default_is_cloud)
            or (self._source_filter == self.SOURCE_FILTER_LOCAL and bool(default_id) and not default_is_cloud)
        )

        if show_default_row:
            is_default_active = not bool(self._state.selected_model_id)
            row_def = _PopoverOptionRow(
                title="По умолчанию режима",
                subtitle=self._state.default_model_label if default_id else "",
                is_selected=is_default_active,
                parent=self._models_list_w,
            )
            row_def.set_title_elided(200)
            row_def.clicked.connect(lambda: self._select_model(""))
            self._models_list_lay.addWidget(row_def)

        if self._source_filter == self.SOURCE_FILTER_LOCAL:
            filtered_opts = [opt for opt in self._state.available_models if not opt.is_cloud]
        elif self._source_filter == self.SOURCE_FILTER_CLOUD:
            filtered_opts = [opt for opt in self._state.available_models if opt.is_cloud]
        else:
            filtered_opts = list(self._state.available_models)

        for opt in filtered_opts:
            tags: List[str] = []
            if opt.is_thinking:
                tags.append("думающая")
            tags.append("облако" if opt.is_cloud else "локальная")
            sub = " • ".join(tags)
            row = _PopoverOptionRow(
                title=opt.display_name,
                subtitle=sub,
                is_selected=(self._state.selected_model_id == opt.model_id),
                parent=self._models_list_w,
            )
            row.setToolTip(opt.model_id)
            row.set_title_elided(200)
            row.clicked.connect(lambda _=False, mid=opt.model_id: self._select_model(mid))
            self._models_list_lay.addWidget(row)

        if not filtered_opts:
            if self._source_filter == self.SOURCE_FILTER_LOCAL:
                empty_text = "Локальные модели на ПК не найдены"
            elif self._source_filter == self.SOURCE_FILTER_CLOUD:
                empty_text = "Облачные модели не настроены"
            else:
                empty_text = "Доступные модели не найдены"
            empty_lbl = QLabel(empty_text, self._models_list_w)
            empty_lbl.setObjectName("PopoverEmptyLabel")
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setWordWrap(True)
            self._models_list_lay.addWidget(empty_lbl)

        self._models_list_lay.addStretch(1)

    def _rebuild_thinking_page(self) -> None:
        self._clear_layout(self._thinking_lay)

        choices = (
            ("auto", "Авто"),
            ("on", "Включены"),
            ("off", "Выключены"),
        )
        cur_mode = (self._state.thinking_mode or "auto").strip().lower()
        for key, title in choices:
            row = _PopoverOptionRow(
                title=title,
                subtitle="",
                is_selected=(cur_mode == key),
                parent=self._page_thinking,
            )
            row.clicked.connect(lambda _=False, m=key: self._select_thinking_mode(m))
            self._thinking_lay.addWidget(row)

    def _switch_page(self, page_index: int) -> None:
        self._stack.setCurrentIndex(page_index)
        if page_index == self.PAGE_MAIN:
            self._btn_back.setVisible(False)
            self._lbl_header_sub.setVisible(False)
            self._lbl_scope.setVisible(True)
            self._lbl_scope.setText("Только для этого чата")
        elif page_index == self.PAGE_MODELS:
            self._btn_back.setVisible(True)
            self._lbl_header_sub.setVisible(True)
            self._lbl_header_sub.setText("Модель")
            self._lbl_scope.setVisible(False)
        else:
            self._btn_back.setVisible(True)
            self._lbl_header_sub.setVisible(True)
            self._lbl_header_sub.setText("Рассуждения")
            self._lbl_scope.setVisible(False)

        self._adjust_popover_height()
        self._reposition_to_anchor()

    def _adjust_popover_height(self) -> None:
        if self._stack.currentIndex() == self.PAGE_MODELS:
            self._models_list_w.ensurePolished()
            items_h = 0
            for i in range(self._models_list_lay.count()):
                w = self._models_list_lay.itemAt(i).widget()
                if w is not None:
                    w.ensurePolished()
                    items_h += max(w.sizeHint().height(), w.height()) + self._models_list_lay.spacing()
            self._models_list_lay.activate()
            self._models_list_w.adjustSize()
            content_h = max(self._models_list_w.sizeHint().height(), items_h)
            self._models_scroll.setFixedHeight(max(68, min(290, content_h + 12)))
        self._stack.updateGeometry()
        if self._surface.layout() is not None:
            self._surface.layout().activate()
        self._surface.adjustSize()
        if self.layout() is not None:
            self.layout().activate()
        self.adjustSize()

    def _select_model(self, model_id: str) -> None:
        self.model_selected.emit(model_id)
        self.close()

    def _select_thinking_mode(self, mode: str) -> None:
        self.thinking_mode_selected.emit(mode)
        self.close()

    def show_above_widget(
        self,
        anchor_widget: QWidget,
        align_widget: Optional[QWidget] = None,
    ) -> None:
        """Показывает поповер над якорем с выравниванием и клампингом в пределах экрана."""
        self._last_anchor = weakref.ref(anchor_widget)
        self._last_align = weakref.ref(align_widget or anchor_widget)
        self._should_restore_focus = True

        self.update_adaptive_palette()
        self._switch_page(self.PAGE_MAIN)
        self.ensurePolished()
        self._reposition_to_anchor()
        self.show()
        self._reposition_to_anchor()
        self.raise_()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._reposition_to_anchor()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.isVisible() and event.size() != event.oldSize():
            self._reposition_to_anchor()

    def _reposition_to_anchor(self) -> None:
        anchor_ref = getattr(self, "_last_anchor", None)
        align_ref = getattr(self, "_last_align", None)
        anchor_w = anchor_ref() if anchor_ref is not None else None
        align_w = align_ref() if align_ref is not None else anchor_w
        if anchor_w is None:
            return

        self._adjust_popover_height()
        hint_sz = self.sizeHint()
        pop_w = self.width() if self.width() > 0 else hint_sz.width()
        pop_h = max(self.height(), hint_sz.height()) if self.isVisible() else hint_sz.height()

        anchor_top_left = anchor_w.mapToGlobal(QPoint(0, 0))
        align_right_x = align_w.mapToGlobal(QPoint(align_w.width(), 0)).x()

        # Выравниваем по правому краю пилла (с сохранением в границах экрана)
        target_x = align_right_x - pop_w
        target_y = anchor_top_left.y() - pop_h - 10

        screen = QApplication.screenAt(anchor_top_left) or QApplication.primaryScreen()
        if screen is not None:
            avail: QRect = screen.availableGeometry()
            target_x = max(avail.left() + 8, min(target_x, avail.right() - pop_w - 8))
            if target_y < avail.top() + 8:
                below_y = anchor_top_left.y() + anchor_w.height() + 6
                if below_y + pop_h <= avail.bottom() - 8:
                    target_y = below_y
                else:
                    target_y = avail.top() + 8
        else:
            target_x = max(8, target_x)
            target_y = max(8, target_y)

        self.move(target_x, target_y)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.end()
        super().paintEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.closed.emit()
        if self._should_restore_focus and self._target_input is not None:
            input_ref = weakref.ref(self._target_input)

            def _restore():
                inp = input_ref()
                if inp is not None:
                    try:
                        if inp.isVisible():
                            inp.setFocus()
                    except RuntimeError:
                        pass

            QTimer.singleShot(0, _restore)

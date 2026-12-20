"""Fluent web-search controls shared by the chat header flyout and settings page."""

from __future__ import annotations

from typing import Any, Dict, Optional, Set

from PyQt6.QtCore import QPoint, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    FluentIcon as FIF,
    IconWidget,
    MenuAnimationManager,
    MenuAnimationType,
    PasswordLineEdit,
    PushButton,
    RoundMenu,
    SwitchButton,
    TransparentToolButton,
)

from services.web_search import (
    PROVIDER_MODES,
    PROVIDER_MODE_LABELS,
    clear_tavily_api_key,
    get_web_search_status,
    save_tavily_api_key,
    set_web_search_enabled,
    set_web_search_provider_mode,
    test_tavily_api_key,
)


_ACTIVE_TEST_THREADS: Set[Any] = set()

WEB_SEARCH_POPUP_MARGIN_RIGHT = 14


def _popup_shadow_insets(menu: Any) -> tuple[int, int]:
    """Left/right shadow insets reserved by qfluentwidgets.RoundMenu's layout."""
    try:
        layout = menu.layout()
        if layout is None:
            return 0, 0
        margins = layout.contentsMargins()
        return max(0, int(margins.left())), max(0, int(margins.right()))
    except Exception:
        return 0, 0


def _popup_available_rect(anchor_button: Any, parent_window: Any) -> Any:
    """Intersection of the parent window frame and the active screen's available area."""
    window_rect = None
    for getter_name in ("frameGeometry", "geometry"):
        if parent_window is None or not hasattr(parent_window, getter_name):
            continue
        try:
            candidate = getattr(parent_window, getter_name)()
        except Exception:
            continue
        if candidate is not None and candidate.isValid() and not candidate.isEmpty():
            window_rect = candidate
            break

    screen = None
    try:
        if anchor_button is not None and hasattr(anchor_button, "screen"):
            screen = anchor_button.screen()
    except Exception:
        screen = None
    if screen is None and parent_window is not None:
        try:
            screen = parent_window.screen()
        except Exception:
            screen = None
    if screen is None:
        screen = QApplication.primaryScreen()
    try:
        screen_rect = screen.availableGeometry() if screen is not None else None
    except Exception:
        screen_rect = None

    if window_rect is not None and screen_rect is not None and screen_rect.isValid():
        intersected = window_rect.intersected(screen_rect)
        if intersected.isValid() and not intersected.isEmpty():
            return intersected
    if screen_rect is not None and screen_rect.isValid():
        return screen_rect
    return window_rect


def position_web_search_popup(
    anchor_button: Any,
    menu: Any,
    parent_window: Any = None,
) -> QPoint:
    """Returns the ``RoundMenu.exec`` point that keeps the visible flyout inside bounds.

    Real x placement happens in ``RoundMenu.exec`` via
    ``DropDownMenuAnimationManager._endPosition``: it subtracts the layout left
    shadow/content margin and clamps to the current screen.  We therefore clamp
    the requested visible-left x against the intersection of the main window's
    ``frameGeometry()`` and the active screen's ``availableGeometry()``, using
    the menu width minus both layout insets (shadow margins).  Qt coordinates
    are device-independent, so this also behaves correctly under DPI scaling.
    """
    if anchor_button is None or menu is None:
        return QPoint(0, 0)
    if parent_window is None:
        try:
            parent_window = anchor_button.window()
        except Exception:
            parent_window = None
    try:
        pos = anchor_button.mapToGlobal(
            QPoint(0, anchor_button.height() + 6)
        )
    except Exception:
        return QPoint(0, 0)

    try:
        available_rect = _popup_available_rect(anchor_button, parent_window)
        if available_rect is None:
            return pos
        left_inset, right_inset = _popup_shadow_insets(menu)
        menu_width = int(menu.width())
        if menu_width <= 0:
            menu_width = int(menu.sizeHint().width())
        menu_width = max(1, menu_width)
        visible_width = max(1, menu_width - left_inset - right_inset)
        min_visible_left = available_rect.left() + WEB_SEARCH_POPUP_MARGIN_RIGHT
        max_visible_left = (
            available_rect.right()
            - WEB_SEARCH_POPUP_MARGIN_RIGHT
            - visible_width
            + 1
        )
        if max_visible_left >= min_visible_left:
            seated_left = max(min(int(pos.x()), max_visible_left), min_visible_left)
        else:
            # The flyout is wider than the available area: keep the right edge
            # inside the margin rather than letting it run off-screen.
            seated_left = max_visible_left
        pos.setX(int(seated_left))
    except Exception:
        pass
    return pos


class WebSearchRoundMenu(RoundMenu):
    """RoundMenu whose final drop-down x is constrained by the visible-edge helper."""

    def __init__(self, title: str = "", parent: Optional[QWidget] = None):
        super().__init__(title=title, parent=parent)
        # qfluentwidgets' MENU QSS gives MenuActionListWidget::item 6px margin +
        # 10px padding on each side, shifting setItemWidget() 16px right and
        # clipping the embedded panel's right edge. Zero those offsets on this
        # popup only via an object-scoped rule while keeping the base MENU style.
        self.view.setObjectName("WebSearchMenuView")
        self.setStyleSheet(
            self.styleSheet()
            + "\nQListWidget#WebSearchMenuView::item, "
            "QListWidget#WebSearchMenuView::item:disabled {"
            " margin-left: 0px; margin-right: 0px;"
            " padding-left: 0px; padding-right: 0px; }"
        )

    def exec(
        self,
        pos: QPoint,
        ani: bool = True,
        aniType: Any = MenuAnimationType.DROP_DOWN,
    ) -> None:
        try:
            # Recompute x at the real show entry point. This also protects
            # callers that pass an unclamped point or open the menu on another
            # monitor. Vertical placement keeps the caller-provided anchor.
            parent_button = self.parent()
            if parent_button is not None and hasattr(parent_button, "mapToGlobal"):
                parent_window = None
                try:
                    parent_window = parent_button.window()
                except Exception:
                    parent_window = None
                clamped = position_web_search_popup(
                    parent_button,
                    self,
                    parent_window,
                )
                pos = QPoint(clamped.x(), pos.y())

            self.aniManager = MenuAnimationManager.make(self, aniType)
            left_inset, _right_inset = _popup_shadow_insets(self)
            desired_frame_x = int(pos.x()) - left_inset
            original_end_position = self.aniManager._endPosition

            def _end_position(requested: QPoint) -> QPoint:
                end = original_end_position(requested)
                end.setX(desired_frame_x)
                return end

            # qfluentwidgets adds an extra "width + 5" screen clamp that would
            # otherwise re-push the flyout closer to the right screen edge.
            self.aniManager._endPosition = _end_position
            self.aniManager.exec(pos)
            self.show()
            if self.isSubMenu and self.menuItem is not None:
                self.menuItem.setSelected(True)
        except Exception:
            RoundMenu.exec(self, pos, ani=ani, aniType=aniType)


class TavilyKeyTestThread(QThread):
    result_ready = pyqtSignal(dict)

    def __init__(self, candidate_key: str = "", timeout_s: float = 8.0):
        super().__init__(None)
        self._candidate_key = str(candidate_key or "")
        self._timeout_s = float(timeout_s)

    def run(self) -> None:  # noqa: D401 - QThread API
        try:
            result = test_tavily_api_key(
                self._candidate_key or None,
                timeout=self._timeout_s,
            )
            if not isinstance(result, dict):
                result = {
                    "ok": False,
                    "status": "error",
                    "http_status": None,
                    "message": "Некорректный ответ проверки ключа.",
                }
        except Exception as exc:
            result = {
                "ok": False,
                "status": "error",
                "http_status": None,
                "message": f"Ошибка проверки ключа: {type(exc).__name__}",
            }
        finally:
            self._candidate_key = ""
        self.result_ready.emit(result)


class WebSearchPlanetButton(TransparentToolButton):
    """Fluent globe button with ON / OFF / cooldown visual states."""

    def __init__(self, parent: Optional[QWidget] = None):
        # qfluentwidgets' singledispatch __init__ overload recursively calls
        # self.__init__(parent); with a subclass that would loop forever, so
        # initialise via the plain parent overload and then set the icon.
        super().__init__(parent)
        self.setIcon(FIF.GLOBE)
        self.setObjectName("WebSearchPlanetButton")
        self.setFixedSize(36, 34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Веб-поиск")
        self._enabled = True
        self._cooldown = False
        self._fallback_ready = False
        self._apply_tooltip("Веб-поиск")
        self._apply_style("on")

    def _apply_style(self, state: str) -> None:
        self.setProperty("state", state)
        if state == "on":
            self.setStyleSheet(
                """
                TransparentToolButton#WebSearchPlanetButton {
                    background-color: rgba(0, 240, 255, 0.13);
                    border: 1px solid rgba(0, 240, 255, 0.55);
                    border-radius: 8px;
                }
                TransparentToolButton#WebSearchPlanetButton:hover {
                    background-color: rgba(0, 240, 255, 0.22);
                    border-color: rgba(0, 240, 255, 0.80);
                }
                """
            )
        elif state == "cooldown":
            self.setStyleSheet(
                """
                TransparentToolButton#WebSearchPlanetButton {
                    background-color: rgba(245, 158, 11, 0.16);
                    border: 1px solid rgba(245, 158, 11, 0.65);
                    border-radius: 8px;
                }
                TransparentToolButton#WebSearchPlanetButton:hover {
                    background-color: rgba(245, 158, 11, 0.24);
                    border-color: rgba(245, 158, 11, 0.85);
                }
                """
            )
        else:
            self.setStyleSheet(
                """
                TransparentToolButton#WebSearchPlanetButton {
                    background-color: rgba(148, 163, 184, 0.10);
                    border: 1px solid rgba(148, 163, 184, 0.30);
                    border-radius: 8px;
                }
                TransparentToolButton#WebSearchPlanetButton:hover {
                    background-color: rgba(148, 163, 184, 0.18);
                    border-color: rgba(148, 163, 184, 0.48);
                }
                """
            )
        try:
            self.style().unpolish(self)
            self.style().polish(self)
        except Exception:
            pass
        self.update()

    def _apply_tooltip(self, status_text: str) -> None:
        self.setToolTip(status_text or "Веб-поиск")

    def set_web_search_state(
        self,
        enabled: bool,
        *,
        cooldown: bool = False,
        fallback_ready: bool = False,
        tooltip: Optional[str] = None,
    ) -> None:
        self._enabled = bool(enabled)
        self._cooldown = bool(cooldown)
        self._fallback_ready = bool(fallback_ready)
        if not self._enabled:
            self._apply_style("off")
        elif self._cooldown:
            self._apply_style("cooldown")
        else:
            self._apply_style("on")
        if tooltip is not None:
            self._apply_tooltip(tooltip)

    def refresh_from_service(self) -> Dict[str, Any]:
        """Reads persisted routing/key state and updates the button."""
        status = get_web_search_status()
        enabled = bool(status.get("enabled"))
        mode = str(status.get("provider_mode") or "auto")
        key_configured = bool(status.get("key_configured"))
        ddg_cooldown = float(status.get("ddg_cooldown_remaining_s") or 0.0) > 0.0
        tavily_cooldown = float(status.get("tavily_cooldown_remaining_s") or 0.0) > 0.0
        missing_tavily_only_key = mode == "tavily_only" and not key_configured
        cooldown = ddg_cooldown or tavily_cooldown or missing_tavily_only_key
        tooltip = f"Веб-поиск: {status.get('status_text') or 'недоступен'}"
        if status.get("provider_mode_label"):
            tooltip += f" · {status['provider_mode_label']}"
        if enabled and not cooldown and mode == "auto" and key_configured:
            tooltip += " · резерв Tavily готов"
        self.set_web_search_state(
            enabled,
            cooldown=cooldown,
            fallback_ready=key_configured,
            tooltip=tooltip,
        )
        return status

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self._enabled:
            # Small OFF badge + diagonal slash make the disabled state readable
            # even when the Fluent icon itself stays muted.
            w, h = self.width(), self.height()
            badge_w, badge_h = 19, 10
            x = w - badge_w - 2
            y = h - badge_h - 2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(148, 163, 184, 235))
            painter.drawRoundedRect(x, y, badge_w, badge_h, 3, 3)
            font = QFont("Segoe UI")
            font.setPixelSize(7)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(15, 23, 42))
            painter.drawText(x, y, badge_w, badge_h, Qt.AlignmentFlag.AlignCenter, "OFF")
            pen = QPen(QColor(203, 213, 225, 225), 1.7)
            painter.setPen(pen)
            painter.drawLine(9, 9, w - 9, h - 10)
        else:
            dot_color = QColor(245, 158, 11) if self._cooldown else QColor(34, 211, 238)
            x, y = self.width() - 7, self.height() - 7
            painter.setPen(QPen(QColor(15, 23, 42, 220), 1.0))
            painter.setBrush(dot_color)
            painter.drawEllipse(x - 3, y - 3, 6, 6)
        painter.end()


class WebSearchPanel(QWidget):
    """Reusable settings block for web search, provider mode and BYOK key."""

    web_search_changed = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None, *, compact: bool = False):
        super().__init__(parent)
        self.setObjectName("WebSearchPanel")
        self._syncing = False
        self._test_thread: Optional[Any] = None
        self._compact = bool(compact)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 16)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        icon = IconWidget(FIF.GLOBE, self)
        icon.setFixedSize(20, 20)
        header.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        title = QLabel("Веб-поиск", self)
        title.setStyleSheet(
            "color: #F8FAFC; font-size: 15px; font-weight: 700; background: transparent;"
        )
        header.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addStretch(1)
        self.state_badge = QLabel("", self)
        self.state_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state_badge.setStyleSheet(
            "color: #67E8F9; font-size: 10px; font-weight: 700; "
            "background: rgba(0, 240, 255, 0.10); border: 1px solid rgba(0, 240, 255, 0.35); "
            "border-radius: 7px; padding: 2px 7px;"
        )
        header.addWidget(self.state_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(header)

        switch_row = QHBoxLayout()
        switch_row.setContentsMargins(0, 0, 0, 0)
        switch_label = QLabel("Веб-поиск", self)
        switch_label.setStyleSheet("color: #E2E8F0; font-size: 13px; font-weight: 600; background: transparent;")
        switch_row.addWidget(switch_label)
        switch_row.addStretch(1)
        self.switch = SwitchButton(self)
        self.switch.setToolTip("Глобальный рубильник веб-поиска")
        self.switch.checkedChanged.connect(self._on_enabled_toggled)
        switch_row.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(switch_row)

        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_label = QLabel("Режим", self)
        mode_label.setStyleSheet("color: #E2E8F0; font-size: 13px; font-weight: 600; background: transparent;")
        mode_row.addWidget(mode_label)
        mode_row.addStretch(1)
        self.mode_combo = ComboBox(self)
        self.mode_combo.setMinimumWidth(205)
        self.mode_combo.addItems([PROVIDER_MODE_LABELS[mode] for mode in PROVIDER_MODES])
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode_combo, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(mode_row)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(
            "color: #94A3B8; font-size: 11px; line-height: 145%; background: transparent;"
        )
        root.addWidget(self.status_label)

        divider = QFrame(self)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet("background: rgba(255, 255, 255, 0.08); border: none; max-height: 1px;")
        root.addWidget(divider)

        key_card = QFrame(self)
        key_card.setObjectName("WebSearchKeyCard")
        key_card.setStyleSheet(
            """
            QFrame#WebSearchKeyCard {
                background-color: rgba(255, 255, 255, 0.035);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 10px;
            }
            """
        )
        key_layout = QVBoxLayout(key_card)
        key_layout.setContentsMargins(12, 10, 12, 10)
        key_layout.setSpacing(8)

        key_title = QLabel("Tavily API Key (BYOK)", key_card)
        key_title.setStyleSheet("color: #E2E8F0; font-size: 12px; font-weight: 700; background: transparent;")
        key_layout.addWidget(key_title)

        self.key_source_label = QLabel("Источник: не задан", key_card)
        self.key_source_label.setWordWrap(True)
        self.key_source_label.setStyleSheet("color: #94A3B8; font-size: 11px; background: transparent;")
        key_layout.addWidget(self.key_source_label)

        self.key_input = PasswordLineEdit(key_card)
        self.key_input.setPlaceholderText("tvly-...")
        self.key_input.setClearButtonEnabled(True)
        self.key_input.returnPressed.connect(self._on_save_key)
        self.key_input.setStyleSheet(
            """
            PasswordLineEdit {
                background-color: rgba(15, 23, 42, 0.72);
                color: #F8FAFC;
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 7px;
                padding: 6px 10px;
                min-height: 28px;
            }
            PasswordLineEdit:focus {
                border-color: rgba(0, 240, 255, 0.65);
            }
            """
        )
        key_layout.addWidget(self.key_input)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(6)
        self.btn_save = PushButton("Сохранить", key_card)
        self.btn_save.setToolTip("Сохранить ключ в защищённом локальном хранилище NeonRoute")
        self.btn_save.clicked.connect(self._on_save_key)
        buttons.addWidget(self.btn_save)
        self.btn_test = PushButton("Тест ключа", key_card)
        self.btn_test.setToolTip("Проверить валидность ключа Tavily (OK / 401)")
        self.btn_test.clicked.connect(self._on_test_key)
        buttons.addWidget(self.btn_test)
        self.btn_clear = PushButton("Очистить", key_card)
        self.btn_clear.setToolTip("Удалить сохранённый ключ Tavily из хранилища")
        self.btn_clear.clicked.connect(self._on_clear_key)
        buttons.addWidget(self.btn_clear)
        buttons.addStretch(1)
        key_layout.addLayout(buttons)

        self.feedback_label = QLabel("", key_card)
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setMinimumHeight(32)
        self.feedback_label.setStyleSheet("color: #94A3B8; font-size: 11px; background: transparent;")
        key_layout.addWidget(self.feedback_label)

        root.addWidget(key_card)

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------
    def _set_feedback(self, text: str, ok: Optional[bool] = None) -> None:
        self.feedback_label.setText(str(text or ""))
        if ok is True:
            color = "#86EFAC"
        elif ok is False:
            color = "#FCA5A5"
        else:
            color = "#94A3B8"
        self.feedback_label.setStyleSheet(f"color: {color}; font-size: 11px; background: transparent;")

    def refresh(self) -> None:
        """Reloads persisted switch/mode/key metadata into the controls."""
        status = get_web_search_status()
        self._syncing = True
        try:
            self.switch.blockSignals(True)
            self.switch.setChecked(bool(status.get("enabled")))
            self.switch.blockSignals(False)
            mode = str(status.get("provider_mode") or PROVIDER_MODES[0])
            mode_index = PROVIDER_MODES.index(mode) if mode in PROVIDER_MODES else 0
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(mode_index)
            self.mode_combo.blockSignals(False)
        finally:
            self._syncing = False

        enabled = bool(status.get("enabled"))
        key_source = str(status.get("key_source") or "none")
        source_label = str(status.get("key_source_label") or "не задан")
        masked = str(status.get("key_masked") or "")
        self.status_label.setText(str(status.get("status_text") or ""))
        source_text = f"Источник: {source_label}"
        if masked:
            source_text += f" · {masked}"
        if status.get("env_override"):
            source_text += " (env имеет приоритет)"
        self.key_source_label.setText(source_text)
        self.key_input.setPlaceholderText(masked or "tvly-...")
        self.btn_clear.setEnabled(bool(status.get("vault_configured")))

        if not enabled:
            badge = "OFF"
            badge_style = (
                "color: #CBD5E1; background: rgba(148, 163, 184, 0.14); "
                "border: 1px solid rgba(148, 163, 184, 0.35); border-radius: 7px; padding: 2px 7px;"
            )
        elif float(status.get("ddg_cooldown_remaining_s") or 0.0) > 0.0:
            badge = "COOLDOWN"
            badge_style = (
                "color: #FCD34D; background: rgba(245, 158, 11, 0.14); "
                "border: 1px solid rgba(245, 158, 11, 0.45); border-radius: 7px; padding: 2px 7px;"
            )
        else:
            badge = "ON"
            badge_style = (
                "color: #67E8F9; background: rgba(0, 240, 255, 0.10); "
                "border: 1px solid rgba(0, 240, 255, 0.35); border-radius: 7px; padding: 2px 7px;"
            )
        self.state_badge.setText(badge)
        self.state_badge.setStyleSheet(
            badge_style + " font-size: 10px; font-weight: 700;"
        )
        if key_source == "env":
            self.key_input.setToolTip("Активен ключ из переменной окружения TAVILY_API_KEY")
        elif key_source == "vault":
            self.key_input.setToolTip("Активен ключ из защищённого локального хранилища NeonRoute")
        else:
            self.key_input.setToolTip("Ключ Tavily не задан")

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------
    def _on_enabled_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        try:
            set_web_search_enabled(bool(checked))
            self._set_feedback(
                "Веб-поиск включён." if checked else "Веб-поиск выключен.",
                ok=True,
            )
        except Exception as exc:
            self._set_feedback(f"Не удалось сохранить переключатель: {type(exc).__name__}", ok=False)
        self.refresh()
        self.web_search_changed.emit()

    def _on_mode_changed(self, index: int) -> None:
        if self._syncing:
            return
        if index < 0 or index >= len(PROVIDER_MODES):
            return
        try:
            set_web_search_provider_mode(PROVIDER_MODES[index])
            self._set_feedback(f"Режим: {PROVIDER_MODE_LABELS[PROVIDER_MODES[index]]}.", ok=True)
        except Exception as exc:
            self._set_feedback(f"Не удалось сохранить режим: {type(exc).__name__}", ok=False)
        self.refresh()
        self.web_search_changed.emit()

    def _on_save_key(self) -> None:
        candidate = str(self.key_input.text() or "").strip()
        if not candidate:
            # Never pass an empty value through: it must not clear an existing key.
            self._set_feedback(
                "Введите ключ. Пустая строка не перезаписывает сохранённый ключ.",
                ok=False,
            )
            return
        try:
            saved = save_tavily_api_key(candidate)
        except Exception as exc:
            self._set_feedback(f"Не удалось сохранить ключ: {type(exc).__name__}", ok=False)
            return
        if not saved:
            self._set_feedback("Ключ не сохранён (пустое значение).", ok=False)
            return
        self.key_input.clear()
        self.refresh()
        status = get_web_search_status()
        if status.get("key_source") == "env":
            self._set_feedback(
                "Ключ сохранён в защищённом хранилище NeonRoute; активен ключ из env.",
                ok=True,
            )
        else:
            self._set_feedback("Ключ сохранён в защищённом хранилище NeonRoute.", ok=True)
        self.web_search_changed.emit()

    def _on_clear_key(self) -> None:
        try:
            cleared = clear_tavily_api_key()
        except Exception as exc:
            self._set_feedback(f"Не удалось очистить ключ: {type(exc).__name__}", ok=False)
            return
        self.key_input.clear()
        self.refresh()
        status = get_web_search_status()
        if status.get("key_source") == "env":
            self._set_feedback(
                "Ключ удалён из хранилища; ключ из env остаётся активным.",
                ok=True,
            )
        elif cleared:
            self._set_feedback("Ключ Tavily удалён из хранилища.", ok=True)
        else:
            self._set_feedback("В хранилище не было сохранённого ключа.", ok=None)
        self.web_search_changed.emit()

    def _on_test_key(self) -> None:
        try:
            if self._test_thread is not None and self._test_thread.isRunning():
                return
        except RuntimeError:
            self._test_thread = None
        candidate = str(self.key_input.text() or "").strip()
        self.btn_test.setEnabled(False)
        self._set_feedback("Проверка ключа Tavily...", ok=None)
        thread = TavilyKeyTestThread(candidate, timeout_s=8.0)
        self._test_thread = thread
        _ACTIVE_TEST_THREADS.add(thread)
        thread.result_ready.connect(self._on_test_result)
        thread.finished.connect(lambda t=thread: self._on_test_thread_finished(t))
        thread.start()

    def _on_test_result(self, result: Any) -> None:
        payload = result if isinstance(result, dict) else {}
        status = str(payload.get("status") or "")
        ok = bool(payload.get("ok"))
        if status == "OK":
            message = "Проверка ключа: OK"
        elif status == "401":
            message = "Проверка ключа: 401 — ключ недействителен"
        elif status == "missing":
            message = "Проверка ключа: ключ не задан"
        elif status:
            message = f"Проверка ключа: {status}"
        else:
            message = "Проверка ключа: ошибка"
        detail = str(payload.get("message") or "").strip()
        if detail and status not in ("OK",):
            message += f" ({detail[:160]})"
        self._set_feedback(message, ok=ok)
        self.btn_test.setEnabled(True)

    def _on_test_thread_finished(self, thread: Any) -> None:
        try:
            thread.wait(100)
        except Exception:
            pass
        _ACTIVE_TEST_THREADS.discard(thread)
        if self._test_thread is thread:
            self._test_thread = None
        try:
            thread.deleteLater()
        except Exception:
            pass

    def shutdown(self) -> None:
        """Waits for an in-flight key check before the owning window is destroyed."""
        thread = self._test_thread
        self._test_thread = None
        if thread is None:
            return
        try:
            if thread.isRunning():
                thread.wait(10000)
        except Exception:
            pass


__all__ = [
    "WEB_SEARCH_POPUP_MARGIN_RIGHT",
    "TavilyKeyTestThread",
    "WebSearchRoundMenu",
    "WebSearchPanel",
    "WebSearchPlanetButton",
    "position_web_search_popup",
]

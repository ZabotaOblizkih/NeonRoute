"""
Единый презентер пользовательских уведомлений NeonRoute.

Старые вызовы QStatusBar.showMessage() на время миграции проходят через
совместимый адаптер и маршрутизируются сюда по каналам toast / header / log.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from PyQt6.QtCore import QObject, pyqtSignal

logger = logging.getLogger("NeonRoute.Notifications")


_PROGRESS_MARKERS = (
    "⏳",
    "выполняется",
    "запуск",
    "остановка",
    "загрузка",
    "поиск",
    "выполняю",
)


class NotificationPresenter(QObject):
    """Маршрутизатор уведомлений: toast / header / log."""

    notification_dispatched = pyqtSignal(str, str, str)  # channel, kind, message
    header_notice = pyqtSignal(str, int)

    def __init__(
        self,
        window: Optional[Any] = None,
        toast_fn: Optional[Callable[..., Any]] = None,
        parent=None,
    ):
        super().__init__(parent or window)
        self._window = window
        self._toast_fn = toast_fn

    @staticmethod
    def _infer_kind(message: str) -> str:
        low = message.lower()
        if "⚠" in message or "ошиб" in low or "сбой" in low or "недоступ" in low or "провал" in low:
            return "error"
        if "✅" in message or "готово" in low or "успешно" in low or "обновл" in low:
            return "success"
        if "внимание" in low or "предел" in low or "лимит" in low:
            return "warning"
        return "info"

    @staticmethod
    def _infer_channel(message: str, timeout_ms: int, kind: str) -> str:
        low = message.lower()
        if kind in ("error", "warning", "success"):
            return "toast"
        if any(marker in low for marker in _PROGRESS_MARKERS) or timeout_ms == 0:
            return "header"
        return "log"

    def notify(
        self,
        message: str,
        timeout_ms: int = 0,
        *,
        channel: str = "auto",
        kind: str = "auto",
        title: Optional[str] = None,
        legacy: bool = False,
    ) -> None:
        text = str(message or "").strip()
        if not text:
            return
        try:
            timeout = max(0, int(timeout_ms or 0))
        except (TypeError, ValueError):
            timeout = 0

        resolved_kind = self._infer_kind(text) if kind == "auto" else str(kind)
        resolved_channel = (
            self._infer_channel(text, timeout, resolved_kind)
            if channel in ("auto", "", None)
            else str(channel)
        )

        # Все сообщения сохраняются в логе: это важно для диагностики после
        # исчезновения старой текстовой зоны QStatusBar.
        log_method = logger.warning if resolved_kind in ("error", "warning") else logger.info
        log_method("[%s] %s", resolved_channel, text)

        if resolved_channel == "toast":
            self._show_toast(text, resolved_kind, title, timeout)
        elif resolved_channel == "header":
            self.header_notice.emit(text, timeout)
        # "log" не создаёт визуального шума.

        self.notification_dispatched.emit(resolved_channel, resolved_kind, text)

    def _show_toast(self, text: str, kind: str, title: Optional[str], timeout_ms: int) -> None:
        titles = {
            "error": "Ошибка",
            "warning": "Внимание",
            "success": "Готово",
            "info": "NeonRoute",
        }
        toast_title = title or titles.get(kind, "NeonRoute")
        toast_fn = self._toast_fn
        try:
            if toast_fn is None:
                from ui.common.toast_helper import show_toast
                toast_fn = show_toast
            kwargs = {
                "parent": self._window,
                "title": toast_title,
                "content": text,
                "kind": kind if kind in ("success", "info", "warning", "error") else "info",
                "is_closable": True,
            }
            if timeout_ms > 0:
                kwargs["duration"] = timeout_ms
            toast_fn(**kwargs)
        except Exception as exc:
            logger.debug("[Notifications] toast failed: %s", exc)


class LegacyStatusBarAdapter:
    """
    Переходный адаптер для существующих ~104 вызовов statusBar().showMessage().
    """

    def __init__(self, presenter: NotificationPresenter, bar: Any):
        self._presenter = presenter
        self._bar = bar

    def showMessage(self, message: str, timeout: int = 0):  # noqa: N802 (Qt API)
        self._presenter.notify(message, timeout, legacy=True)

    def refresh_llm_cloud_status(self, cfg: Optional[dict] = None) -> bool:
        return bool(self._bar.refresh_llm_cloud_status(cfg)) if self._bar else False

    def refresh_forge_cloud_status(self, cfg: Optional[dict] = None) -> bool:
        return bool(self._bar.refresh_forge_cloud_status(cfg)) if self._bar else False

    def setVisible(self, visible: bool):  # noqa: N802 (Qt API)
        if self._bar is not None:
            self._bar.setVisible(bool(visible))

    def isVisible(self) -> bool:  # noqa: N802
        return bool(self._bar.isVisible()) if self._bar is not None else False

    def __bool__(self) -> bool:
        return True

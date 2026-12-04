"""
ui_context.py — Единый источник правды (SSOT) состояния интерфейса и диалогового цикла NeonRoute.
Инкапсулирует сессию, активный бабл стриминга и флаги занятости, устраняя дефект 'хрупкого базового класса'.
"""
import logging
import threading
from enum import Enum
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("NeonRoute.UIContext")


class ServiceReadiness(str, Enum):
    """Явная модель состояний готовности фоновых подсистем на старте и в рантайме."""
    WARMING = "WARMING"
    READY = "READY"
    DEGRADED = "DEGRADED"
    ERROR = "ERROR"


class UIContext:
    """Контейнер состояния интерфейса и диалогового цикла MainWindow."""

    def __init__(self, main_window: Optional[Any] = None):
        self._main_window = main_window
        self._current_session: Optional[Dict[str, Any]] = None
        self._turn_bubble: Optional[Any] = None
        self._is_busy: bool = False
        self._is_generating: bool = False
        self._service_lock = threading.RLock()
        self.service_states: Dict[str, ServiceReadiness] = {
            "llm_server": ServiceReadiness.WARMING,
            "memory_warmup": ServiceReadiness.WARMING,
            "knowledge_sync": ServiceReadiness.WARMING,
            "model_discovery": ServiceReadiness.WARMING,
        }
        self.service_messages: Dict[str, str] = {}

    def set_service_state(self, name: str, state: ServiceReadiness, message: str = "") -> None:
        with self._service_lock:
            self.service_states[name] = state
            if message:
                self.service_messages[name] = message
            elif name in self.service_messages:
                self.service_messages.pop(name, None)

    def get_service_state(self, name: str) -> ServiceReadiness:
        with self._service_lock:
            return self.service_states.get(name, ServiceReadiness.WARMING)

    def get_readiness_summary(self) -> Tuple[ServiceReadiness, str]:
        with self._service_lock:
            states = dict(self.service_states)
            msgs = dict(self.service_messages)
        if any(s == ServiceReadiness.ERROR for s in states.values()):
            err_msg = next((msgs.get(k, "") for k, v in states.items() if v == ServiceReadiness.ERROR and msgs.get(k)), "Ошибка фонового сервиса")
            return ServiceReadiness.ERROR, err_msg
        if any(s == ServiceReadiness.WARMING for s in states.values()):
            warming_names = [k for k, v in states.items() if v == ServiceReadiness.WARMING]
            return ServiceReadiness.WARMING, f"Инициализация подсистем: {', '.join(warming_names)}..."
        if any(s == ServiceReadiness.DEGRADED for s in states.values()):
            deg_msg = next((msgs.get(k, "") for k, v in states.items() if v == ServiceReadiness.DEGRADED and msgs.get(k)), "Часть функций работает в ограниченном режиме")
            return ServiceReadiness.DEGRADED, deg_msg
        return ServiceReadiness.READY, "Все подсистемы готовы"

    @property
    def current_session(self) -> Optional[Dict[str, Any]]:
        return self._current_session

    @current_session.setter
    def current_session(self, value: Optional[Dict[str, Any]]) -> None:
        old_id = self._current_session.get("id") if isinstance(self._current_session, dict) else None
        new_id = value.get("id") if isinstance(value, dict) else None
        if old_id != new_id:
            logger.debug(f"[UIContext] Смена сессии: {old_id} -> {new_id}")
        self._current_session = value

    @property
    def turn_bubble(self) -> Optional[Any]:
        return self._turn_bubble

    @turn_bubble.setter
    def turn_bubble(self, widget: Optional[Any]) -> None:
        self._turn_bubble = widget

    @property
    def is_busy(self) -> bool:
        return self._is_busy

    @is_busy.setter
    def is_busy(self, val: bool) -> None:
        self._is_busy = bool(val)

    def begin_turn(self, bubble_widget: Any) -> None:
        """Атомарный старт хода генерации ответа."""
        self._turn_bubble = bubble_widget
        self._is_generating = True
        self._is_busy = True

    def finish_turn(self) -> None:
        """Атомарное завершение хода генерации ответа."""
        self._turn_bubble = None
        self._is_generating = False
        self._is_busy = False

    def get_session_id(self) -> Optional[str]:
        """Безопасное получение ID активной сессии."""
        if isinstance(self._current_session, dict):
            return self._current_session.get("id")
        return None

    def get_mode(self) -> Optional[str]:
        """Безопасное получение режима активной сессии."""
        if isinstance(self._current_session, dict):
            return self._current_session.get("mode")
        return None

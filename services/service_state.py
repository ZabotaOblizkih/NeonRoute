"""
Единый источник истины готовности сервисов NeonRoute.

ServiceStateStore не зависит от виджетов: UI-плашки являются только его
представлениями. Это позволяет бизнес-логике не читать состояние из QLabel.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional

from PyQt6.QtCore import QObject, pyqtSignal

from services.telemetry import ServiceStateSnapshot

logger = logging.getLogger("NeonRoute.ServiceState")


_DEFAULT_SERVICES = {
    "llm_server": {"name": "LLM Server", "port": 1234, "message": "LM Studio Offline"},
    "forge": {"name": "Forge", "port": 7860, "message": "SD Forge Offline"},
    "tts": {"name": "F5-TTS", "port": 5010, "message": "F5-TTS Offline (CPU Mode)"},
}


class ServiceStateStore(QObject):
    """Потокобезопасный store состояний LLM Server / Forge / F5-TTS."""

    state_changed = pyqtSignal(str, object)
    snapshot_changed = pyqtSignal(int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.RLock()
        self._revision = 0
        self._states: Dict[str, ServiceStateSnapshot] = {}
        for service_id, meta in _DEFAULT_SERVICES.items():
            self._states[service_id] = ServiceStateSnapshot(
                service_id=service_id,
                name=meta["name"],
                port=meta["port"],
                online=False,
                message=meta["message"],
            )

    def revision(self) -> int:
        with self._lock:
            return self._revision

    def get_state(self, service_id: str) -> Optional[ServiceStateSnapshot]:
        with self._lock:
            return self._states.get(service_id)

    def snapshots(self) -> Dict[str, ServiceStateSnapshot]:
        with self._lock:
            return dict(self._states)

    def is_online(self, service_id: str) -> bool:
        state = self.get_state(service_id)
        return bool(state.online) if state is not None else False

    def set_state(
        self,
        service_id: str,
        online: bool,
        message: str = "",
        *,
        display_name: Optional[str] = None,
        is_cloud: bool = False,
        force_emit: bool = False,
    ) -> ServiceStateSnapshot:
        """Обновляет состояние сервиса и эмитит сигнал только при реальном изменении."""
        if service_id not in _DEFAULT_SERVICES:
            raise KeyError(f"Unknown service_id: {service_id}")
        meta = _DEFAULT_SERVICES[service_id]
        new_state = ServiceStateSnapshot(
            service_id=service_id,
            name=meta["name"],
            port=meta["port"],
            online=bool(online),
            message=str(message or ""),
            display_name=display_name or None,
            is_cloud=bool(is_cloud),
            updated_at=time.time(),
        )
        with self._lock:
            old = self._states.get(service_id)
            changed = (
                force_emit
                or old is None
                or old.online != new_state.online
                or old.message != new_state.message
                or old.display_name != new_state.display_name
                or old.is_cloud != new_state.is_cloud
            )
            if not changed:
                return old
            self._states[service_id] = new_state
            self._revision += 1
            revision = self._revision
            snapshot = dict(self._states)
        self.state_changed.emit(service_id, new_state)
        self.snapshot_changed.emit(revision, snapshot)
        return new_state

    def refresh_llm_cloud_status(self, cfg: Optional[Dict[str, Any]] = None) -> bool:
        """Возвращает True, если активен облачный LLM-режим (и обновляет store)."""
        from utils.config_manager import ConfigManager, get_active_cloud_config, is_cloud_api_enabled

        app_cfg = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
        if not is_cloud_api_enabled(app_cfg):
            current = self.get_state("llm_server")
            if current is not None and (current.is_cloud or current.display_name):
                self.set_state(
                    "llm_server",
                    current.online,
                    current.message,
                    display_name=None,
                    is_cloud=False,
                )
            return False

        cloud_cfg = get_active_cloud_config(app_cfg)
        if cloud_cfg is not None:
            model_id = str(cloud_cfg.get("model_id") or "").strip()
            short_name = model_id.rsplit("/", 1)[-1]
            if len(short_name) > 22:
                short_name = short_name[:20] + "…"
            self.set_state(
                "llm_server",
                True,
                f"Cloud API: {model_id}",
                display_name=f"Cloud API ({short_name})" if short_name else "Cloud API",
                is_cloud=True,
            )
        else:
            self.set_state(
                "llm_server",
                False,
                "Cloud API: не настроен (укажите URL, ключ и модель)",
                display_name="Cloud API",
                is_cloud=True,
            )
        return True

    def refresh_forge_cloud_status(self, cfg: Optional[Dict[str, Any]] = None) -> bool:
        """Возвращает True, если активна облачная генерация изображений (и обновляет store)."""
        from utils.config_manager import (
            ConfigManager,
            get_active_cloud_image_config,
            is_cloud_image_enabled,
        )

        app_cfg = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
        if not is_cloud_image_enabled(app_cfg):
            current = self.get_state("forge")
            if current is not None and (current.is_cloud or current.display_name):
                self.set_state(
                    "forge",
                    current.online,
                    current.message,
                    display_name=None,
                    is_cloud=False,
                )
            return False

        cloud_img_cfg = get_active_cloud_image_config(app_cfg)
        if cloud_img_cfg is not None:
            model_id = str(cloud_img_cfg.get("model_id") or "").strip()
            short_name = model_id.rsplit("/", 1)[-1]
            if len(short_name) > 20:
                short_name = short_name[:18] + "…"
            self.set_state(
                "forge",
                True,
                f"Cloud Art: {model_id}",
                display_name=f"Cloud Art ({short_name})" if short_name else "Cloud Art",
                is_cloud=True,
            )
        else:
            self.set_state(
                "forge",
                False,
                "Cloud Art: не настроен (укажите URL, ключ и модель)",
                display_name="Cloud Art",
                is_cloud=True,
            )
        return True


def service_is_online(host: Any, service_id: str, fallback_attr: str) -> bool:
    """
    Совместимый доступ к готовности сервиса.

    В production-окружении читает ServiceStateStore; в изолированных
    unit-тестах с fake-host допускает fallback на прежний view-атрибут.
    """
    store = getattr(host, "service_state_store", None)
    if store is not None and hasattr(store, "is_online"):
        try:
            return bool(store.is_online(service_id))
        except Exception:
            pass
    pill = getattr(host, fallback_attr, None)
    return bool(getattr(pill, "is_online", False))

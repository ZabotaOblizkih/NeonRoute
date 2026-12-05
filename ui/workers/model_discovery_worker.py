import logging
from PyQt6.QtCore import QThread, pyqtSignal

logger = logging.getLogger("NeonRoute.ModelDiscoveryWorker")


class ModelDiscoveryWorker(QThread):
    """
    Фоновый рабочий поток обнаружения моделей LM Studio и чекпоинтов Forge.
    Исключает синхронные вызовы CLI и дискового I/O в GUI-потоке при старте.
    """
    lms_models_ready = pyqtSignal(list)
    forge_models_ready = pyqtSignal(list)

    def __init__(self, process_manager, lm_client, forge_client):
        super().__init__()
        self.process_manager = process_manager
        self.lm_client = lm_client
        self.forge_client = forge_client
        self._cancelled = False

    def stop(self):
        self._cancelled = True
        self.requestInterruption()

    def cancel(self):
        self.stop()

    def _is_cancelled(self) -> bool:
        return bool(self._cancelled or self.isInterruptionRequested())

    def run(self):
        if self._is_cancelled():
            return

        # 1. Фоновое обнаружение моделей LM Studio
        try:
            cli_models = self.process_manager.get_available_lms_models()
            if self._is_cancelled():
                return
            api_models = []
            if hasattr(self.process_manager, "is_lm_studio_running") and self.process_manager.is_lm_studio_running():
                if self._is_cancelled():
                    return
                api_models = self.lm_client.get_models()
            if self._is_cancelled():
                return
            all_lms = []
            for m in cli_models + api_models:
                if m and m not in all_lms:
                    all_lms.append(m)
            self.lms_models_ready.emit(all_lms)
        except Exception as e:
            if self._is_cancelled():
                return
            logger.debug(f"Фоновое сканирование моделей LMS: {e}")
            self.lms_models_ready.emit([])

        if self._is_cancelled():
            return

        # 2. Фоновое обнаружение чекпоинтов Forge
        try:
            items = ["✨ Арт-директор (Авто)"]
            models = []
            if hasattr(self.forge_client, "is_running") and self.forge_client.is_running():
                if self._is_cancelled():
                    return
                models = self.forge_client.get_models(force_refresh=True)
            if self._is_cancelled():
                return
            if models:
                for m in models:
                    t = m.get("title", m.get("model_name", "checkpoint"))
                    if t and t not in items:
                        items.append(t)
            else:
                installed = self.forge_client.get_installed_checkpoints()
                for ckpt in installed:
                    if ckpt and ckpt not in items:
                        items.append(ckpt)
            if not self._is_cancelled():
                self.forge_models_ready.emit(items)
        except Exception as e:
            if not self._is_cancelled():
                logger.debug(f"Фоновое сканирование чекпоинтов Forge: {e}")
                self.forge_models_ready.emit(["✨ Арт-директор (Авто)"])

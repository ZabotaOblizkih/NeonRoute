import os
import time
import logging
import threading
from typing import TYPE_CHECKING, Optional
from PyQt6.QtCore import QThread
from utils.config_manager import ConfigManager

if TYPE_CHECKING:
    from ui.main_window import MainWindow

logger = logging.getLogger("NeonRoute.ShutdownWorker")


class ShutdownWorker(QThread):
    """
    Background worker thread that runs ProcessManager.shutdown() and state persistence
    to prevent GUI event loop freeze on application exit.
    """
    def __init__(self, main_window: 'MainWindow', session_id: Optional[str] = None):
        super().__init__()
        self.main_window = main_window
        self._stop_watchdog = threading.Event()
        if session_id is None:
            current_session = getattr(main_window, "current_session", None)
            if isinstance(current_session, dict):
                session_id = str(current_session.get("id") or "")
        self.session_id = str(session_id).strip() or None

    def run(self):
        # Аварийный сторожевой таймер на 8.0 сек
        def _watchdog():
            if not self._stop_watchdog.wait(8.0):
                logger.info("Shutdown watchdog triggered. Forcing exit.")
                os._exit(0)
        t = threading.Thread(target=_watchdog, daemon=True)
        t.start()

        try:
            # 1. Сохранение активной сессии и конфигурации
            try:
                self.main_window._save_current_session()
                ConfigManager.save_config(self.main_window.app_config)
            except Exception as e:
                logger.error(f"Error saving session/config on close: {e}")

            # 1.5. Оптимизация векторной памяти LanceDB (сжатие фрагментов и удаление .txn)
            try:
                from services.memory_db import memory_db
                memory_db.close()
            except Exception as e:
                logger.debug(f"Error optimizing LanceDB on shutdown: {e}")

            # 2. Остановка рабочих потоков с таймаутом
            try:
                try:
                    if hasattr(self.main_window, "_stop_dsh_engineer_runtime"):
                        self.main_window._stop_dsh_engineer_runtime(synchronous=True)
                except Exception as dsh_err:
                    logger.debug(f"Error stopping DSH runtime on shutdown: {dsh_err}")
                try:
                    from services.vram_arbiter import VRAMArbiter
                    VRAMArbiter.get_instance().cancel_idle_consolidation()
                    VRAMArbiter.get_instance().cancel_llm_reload(reason="app_shutdown")
                except Exception:
                    pass
                try:
                    from services.web_research_cache import wait_for_active_tasks
                    wait_for_active_tasks(timeout=3.5)
                except Exception as wrc_err:
                    logger.debug(f"Error waiting for WebResearchCache on shutdown: {wrc_err}")

                self.main_window.health_worker.stop()
                self.main_window.system_monitor.stop()
                self.main_window.task_queue.stop()

                self.main_window.health_worker.wait(1000)
                self.main_window.system_monitor.wait(1000)
                self.main_window.task_queue.wait(1000)

                try:
                    from services.voice_worker import shutdown_voice_worker
                    shutdown_voice_worker(timeout=1.5)
                except Exception as vw_err:
                    logger.debug(f"Error stopping VoiceWorker on shutdown: {vw_err}")

                for attr_name in (
                    "_knowledge_sync_worker",
                    "_discovery_worker",
                    "_integrity_worker",
                    "_tool_worker",
                    "_active_manual_script_worker",
                ):
                    worker = getattr(self.main_window, attr_name, None)
                    if worker is None:
                        continue
                    try:
                        if hasattr(worker, "isRunning") and worker.isRunning():
                            if hasattr(worker, "stop") and callable(worker.stop):
                                worker.stop()
                            elif hasattr(worker, "cancel") and callable(worker.cancel):
                                worker.cancel()
                            if hasattr(worker, "requestInterruption"):
                                worker.requestInterruption()
                            worker.wait(1000)
                    except Exception as w_err:
                        logger.debug(f"Error stopping worker '{attr_name}': {w_err}")
            except Exception as e:
                logger.debug(f"Error terminating background threads: {e}")

            # 2.5. Отмена активной фоновой загрузки GGUF-модели (если скачивается)
            try:
                from ui.dialogs.gguf_catalog_dialog import get_active_download_worker
                active_dl = get_active_download_worker()
                if active_dl is not None:
                    active_dl.cancel()
            except Exception as e:
                logger.debug(f"Error cancelling active GGUF download on shutdown: {e}")

            # 2.6. Отмена активной фоновой загрузки SD WebUI Forge (если скачивается)
            try:
                from services.forge_downloader import get_active_forge_download_worker
                active_forge_dl = get_active_forge_download_worker()
                if active_forge_dl is not None:
                    active_forge_dl.cancel()
            except Exception as e:
                logger.debug(f"Error cancelling active Forge download on shutdown: {e}")

            # 2.7. Пауза активной фоновой загрузки Civitai (сохраняем .part для докачки)
            try:
                import sys
                if "ui.dialogs.civitai_catalog_dialog" in sys.modules:
                    sys.modules["ui.dialogs.civitai_catalog_dialog"].pause_active_civitai_download(wait_ms=1500)
            except Exception as e:
                logger.debug(f"Error pausing active Civitai download on shutdown: {e}")

            # 3. Выгрузка VRAM и серверов
            try:
                import sys
                if "mobile_server.api" in sys.modules:
                    sys.modules["mobile_server.api"].stop_mobile_server_thread(timeout=1.5)
            except Exception as e:
                logger.debug(f"Error stopping mobile server on shutdown: {e}")

            try:
                process_manager = getattr(self.main_window, "process_manager", None)
                if process_manager:
                    process_manager.shutdown_all(
                        session_id=self.session_id,
                        preserve_kv_slot=True,
                    )
            except Exception as e:
                logger.error(f"Error in process_manager.shutdown_all: {e}")
        finally:
            self._stop_watchdog.set()

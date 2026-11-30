"""
Background QThread worker for resolving LLM sampling presets without blocking the UI.
Follows Architecture Invariant 8 (parent=None, explicit abort, deleteLater on finish).
"""

import logging
import time
from typing import Optional
from PyQt6.QtCore import QThread, pyqtSignal

logger = logging.getLogger("NeonRoute.LLMSamplingWorker")


class LLMSamplingAutoFillWorker(QThread):
    """Фоновый воркер каскадной автонастройки параметров сэмплинга LLM."""

    preset_ready = pyqtSignal(dict)
    error_occurred = pyqtSignal(str)

    def __init__(
        self,
        model_path_or_name: str,
        mode: str = "assistant",
        allow_network: bool = True,
    ):
        super().__init__(parent=None)
        self.model_path_or_name = str(model_path_or_name or "").strip()
        self.mode = str(mode or "assistant").strip()
        self.allow_network = bool(allow_network)
        self._aborted = False

    def abort(self) -> None:
        self._aborted = True
        self.requestInterruption()

    def run(self) -> None:
        if self._aborted or self.isInterruptionRequested():
            return
        t0 = time.perf_counter()
        try:
            from services.llm_catalog_service import resolve_llm_sampling_preset
            result = resolve_llm_sampling_preset(
                self.model_path_or_name,
                self.mode,
                allow_network=self.allow_network,
            )
            elapsed = time.perf_counter() - t0
            logger.debug(f"[LLMSamplingWorker] Завершено за {elapsed:.2f}s (aborted={self._aborted})")
            if self._aborted or self.isInterruptionRequested():
                return
            self.preset_ready.emit(result if isinstance(result, dict) else {})
        except Exception as exc:
            elapsed = time.perf_counter() - t0
            logger.warning(f"[LLMSamplingWorker] Ошибка автонастройки за {elapsed:.2f}s: {exc}", exc_info=True)
            if not self._aborted and not self.isInterruptionRequested():
                self.error_occurred.emit(str(exc))

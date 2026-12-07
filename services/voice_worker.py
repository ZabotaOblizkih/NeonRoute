"""
Dedicated CPU-only Voice Worker for NeonRoute (Silero TTS v5 & GigaAM/Whisper ASR).
Pure Python (no QObject/QThread) so both Desktop UI and Headless Mobile Server
can share a single serialized CPU execution lane without touching TaskQueueWorker or VRAMArbiter.
"""

from __future__ import annotations

import inspect
import logging
import queue
import threading
import traceback
import uuid
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("NeonRoute.VoiceWorker")


@dataclass
class VoiceTaskHandle:
    """Handle for a queued or running CPU voice task."""

    task_id: str
    task_type: str
    epoch: int
    abort_event: threading.Event
    future: Future = field(default_factory=Future)

    def cancel(self) -> None:
        """Signals local task cancellation without touching global LLM/Forge flags."""
        self.abort_event.set()
        if not self.future.done():
            self.future.cancel()

    @property
    def is_aborted(self) -> bool:
        return self.abort_event.is_set()


@dataclass
class _VoiceQueuedItem:
    handle: VoiceTaskHandle
    func: Callable[..., Any]
    args: tuple
    kwargs: Dict[str, Any]
    on_done: Optional[Callable[[Any], None]] = None
    on_error: Optional[Callable[[Exception], None]] = None
    on_aborted: Optional[Callable[[], None]] = None


class VoiceWorker:
    """
    Serialized CPU-only worker (max_workers=1) for voice synthesis and recognition.
    Uses per-task local abort_event and monotonic generation_epoch for instant barge-in.
    """

    def __init__(self, name: str = "NeonRoute.VoiceCPU"):
        self._name = name
        self._queue: queue.Queue[Optional[_VoiceQueuedItem]] = queue.Queue()
        self._lock = threading.RLock()
        self._generation_epoch: int = 0
        self._running: bool = False
        self._thread: Optional[threading.Thread] = None
        self._current_item: Optional[_VoiceQueuedItem] = None

    @property
    def generation_epoch(self) -> int:
        with self._lock:
            return self._generation_epoch

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running and self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self.is_running:
                return
            self._running = True
            self._thread = threading.Thread(target=self._run_loop, name=self._name, daemon=True)
            self._thread.start()
            logger.debug("[VoiceWorker] CPU voice worker started.")

    def bump_epoch(self) -> int:
        """Increments generation_epoch and aborts current + stale queued tasks."""
        with self._lock:
            self._generation_epoch += 1
            new_epoch = self._generation_epoch
            if self._current_item is not None:
                self._current_item.handle.abort_event.set()
            # Signal abort on any queued items belonging to older epochs
            for item in list(self._queue.queue):
                if item is not None and item.handle.epoch < new_epoch:
                    item.handle.abort_event.set()
            return new_epoch

    def abort_current(self) -> bool:
        """Aborts only the currently executing voice task via its local abort_event."""
        with self._lock:
            if self._current_item is not None:
                self._current_item.handle.abort_event.set()
                return True
            return False

    def submit(
        self,
        task_type: str,
        func: Callable[..., Any],
        *,
        args: tuple = (),
        kwargs: Optional[Dict[str, Any]] = None,
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
        on_aborted: Optional[Callable[[], None]] = None,
        preempt_previous: bool = False,
    ) -> VoiceTaskHandle:
        """
        Enqueues a CPU voice task.
        If preempt_previous=True, bumps generation_epoch so older tasks abort immediately.
        """
        self.start()
        with self._lock:
            if preempt_previous:
                epoch = self.bump_epoch()
            else:
                epoch = self._generation_epoch

            abort_event = threading.Event()
            handle = VoiceTaskHandle(
                task_id=str(uuid.uuid4()),
                task_type=task_type,
                epoch=epoch,
                abort_event=abort_event,
            )
            item = _VoiceQueuedItem(
                handle=handle,
                func=func,
                args=args,
                kwargs=dict(kwargs or {}),
                on_done=on_done,
                on_error=on_error,
                on_aborted=on_aborted,
            )
            self._queue.put(item)
            return handle

    def submit_tts(
        self,
        func: Callable[..., Any],
        *,
        args: tuple = (),
        kwargs: Optional[Dict[str, Any]] = None,
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
        on_aborted: Optional[Callable[[], None]] = None,
        preempt_previous: bool = True,
    ) -> VoiceTaskHandle:
        return self.submit(
            "tts",
            func,
            args=args,
            kwargs=kwargs,
            on_done=on_done,
            on_error=on_error,
            on_aborted=on_aborted,
            preempt_previous=preempt_previous,
        )

    def submit_asr(
        self,
        func: Callable[..., Any],
        *,
        args: tuple = (),
        kwargs: Optional[Dict[str, Any]] = None,
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
        on_aborted: Optional[Callable[[], None]] = None,
        preempt_previous: bool = False,
    ) -> VoiceTaskHandle:
        return self.submit(
            "asr",
            func,
            args=args,
            kwargs=kwargs,
            on_done=on_done,
            on_error=on_error,
            on_aborted=on_aborted,
            preempt_previous=preempt_previous,
        )

    @staticmethod
    def _accepts_abort_event(func: Callable[..., Any]) -> bool:
        try:
            sig = inspect.signature(func)
            for param in sig.parameters.values():
                if param.name == "abort_event" or param.kind == inspect.Parameter.VAR_KEYWORD:
                    return True
        except (TypeError, ValueError):
            pass
        return False

    def _run_loop(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                with self._lock:
                    if not self._running:
                        break
                continue

            if item is None:
                self._queue.task_done()
                break

            handle = item.handle
            with self._lock:
                self._current_item = item
                stale = handle.epoch < self._generation_epoch

            if stale or handle.abort_event.is_set() or not self._running:
                handle.abort_event.set()
                if not handle.future.done():
                    handle.future.cancel()
                self._safe_callback(item.on_aborted)
                with self._lock:
                    self._current_item = None
                self._queue.task_done()
                continue

            try:
                call_kwargs = dict(item.kwargs)
                if "abort_event" not in call_kwargs and self._accepts_abort_event(item.func):
                    call_kwargs["abort_event"] = handle.abort_event

                result = item.func(*item.args, **call_kwargs)

                with self._lock:
                    aborted = handle.abort_event.is_set() or handle.epoch < self._generation_epoch
                if aborted:
                    if not handle.future.done():
                        handle.future.cancel()
                    self._safe_callback(item.on_aborted)
                else:
                    if not handle.future.done():
                        handle.future.set_result(result)
                    self._safe_callback(item.on_done, result)
            except InterruptedError:
                handle.abort_event.set()
                if not handle.future.done():
                    handle.future.cancel()
                self._safe_callback(item.on_aborted)
            except Exception as exc:
                if handle.abort_event.is_set():
                    if not handle.future.done():
                        handle.future.cancel()
                    self._safe_callback(item.on_aborted)
                else:
                    logger.error(f"[VoiceWorker] Task {handle.task_id} ({handle.task_type}) failed: {exc}", exc_info=True)
                    try:
                        from services.bug_report_service import record_last_error
                        record_last_error(
                            summary=f"VoiceWorker ({handle.task_type}): {exc}",
                            traceback_text=traceback.format_exc(),
                            source="voice_worker",
                        )
                    except Exception:
                        pass
                    if not handle.future.done():
                        handle.future.set_exception(exc)
                    self._safe_callback(item.on_error, exc)
            finally:
                with self._lock:
                    self._current_item = None
                self._queue.task_done()

    @staticmethod
    def _safe_callback(cb: Optional[Callable[..., Any]], *args: Any) -> None:
        if cb is None:
            return
        try:
            cb(*args)
        except Exception as exc:
            logger.error(f"[VoiceWorker] Callback error: {exc}", exc_info=True)

    def stop(self, timeout: float = 1.5) -> None:
        """Stops the worker cleanly, aborting active and pending tasks."""
        with self._lock:
            self._running = False
            self.bump_epoch()
            thread = self._thread
        self._queue.put(None)
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        with self._lock:
            self._thread = None


_GLOBAL_VOICE_WORKER_LOCK = threading.Lock()
_GLOBAL_VOICE_WORKER: Optional[VoiceWorker] = None


def get_voice_worker() -> VoiceWorker:
    """Returns the shared singleton CPU VoiceWorker."""
    global _GLOBAL_VOICE_WORKER
    with _GLOBAL_VOICE_WORKER_LOCK:
        if _GLOBAL_VOICE_WORKER is None:
            _GLOBAL_VOICE_WORKER = VoiceWorker()
        return _GLOBAL_VOICE_WORKER


def shutdown_voice_worker(timeout: float = 1.5) -> None:
    """Stops and clears the global VoiceWorker singleton."""
    global _GLOBAL_VOICE_WORKER
    with _GLOBAL_VOICE_WORKER_LOCK:
        worker = _GLOBAL_VOICE_WORKER
        _GLOBAL_VOICE_WORKER = None
    if worker is not None:
        worker.stop(timeout=timeout)

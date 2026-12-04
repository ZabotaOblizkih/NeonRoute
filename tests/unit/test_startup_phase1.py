"""
Isolated unit tests for Startup Optimization Phase 1:
1. Lazy, thread-safe MemoryDB initialization under RLock (zero DB I/O on construction/import).
2. Lazy service properties on MainWindow (art_director, tts_service, stt_service).
3. Clean stop/cancel/requestInterruption + wait() for all background workers in ShutdownWorker.
"""

import concurrent.futures
from types import SimpleNamespace
from unittest.mock import MagicMock

from services.memory_db import MemoryDB


def test_memory_db_lazy_init_no_io_on_construction_and_threadsafe(tmp_path):
    """MemoryDB не создаёт и не открывает SQLite файл при создании экземпляра и потокобезопасен под RLock."""
    db_file = tmp_path / "lazy_memory.db"
    db = MemoryDB(db_path=db_file)

    assert not db_file.exists()
    assert db._db_initialized is False

    # Параллельная ленивая инициализация из 8 потоков не вызывает гонок SQLite
    def _worker(idx: int) -> int:
        return db.add_fact(f"Факт номер {idx}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(8)))

    assert db_file.exists()
    assert db._db_initialized is True
    assert all(r > 0 for r in results)


def test_main_window_lazy_service_properties(qapp, tmp_path, monkeypatch):
    """Ленивые свойства art_director / tts_service / stt_service не создаются при __init__ и работают при обращении."""
    monkeypatch.setattr("services.lm_studio.LMStudioClient.check_health", lambda self: True)
    monkeypatch.setattr("ui.main_window.MainWindow._start_background_services", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._release_startup_barrier", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._load_initial_background", lambda self: None)
    monkeypatch.setattr("services.process_manager.ProcessManager.start_lm_studio_async", lambda *a, **kw: None)

    from ui.main_window import MainWindow

    win = MainWindow()
    try:
        assert win._art_director is None
        assert win._tts_service is None
        assert win._stt_service is None

        # closeEvent не должен провоцировать создание _art_director, если он не использовался
        win._shutdown_completed = True
        win.close()
        assert win._art_director is None

        # При первом обращении свойства лениво инициализируются
        assert win.art_director is not None
        assert win._art_director is not None
        assert win.tts_service is not None
        assert win._tts_service is not None
        assert win.stt_service is not None
        assert win._stt_service is not None
    finally:
        if hasattr(win, "_startup_watchdog_timer") and win._startup_watchdog_timer:
            win._startup_watchdog_timer.stop()
        if hasattr(win, "reminder_controller") and win.reminder_controller:
            win.reminder_controller.cleanup()
        if hasattr(win, "health_worker") and win.health_worker:
            win.health_worker.stop()
            win.health_worker.wait(1000)
        if hasattr(win, "system_monitor") and win.system_monitor:
            win.system_monitor.stop()
            win.system_monitor.wait(1000)
        if hasattr(win, "task_queue") and win.task_queue:
            win.task_queue.stop()
            win.task_queue.wait(1000)
        qapp._kept_windows = getattr(qapp, "_kept_windows", [])
        qapp._kept_windows.append(win)


def test_shutdown_worker_stops_all_background_workers(qapp, monkeypatch):
    """ShutdownWorker останавливает и дожидается всех активных фоновых воркеров на MainWindow."""
    from ui.workers.shutdown_worker import ShutdownWorker

    def _make_worker(has_stop=False, has_cancel=False):
        w = MagicMock()
        w.isRunning.return_value = True
        if not has_stop:
            del w.stop
        if not has_cancel:
            del w.cancel
        return w

    knowledge_w = _make_worker()
    discovery_w = _make_worker()
    integrity_w = _make_worker()
    tool_w = _make_worker(has_cancel=True)
    manual_w = _make_worker(has_stop=True)

    fake_win = SimpleNamespace(
        _save_current_session=MagicMock(),
        app_config={},
        health_worker=MagicMock(),
        system_monitor=MagicMock(),
        task_queue=MagicMock(),
        _knowledge_sync_worker=knowledge_w,
        _discovery_worker=discovery_w,
        _integrity_worker=integrity_w,
        _tool_worker=tool_w,
        _active_manual_script_worker=manual_w,
        process_manager=MagicMock(),
    )

    monkeypatch.setattr("utils.config_manager.ConfigManager.save_config", lambda cfg: True)
    monkeypatch.setattr("services.memory_db.memory_db.close", lambda: None)

    worker = ShutdownWorker(fake_win)
    worker.run()

    for w in (knowledge_w, discovery_w, integrity_w, tool_w, manual_w):
        w.requestInterruption.assert_called_once()
        w.wait.assert_called_once_with(1000)
    tool_w.cancel.assert_called_once()
    manual_w.stop.assert_called_once()

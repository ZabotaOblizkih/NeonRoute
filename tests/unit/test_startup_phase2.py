"""
Isolated unit tests for Startup Optimization Phase 2 (background I/O):
1. Async session list loading with monotonic generation guard and close safety.
2. Async EnvironmentDoctor.check_missing() ignoring results when window is closing.
3. Background QImage loading -> GUI-thread QPixmap conversion and OSError-safe log cleanup.
"""

import os
import time
from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image
from PyQt6.QtGui import QImage


def _make_isolated_window(monkeypatch, stub_bg: bool = True):
    monkeypatch.setattr("services.lm_studio.LMStudioClient.check_health", lambda self: True)
    monkeypatch.setattr("ui.main_window.MainWindow._start_background_services", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._release_startup_barrier", lambda self: None)
    if stub_bg:
        monkeypatch.setattr("ui.main_window.MainWindow._load_initial_background", lambda self, sync=None: None)
    monkeypatch.setattr("services.process_manager.ProcessManager.start_lm_studio_async", lambda *a, **kw: None)

    from ui.main_window import MainWindow
    return MainWindow()


def _cleanup_window(qapp, win):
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


def test_async_session_load_ignores_stale_generation_and_closing(qapp, tmp_path, monkeypatch):
    """Устаревший результат фоновой загрузки сессий игнорируется при смене поколения или закрытии окна."""
    win = _make_isolated_window(monkeypatch, stub_bg=False)
    try:
        stale_sessions = [{"id": "stale_1", "title": "Устаревшая", "mode": "assistant"}]
        fresh_sessions = [{"id": "fresh_1", "title": "Актуальная", "mode": "assistant"}]

        monkeypatch.setattr("services.session_manager.SessionManager.list_sessions", staticmethod(lambda: fresh_sessions))
        monkeypatch.setattr(win, "_switch_to_session", MagicMock())
        monkeypatch.setattr(win, "_create_new_session", MagicMock())

        win._load_saved_sessions(sync=False)
        # Пока поток читает, в списке виден плейсхолдер
        assert win.chat_list_widget.count() >= 1

        # Ожидаем прихода сигнала от фонового потока
        t0 = time.monotonic()
        while "fresh_1" not in win._session_items and (time.monotonic() - t0) < 3.0:
            qapp.processEvents()
            time.sleep(0.01)

        assert "fresh_1" in win._session_items

        # Имитируем устаревшее поколение (generation - 1): не должно перезаписать _session_items
        stale_gen = win._sessions_load_generation - 1
        win._on_sessions_loaded(stale_gen, stale_sessions)
        assert "stale_1" not in win._session_items
        assert "fresh_1" in win._session_items

        # При закрытии окна _on_sessions_loaded также игнорируется
        win._is_closing = True
        win._on_sessions_loaded(win._sessions_load_generation, stale_sessions)
        assert "stale_1" not in win._session_items
    finally:
        _cleanup_window(qapp, win)


def test_async_env_doctor_ignored_when_window_closing(qapp, monkeypatch):
    """Результат EnvironmentDoctor.check_missing() не открывает диалог, если окно уже закрывается."""
    win = _make_isolated_window(monkeypatch, stub_bg=False)
    try:
        opened = []
        monkeypatch.setattr(win, "open_dependency_dialog", lambda: opened.append(True))
        monkeypatch.setattr("services.environment_doctor.EnvironmentDoctor.check_missing", staticmethod(lambda: ["numpy"]))

        win._is_closing = True
        win._shutdown_started = True
        win._on_deps_checked(["numpy"])
        qapp.processEvents()

        assert opened == []
    finally:
        _cleanup_window(qapp, win)


def test_background_image_loader_and_safe_log_cleanup(qapp, tmp_path, monkeypatch):
    """Фон декодируется в QImage, конвертируется в QPixmap на GUI-потоке; очистка логов устойчива к OSError."""
    bg_file = tmp_path / "bg.png"
    Image.new("RGBA", (64, 64), (10, 20, 30, 255)).save(bg_file, format="PNG")

    win = _make_isolated_window(monkeypatch, stub_bg=False)
    try:
        win._active_bg_path = str(bg_file)
        win.background_pixmap = None
        win._load_initial_background(sync=False)

        t0 = time.monotonic()
        while win.background_pixmap is None and (time.monotonic() - t0) < 3.0:
            qapp.processEvents()
            time.sleep(0.01)

        assert win.background_pixmap is not None
        assert not win.background_pixmap.isNull()
    finally:
        _cleanup_window(qapp, win)

    # Проверяем _cleanup_expired_logs_async: сохраняет активные логи, удаляет старые и не падает при OSError
    from main import _cleanup_expired_logs_async

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    active_log = logs_dir / "neonroute.log"
    active_log.write_text("active", encoding="utf-8")
    old_archive = logs_dir / "neonroute.log.2020-01-01"
    old_archive.write_text("old", encoding="utf-8")
    locked_archive = logs_dir / "neonroute.log.2020-01-02"
    locked_archive.write_text("locked", encoding="utf-8")

    old_ts = time.time() - (10 * 86400)
    os.utime(active_log, (old_ts, old_ts))
    os.utime(old_archive, (old_ts, old_ts))
    os.utime(locked_archive, (old_ts, old_ts))

    orig_unlink = Path.unlink

    def _guarded_unlink(self, *args, **kwargs):
        if self.name == "neonroute.log.2020-01-02":
            raise PermissionError("WinError 32 mock")
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _guarded_unlink)

    _cleanup_expired_logs_async(logs_dir=logs_dir, max_age_days=7)

    assert active_log.exists()
    assert not old_archive.exists()
    assert locked_archive.exists()

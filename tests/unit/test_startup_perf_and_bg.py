"""
Isolated unit tests for background QImage downscaling and resizeEvent debounce:
1. Background QImage pre-scaling in load_display_master_image & BgImageLoader, plus safe close/path mismatch guards.
2. 60ms debounce of _update_background_cache() across burst resizeEvent() calls and clean timer stop on closeEvent().
"""

import time
from unittest.mock import MagicMock

from PIL import Image
from PyQt6.QtCore import QEvent, QSize
from PyQt6.QtGui import QResizeEvent

from ui.common.image_utils import create_hidpi_background_buffer, load_display_master_image


def _make_win(monkeypatch):
    monkeypatch.setattr("services.lm_studio.LMStudioClient.check_health", lambda self: True)
    monkeypatch.setattr("ui.main_window.MainWindow._start_background_services", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._load_initial_background", lambda self, sync=None: None)
    monkeypatch.setattr("services.environment_doctor.EnvironmentDoctor.check_missing", staticmethod(lambda: []))

    from ui.main_window import MainWindow
    return MainWindow()


def _cleanup_win(qapp, win):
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


def test_background_qimage_downscale_and_guards(qapp, tmp_path, monkeypatch):
    """Фоновый даунскейл QImage уменьшает 4K-фон до целевого размера; при смене пути/закрытии результат игнорируется."""
    bg_4k = tmp_path / "bg_4k.png"
    Image.new("RGBA", (3840, 2160), (20, 40, 60, 255)).save(bg_4k, format="PNG")

    qimg = load_display_master_image(str(bg_4k), target_size=QSize(1280, 720), dpr=1.0)
    assert qimg is not None
    assert not qimg.isNull()
    assert qimg.width() <= 1280 and qimg.height() <= 720

    win = _make_win(monkeypatch)
    try:
        win._active_bg_path = str(bg_4k)
        win.background_pixmap = None

        # Несовпадающий путь игнорируется
        win._on_bg_image_loaded(str(tmp_path / "other.png"), qimg)
        assert win.background_pixmap is None

        # Закрывающееся окно игнорирует поздний сигнал
        win._is_closing = True
        win._on_bg_image_loaded(str(bg_4k), qimg)
        assert win.background_pixmap is None

        # Валидное окно применяет QImage -> QPixmap и собирает HiDPI-буфер
        win._is_closing = False
        win._on_bg_image_loaded(str(bg_4k), qimg)
        assert win.background_pixmap is not None
        buf = create_hidpi_background_buffer(win.background_pixmap, QSize(1280, 720), dpr=1.0)
        assert buf is not None and not buf.isNull()
    finally:
        win._shutdown_completed = True
        win.close()
        _cleanup_win(qapp, win)


def test_resize_event_debounces_background_cache_and_stops_on_close(qapp, monkeypatch):
    """Серия resizeEvent() вызывает _update_background_cache() 1 раз после дебаунса; closeEvent() стопает таймер."""
    win = _make_win(monkeypatch)
    try:
        update_mock = MagicMock()
        monkeypatch.setattr(win, "_update_background_cache", update_mock)

        for w, h in ((1000, 700), (1100, 750), (1200, 820)):
            ev = QResizeEvent(QSize(w, h), QSize(900, 650))
            win.resizeEvent(ev)

        # Сразу после серии resizeEvent пересчёт не вызван синхронно
        assert update_mock.call_count == 0
        assert getattr(win, "_bg_resize_timer", None) is not None
        assert win._bg_resize_timer.isActive() is True

        # После 60 мс дебаунса пересчёт выполняется ровно 1 раз
        t0 = time.monotonic()
        while update_mock.call_count == 0 and (time.monotonic() - t0) < 1.0:
            qapp.processEvents()
            time.sleep(0.01)

        assert update_mock.call_count == 1

        # При closeEvent таймер гарантированно останавливается
        win._schedule_background_cache_update(60)
        assert win._bg_resize_timer.isActive() is True
        win._shutdown_completed = True
        win.close()
        assert win._bg_resize_timer.isActive() is False
    finally:
        _cleanup_win(qapp, win)

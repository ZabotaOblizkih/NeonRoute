"""
NeonRoute - Desktop AI Orchestrator
Optimized for 8 GB VRAM (RTX 5050 Laptop / MSI Cyborg 15)
Main Entry Point
"""

import gc
import os
import sys
import logging
import threading
import traceback
import faulthandler
from datetime import datetime
from pathlib import Path
from typing import Optional
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

from config import (
    BASE_DIR, EXPORTS_DIR, OUTPUTS_DIR, AUDIO_DIR, LOGS_DIR,
    CHARACTERS_DIR, APP_NAME, APP_VERSION, SPLASH_PATH, APP_ICON_PATH,
    _rotate_if_oversized
)
# NOTE: ui.main_window is intentionally NOT imported here at module level.
# It is deferred inside main() so the splash screen can show and animate
# during the heavy transitive import chain (~50+ modules).

_FAULTHANDLER_FILE = None
_ACTIVE_CRASH_DIALOG = False
_LAST_CRASH_SIGNATURE = None
_LAST_CRASH_TS = 0.0


def _write_to_crash_log(header: str, err_msg: str):
    """Синхронная безопасная запись трассировки падения в logs/crash.log."""
    try:
        crash_file = LOGS_DIR / "crash.log"
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(crash_file, "a", encoding="utf-8") as f:
            f.write(f"\n{'='*70}\n[{timestamp}] {header}\n{'='*70}\n{err_msg}\n")
    except Exception:
        pass


def global_exception_handler(exc_type, exc_value, exc_traceback):
    """
    Global exception interceptor: logs full traceback to file/console
    and displays an interactive error dialog to prevent silent app crashes.
    """
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    err_msg = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    logging.error(f"Unhandled exception:\n{err_msg}")
    _write_to_crash_log("UNHANDLED MAIN THREAD EXCEPTION", err_msg)

    # If QApplication instance is already running, show informative modal error dialog
    if QApplication.instance():
        global _ACTIVE_CRASH_DIALOG, _LAST_CRASH_SIGNATURE, _LAST_CRASH_TS
        import time

        now = time.monotonic()
        sig = (getattr(exc_type, "__name__", str(exc_type)), str(exc_value))
        if _ACTIVE_CRASH_DIALOG or (sig == _LAST_CRASH_SIGNATURE and (now - _LAST_CRASH_TS) < 10.0):
            return

        _ACTIVE_CRASH_DIALOG = True
        _LAST_CRASH_SIGNATURE = sig
        _LAST_CRASH_TS = now
        open_report = False
        try:
            msg_box = QMessageBox()
            msg_box.setIcon(QMessageBox.Icon.Critical)
            msg_box.setWindowTitle("Ошибка NeonRoute")
            msg_box.setText("Произошла непредвиденная ошибка в приложении:")
            msg_box.setInformativeText(str(exc_value))
            msg_box.setDetailedText(err_msg)
            btn_report = msg_box.addButton("Сообщить об ошибке...", QMessageBox.ButtonRole.ActionRole)
            msg_box.setStandardButtons(QMessageBox.StandardButton.Ok)
            msg_box.exec()
            open_report = msg_box.clickedButton() is btn_report
        except Exception as dialog_err:
            logging.error(f"Failed to display error dialog: {dialog_err}")
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
        finally:
            _ACTIVE_CRASH_DIALOG = False

        if open_report:
            try:
                app = QApplication.instance()
                main_win = getattr(app, "_main_window", None) if app else None
                summary = f"{getattr(exc_type, '__name__', 'Exception')}: {exc_value}"
                if main_win is not None and hasattr(main_win, "open_bug_report_dialog"):
                    QTimer.singleShot(
                        0,
                        lambda: main_win.open_bug_report_dialog(
                            error_summary=summary,
                            traceback_text=err_msg,
                            source="crash_handler",
                        ),
                    )
                else:
                    from ui.dialogs.bug_report_dialog import BugReportDialog

                    dlg = BugReportDialog(
                        parent=None,
                        error_summary=summary,
                        traceback_text=err_msg,
                        source="crash_handler",
                    )
                    dlg.exec()
            except Exception as report_err:
                logging.error(f"Failed to open bug report dialog: {report_err}")
    else:
        sys.__excepthook__(exc_type, exc_value, exc_traceback)


def threading_exception_handler(args: threading.ExceptHookArgs):
    """
    Перехватчик необработанных исключений в фоновых потоках threading.Thread:
    логирует traceback в neonroute.log и гарантированно записывает в crash.log.
    """
    if issubclass(args.exc_type, KeyboardInterrupt):
        return

    err_msg = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
    thread_name = getattr(args.thread, "name", "UnknownThread")
    logging.error(f"Unhandled exception in background thread '{thread_name}':\n{err_msg}")
    _write_to_crash_log(f"UNHANDLED BACKGROUND THREAD EXCEPTION ({thread_name})", err_msg)


sys.excepthook = global_exception_handler
threading.excepthook = threading_exception_handler


def _cleanup_expired_logs_async(logs_dir: Optional[Path] = None, max_age_days: int = 7) -> None:
    """Удаляет архивы логов старше max_age_days в фоне, не блокируя старт и не падая при WinError 32."""
    import time

    target_dir = Path(logs_dir) if logs_dir else LOGS_DIR
    now = time.time()
    cutoff_seconds = max_age_days * 86400
    preserve_logs = {"crash.log", "stdout.log", "stderr.log", "neonroute.log", "llama_server.log"}
    try:
        candidates = list(target_dir.glob("*.log*"))
    except OSError:
        return

    for p in candidates:
        try:
            if p.is_file() and p.name not in preserve_logs and (now - p.stat().st_mtime) > cutoff_seconds:
                p.unlink(missing_ok=True)
        except OSError:
            pass


def setup_environment_and_logging():
    """Ensures directories exist, redirects pythonw streams, and enables faulthandler."""
    from logging.handlers import TimedRotatingFileHandler

    for directory in [BASE_DIR, EXPORTS_DIR, OUTPUTS_DIR, AUDIO_DIR, LOGS_DIR, CHARACTERS_DIR]:
        directory.mkdir(parents=True, exist_ok=True)

    # 0. Безопасная атомарная ротация логов до открытия дескрипторов (защита от WinError 32)
    _rotate_if_oversized(LOGS_DIR / "stdout.log")
    _rotate_if_oversized(LOGS_DIR / "stderr.log")
    _rotate_if_oversized(LOGS_DIR / "crash.log")
    _rotate_if_oversized(LOGS_DIR / "llama_server.log")

    # 1. Гигиена потоков в pythonw.exe: перенаправление sys.stdout и sys.stderr, если они None
    if sys.stdout is None:
        try:
            sys.stdout = open(LOGS_DIR / "stdout.log", "a", encoding="utf-8", buffering=1)
        except Exception:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")

    if sys.stderr is None:
        try:
            sys.stderr = open(LOGS_DIR / "stderr.log", "a", encoding="utf-8", buffering=1)
        except Exception:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")

    # 2. Активация faulthandler в logs/crash.log для отлова фатальных сбоев C++ / SEH / abort()
    global _FAULTHANDLER_FILE
    if _FAULTHANDLER_FILE is None:
        try:
            _FAULTHANDLER_FILE = open(LOGS_DIR / "crash.log", "a", encoding="utf-8")
            faulthandler.enable(file=_FAULTHANDLER_FILE, all_threads=True)
        except Exception as fh_err:
            logging.debug(f"Failed to enable faulthandler: {fh_err}")

    # 3. Daily rotating log file with 7-day retention
    log_file = LOGS_DIR / "neonroute.log"
    file_handler = TimedRotatingFileHandler(
        log_file,
        when="midnight",
        interval=1,
        backupCount=7,
        encoding="utf-8"
    )

    handlers = [file_handler]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))

    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        handlers=handlers
    )

    # Приглушаем INFO-спам сторонних HTTP/HF клиентов, сохраняя WARNING и ERROR
    for _noisy_logger in ("httpx", "httpcore", "huggingface_hub"):
        logging.getLogger(_noisy_logger).setLevel(logging.WARNING)

    try:
        from ui.log_console import setup_global_log_handler
        setup_global_log_handler()
    except Exception:
        pass

    logging.info(f"Initialized {APP_NAME} v{APP_VERSION} in {BASE_DIR}")


def main():
    setup_environment_and_logging()

    if sys.platform == "win32":
        import ctypes
        from config import APP_USER_MODEL_ID
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)

    # Qt High DPI & Rendering configuration
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    from qfluentwidgets import setTheme, Theme
    setTheme(Theme.DARK)

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)

    if APP_ICON_PATH.exists():
        from PyQt6.QtGui import QIcon
        app.setWindowIcon(QIcon(str(APP_ICON_PATH)))

    # --- Splash screen: visible immediately while MainWindow loads ---
    splash = None
    if SPLASH_PATH.exists():
        from ui.widgets.splash_screen import launch_isolated_splash
        splash = launch_isolated_splash(SPLASH_PATH)
        if hasattr(splash, "attach_import_pulse"):
            splash.attach_import_pulse()
        app.processEvents()

    threading.Thread(
        target=_cleanup_expired_logs_async,
        args=(LOGS_DIR,),
        daemon=True,
        name="LogCleanupWorker",
    ).start()

    def _boot_main_window() -> None:
        import time as _perf_time
        try:
            # Heavy transitive import of ~50+ modules happens here,
            # while the splash is visible and animating via import pulse.
            t_imp = _perf_time.perf_counter()
            from ui.main_window import MainWindow
            logging.info(f"[StartupPerf] import MainWindow: {(_perf_time.perf_counter() - t_imp) * 1000.0:.1f} ms")

            if splash:
                splash.pump_animation()

            t_init = _perf_time.perf_counter()
            window = MainWindow()
            logging.info(f"[StartupPerf] MainWindow(): {(_perf_time.perf_counter() - t_init) * 1000.0:.1f} ms")
            app._main_window = window  # keep strong reference, prevent GC

            # Показываем главное окно сразу после сборки UI, не блокируя его фоновым прогревом
            t_show = _perf_time.perf_counter()
            window.showMaximized()
            logging.info(f"[StartupPerf] showMaximized(): {(_perf_time.perf_counter() - t_show) * 1000.0:.1f} ms")
            if splash:
                splash.fade_out_and_close(duration_ms=450)
        except Exception:
            # If MainWindow construction crashes, ensure splash is dismissed
            if splash:
                splash.fade_out_and_close(duration_ms=450)
            raise

    # 15 ms delay gives the event loop one full paint cycle so the splash
    # frame is composited on-screen before the blocking import starts.
    QTimer.singleShot(15, _boot_main_window)
    exit_code = app.exec()
    win = getattr(app, "_main_window", None)
    app._main_window = None
    if win is not None:
        del win
    if splash is not None:
        try:
            splash.close()
        except Exception:
            pass
        del splash
    gc.collect()
    logging.shutdown()
    sys.exit(exit_code)
    # --- End splash integration ---


if __name__ == "__main__":
    main()

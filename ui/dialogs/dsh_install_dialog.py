"""
ui/dialogs/dsh_install_dialog.py
================================
Fluent-диалог проверки и фоновой установки CLI @deepseek-ai/dsh для режима «Инженер».
Наследуется от IsolatedFramelessDialog (без Win32 owner-связи GWLP_HWNDPARENT).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentTitleBar,
    IndeterminateProgressBar,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SubtitleLabel,
)

from services.dsh_agent_runtime import (
    DSH_EXPECTED_VERSION,
    DshAvailability,
    check_dsh_availability,
)
from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog

logger = logging.getLogger("NeonRoute.DshInstallDialog")

NODEJS_DOWNLOAD_URL = "https://nodejs.org/"


def _get_default_dsh_target_dir() -> Path:
    try:
        import config

        return Path(config.LOCAL_BIN_DIR) / "dsh"
    except Exception:
        return Path(__file__).resolve().parent.parent.parent / "bin" / "dsh"


def _dir_size_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    try:
        stack = [path]
        while stack:
            curr = stack.pop()
            try:
                with os.scandir(curr) as it:
                    for entry in it:
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(Path(entry.path))
                            else:
                                total += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
            except OSError:
                continue
    except OSError:
        return total
    return total


def _format_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024.0 * 1024.0):.1f} МБ"


def _format_elapsed(seconds: float) -> str:
    sec = max(0, int(seconds))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
                timeout=10,
            )
        else:
            proc.terminate()
            proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class DshInstallWorker(QThread):
    """Фоновый поток запуска scripts/setup_environment.py --step dsh без консоли."""

    finished_signal = pyqtSignal(bool, bool, str)  # ok, cancelled, message
    status_signal = pyqtSignal(str)

    def __init__(self, target_dir: Path, progress_file: Path, base_dir: Path):
        super().__init__(parent=None)
        self._target_dir = target_dir
        self._progress_file = progress_file
        self._base_dir = base_dir
        self._cancel_event = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()

    def cancel(self) -> None:
        self._cancel_event.set()
        with self._proc_lock:
            proc = self._proc
        if proc is not None:
            _terminate_process_tree(proc)

    def run(self) -> None:
        setup_script = self._base_dir / "scripts" / "setup_environment.py"
        if setup_script.is_file():
            cmd = [
                sys.executable,
                str(setup_script),
                "--step",
                "dsh",
                "--base-dir",
                str(self._base_dir),
                "--progress-file",
                str(self._progress_file),
            ]
        else:
            dl_script = self._base_dir / "scripts" / "download_dsh.py"
            cmd = [sys.executable, str(dl_script), "--if-missing"]

        env = os.environ.copy()
        env["NEONROUTE_INSTALL_PROGRESS_FILE"] = str(self._progress_file)
        env["PYTHONUNBUFFERED"] = "1"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

        self.status_signal.emit(f"Подготовка установки @deepseek-ai/dsh {DSH_EXPECTED_VERSION}...")
        output_lines: list[str] = []

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self._base_dir),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            with self._proc_lock:
                self._proc = proc
                if self._cancel_event.is_set():
                    _terminate_process_tree(proc)

            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if line:
                        output_lines.append(line)
                        if len(output_lines) > 40:
                            output_lines.pop(0)
                    if self._cancel_event.is_set():
                        _terminate_process_tree(proc)
                        break

            rc = proc.wait(timeout=15)
        except Exception as exc:
            if self._cancel_event.is_set():
                self._cleanup_after_abort()
                self.finished_signal.emit(False, True, "Установка отменена.")
                return
            self._cleanup_after_abort()
            self.finished_signal.emit(False, False, f"Ошибка запуска установщика: {exc}")
            return
        finally:
            with self._proc_lock:
                self._proc = None

        if self._cancel_event.is_set():
            self._cleanup_after_abort()
            self.finished_signal.emit(False, True, "Установка отменена. Незавершённые файлы очищены.")
            return

        if rc == 0:
            self.finished_signal.emit(True, False, f"@deepseek-ai/dsh {DSH_EXPECTED_VERSION} успешно установлен.")
            return

        self._cleanup_after_abort()
        tail = "\n".join(output_lines[-8:]) if output_lines else f"Код завершения: {rc}"
        self.finished_signal.emit(False, False, tail)

    def _cleanup_after_abort(self) -> None:
        try:
            from services.dsh_agent_runtime import cleanup_incomplete_dsh_install

            cleanup_incomplete_dsh_install(self._target_dir, keep_cache=True)
        except Exception as exc:
            logger.debug("[DshInstallDialog] Не удалось очистить незавершённую установку: %s", exc)


class DshInstallDialog(IsolatedFramelessDialog):
    """Fluent-окно с предложением установить DSH CLI и живым отображением прогресса."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        availability: Optional[DshAvailability] = None,
    ):
        super().__init__(parent=parent)
        self.setObjectName("DshInstallDialog")
        self.setWindowTitle("Установка DeepSeek Harness CLI — NeonRoute")
        self.setMinimumWidth(500)
        self.setMaximumWidth(580)

        self._availability = availability or check_dsh_availability()
        self._installed_ok = False
        self._worker: Optional[DshInstallWorker] = None
        self._temp_dir: Optional[tempfile.TemporaryDirectory] = None
        self._progress_file: Optional[Path] = None
        self._target_dir = _get_default_dsh_target_dir()
        self._base_dir = Path(__file__).resolve().parent.parent.parent
        self._start_time = 0.0
        self._last_sample_time = 0.0
        self._last_size_bytes = 0

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(500)
        self._poll_timer.timeout.connect(self._on_poll_progress)

        self._build_ui()
        self._apply_state_from_availability()

    def _build_ui(self) -> None:
        title_bar = FluentTitleBar(self)
        self.setTitleBar(title_bar)
        title_bar.raise_()

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 48, 24, 20)
        root.setSpacing(12)

        self.lbl_title = SubtitleLabel("Режим «Инженер» требует DSH CLI", self)
        root.addWidget(self.lbl_title)

        self.lbl_desc = BodyLabel("", self)
        self.lbl_desc.setWordWrap(True)
        root.addWidget(self.lbl_desc)

        self.progress_indeterminate = IndeterminateProgressBar(self)
        self.progress_indeterminate.setVisible(False)
        root.addWidget(self.progress_indeterminate)

        self.progress_bar = ProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        self.metrics_row = QWidget(self)
        m_layout = QHBoxLayout(self.metrics_row)
        m_layout.setContentsMargins(0, 0, 0, 0)
        m_layout.setSpacing(16)
        self.lbl_downloaded = CaptionLabel("Загружено: ~0.0 МБ", self.metrics_row)
        self.lbl_speed = CaptionLabel("Скорость: 0.0 МБ/с", self.metrics_row)
        self.lbl_elapsed = CaptionLabel("Время: 00:00", self.metrics_row)
        m_layout.addWidget(self.lbl_downloaded)
        m_layout.addWidget(self.lbl_speed)
        m_layout.addStretch(1)
        m_layout.addWidget(self.lbl_elapsed)
        self.metrics_row.setVisible(False)
        root.addWidget(self.metrics_row)

        self.lbl_stage = CaptionLabel("", self)
        self.lbl_stage.setWordWrap(True)
        self.lbl_stage.setVisible(False)
        root.addWidget(self.lbl_stage)

        self.lbl_detail = CaptionLabel("", self)
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_detail.setVisible(False)
        root.addWidget(self.lbl_detail)

        root.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.btn_secondary = PushButton("Отмена", self)
        self.btn_secondary.clicked.connect(self._on_secondary_clicked)
        btn_row.addWidget(self.btn_secondary)

        self.btn_recheck = PushButton("Проверить снова", self)
        self.btn_recheck.clicked.connect(self._on_recheck_clicked)
        self.btn_recheck.setVisible(False)
        btn_row.addWidget(self.btn_recheck)

        self.btn_primary = PrimaryPushButton("Установить DSH", self)
        self.btn_primary.clicked.connect(self._on_primary_clicked)
        btn_row.addWidget(self.btn_primary)

        root.addLayout(btn_row)

    @property
    def installed_ok(self) -> bool:
        return self._installed_ok

    def _apply_state_from_availability(self) -> None:
        av = self._availability
        self._mode = "ready"
        self.progress_indeterminate.stop()
        self.progress_indeterminate.setVisible(False)
        self.progress_bar.setVisible(False)
        self.metrics_row.setVisible(False)
        self.lbl_stage.setVisible(False)
        self.lbl_detail.setVisible(False)
        self.btn_recheck.setVisible(False)

        if av.ready:
            self._installed_ok = True
            self.lbl_title.setText("DSH CLI готов к работе")
            self.lbl_desc.setText(f"Обнаружен @deepseek-ai/dsh. Переход в режим «Инженер»...")
            self.btn_primary.setVisible(False)
            self.btn_secondary.setText("Закрыть")
            QTimer.singleShot(300, self.accept)
            return

        if not av.node_found or (not av.installed and not av.npm_found):
            missing = []
            if not av.node_found:
                missing.append("node")
            if not av.installed and not av.npm_found:
                missing.append("npm")
            self._mode = "node_missing"
            self.lbl_title.setText("Требуется Node.js 24+")
            self.lbl_desc.setText(
                f"Для установки и запуска @deepseek-ai/dsh {DSH_EXPECTED_VERSION} "
                f"не найден(ы) в PATH: {', '.join(missing)}.\n"
                "Установите Node.js 24+ с официального сайта и нажмите «Проверить снова»."
            )
            self.btn_primary.setText("Открыть nodejs.org")
            self.btn_primary.setVisible(True)
            self.btn_primary.setEnabled(True)
            self.btn_recheck.setVisible(True)
            self.btn_secondary.setText("Закрыть")
            return

        self._mode = "confirm"
        self.lbl_title.setText("Режим «Инженер» требует DSH CLI")
        self.lbl_desc.setText(
            f"Автономный CLI @deepseek-ai/dsh {DSH_EXPECTED_VERSION} не установлен.\n"
            "Установить его сейчас в папку bin/dsh? "
            "При сбое сети кэш npm сохраняется, а незавершённые файлы автоматически очищаются."
        )
        self.btn_primary.setText("Установить DSH")
        self.btn_primary.setVisible(True)
        self.btn_primary.setEnabled(True)
        self.btn_secondary.setText("Отмена")

    def _on_primary_clicked(self) -> None:
        if self._mode == "node_missing":
            QDesktopServices.openUrl(QUrl(NODEJS_DOWNLOAD_URL))
            return
        if self._mode in ("confirm", "error"):
            self._start_install()

    def _on_recheck_clicked(self) -> None:
        self._availability = check_dsh_availability()
        self._apply_state_from_availability()

    def _on_secondary_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self.lbl_stage.setText("Отмена установки и очистка незавершённых файлов...")
            self.btn_secondary.setEnabled(False)
            self._worker.cancel()
            return
        self.reject()

    def _start_install(self) -> None:
        self._mode = "installing"
        self._temp_dir = tempfile.TemporaryDirectory(prefix="neonroute_dsh_progress_")
        self._progress_file = Path(self._temp_dir.name) / "progress.txt"

        self.lbl_title.setText("Установка @deepseek-ai/dsh")
        self.lbl_desc.setText(f"Устанавливается @deepseek-ai/dsh {DSH_EXPECTED_VERSION} в bin/dsh...")
        self.lbl_detail.setVisible(False)
        self.lbl_stage.setText("Подготовка окружения...")
        self.lbl_stage.setVisible(True)

        self.progress_bar.setVisible(False)
        self.progress_indeterminate.setVisible(True)
        self.progress_indeterminate.start()

        self.lbl_downloaded.setText("Загружено: ~0.0 МБ")
        self.lbl_speed.setText("Скорость: 0.0 МБ/с")
        self.lbl_elapsed.setText("Время: 00:00")
        self.metrics_row.setVisible(True)

        self.btn_primary.setVisible(False)
        self.btn_recheck.setVisible(False)
        self.btn_secondary.setText("Отмена")
        self.btn_secondary.setEnabled(True)

        now = time.monotonic()
        self._start_time = now
        self._last_sample_time = now
        self._last_size_bytes = _dir_size_bytes(self._target_dir / "node_modules")

        self._worker = DshInstallWorker(
            target_dir=self._target_dir,
            progress_file=self._progress_file,
            base_dir=self._base_dir,
        )
        self._worker.status_signal.connect(self._on_worker_status)
        self._worker.finished_signal.connect(self._on_worker_finished)
        self._worker.start()
        self._poll_timer.start()

    def _on_worker_status(self, text: str) -> None:
        self.lbl_stage.setText(text)

    def _on_poll_progress(self) -> None:
        now = time.monotonic()
        elapsed = now - self._start_time
        self.lbl_elapsed.setText(f"Время: {_format_elapsed(elapsed)}")

        if self._progress_file is not None and self._progress_file.is_file():
            try:
                line = self._progress_file.read_text(encoding="utf-8", errors="replace").strip()
                if line:
                    self.lbl_stage.setText(line)
            except OSError:
                pass

        curr_size = _dir_size_bytes(self._target_dir / "node_modules")
        dt = max(0.001, now - self._last_sample_time)
        delta = max(0, curr_size - self._last_size_bytes)
        speed_mb_s = (delta / (1024.0 * 1024.0)) / dt
        self._last_sample_time = now
        self._last_size_bytes = curr_size

        self.lbl_downloaded.setText(f"Загружено: ~{_format_mb(curr_size)}")
        self.lbl_speed.setText(f"Скорость: {speed_mb_s:.1f} МБ/с")

    def _on_worker_finished(self, ok: bool, cancelled: bool, message: str) -> None:
        self._poll_timer.stop()
        self.progress_indeterminate.stop()
        self.progress_indeterminate.setVisible(False)
        self._cleanup_temp_dir()

        if ok:
            self._installed_ok = True
            self._mode = "done"
            self.progress_bar.setValue(100)
            self.progress_bar.setVisible(True)
            self.lbl_title.setText("DSH CLI установлен")
            self.lbl_desc.setText(message)
            self.lbl_stage.setText("Готово. Переход в режим «Инженер»...")
            self.btn_secondary.setText("Закрыть")
            self.btn_secondary.setEnabled(True)
            QTimer.singleShot(600, self.accept)
            return

        if cancelled:
            self._mode = "confirm"
            self.lbl_title.setText("Установка отменена")
            self.lbl_desc.setText(message)
            self.lbl_stage.setVisible(False)
            self.metrics_row.setVisible(False)
            self.btn_primary.setText("Установить DSH")
            self.btn_primary.setVisible(True)
            self.btn_primary.setEnabled(True)
            self.btn_secondary.setText("Закрыть")
            self.btn_secondary.setEnabled(True)
            return

        self._mode = "error"
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        self.lbl_title.setText("Не удалось установить DSH CLI")
        self.lbl_desc.setText(
            "Во время установки произошла ошибка. Незавершённые файлы очищены, "
            "а уже скачанные пакеты сохранены в кэше npm для быстрого повтора."
        )
        self.lbl_detail.setText(message)
        self.lbl_detail.setVisible(True)
        self.btn_primary.setText("Повторить")
        self.btn_primary.setVisible(True)
        self.btn_primary.setEnabled(True)
        self.btn_secondary.setText("Закрыть")
        self.btn_secondary.setEnabled(True)

    def _cleanup_temp_dir(self) -> None:
        if self._temp_dir is not None:
            try:
                self._temp_dir.cleanup()
            except Exception:
                pass
            self._temp_dir = None
        self._progress_file = None

    def _stop_worker_sync(self) -> None:
        self._poll_timer.stop()
        if self._worker is not None:
            if self._worker.isRunning():
                self._worker.cancel()
                self._worker.wait(5000)
            self._worker = None
        self._cleanup_temp_dir()

    def reject(self) -> None:
        self._stop_worker_sync()
        super().reject()

    def closeEvent(self, event) -> None:
        self._stop_worker_sync()
        super().closeEvent(event)


def ensure_dsh_available_with_dialog(parent: Optional[QWidget] = None) -> bool:
    """
    Быстро проверяет готовность DSH CLI; если не установлен — открывает Fluent-диалог
    с предложением установки. Возвращает True, если DSH готов к работе.
    """
    availability = check_dsh_availability()
    if availability.ready:
        return True
    dialog = DshInstallDialog(parent=parent, availability=availability)
    dialog.exec()
    if dialog.installed_ok:
        return True
    return check_dsh_availability().ready

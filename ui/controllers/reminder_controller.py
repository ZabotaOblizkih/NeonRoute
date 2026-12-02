"""
Reminder Controller for NeonRoute.
Periodically polls SQLite for due reminders and dispatches Windows Tray,
PowerShell Toasts, and in-app neon Toast widgets.
"""

import os
import subprocess
import threading
import logging
from datetime import datetime
from typing import List, Optional
from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QSystemTrayIcon, QStyle, QWidget
from ui.components.reminder_toast import ReminderToastWidget

logger = logging.getLogger("NeonRoute.ReminderController")


class ReminderController(QObject):
    reminder_triggered = pyqtSignal(str)

    def __init__(self, parent_window: QWidget):
        super().__init__(parent_window)
        self.window = parent_window
        self._active_toasts: List[ReminderToastWidget] = []

        # System Tray Icon
        self.tray_icon = QSystemTrayIcon(self.window)
        app_icon = self.window.windowIcon()
        if not app_icon.isNull():
            self.tray_icon.setIcon(app_icon)
        else:
            self.tray_icon.setIcon(self.window.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxInformation))
        self.tray_icon.show()

        # Heartbeat timer (every 4 seconds)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._check_reminders)
        self._timer.start(4000)

    def _check_reminders(self):
        try:
            from services.memory_db import memory_db
            due_list = memory_db.get_due_reminders()
            for item in due_list:
                r_id = item["id"]
                r_text = item["text"]
                r_time = item["remind_at"]
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                logger.info(f"[Reminder] Срабатывание #{r_id} (план: {r_time}, факт: {now_str}): {r_text!r}")
                memory_db.mark_reminder_done(r_id)

                self._dispatch_toast(r_text, r_time, reminder_id=r_id)
                self.reminder_triggered.emit(r_text)
        except Exception as e:
            logger.debug(f"[ReminderController] Heartbeat error: {e}")

    @staticmethod
    def _monitor_powershell_toast(proc: subprocess.Popen) -> None:
        """Проверяет код возврата и stderr процесса PowerShell Toast без блокировки UI."""
        try:
            _, stderr_bytes = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            logger.warning("[Reminder] Windows Toast (PowerShell) превысил таймаут 15с и был завершён")
            return
        except Exception as e:
            logger.debug(f"[Reminder] Ошибка чтения результата PowerShell Toast: {e}")
            return

        stderr_text = ""
        if stderr_bytes:
            try:
                stderr_text = stderr_bytes.decode("utf-8").strip()
            except UnicodeDecodeError:
                stderr_text = stderr_bytes.decode("cp1251", errors="replace").strip()

        if proc.returncode != 0 or stderr_text:
            logger.warning(f"[Reminder] Windows Toast вернул код {proc.returncode}: {stderr_text}")

    def _dispatch_toast(self, text: str, remind_at: str, reminder_id: Optional[int] = None):
        # 1. Native Windows Tray
        try:
            self.tray_icon.showMessage(
                "Элария • Напоминание",
                f"{text}\n({remind_at})",
                QSystemTrayIcon.MessageIcon.Information,
                12000
            )
        except Exception as te:
            logger.warning(f"[Reminder] Сбой QSystemTrayIcon.showMessage: {te}")

        # 2. PowerShell Toast Notification
        try:
            env = os.environ.copy()
            env["NR_TOAST_TEXT"] = str(text)
            ps_cmd = (
                '[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; '
                '$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); '
                '$textNodes = $template.GetElementsByTagName("text"); '
                '$textNodes.Item(0).AppendChild($template.CreateTextNode("Элария • Напоминание")) > $null; '
                '$textNodes.Item(1).AppendChild($template.CreateTextNode($env:NR_TOAST_TEXT)) > $null; '
                '$toast = [Windows.UI.Notifications.ToastNotification]::new($template); '
                '[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("NeonRoute").Show($toast);'
            )
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=0x08000000,
            )
            threading.Thread(
                target=self._monitor_powershell_toast,
                args=(proc,),
                daemon=True,
            ).start()
        except Exception as e:
            logger.error(f"[Reminder] Не удалось запустить PowerShell для Windows Toast: {e}", exc_info=True)

        # 3. In-App Neon Toast Widget
        toast = ReminderToastWidget(text, remind_at, self.window)
        toast.adjustSize()
        toast.setFixedWidth(320)

        margin_x = 24
        margin_y = 48
        x = self.window.width() - toast.width() - margin_x
        y = self.window.height() - toast.height() - margin_y

        active = [t for t in self._active_toasts if t.isVisible()]
        if active:
            y -= len(active) * (toast.height() + 10)

        toast.move(max(10, x), max(10, y))
        toast.show()
        toast.raise_()
        self._active_toasts.append(toast)
        rid_label = f"#{reminder_id}" if reminder_id is not None else "ad-hoc"
        logger.debug(f"[Reminder] Отображён внутриоконный ReminderToastWidget для {rid_label}")

    def cleanup(self) -> None:
        """Останавливает внутренний таймер и убирает трей-иконку с панели задач."""
        if hasattr(self, "_timer") and self._timer is not None:
            try:
                self._timer.stop()
            except Exception as te:
                logger.debug(f"[ReminderController] Error stopping timer: {te}")
        if hasattr(self, "tray_icon") and self.tray_icon is not None:
            try:
                self.tray_icon.hide()
            except Exception as ie:
                logger.debug(f"[ReminderController] Error hiding tray icon: {ie}")

    def stop(self) -> None:
        """Алиас для cleanup()."""
        self.cleanup()


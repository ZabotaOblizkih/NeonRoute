"""
Unit & UI tests for FloatingChatStatusWidget and viewport status overlay integration.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from PyQt6.QtCore import QAbstractAnimation, Qt
from PyQt6.QtWidgets import QWidget


def test_floating_chat_status_widget_priority_and_cleanup(qapp):
    from ui.components.typing_loader import FloatingChatStatusWidget

    host = QWidget()
    host.resize(640, 480)
    reposition_calls = []
    widget = FloatingChatStatusWidget(parent=host, on_geometry_changed=lambda: reposition_calls.append(1))
    host.show()
    try:
        assert widget.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is True
        assert widget.isVisible() is False
        assert widget.ring.aniGroup.state() == QAbstractAnimation.State.Stopped

        # 1. Assistant typing state
        widget.set_typing(True, "Элария думает")
        qapp.processEvents()
        assert widget.isVisible() is True
        assert widget.lbl_status.text() == "Элария думает..."
        assert widget.ring.aniGroup.state() == QAbstractAnimation.State.Running
        assert len(reposition_calls) >= 1

        # 2. Model loading takes priority over typing without losing typing state
        widget.set_model_loading(True, "Загрузка модели...")
        qapp.processEvents()
        assert widget.isVisible() is True
        assert widget.lbl_status.text() == "Загрузка модели..."

        # 3. Model ready falls back to active typing state seamlessly
        widget.set_model_loading(False)
        qapp.processEvents()
        assert widget.isVisible() is True
        assert widget.lbl_status.text() == "Элария думает..."

        # 4. Clearing typing hides widget and stops animation
        widget.clear_typing()
        qapp.processEvents()
        assert widget.isVisible() is False
        assert widget.ring.aniGroup.state() == QAbstractAnimation.State.Stopped

        # 5. Cleanup disposes permanently and ignores late signals
        widget.cleanup()
        widget.set_model_loading(True, "Загрузка модели...")
        widget.set_typing(True, "Элария думает")
        assert widget.isVisible() is False
        assert widget.ring.aniGroup.state() == QAbstractAnimation.State.Stopped
    finally:
        widget.cleanup()
        host.close()
        host.deleteLater()


def test_resolve_server_state_name_supports_both_signal_contracts():
    from ui.controllers.hardware_engine import resolve_server_state_name

    # ProcessManager contract: (state_name, message)
    assert resolve_server_state_name("STARTING", "Запуск сервера llama-server...") == "starting"
    assert resolve_server_state_name("SWITCHING_MODEL", "Загрузка модели 'qwen.gguf'...") == "switching_model"
    assert resolve_server_state_name("READY", "Модель готова к работе (3.2 с).") == "ready"
    assert resolve_server_state_name("ERROR", "OOM") == "error"

    # Legacy test contract: (old_state, new_state)
    assert resolve_server_state_name("STOPPED", "STARTING") == "starting"
    assert resolve_server_state_name("STARTING", "READY") == "ready"
    assert resolve_server_state_name("READY", "ERROR") == "error"


def test_main_window_floating_status_no_chat_bubble_and_viewport_positioning(qapp, monkeypatch):
    monkeypatch.setattr("services.lm_studio.LMStudioClient.check_health", lambda self: True)
    monkeypatch.setattr("ui.main_window.MainWindow._start_background_services", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._load_initial_background", lambda self, sync=None: None)
    monkeypatch.setattr("services.environment_doctor.EnvironmentDoctor.check_missing", staticmethod(lambda: []))

    from ui.main_window import MainWindow

    win = MainWindow()
    try:
        win.resize(960, 700)
        win.show()
        qapp.processEvents()

        bar = win.bottom_status_bar
        assert win.floating_status is not None
        assert win.floating_status.parent() is win.scroll_area.viewport()
        assert win.floating_status.isVisible() is False
        assert bar is not None
        assert bar.center_status.isVisible() is False

        # 1. Server state STARTING (ProcessManager format) shows centered
        # "Загрузка модели..." in the bottom status bar; the legacy floating
        # overlay stays hidden.
        win._on_server_state_changed("STARTING", "Загрузка модели 'test.gguf'...")
        qapp.processEvents()
        assert bar.center_status.isVisible() is True
        assert bar.center_status_label.text() == "Загрузка модели..."
        assert win.floating_status.isVisible() is False

        # 2. Task started while model is still loading keeps priority on model loading,
        # and does NOT insert TypingLoaderWidget bubble into chat_layout
        initial_layout_count = win.chat_layout.count()
        task = SimpleNamespace(
            id="t_float_1",
            task_type="llm",
            metadata={"session_id": win.current_session.get("id") if win.current_session else None},
        )
        win._active_tasks["t_float_1"] = task
        win._on_task_started("t_float_1", "Генерация ответа", "llm")
        qapp.processEvents()
        assert win.typing_loader is None
        assert win.chat_layout.count() == initial_layout_count
        assert bar.center_status_label.text() == "Загрузка модели..."
        assert bar.is_center_typing_active() is True
        assert win.floating_status.isVisible() is False

        # 3. Server becomes READY -> transitions smoothly to "Элария думает..."
        win._on_server_state_changed("READY", "Модель test.gguf готова к работе.")
        qapp.processEvents()
        assert bar.center_status.isVisible() is True
        assert bar.center_status_label.text() == "Элария думает..."
        assert win.floating_status.isVisible() is False

        # Center indicator is mounted inside the bottom status bar.
        assert bar.center_status.parent() is bar

        # 4. First streamed token immediately hides "Элария думает..." during streaming
        win._on_token_streamed("<think>Начинаю ответ")
        qapp.processEvents()
        assert bar.center_status.isVisible() is False
        assert bar.center_ring.aniGroup.state() == QAbstractAnimation.State.Stopped
        assert win.floating_status.isVisible() is False

        # 5. Removing typing loader remains idempotent
        win._remove_typing_loader()
        qapp.processEvents()
        assert bar.center_status.isVisible() is False
        assert bar.center_ring.aniGroup.state() == QAbstractAnimation.State.Stopped
    finally:
        from services.sandbox_manager import SandboxManager
        from services.tool_engine import ToolEngine
        win._shutdown_completed = True
        win.close()
        SandboxManager.set_active_session_id(None)
        ToolEngine.set_active_session_id(None)
        if hasattr(win, "reminder_controller") and win.reminder_controller:
            win.reminder_controller.cleanup()
        if hasattr(win, "system_monitor") and win.system_monitor:
            win.system_monitor.stop()
            win.system_monitor.wait(1000)
        if hasattr(win, "health_worker") and win.health_worker:
            win.health_worker.stop()
            win.health_worker.wait(1000)
        if hasattr(win, "task_queue") and win.task_queue:
            win.task_queue.stop()
            win.task_queue.wait(1000)
        qapp._kept_windows = getattr(qapp, "_kept_windows", [])
        qapp._kept_windows.append(win)

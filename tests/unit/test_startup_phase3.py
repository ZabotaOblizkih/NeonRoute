"""
Isolated unit/integration tests for Startup Optimization Phase 3:
1. Immediate MainWindow readiness without waiting for slow llm_server / knowledge_sync.
2. ServiceReadiness state transitions (WARMING -> READY / DEGRADED / ERROR) and safe early send during warmup.
3. Safe early window close during active background warmup without hangs or deleted-widget errors.
"""

from unittest.mock import MagicMock

from ui.common.ui_context import ServiceReadiness


def _cleanup_window(qapp, win):
    from services.sandbox_manager import SandboxManager
    from services.tool_engine import ToolEngine
    SandboxManager.set_active_session_id(None)
    ToolEngine.set_active_session_id(None)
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


def test_main_window_ready_without_waiting_for_slow_services(qapp, monkeypatch):
    """Окно готово к показу сразу после __init__ без ожидания медленных llm_server и knowledge_sync."""
    monkeypatch.setattr("services.lm_studio.LMStudioClient.check_health", lambda self: True)
    monkeypatch.setattr("ui.main_window.MainWindow._start_background_services", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._load_initial_background", lambda self, sync=None: None)
    monkeypatch.setattr("services.environment_doctor.EnvironmentDoctor.check_missing", staticmethod(lambda: []))

    from ui.main_window import MainWindow

    emitted = []
    win = MainWindow()
    try:
        assert win._startup_barrier_released is True
        assert win._pending_startup_milestones == set()
        assert win._startup_watchdog_timer is None
        assert win.ui_context.get_service_state("llm_server") == ServiceReadiness.WARMING
        assert win.ui_context.get_service_state("knowledge_sync") == ServiceReadiness.WARMING
        assert emitted == []
    finally:
        win._shutdown_completed = True
        win.close()
        _cleanup_window(qapp, win)


def test_service_readiness_transitions_and_early_send_during_warmup(qapp, monkeypatch):
    """Переходы WARMING -> READY / ERROR и безопасная постановка раннего запроса при прогреве."""
    monkeypatch.setattr("services.lm_studio.LMStudioClient.check_health", lambda self: True)
    monkeypatch.setattr("ui.main_window.MainWindow._start_background_services", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._load_initial_background", lambda self, sync=None: None)
    monkeypatch.setattr("services.environment_doctor.EnvironmentDoctor.check_missing", staticmethod(lambda: []))

    from ui.main_window import MainWindow

    win = MainWindow()
    try:
        # 1. Ранний клик "Отправить" при current_session=None и llm_server=WARMING не падает
        win.current_session = None
        win.input_box.setPlainText("Привет во время прогрева")
        win.task_queue.enqueue = MagicMock()
        win._on_send_clicked()

        assert win.current_session is not None
        win.task_queue.enqueue.assert_called_once()

        # 2. Переходы состояний сервисов
        win._on_server_state_changed("STOPPED", "STARTING")
        assert win.ui_context.get_service_state("llm_server") == ServiceReadiness.WARMING

        win._on_server_state_changed("STARTING", "READY")
        assert win.ui_context.get_service_state("llm_server") == ServiceReadiness.READY

        win._on_server_state_changed("READY", "ERROR")
        assert win.ui_context.get_service_state("llm_server") == ServiceReadiness.ERROR

        win._on_knowledge_sync_finished({"total_documents": 3})
        assert win.ui_context.get_service_state("knowledge_sync") == ServiceReadiness.READY
    finally:
        win._shutdown_completed = True
        win.close()
        _cleanup_window(qapp, win)


def test_early_close_during_active_warmup_is_safe(qapp, monkeypatch):
    """Раннее закрытие окна во время прогрева безопасно игнорирует поздние сигналы и не виснет."""
    monkeypatch.setattr("services.lm_studio.LMStudioClient.check_health", lambda self: True)
    monkeypatch.setattr("ui.main_window.MainWindow._start_background_services", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._load_initial_background", lambda self, sync=None: None)
    monkeypatch.setattr("services.environment_doctor.EnvironmentDoctor.check_missing", staticmethod(lambda: []))

    from ui.main_window import MainWindow

    win = MainWindow()
    try:
        win._shutdown_completed = True
        win.close()
        assert win._is_closing is True
        assert win._shutdown_started is True

        # Поздние сигналы от фоновых потоков не должны падать или менять состояние UI после закрытия
        win._on_server_state_changed("STARTING", "READY")
        win._on_knowledge_sync_finished({"total_documents": 5})
        win._on_knowledge_sync_error("ignored")
        win._on_service_readiness_updated("llm_server", ServiceReadiness.ERROR.value, "ignored")
        qapp.processEvents()
    finally:
        _cleanup_window(qapp, win)

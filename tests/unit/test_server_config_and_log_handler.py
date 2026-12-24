import logging
from pathlib import Path

from PyQt6 import sip

from services.server_config import ServerConfigResolver
from ui import log_console


def test_resolve_model_path_returns_none_for_cloud_model_without_warning(monkeypatch):
    records = []

    class CaptureHandler(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    sc_logger = logging.getLogger("NeonRoute.ServerConfig")
    cap = CaptureHandler()
    sc_logger.addHandler(cap)
    try:
        monkeypatch.setattr(
            ServerConfigResolver,
            "discover_gguf_models",
            staticmethod(lambda: {"gemma-4-12b-it-Q4_K_S": Path("gemma-4-12b-it-Q4_K_S.gguf")}),
        )
        monkeypatch.setattr(ServerConfigResolver, "load_ini", staticmethod(lambda: {}))

        res = ServerConfigResolver.resolve_model_path("cloud::huggingface::Qwen/Qwen4-35B-A3B")

        assert res is None
        assert not any("не найдена на диске" in msg for msg in records)
    finally:
        sc_logger.removeHandler(cap)


def test_teardown_global_log_handler_removes_handler_before_qt_delete(qapp):
    log_console.teardown_global_log_handler()
    handler = log_console.setup_global_log_handler()
    root = logging.getLogger()

    assert handler in root.handlers

    log_console.teardown_global_log_handler()

    assert handler not in root.handlers
    assert log_console._GLOBAL_QT_HANDLER is None
    assert all(ref() is not handler for ref in list(getattr(logging, "_handlerList", [])))

    # Deleting the wrapped C++ object afterwards must no longer expose it to logging.shutdown()
    sip.delete(handler)
    log_console.teardown_global_log_handler()  # idempotent

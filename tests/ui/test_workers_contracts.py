"""
Contract & QThread lifecycle tests for ui/workers/*:
- LocalIntegrityWorker, RemoteUpdateCheckWorker, SelectiveUpdateApplyWorker
- BugReportSendWorker
- ModelDiscoveryWorker
- ToolExecutionWorker
"""

import os
import time
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication(["-platform", "offscreen"])
    return app


def _run_worker_and_wait(qapp, worker, timeout_sec: float = 3.0) -> None:
    worker.start()
    t0 = time.time()
    while worker.isRunning() and (time.time() - t0) < timeout_sec:
        qapp.processEvents()
        time.sleep(0.01)
    assert worker.wait(1500) is True
    qapp.processEvents()


def test_local_integrity_worker_emits_report(qapp, tmp_path, monkeypatch):
    from ui.workers.integrity_worker import LocalIntegrityWorker

    fake_report = SimpleNamespace(ok=True, missing=[], mismatched=[])
    monkeypatch.setattr("ui.workers.integrity_worker.verify_local_integrity", lambda *a, **kw: fake_report)

    worker = LocalIntegrityWorker(tmp_path)
    received = []
    worker.check_completed.connect(lambda r: received.append(r))

    _run_worker_and_wait(qapp, worker)
    assert len(received) == 1
    assert received[0].ok is True


def test_local_integrity_worker_handles_exception_gracefully(qapp, tmp_path, monkeypatch):
    from ui.workers.integrity_worker import LocalIntegrityWorker

    monkeypatch.setattr(
        "ui.workers.integrity_worker.verify_local_integrity",
        MagicMock(side_effect=RuntimeError("Corrupted manifest JSON")),
    )

    worker = LocalIntegrityWorker(tmp_path)
    received = []
    worker.check_completed.connect(lambda r: received.append(r))

    _run_worker_and_wait(qapp, worker)
    assert received == [None]


def test_remote_update_check_worker_success_and_exception(qapp, tmp_path, monkeypatch):
    from ui.workers.integrity_worker import RemoteUpdateCheckWorker

    # 1. Штатный прогон
    monkeypatch.setattr(
        "ui.workers.integrity_worker.fetch_remote_release_manifest",
        lambda **kw: ({"version": "1.0.0"}, {"tag": "v1.0.0"}, None),
    )
    monkeypatch.setattr(
        "ui.workers.integrity_worker.analyze_three_way_updates",
        lambda **kw: SimpleNamespace(updates=["a.py"]),
    )
    w_ok = RemoteUpdateCheckWorker(tmp_path, "0.9.9")
    out_ok = []
    w_ok.check_finished.connect(lambda rep, meta, err: out_ok.append((rep, meta, err)))
    _run_worker_and_wait(qapp, w_ok)

    assert len(out_ok) == 1
    assert out_ok[0][0].updates == ["a.py"]
    assert out_ok[0][1]["remote_manifest"] == {"version": "1.0.0"}
    assert out_ok[0][2] is None

    # 2. Обработка исключения внутри run()
    monkeypatch.setattr(
        "ui.workers.integrity_worker.fetch_remote_release_manifest",
        MagicMock(side_effect=RuntimeError("GitHub rate limit")),
    )
    w_err = RemoteUpdateCheckWorker(tmp_path, "0.9.9")
    out_err = []
    w_err.check_finished.connect(lambda rep, meta, err: out_err.append((rep, meta, err)))
    _run_worker_and_wait(qapp, w_err)

    assert len(out_err) == 1
    assert out_err[0][0] is None
    assert "GitHub rate limit" in out_err[0][2]


def test_selective_update_apply_worker_cancel_and_error(qapp, tmp_path, monkeypatch):
    from ui.workers.integrity_worker import SelectiveUpdateApplyWorker

    def _fake_download(*args, progress_cb=None, cancel_check=None, **kwargs):
        if progress_cb:
            progress_cb(1, 2, "Downloading")
        if cancel_check and cancel_check():
            return {"cancelled": True}
        return {"applied": ["a.py"]}

    monkeypatch.setattr("ui.workers.integrity_worker.download_and_stage_update", _fake_download)

    w_cancel = SelectiveUpdateApplyWorker("https://example.com/rel.zip", tmp_path, ["a.py"], {}, {})
    w_cancel.cancel()
    prog = []
    res_cancel = []
    w_cancel.progress_updated.connect(lambda c, t, m: prog.append((c, t, m)))
    w_cancel.apply_finished.connect(lambda r, err: res_cancel.append((r, err)))
    _run_worker_and_wait(qapp, w_cancel)

    assert prog == [(1, 2, "Downloading")]
    assert res_cancel == [({"cancelled": True}, None)]

    # Исключение внутри run()
    monkeypatch.setattr(
        "ui.workers.integrity_worker.download_and_stage_update",
        MagicMock(side_effect=OSError("Disk full")),
    )
    w_err = SelectiveUpdateApplyWorker("https://example.com/rel.zip", tmp_path, ["a.py"], {}, {})
    res_err = []
    w_err.apply_finished.connect(lambda r, err: res_err.append((r, err)))
    _run_worker_and_wait(qapp, w_err)
    assert res_err[0][0] is None
    assert "Disk full" in res_err[0][1]


def test_bug_report_send_worker_success_and_exception(qapp, monkeypatch):
    from ui.workers.bug_report_worker import BugReportSendWorker

    monkeypatch.setattr("ui.workers.bug_report_worker.send_bug_report", lambda **kw: {"ok": True, "id": "bug-42"})
    w_ok = BugReportSendWorker("https://example.com/bug", "Crash", "Traceback...")
    ok_res = []
    w_ok.finished_with_result.connect(lambda r: ok_res.append(r))
    _run_worker_and_wait(qapp, w_ok)
    assert ok_res == [{"ok": True, "id": "bug-42"}]

    monkeypatch.setattr(
        "ui.workers.bug_report_worker.send_bug_report",
        MagicMock(side_effect=ConnectionError("Worker unreachable")),
    )
    w_err = BugReportSendWorker("https://example.com/bug", "Crash", "Traceback...")
    err_res = []
    w_err.error_occurred.connect(lambda e: err_res.append(e))
    _run_worker_and_wait(qapp, w_err)
    assert err_res == ["Worker unreachable"]


def test_model_discovery_worker_success_and_exception_fallback(qapp):
    from ui.workers.model_discovery_worker import ModelDiscoveryWorker

    pm = MagicMock()
    pm.get_available_lms_models.return_value = ["qwen-7b", "llama-8b"]
    pm.is_lm_studio_running.return_value = True
    lm = MagicMock()
    lm.get_models.return_value = ["llama-8b", "gemma-12b"]
    fc = MagicMock()
    fc.is_running.return_value = False
    fc.get_installed_checkpoints.return_value = ["sdxl_v1.safetensors"]

    w_ok = ModelDiscoveryWorker(pm, lm, fc)
    lms_out, forge_out = [], []
    w_ok.lms_models_ready.connect(lambda m: lms_out.append(m))
    w_ok.forge_models_ready.connect(lambda f: forge_out.append(f))
    _run_worker_and_wait(qapp, w_ok)

    assert lms_out == [["qwen-7b", "llama-8b", "gemma-12b"]]
    assert forge_out == [["✨ Арт-директор (Авто)", "sdxl_v1.safetensors"]]

    # При падении провайдеров поток не роняет приложение и эмитит безопасные фолбэки
    pm_bad = MagicMock()
    pm_bad.get_available_lms_models.side_effect = RuntimeError("cli failed")
    fc_bad = MagicMock()
    fc_bad.is_running.side_effect = RuntimeError("forge failed")

    w_err = ModelDiscoveryWorker(pm_bad, lm, fc_bad)
    lms_err, forge_err = [], []
    w_err.lms_models_ready.connect(lambda m: lms_err.append(m))
    w_err.forge_models_ready.connect(lambda f: forge_err.append(f))
    _run_worker_and_wait(qapp, w_err)

    assert lms_err == [[]]
    assert forge_err == [["✨ Арт-директор (Авто)"]]


def test_tool_execution_worker_success_and_error(qapp, tmp_path, monkeypatch):
    import shutil
    import config
    import services.sandbox_manager as sbm
    from services.sandbox_manager import SandboxManager
    from ui.workers.tool_execution_worker import ToolExecutionWorker

    sandbox_root = (config.BASE_DIR / "pytest_airgap_sandbox" / f"worker_{tmp_path.name}").resolve()
    ws = sandbox_root / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "WORKSPACE_DIR", ws)
    monkeypatch.setattr(sbm, "WORKSPACE_DIR", ws, raising=False)
    monkeypatch.setattr(SandboxManager, "_workspace_dir_override", ws)
    SandboxManager.set_active_session_id(None)

    try:
        w_ok = ToolExecutionWorker(tool_name="write_file", params={"filename": "hello.txt"}, content="hello world")
        out_ok = []
        w_ok.finished.connect(lambda payload: out_ok.append(payload))
        _run_worker_and_wait(qapp, w_ok)

        assert len(out_ok) == 1
        assert out_ok[0]["overall_success"] is True
        assert (ws / "hello.txt").read_text(encoding="utf-8") == "hello world"

        # Исключение внутри ToolEngine.execute_tool перехватывается воркером
        monkeypatch.setattr(
            "services.tool_engine.ToolEngine.execute_tool",
            MagicMock(side_effect=RuntimeError("Unexpected disk error")),
        )
        w_err = ToolExecutionWorker(tool_name="read_file", params={"filename": "hello.txt"})
        out_err = []
        w_err.finished.connect(lambda payload: out_err.append(payload))
        _run_worker_and_wait(qapp, w_err)

        assert len(out_err) == 1
        assert out_err[0]["overall_success"] is False
        assert "Unexpected disk error" in out_err[0]["results"][0]["result"]
    finally:
        SandboxManager.set_active_session_id(None)
        shutil.rmtree(sandbox_root, ignore_errors=True)

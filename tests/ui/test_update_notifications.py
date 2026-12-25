"""Focused tests for in-window update banner, auto-check toggle, and non-blocking worker lifecycle."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from PyQt6.QtWidgets import QWidget

from services.integrity_service import FileUpdateStatus, ThreeWayFileEntry, ThreeWayReport


def _sample_report(is_up_to_date: bool = False, version: str = "2.0.0-beta") -> ThreeWayReport:
    entries = []
    if not is_up_to_date:
        entries.append(
            ThreeWayFileEntry(
                rel_path="ui/main_window.py",
                status=FileUpdateStatus.UPDATE_SAFE,
                local_sha="aaa",
                base_sha="aaa",
                remote_sha="bbb",
                remote_size=2048,
                default_checked=True,
            )
        )
    return ThreeWayReport(
        remote_version=version,
        remote_tag=f"v{version}",
        remote_aggregate_hash="hash-remote",
        local_version="1.0.0-beta",
        local_aggregate_hash="hash-local",
        base_available=True,
        is_up_to_date=is_up_to_date,
        entries=entries,
    )


def test_updates_dialog_preloaded_report_and_auto_check_toggle(qapp, monkeypatch):
    from utils.config_manager import ConfigManager
    from ui.dialogs.updates_dialog import UpdatesDialog

    saved_settings = {}
    monkeypatch.setattr(
        ConfigManager,
        "update_setting",
        lambda key, value: saved_settings.__setitem__(key, value),
    )

    parent = QWidget()
    parent.app_config = {"auto_check_updates": True}
    toggled_events = []
    synced_events = []
    parent._on_auto_check_updates_changed = lambda enabled: toggled_events.append(enabled)
    parent._sync_update_state_from_dialog = lambda report, meta: synced_events.append((report, meta))

    report = _sample_report(is_up_to_date=False, version="2.1.0-beta")
    meta = {"body": "### What's new\n- Test fix", "zip_url": "https://example.invalid/update.zip"}

    dlg = UpdatesDialog(parent=parent, initial_report=report, initial_meta=meta)
    try:
        assert dlg.switch_auto_check.isChecked() is True
        assert "v2.1.0-beta" in dlg.lbl_remote_status.text()
        assert dlg.btn_apply.isEnabled() is True
        assert len(synced_events) == 1

        dlg.switch_auto_check.setChecked(False)
        qapp.processEvents()
        assert saved_settings["auto_check_updates"] is False
        assert parent.app_config["auto_check_updates"] is False
        assert toggled_events == [False]
    finally:
        dlg.close()
        parent.close()


def test_main_window_background_update_check_guards_and_non_blocking_detach(monkeypatch):
    from ui.main_window import MainWindow, _DETACHED_UPDATE_WORKERS

    class _FakeStatusBar:
        def __init__(self):
            self.calls = []

        def set_update_available(self, available: bool, version: str = ""):
            self.calls.append((available, version))

    class _FakeMain:
        _is_auto_check_updates_enabled = MainWindow._is_auto_check_updates_enabled
        _start_background_update_check = MainWindow._start_background_update_check
        _cancel_and_detach_update_worker = MainWindow._cancel_and_detach_update_worker
        _on_background_update_check_finished = MainWindow._on_background_update_check_finished
        _on_auto_check_updates_changed = MainWindow._on_auto_check_updates_changed

        def __init__(self):
            self.app_config = {"auto_check_updates": False}
            self.bottom_status_bar = _FakeStatusBar()
            self._update_check_generation = 0
            self._update_check_worker = None
            self.banners = []

        def _show_update_available_banner(self, version: str):
            self.banners.append(version)

    win = _FakeMain()

    # 1. Disabled in settings -> worker must not start.
    win._start_background_update_check()
    assert win._update_check_worker is None

    # 2. Enabled -> shows button + banner once per version, ignores stale generation.
    win.app_config["auto_check_updates"] = True
    win._update_check_generation = 2
    report = _sample_report(is_up_to_date=False, version="2.2.0-beta")

    win._on_background_update_check_finished(report, {}, None, generation=1)
    assert win.bottom_status_bar.calls == []
    assert win.banners == []

    win._on_background_update_check_finished(report, {}, None, generation=2)
    win._on_background_update_check_finished(report, {}, None, generation=2)
    assert win.bottom_status_bar.calls == [(True, "2.2.0-beta"), (True, "2.2.0-beta")]
    assert win.banners == ["2.2.0-beta"]

    # 3. Cancel & detach never calls wait() and detaches running worker safely.
    fake_worker = MagicMock()
    fake_worker.isRunning.return_value = True
    win._update_check_worker = fake_worker

    win._on_auto_check_updates_changed(False)
    fake_worker.cancel.assert_called_once()
    fake_worker.wait.assert_not_called()
    assert fake_worker in _DETACHED_UPDATE_WORKERS
    assert win._update_check_worker is None
    assert win.bottom_status_bar.calls[-1] == (False, "")

    _DETACHED_UPDATE_WORKERS.discard(fake_worker)


def test_update_banner_fits_inside_parent_without_right_clipping(qapp):
    from qfluentwidgets import InfoBarPosition
    from qfluentwidgets.components.widgets.info_bar import InfoBarManager
    from ui.main_window import MainWindow

    class _Host(QWidget):
        _show_update_available_banner = MainWindow._show_update_available_banner

        def _open_updates_dialog(self):
            pass

    host = _Host()
    host.resize(1280, 720)
    host.show()
    qapp.processEvents()
    try:
        host._show_update_available_banner("1.0.1.6-beta")
        qapp.processEvents()
        bar = host._update_info_bar
        assert bar is not None
        assert bar.isVisible()
        end_pos = InfoBarManager.make(InfoBarPosition.TOP_RIGHT)._pos(bar, host)
        assert end_pos.x() >= 0
        assert end_pos.x() + bar.width() <= host.width()
    finally:
        bar = getattr(host, "_update_info_bar", None)
        if bar is not None:
            bar.close()
        host.close()


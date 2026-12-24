from pathlib import Path
from unittest.mock import MagicMock

from scripts import download_dsh
from services import dsh_agent_runtime as dsh_rt
from services.mode_coordinator import AppMode, ModeCoordinator


def test_cleanup_incomplete_dsh_install_removes_broken_node_modules_but_keeps_cache(tmp_path):
    target = tmp_path / "dsh"
    broken_pkg = target / "node_modules" / "@deepseek-ai" / "dsh"
    broken_pkg.mkdir(parents=True)
    (broken_pkg / "partial.tmp").write_text("partial", encoding="utf-8")
    npm_cache = target / ".npm-cache"
    npm_cache.mkdir()
    (npm_cache / "index").write_text("cached", encoding="utf-8")
    stale_tmp = target / ".npm-tmp-123"
    stale_tmp.mkdir()

    download_dsh.cleanup_incomplete_dsh_install(target, keep_cache=True)

    assert not (target / "node_modules").exists()
    assert not stale_tmp.exists()
    assert (npm_cache / "index").is_file()


def test_cleanup_incomplete_dsh_install_preserves_valid_install(tmp_path):
    target = tmp_path / "dsh"
    cli = target / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("// ok", encoding="utf-8")

    download_dsh.cleanup_incomplete_dsh_install(target, keep_cache=True)

    assert cli.is_file()


def test_check_dsh_availability_reports_missing_cli_and_node(tmp_path, monkeypatch):
    monkeypatch.delenv("DSH_INSTALL_DIR", raising=False)
    monkeypatch.delenv("DSH_NODE_EXECUTABLE", raising=False)
    monkeypatch.setattr(dsh_rt, "_default_dsh_install_dir", lambda: None)
    monkeypatch.setattr(dsh_rt.shutil, "which", lambda name: None)

    av = dsh_rt.check_dsh_availability()

    assert av.installed is False
    assert av.node_found is False
    assert av.npm_found is False
    assert av.ready is False
    assert "DSH_INSTALL_DIR" in av.reason


def test_check_dsh_availability_ready_when_cli_and_node_exist(tmp_path, monkeypatch):
    cli = tmp_path / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("// ok", encoding="utf-8")
    monkeypatch.setenv("DSH_INSTALL_DIR", str(tmp_path))
    monkeypatch.setenv("DSH_NODE_EXECUTABLE", "node.exe")
    monkeypatch.setattr(dsh_rt.shutil, "which", lambda name: "npm.cmd" if "npm" in name else "node.exe")

    av = dsh_rt.check_dsh_availability()

    assert av.installed is True
    assert av.node_found is True
    assert av.npm_found is True
    assert av.ready is True


def test_mode_coordinator_blocks_engineer_when_dsh_missing(monkeypatch):
    mw = MagicMock()
    mw.current_mode = "assistant"
    mw._is_switching_session = False
    coord = ModeCoordinator(mw)
    teardown = MagicMock()
    monkeypatch.setattr(coord, "_teardown_current_mode", teardown)
    monkeypatch.setattr(coord, "_ensure_dsh_ready", lambda: False)

    ok = coord.transition_to(AppMode.ENGINEER)

    assert ok is False
    assert coord.current_mode == AppMode.ASSISTANT
    teardown.assert_not_called()


def test_mode_coordinator_allows_engineer_when_dsh_ready(monkeypatch):
    mw = MagicMock()
    mw.current_mode = "assistant"
    mw._is_switching_session = False
    mw.chat_history = []
    coord = ModeCoordinator(mw)
    monkeypatch.setattr(coord, "_ensure_dsh_ready", lambda: True)
    monkeypatch.setattr(coord, "_teardown_current_mode", lambda: None)
    monkeypatch.setattr(coord, "_find_latest_session_for_mode", lambda mode: {"id": "s1", "mode": "engineer"})
    monkeypatch.setattr(coord, "_boot_target_mode", lambda mode, sess: None)
    monkeypatch.setattr(coord, "_mount_session", lambda mode, sess, is_new=False: None)

    ok = coord.transition_to(AppMode.ENGINEER)

    assert ok is True
    assert coord.current_mode == AppMode.ENGINEER


def test_dsh_install_dialog_states_and_clean_close(qapp):
    from ui.dialogs.dsh_install_dialog import DshInstallDialog

    missing_node = dsh_rt.DshAvailability(
        installed=False,
        node_found=False,
        npm_found=False,
        reason="node missing",
    )
    dlg_node = DshInstallDialog(parent=None, availability=missing_node)
    try:
        assert dlg_node.btn_recheck.isHidden() is False
        assert "Node.js" in dlg_node.lbl_title.text()
        assert "nodejs.org" in dlg_node.btn_primary.text()
    finally:
        dlg_node.reject()

    missing_cli = dsh_rt.DshAvailability(
        installed=False,
        node_found=True,
        npm_found=True,
        reason="cli missing",
    )
    dlg_cli = DshInstallDialog(parent=None, availability=missing_cli)
    try:
        assert dlg_cli.btn_recheck.isHidden() is True
        assert "Установить DSH" in dlg_cli.btn_primary.text()
    finally:
        dlg_cli.reject()


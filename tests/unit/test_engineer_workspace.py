from pathlib import Path

import pytest

import config
from services.engineer_workspace import EngineerWorkspace, EngineerWorkspaceError
from services.sandbox_manager import SandboxManager
from services.session_manager import SessionManager
from utils.config_manager import ConfigManager


def _set_workspace_root(monkeypatch, tmp_path):
    workspace_root = tmp_path / "workspace"
    monkeypatch.setattr(config, "WORKSPACE_DIR", workspace_root)
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    return workspace_root


def test_default_workspace_is_app_relative_projects_default(monkeypatch, tmp_path):
    workspace_root = _set_workspace_root(monkeypatch, tmp_path)

    workspace = EngineerWorkspace.get_workspace_dir(create=True)

    assert workspace == (workspace_root / "projects" / "default").resolve()
    assert workspace.is_dir()
    assert list((workspace_root / "projects").iterdir()) == [workspace]


def test_single_legacy_project_is_renamed_to_default_without_copy(monkeypatch, tmp_path):
    workspace_root = _set_workspace_root(monkeypatch, tmp_path)
    legacy = workspace_root / "projects" / "old-session-id"
    legacy.mkdir(parents=True)
    (legacy / "game.html").write_text("game", encoding="utf-8")
    (legacy / ".git").mkdir()
    (legacy / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    workspace = EngineerWorkspace.get_workspace_dir(create=True)

    assert workspace.name == "default"
    assert (workspace / "game.html").read_text(encoding="utf-8") == "game"
    assert (workspace / ".git" / "HEAD").is_file()
    assert not legacy.exists()


def test_multiple_legacy_projects_are_not_merged(monkeypatch, tmp_path):
    workspace_root = _set_workspace_root(monkeypatch, tmp_path)
    projects = workspace_root / "projects"
    first = projects / "session-one"
    second = projects / "session-two"
    first.mkdir(parents=True)
    second.mkdir()
    (first / "one.txt").write_text("one", encoding="utf-8")
    (second / "two.txt").write_text("two", encoding="utf-8")

    workspace = EngineerWorkspace.get_workspace_dir(create=True)

    assert workspace == (projects / "default").resolve()
    assert workspace.is_dir()
    assert (first / "one.txt").read_text(encoding="utf-8") == "one"
    assert (second / "two.txt").read_text(encoding="utf-8") == "two"
    assert list(workspace.iterdir()) == []


def test_existing_default_is_never_overwritten_by_legacy_project(monkeypatch, tmp_path):
    workspace_root = _set_workspace_root(monkeypatch, tmp_path)
    default = workspace_root / "projects" / "default"
    legacy = workspace_root / "projects" / "old-session-id"
    default.mkdir(parents=True)
    legacy.mkdir()
    (default / "keep.txt").write_text("keep", encoding="utf-8")
    (legacy / "old.txt").write_text("old", encoding="utf-8")

    workspace = EngineerWorkspace.get_workspace_dir(create=True)

    assert workspace == default.resolve()
    assert (default / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert not (default / "old.txt").exists()
    assert legacy.is_dir()


def test_custom_workspace_inside_app_is_stored_relatively_and_persists(monkeypatch, tmp_path):
    _set_workspace_root(monkeypatch, tmp_path)
    custom = tmp_path / "my project"
    custom.mkdir()

    selected = EngineerWorkspace.set_workspace_dir(custom)

    assert selected == custom.resolve()
    assert EngineerWorkspace.get_workspace_dir() == custom.resolve()
    assert ConfigManager.load_config()[EngineerWorkspace.CONFIG_KEY] == "my project"
    assert EngineerWorkspace.is_default() is False


def test_external_workspace_is_stored_as_absolute_path(monkeypatch, tmp_path):
    app_root = tmp_path / "app"
    app_root.mkdir()
    monkeypatch.setattr(config, "BASE_DIR", app_root)
    monkeypatch.setattr(config, "WORKSPACE_DIR", app_root / "workspace")
    external = tmp_path / "external-project"
    external.mkdir()

    EngineerWorkspace.set_workspace_dir(external)

    cfg = ConfigManager.load_config()
    assert cfg[EngineerWorkspace.CONFIG_KEY] == str(external.resolve())
    assert EngineerWorkspace.get_workspace_dir() == external.resolve()


def test_missing_saved_workspace_is_reported_and_not_replaced(monkeypatch, tmp_path):
    workspace_root = _set_workspace_root(monkeypatch, tmp_path)
    missing = tmp_path / "disconnected-drive" / "project"
    ConfigManager.update_setting(EngineerWorkspace.CONFIG_KEY, str(missing))

    with pytest.raises(EngineerWorkspaceError, match="недоступна"):
        EngineerWorkspace.get_workspace_dir(create=True)

    assert not missing.exists()
    assert not (workspace_root / "projects" / "default").exists()


def test_reset_to_default_clears_saved_selection(monkeypatch, tmp_path):
    workspace_root = _set_workspace_root(monkeypatch, tmp_path)
    custom = tmp_path / "other"
    custom.mkdir()
    EngineerWorkspace.set_workspace_dir(custom)

    reset = EngineerWorkspace.reset_to_default()

    assert reset == (workspace_root / "projects" / "default").resolve()
    assert reset.is_dir()
    assert EngineerWorkspace.is_default() is True
    assert ConfigManager.load_config()[EngineerWorkspace.CONFIG_KEY] == ""


def test_candidate_validation_rejects_empty_file_and_drive_root(tmp_path):
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")

    with pytest.raises(EngineerWorkspaceError):
        EngineerWorkspace.validate_candidate("")
    with pytest.raises(EngineerWorkspaceError):
        EngineerWorkspace.validate_candidate(file_path)
    with pytest.raises(EngineerWorkspaceError):
        EngineerWorkspace.validate_candidate(Path(tmp_path).anchor)


def test_deleting_dialog_keeps_shared_project_files(monkeypatch, tmp_path):
    workspace_root = _set_workspace_root(monkeypatch, tmp_path)
    project = EngineerWorkspace.get_workspace_dir(create=True)
    (project / "important.txt").write_text("do not delete", encoding="utf-8")
    session = SessionManager.create_session(mode="engineer", title="Рабочий диалог")
    session_id = session["id"]
    SessionManager.save_session(session)
    assert (workspace_root / "history" / f"chat_{session_id}.json").is_file() or (
        Path(config.HISTORY_DIR) / f"chat_{session_id}.json"
    ).is_file()

    SessionManager.delete_session(session_id)

    assert (project / "important.txt").read_text(encoding="utf-8") == "do not delete"
    assert project.is_dir()
    assert not (workspace_root / "projects" / session_id).exists()


def test_manual_commit_does_not_initialize_git_in_arbitrary_folder(tmp_path):
    folder = tmp_path / "plain-folder"
    folder.mkdir()
    (folder / "file.py").write_text("print('ok')\n", encoding="utf-8")

    result = SandboxManager.commit_manual_edit(folder, "file.py", "", "без изменений")

    assert result is False
    assert not (folder / ".git").exists()

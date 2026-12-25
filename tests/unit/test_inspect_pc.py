"""Read-only inspect_pc scope, traversal and truncation tests."""

import json
import threading
from pathlib import Path

import pytest

from services.pc_inspector import inspect_pc
from services.sandbox_manager import SandboxManager
from services.tool_engine import ToolCall, ToolEngine


@pytest.fixture
def scoped_root(tmp_path, monkeypatch):
    root = tmp_path / "scope_root"
    root.mkdir()
    monkeypatch.setattr(
        SandboxManager,
        "get_assistant_scope_root",
        classmethod(lambda cls, scope: root.resolve()),
    )
    return root


def test_unknown_scope_is_rejected():
    result = inspect_pc("unknown_scope")

    assert result["status"] == "error"
    assert result["error"] == "INVALID_SCOPE"
    assert result["truncated"] is False


def test_path_traversal_and_absolute_paths_are_rejected(scoped_root, tmp_path):
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("secret", encoding="utf-8")

    traversal = inspect_pc("workspace", "../outside.txt")
    assert traversal["status"] == "error"
    assert traversal["error"] == "INVALID_PATH"

    absolute = inspect_pc("workspace", str(outside_file))
    assert absolute["status"] == "error"
    assert absolute["error"] == "INVALID_PATH"


def test_directory_listing_sets_truncated_at_file_limit(scoped_root):
    for name in ("a.txt", "b.txt", "c.txt"):
        (scoped_root / name).write_text(name, encoding="utf-8")

    result = inspect_pc("workspace", "", max_files=1)

    assert result["status"] == "ok"
    assert result["kind"] == "directory"
    assert len(result["files"]) == 1
    assert result["truncated"] is True


def test_file_snippet_is_truncated_and_flagged(scoped_root):
    (scoped_root / "big.txt").write_text("x" * 1000, encoding="utf-8")

    result = inspect_pc(
        "workspace",
        "big.txt",
        max_file_bytes=100,
        max_snippet_chars=30,
    )

    assert result["status"] == "ok"
    assert result["kind"] == "file"
    assert result["truncated"] is True
    assert len(result["content"]) == 30


def test_directory_depth_limit_is_flagged(scoped_root):
    (scoped_root / "top.txt").write_text("top", encoding="utf-8")
    (scoped_root / "sub").mkdir()
    (scoped_root / "sub" / "mid.txt").write_text("mid", encoding="utf-8")
    (scoped_root / "sub" / "deep").mkdir()
    (scoped_root / "sub" / "deep" / "bottom.txt").write_text("bottom", encoding="utf-8")

    result = inspect_pc("workspace", "", max_depth=1)

    paths = {entry["path"] for entry in result["files"]}
    assert "sub/mid.txt" in paths
    assert "sub/deep/bottom.txt" not in paths
    assert result["truncated"] is True


def test_symlink_escape_is_rejected(scoped_root, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    link = scoped_root / "escape.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted on this Windows host")

    result = inspect_pc("workspace", "escape.txt")

    assert result["status"] == "error"
    assert result["error"] == "INVALID_PATH"


def test_resolved_escape_outside_scope_is_rejected(scoped_root, tmp_path, monkeypatch):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    link = scoped_root / "simulated-link.txt"
    link.write_text("link", encoding="utf-8")
    original_resolve = Path.resolve

    def fake_resolve(self, *args, **kwargs):
        if self == link:
            return outside.resolve()
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fake_resolve)

    result = inspect_pc("workspace", "simulated-link.txt")

    assert result["status"] == "error"
    assert result["error"] == "INVALID_PATH"


def test_workspace_scope_root_ignores_active_session_id(tmp_path, monkeypatch):
    import services.sandbox_manager as sbm

    monkeypatch.setattr(sbm, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(SandboxManager, "_active_session_id", "session-without-dir")
    sample = tmp_path / "test_calc.py"
    sample.write_text("x = 1\n", encoding="utf-8")

    root = SandboxManager.get_assistant_scope_root("workspace")
    assert root == tmp_path.resolve()

    result = inspect_pc("workspace", "")
    assert result["status"] == "ok"
    assert any(item["path"] == "test_calc.py" for item in result["files"])


def test_abort_event_stops_inspection(scoped_root):
    (scoped_root / "a.txt").write_text("a", encoding="utf-8")
    abort_event = threading.Event()
    abort_event.set()

    result = inspect_pc("workspace", "", abort_event=abort_event)

    assert result["status"] == "aborted"
    assert result["truncated"] is True


def test_tool_engine_passes_abort_event_to_inspect_pc(scoped_root):
    (scoped_root / "a.txt").write_text("a", encoding="utf-8")
    abort_event = threading.Event()
    abort_event.set()

    result = ToolEngine.execute_tool_call(
        ToolCall(name="inspect_pc", params={"scope": "workspace"}),
        mode="assistant",
        abort_event=abort_event,
    )

    data = json.loads(result.output)
    assert result.success is False
    assert data["status"] == "aborted"


def test_directory_listing_filters_system_binary_and_cache_files(scoped_root):
    for name in (
        "notes.txt",
        "photo.png",
        "archive.zip",
        "desktop.ini",
        "Thumbs.db",
        "app.dll",
        "setup.exe",
        "cache.dat",
        "history.db",
        "shortcut.lnk",
        "link.url",
        "appmanifest_123.acf",
        "draft.tmp",
        "backup.bak",
        "download.part",
    ):
        (scoped_root / name).write_text("x", encoding="utf-8")

    result = inspect_pc("workspace", "")

    assert result["status"] == "ok"
    paths = {entry["path"] for entry in result["files"]}
    assert paths == {"notes.txt", "photo.png", "archive.zip"}


def test_explicit_file_path_is_still_readable_for_filtered_extension(scoped_root):
    (scoped_root / "notes.bak").write_text("backup content", encoding="utf-8")

    result = inspect_pc("workspace", "notes.bak")

    assert result["status"] == "ok"
    assert result["kind"] == "file"
    assert result["content"] == "backup content"

"""Unit tests for read-only search_in_files tool, schema, parser, and sandbox safety."""

import json
import threading
from pathlib import Path

import pytest

from services.pc_inspector import search_in_files
from services.sandbox_manager import SandboxManager
from services.tool_engine import ToolCall, ToolEngine
from services.tool_specs import build_tool_schemas, parse_search_in_files_arguments


@pytest.fixture
def isolated_scope(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(
        SandboxManager,
        "get_assistant_scope_root",
        classmethod(lambda cls, scope: root.resolve()),
    )
    return root


def test_search_in_files_schema_is_flat_and_assistant_only():
    assistant_schemas = {s["function"]["name"]: s for s in build_tool_schemas(mode="assistant")}
    assert "search_in_files" in assistant_schemas
    params = assistant_schemas["search_in_files"]["function"]["parameters"]
    assert params["required"] == ["query"]
    assert params["additionalProperties"] is False
    assert "anyOf" not in json.dumps(params)
    assert "oneOf" not in json.dumps(params)

    assert "search_in_files" not in {s["function"]["name"] for s in build_tool_schemas(mode="engineer")}
    assert "search_in_files" not in {s["function"]["name"] for s in build_tool_schemas(mode="roleplay")}


def test_parse_search_in_files_arguments_valid_and_invalid():
    parsed, error = parse_search_in_files_arguments('{"query": "  TODO  "}')
    assert error is None
    assert parsed == {
        "query": "TODO",
        "scope": "workspace",
        "path": "",
        "glob": "",
        "max_results": 10,
    }

    parsed, error = parse_search_in_files_arguments(
        {"query": "hello", "scope": "docs", "path": "notes", "glob": "*.md", "max_results": 5}
    )
    assert error is None
    assert parsed == {
        "query": "hello",
        "scope": "docs",
        "path": "notes",
        "glob": "*.md",
        "max_results": 5,
    }

    for bad_args in (
        "{}",
        '{"query": "   "}',
        '{"query": "x", "extra": 1}',
        '{"query": "x", "scope": "system"}',
        '{"query": "x", "max_results": 0}',
        '{"query": "x", "max_results": 21}',
        '{"query": "x", "max_results": true}',
        '{"query": "' + "a" * 201 + '"}',
        '{"query": "x", "glob": "' + "*" * 65 + '"}',
    ):
        parsed, error = parse_search_in_files_arguments(bad_args)
        assert parsed is None
        assert error


def test_search_in_files_matches_glob_and_skips_sensitive_binary(isolated_scope):
    (isolated_scope / "app.py").write_text("alpha = 1\ndef calc():\n    return alpha\n", encoding="utf-8")
    (isolated_scope / "notes.md").write_text("alpha in markdown\n", encoding="utf-8")
    (isolated_scope / "binary.dat").write_bytes(b"alpha\x00binary")
    (isolated_scope / ".env").write_text("SECRET_ALPHA=123\n", encoding="utf-8")
    git_dir = isolated_scope / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("alpha\n", encoding="utf-8")

    res = ToolEngine.execute_tool_call(
        ToolCall(
            name="search_in_files",
            params={"query": "ALPHA", "scope": "workspace", "glob": "*.py", "max_results": 10},
        ),
        mode="assistant",
    )
    assert res.success is True
    data = json.loads(res.output)
    assert data["status"] == "ok"
    assert data["scanned_files"] == 1
    assert [m["path"] for m in data["matches"]] == ["app.py", "app.py"]
    assert [m["line"] for m in data["matches"]] == [1, 3]
    assert "SECRET_ALPHA" not in res.output
    assert str(isolated_scope) not in res.output


def test_search_in_files_rejects_traversal_and_symlink_escape(isolated_scope, tmp_path, monkeypatch):
    res = search_in_files("secret", scope="workspace", path="../outside")
    assert res["status"] == "error"
    assert res["error"] == "INVALID_PATH"
    assert str(tmp_path) not in json.dumps(res)

    outside = tmp_path / "outside.txt"
    outside.write_text("secret token\n", encoding="utf-8")
    link = isolated_scope / "escape.txt"
    link.write_text("placeholder\n", encoding="utf-8")
    original_resolve = Path.resolve

    def fake_resolve(self, *args, **kwargs):
        if self == link:
            return outside.resolve()
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    res = search_in_files("secret", scope="workspace", path="")
    assert res["status"] == "ok"
    assert res["matches"] == []


def test_search_in_files_truncation_and_abort(isolated_scope):
    text = "\n".join(f"needle line {i} " + ("x" * 120) for i in range(15))
    (isolated_scope / "many.txt").write_text(text, encoding="utf-8")

    res = search_in_files("needle", scope="workspace", max_results=3)
    assert res["status"] == "ok"
    assert len(res["matches"]) == 3
    assert res["truncated"] is True

    res_cap = search_in_files("needle", scope="workspace", max_results=20, max_output_chars=250)
    assert res_cap["status"] == "ok"
    assert res_cap["truncated"] is True
    assert len(res_cap["matches"]) < 15

    abort_event = threading.Event()
    abort_event.set()
    res_abort = search_in_files("needle", scope="workspace", abort_event=abort_event)
    assert res_abort["status"] == "aborted"
    assert res_abort["error"] == "ABORTED"
    assert res_abort["truncated"] is True


def test_search_in_files_matches_filenames_first_including_binary_docs(isolated_scope):
    (isolated_scope / "Рабочий чат.txt").write_text("привет\n", encoding="utf-8")
    (isolated_scope / "sub").mkdir()
    (isolated_scope / "sub" / "Рабочий чат.docx").write_bytes(b"PK\x03\x04\x00binary")
    (isolated_scope / "other.txt").write_text("обсуждение: рабочий чат сегодня\n", encoding="utf-8")
    (isolated_scope / "Рабочий чат.dll").write_bytes(b"MZ\x00binary")

    res = search_in_files("рабочий чат", scope="workspace", max_results=10)

    assert res["status"] == "ok"
    assert res["matches"][0] == {
        "path": "Рабочий чат.txt",
        "line": 0,
        "snippet": "[filename match; use inspect_pc with this scope and path to read]",
    }
    assert res["matches"][1] == {
        "path": "sub/Рабочий чат.docx",
        "line": 0,
        "snippet": "[filename match; use inspect_pc with this scope and path to read]",
    }
    assert res["matches"][2]["path"] == "other.txt"
    assert res["matches"][2]["line"] == 1
    assert all(m["path"] != "Рабочий чат.dll" for m in res["matches"])

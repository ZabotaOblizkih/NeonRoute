"""Unit tests for manage_reminders schema, parser, MemoryDB, ToolEngine, and no mutation caching."""

import json
import threading

import pytest

from services.memory_db import MemoryDB
from services.tool_engine import ToolCall, ToolEngine
from services.tool_specs import build_tool_schemas, parse_manage_reminders_arguments


@pytest.fixture
def isolated_memory_db(tmp_path, monkeypatch):
    db = MemoryDB(db_path=str(tmp_path / "memory.db"))
    monkeypatch.setattr("services.memory_db.memory_db", db)
    yield db
    db.close()


def test_manage_reminders_schema_is_flat_and_assistant_only():
    assistant_schemas = {s["function"]["name"]: s for s in build_tool_schemas(mode="assistant")}
    assert "manage_reminders" in assistant_schemas
    params = assistant_schemas["manage_reminders"]["function"]["parameters"]
    assert params["required"] == ["action"]
    assert params["additionalProperties"] is False
    assert params["properties"]["action"]["enum"] == ["list", "complete", "delete"]
    assert "anyOf" not in json.dumps(params)
    assert "oneOf" not in json.dumps(params)

    assert "manage_reminders" not in {s["function"]["name"] for s in build_tool_schemas(mode="engineer")}
    assert "manage_reminders" not in {s["function"]["name"] for s in build_tool_schemas(mode="roleplay")}


def test_parse_manage_reminders_arguments_valid_and_invalid():
    parsed, error = parse_manage_reminders_arguments('{"action": "list"}')
    assert error is None
    assert parsed == {"action": "list", "id": None, "limit": 10, "include_done": False}

    parsed, error = parse_manage_reminders_arguments({"action": "list", "limit": 5, "include_done": True})
    assert error is None
    assert parsed == {"action": "list", "id": None, "limit": 5, "include_done": True}

    parsed, error = parse_manage_reminders_arguments({"action": "complete", "id": 7})
    assert error is None
    assert parsed["action"] == "complete" and parsed["id"] == 7

    parsed, error = parse_manage_reminders_arguments({"action": "delete", "id": 3})
    assert error is None
    assert parsed["action"] == "delete" and parsed["id"] == 3

    for bad_args in (
        "{}",
        '{"action": "create"}',
        '{"action": "list", "id": 1}',
        '{"action": "list", "limit": 0}',
        '{"action": "list", "limit": 21}',
        '{"action": "list", "limit": true}',
        '{"action": "list", "include_done": "yes"}',
        '{"action": "complete"}',
        '{"action": "complete", "id": 0}',
        '{"action": "complete", "id": true}',
        '{"action": "delete", "id": -2}',
        '{"action": "list", "extra": 1}',
    ):
        parsed, error = parse_manage_reminders_arguments(bad_args)
        assert parsed is None
        assert error


def test_manage_reminders_list_complete_delete_and_not_found(isolated_memory_db):
    r1 = isolated_memory_db.add_reminder("Чай", "2026-12-21 10:00:00")
    r2 = isolated_memory_db.add_reminder("Встреча", "2026-12-21 12:00:00")
    assert r1 > 0 and r2 > 0

    res_list = ToolEngine.execute_tool_call(
        ToolCall(name="manage_reminders", params={"action": "list", "limit": 10, "include_done": False}),
        mode="assistant",
    )
    assert res_list.success is True
    data_list = json.loads(res_list.output)
    assert data_list["count"] == 2

    res_complete = ToolEngine.execute_tool_call(
        ToolCall(name="manage_reminders", params={"action": "complete", "id": r1}),
        mode="assistant",
    )
    assert res_complete.success is True
    assert json.loads(res_complete.output)["status"] == "ok"

    res_pending = ToolEngine.execute_tool_call(
        ToolCall(name="manage_reminders", params={"action": "list", "limit": 10, "include_done": False}),
        mode="assistant",
    )
    pending_ids = [item["id"] for item in json.loads(res_pending.output)["reminders"]]
    assert pending_ids == [r2]

    res_all = ToolEngine.execute_tool_call(
        ToolCall(name="manage_reminders", params={"action": "list", "limit": 10, "include_done": True}),
        mode="assistant",
    )
    all_ids = {item["id"] for item in json.loads(res_all.output)["reminders"]}
    assert all_ids == {r1, r2}

    res_del = ToolEngine.execute_tool_call(
        ToolCall(name="manage_reminders", params={"action": "delete", "id": r2}),
        mode="assistant",
    )
    assert res_del.success is True

    res_missing = ToolEngine.execute_tool_call(
        ToolCall(name="manage_reminders", params={"action": "delete", "id": 99999}),
        mode="assistant",
    )
    assert res_missing.success is False
    assert json.loads(res_missing.output)["error"] == "NOT_FOUND"


def test_manage_reminders_respects_abort_event(isolated_memory_db):
    abort_event = threading.Event()
    abort_event.set()
    res = ToolEngine.manage_reminders("list", abort_event=abort_event)
    assert res["status"] == "aborted"
    assert res["error"] == "ABORTED"


@pytest.mark.parametrize(
    "text",
    [
        "Удали эти напоминания",
        "Удали напоминание #5",
        "Удали файл test.txt",
        "Delete reminder 3",
        "Удали его",
        "Удали их",
        "Удали это",
        "Delete it",
    ],
)
def test_handle_memory_command_does_not_intercept_reminder_or_file_deletes(isolated_memory_db, text):
    from services.memory_db import handle_memory_command

    handled, reply = handle_memory_command(text, db=isolated_memory_db)
    assert handled is False
    assert reply is None


def test_handle_memory_command_still_handles_explicit_memory_delete(isolated_memory_db):
    from services.memory_db import handle_memory_command

    handled, reply = handle_memory_command("Удали из памяти напоминание о встрече", db=isolated_memory_db)
    assert handled is True
    assert reply is not None

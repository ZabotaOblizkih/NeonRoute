"""Unit tests for the autonomous <<TOOL:set_reminder>> subsystem."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from services.memory_db import MemoryDB
from services.tool_engine import ToolEngine
from services.tool_parser import ToolCall, ToolParser


@pytest.fixture
def temp_memory_db(tmp_path, monkeypatch):
    """Creates an isolated temporary MemoryDB instance for reminder tests."""
    db_file = tmp_path / "test_reminders.db"
    db = MemoryDB.__new__(MemoryDB)
    db.db_path = db_file
    db._init_db()
    monkeypatch.setattr("services.memory_db.memory_db", db)
    return db


def test_tool_parser_set_reminder_parse_and_strip():
    """Parses <<TOOL:set_reminder ...>> and strips tool tags from assistant text."""
    raw = (
        'Хорошо, напомню вечером.\n'
        '<<TOOL:set_reminder text="Выключить духовку" time="2026-12-03 18:30:00">>'
    )
    calls = ToolParser.parse_tool_calls(raw)
    assert len(calls) == 1
    assert calls[0].name == "set_reminder"
    assert calls[0].params["text"] == "Выключить духовку"
    assert calls[0].params["time"] == "2026-12-03 18:30:00"

    cleaned = ToolParser.strip_tool_tags(raw)
    assert cleaned == "Хорошо, напомню вечером."
    assert "<<TOOL:" not in cleaned


def test_tool_engine_set_reminder_exact_and_relative(temp_memory_db):
    """Executes set_reminder with exact YYYY-MM-DD HH:MM:SS and relative +30m formats."""
    fixed_now = datetime(2026, 12, 3, 12, 0, 0)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    with patch("datetime.datetime", _FixedDatetime):
        res_exact = ToolEngine.execute_tool_call(
            ToolCall(
                name="set_reminder",
                params={"text": "Выключить духовку", "time": "2026-12-03 18:30:00"},
            )
        )
        assert res_exact.success is True
        assert "2026-12-03 18:30:00" in res_exact.output

        res_rel = ToolEngine.execute_tool_call(
            ToolCall(
                name="set_reminder",
                params={"text": "Проверить чай", "time": "+30m"},
            )
        )
        assert res_rel.success is True
        assert "2026-12-03 12:30:00" in res_rel.output


def test_tool_engine_set_reminder_midnight_rollover_and_past_error(temp_memory_db):
    """Rolls over <24h past times across midnight and rejects distant past or invalid times."""
    fixed_now = datetime(2026, 12, 3, 23, 55, 0)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    with patch("datetime.datetime", _FixedDatetime):
        # 00:30 with today's date at 23:55 -> shifts to 2026-12-04 00:30:00
        res_rollover = ToolEngine.execute_tool_call(
            ToolCall(
                name="set_reminder",
                params={"text": "Выпить воды", "time": "2026-12-03 00:30:00"},
            )
        )
        assert res_rollover.success is True
        assert "2026-12-04 00:30:00" in res_rollover.output

        # Distant past date -> rejected with error
        res_past = ToolEngine.execute_tool_call(
            ToolCall(
                name="set_reminder",
                params={"text": "Старая задача", "time": "2025-01-01 10:00:00"},
            )
        )
        assert res_past.success is False
        assert "уже прошло" in res_past.output

        # Unparseable time -> rejected with error
        res_invalid = ToolEngine.execute_tool_call(
            ToolCall(
                name="set_reminder",
                params={"text": "Непонятно когда", "time": "когда-нибудь потом"},
            )
        )
        assert res_invalid.success is False
        assert "Не удалось распознать время" in res_invalid.output


def test_memory_db_add_reminder_idempotency_and_due_lifecycle(temp_memory_db):
    """Deduplicates identical pending reminders within +-60s and transitions due items to done."""
    t_future = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    t_future_near = (datetime.now() + timedelta(hours=2, seconds=30)).strftime("%Y-%m-%d %H:%M:%S")

    id1 = temp_memory_db.add_reminder("Позвонить маме", t_future)
    id2 = temp_memory_db.add_reminder("Позвонить маме", t_future_near)
    assert id1 > 0
    assert id2 == id1
    assert len(temp_memory_db.get_all_reminders()) == 1

    # Due reminder lifecycle
    t_past = (datetime.now() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
    due_id = temp_memory_db.add_reminder("Проверить сборку", t_past)
    assert due_id > 0

    due = temp_memory_db.get_due_reminders()
    assert any(item["id"] == due_id and item["text"] == "Проверить сборку" for item in due)

    assert temp_memory_db.mark_reminder_done(due_id) is True
    assert not any(item["id"] == due_id for item in temp_memory_db.get_due_reminders())


def test_tool_engine_set_reminder_dmy_ambiguous_date(temp_memory_db):
    """Parses ambiguous DD.MM.YYYY HH:MM:SS (e.g. 07.12.2026 01:00:00) as DMY, not MDY."""
    fixed_now = datetime(2026, 12, 7, 0, 19, 43)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    with patch("datetime.datetime", _FixedDatetime):
        res = ToolEngine.execute_tool_call(
            ToolCall(
                name="set_reminder",
                params={"text": "Проверить релиз", "time": "07.12.2026 01:00:00"},
            )
        )
        assert res.success is True
        assert "2026-12-07 01:00:00" in res.output

        res_dmy_hm = ToolEngine.execute_tool_call(
            ToolCall(
                name="set_reminder",
                params={"text": "Вечерний созвон", "time": "07.12.2026 20:30"},
            )
        )
        assert res_dmy_hm.success is True
        assert "2026-12-07 20:30:00" in res_dmy_hm.output


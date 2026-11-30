"""
Unit tests for SessionManager resilience to corrupted session JSON files.
Strictly isolated in tmp_path.
"""

import json
import pytest

import services.session_manager as sm
from services.session_manager import SessionManager


@pytest.fixture
def isolated_history(tmp_path, monkeypatch):
    hist = tmp_path / "history"
    hist.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sm, "HISTORY_DIR", hist)
    SessionManager.set_active_session(None)
    yield hist
    SessionManager.set_active_session(None)


def test_list_sessions_skips_corrupted_and_non_dict_files(isolated_history):
    """
    При сканировании history/ битые JSON-файлы (JSONDecodeError, 0 байт, null, list)
    пропускаются без падения list_sessions(), а валидные сессии возвращаются.
    """
    valid_session = {
        "id": "valid_abc_1",
        "title": "Рабочий диалог",
        "mode": "assistant",
        "messages": [{"role": "user", "content": "Привет"}],
        "updated_at": "2026-11-29T12:00:00",
        "created_at": "2026-11-29T11:00:00",
    }
    (isolated_history / "chat_valid_abc_1.json").write_text(
        json.dumps(valid_session, ensure_ascii=False), encoding="utf-8"
    )

    # Повреждённые и невалидные по структуре файлы
    (isolated_history / "chat_broken_trunc.json").write_text('{"id": "broken_trunc", "title": ', encoding="utf-8")
    (isolated_history / "chat_broken_empty.json").write_bytes(b"")
    (isolated_history / "chat_broken_null.json").write_text("null", encoding="utf-8")
    (isolated_history / "chat_broken_list.json").write_text('["not", "a", "dict"]', encoding="utf-8")

    sessions = SessionManager.list_sessions(include_message_count=True)
    ids = [s["id"] for s in sessions]
    assert ids == ["valid_abc_1"]
    assert sessions[0]["title"] == "Рабочий диалог"
    assert sessions[0]["message_count"] == 1


@pytest.mark.parametrize(
    "sid,payload",
    [
        ("corrupt_trunc", b'{"id": "corrupt_trunc", '),
        ("corrupt_zero", b""),
        ("corrupt_bytes", b"\xff\xfe\x00\x00"),
        ("corrupt_null", b"null"),
        ("corrupt_list", b"[1, 2, 3]"),
    ],
)
def test_load_session_returns_none_or_safe_on_corrupted_file(isolated_history, sid, payload):
    """load_session не падает и возвращает строго None на повреждённом или не-dict файле сессии."""
    (isolated_history / f"chat_{sid}.json").write_bytes(payload)

    res = SessionManager.load_session(sid)
    assert res is None

import os

import pytest
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget

from services.session_manager import SessionManager
from ui.builders.chat_bubble_builder import ChatBubbleBuilderMixin
from ui.controllers.chat_flow_controller import ChatFlowControllerMixin


@pytest.fixture(scope="session")
def qapp():
    """Headless Qt Application fixture."""
    app = QApplication.instance()
    if app is None:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        app = QApplication(["-platform", "offscreen"])
    return app


class _SyncHost(ChatFlowControllerMixin):
    def __init__(self):
        self.current_session = {
            "id": "sess-sync",
            "mode": "engineering",
            "messages": [
                {
                    "id": "m-assistant",
                    "role": "assistant",
                    "sender": "Элария",
                    "text": "placeholder",
                    "is_user": False,
                }
            ],
            "chat_history": [],
        }
        self.chat_history = []
        self.current_mode = "engineering"
        self.active_character = None


class _BuilderHost(QWidget, ChatBubbleBuilderMixin):
    def __init__(self):
        super().__init__()
        self.current_mode = "engineering"
        self.current_session = {
            "id": "sess-builder",
            "mode": "engineering",
            "type": "engineering",
        }
        self.chat_container = self
        self.chat_layout = QVBoxLayout(self)
        self.chat_layout.addStretch(1)
        self._enqueue_tts_task = lambda *a: None
        self._on_message_translate_requested = lambda *a: None
        self._on_message_regenerate_requested = lambda *a: None
        self._on_message_delete_requested = lambda *a: None
        self._on_scene_art_requested = lambda *a: None
        self._execute_workspace_script = lambda *a: None
        self._on_rpg_choice_selected = lambda *a: None

    def is_engineer_mode_active(self):
        return True

    def _get_current_avatar_path(self):
        return None

    def _get_user_avatar_path(self):
        return None


def test_sync_turn_roundtrip_preserves_failed_step_fields(tmp_path, monkeypatch):
    history_dir = tmp_path / "history"
    outputs_dir = tmp_path / "outputs"
    history_dir.mkdir(parents=True, exist_ok=True)
    outputs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("services.session_manager.HISTORY_DIR", history_dir)
    monkeypatch.setattr("services.session_manager.OUTPUTS_DIR", outputs_dir)
    monkeypatch.setattr("services.memory_db.memory_db.db_path", tmp_path / "memory.db")
    monkeypatch.setattr(SessionManager, "_sessions_cache", {})
    monkeypatch.setattr(SessionManager, "_current_session", None)

    host = _SyncHost()
    host._sync_turn(
        role="assistant",
        content="⚠️ DSH: boom",
        replace_last=True,
        steps=[
            {
                "action_text": "pwsh · pytest",
                "status": "error",
                "step_key": "call-1",
                "call_id": "call-1",
                "is_error": True,
                "error_code": "SPAWN_FAILED",
                "exit_code": 2,
                "signal": None,
                "duration_ms": 150,
                "stopped": False,
                "console_output": "line 0\n… Консольный вывод усечён для сохранения",
                "console_title": "Ошибка: pwsh",
                "console_is_error": True,
                "console_return_code": 2,
                "schema_version": 1,
            }
        ],
        is_error=True,
        error="boom",
        schema_version=1,
        deliverable_paths=[
            str(tmp_path / "game.py"),
            str(tmp_path / "README.md"),
        ],
        deliverable_label="game.py, README.md",
    )

    loaded = SessionManager.load_session("sess-sync")
    assert loaded is not None
    message = loaded["messages"][-1]
    assert message["is_error"] is True
    assert message["error"] == "boom"
    assert message["schema_version"] == 1
    assert message["deliverable_paths"] == [
        str(tmp_path / "game.py"),
        str(tmp_path / "README.md"),
    ]
    assert message["deliverable_label"] == "game.py, README.md"
    step = message["steps"][0]
    assert step["call_id"] == "call-1"
    assert step["exit_code"] == 2
    assert step["error_code"] == "SPAWN_FAILED"
    assert step["duration_ms"] == 150
    assert "усечён" in step["console_output"]


def test_render_stored_failed_message_restores_steps_and_blocks(qapp):
    host = _BuilderHost()
    message = {
        "id": "m-failed",
        "role": "assistant",
        "sender": "Элария",
        "text": "⚠️ DSH: boom\n\nШаги выполнения:\n- ⚠️ pwsh · pytest",
        "is_user": False,
        "is_error": True,
        "schema_version": 1,
        "steps": [
            {
                "action_text": "pwsh · pytest",
                "status": "error",
                "step_key": "call-console",
                "call_id": "call-console",
                "tool_name": "pwsh",
                "is_error": True,
                "exit_code": 2,
                "console_title": "Ошибка: pwsh",
                "console_output": "line 0\n… Консольный вывод усечён для сохранения",
                "console_is_error": True,
                "console_return_code": 2,
            },
            {
                "action_text": "apply_patch · a.py",
                "status": "completed",
                "step_key": "call-diff",
                "call_id": "call-diff",
                "tool_name": "apply_patch",
                "diff_title": "Diff: a.py",
                "diff_output": "--- a.py\n+++ a.py\n@@\n-old\n+new",
                "diff_is_error": False,
                "diffs": [{"path": "a.py", "oldText": "old", "newText": "new"}],
            },
            {
                "action_text": "apply_patch · b.py",
                "status": "completed",
                "step_key": "call-fallback",
                "tool_name": "apply_patch",
                "affected_paths": ["b.py"],
                "diffs": [{"path": "b.py", "oldText": "old", "newText": "new"}],
            },
        ],
    }
    widget = host._render_stored_message(message)
    assert widget is not None
    assert widget.is_error is True
    assert widget.schema_version == 1
    assert widget.phase_indicator.full_text() == "Ошибка"
    assert widget._file_badges["call-console"].status == "error"

    console_blocks = widget._step_output_widgets.get("call-console", [])
    assert console_blocks
    assert "усечён" in console_blocks[0].output
    assert console_blocks[0].title == "Ошибка: Команда PowerShell"
    assert widget.steps_body_layout.indexOf(console_blocks[0]) > widget.steps_body_layout.indexOf(
        widget._file_badges["call-console"]
    )

    diff_blocks = widget._step_output_widgets.get("call-diff", [])
    assert diff_blocks
    assert "--- a.py" in diff_blocks[0].output
    fallback_blocks = widget._step_output_widgets.get("call-fallback", [])
    assert fallback_blocks
    assert "--- b.py" in fallback_blocks[0].output


def test_render_stored_message_tolerates_legacy_thought_and_malformed_steps(qapp):
    host = _BuilderHost()
    widget = host._render_stored_message(
        {
            "role": "assistant",
            "sender": "Элария",
            "text": "Старый ответ",
            "is_user": False,
            "thought": "legacy string thought",
            "steps": "not-a-list",
            "schema_version": "legacy",
        }
    )
    assert widget is not None

    widget2 = host._render_stored_message(
        {
            "role": "assistant",
            "sender": "Элария",
            "text": "Ещё старый ответ",
            "is_user": False,
            "steps": [
                "not-a-dict",
                {"action_text": "read · a.py", "file_path": {"bad": "path"}},
            ],
            "thought": {"content": "ok", "duration": "bad", "token_count": "bad"},
            "schema_version": None,
        }
    )
    assert widget2 is not None


def test_render_stored_message_restores_presented_deliverables(qapp, tmp_path):
    host = _BuilderHost()
    step_file = tmp_path / "game.py"
    fallback_file = tmp_path / "README.md"
    message = {
        "role": "assistant",
        "sender": "Elaria",
        "text": "done",
        "is_user": False,
        "deliverable_paths": [str(fallback_file)],
        "deliverable_label": "README.md",
        "steps": [
            {
                "action_text": "present",
                "status": "completed",
                "step_key": "present-step",
                "call_id": "present-step",
                "tool_name": "present",
                "deliverable_paths": [str(step_file)],
                "deliverable_label": "game.py",
            }
        ],
    }
    widget = host._render_stored_message(message)
    assert widget is not None
    step_outputs = widget._step_output_widgets.get("present-step", [])
    assert step_outputs
    artifact = step_outputs[0]
    assert [path.name for path in artifact.paths] == ["game.py"]
    assert artifact.title_lbl.full_text() == "Файлы результата"
    assert artifact.file_buttons
    assert not artifact.file_buttons[0].icon().isNull()
    assert widget.steps_body_layout.indexOf(artifact) > widget.steps_body_layout.indexOf(
        widget._file_badges["present-step"]
    )

    assert not widget.result_files_container.isHidden()
    assert widget.result_files_layout.count() == 1
    fallback = widget.result_files_layout.itemAt(0).widget()
    assert [path.name for path in fallback.paths] == ["README.md"]
    assert widget.card_layout.indexOf(widget.result_files_container) < widget.card_layout.indexOf(
        widget.summary_browser
    )


def test_render_v1_steps_migrates_registry_labels_and_v2_structured_fields(qapp, tmp_path):
    host = _BuilderHost()
    read_path = tmp_path / "a.py"
    read_path.write_text("print(1)\n", encoding="utf-8")
    message = {
        "role": "assistant",
        "sender": "Элария",
        "text": "Готово",
        "is_user": False,
        "schema_version": 1,
        "steps": [
            {
                "action_text": "read · a.py",
                "status": "completed",
                "step_key": "legacy-read",
                "file_path": str(read_path),
            },
            {
                "action_text": "custom · шаг",
                "status": "completed",
                "step_key": "legacy-unknown",
            },
            {
                "tool_name": "pwsh",
                "title": "Старый заголовок",
                "detail": "Run tests",
                "detail_full": "Run tests\npytest -q",
                "status": "completed",
                "is_test_run": True,
                "schema_version": 2,
                "step_key": "v2-shell",
            },
        ],
    }
    widget = host._render_stored_message(message)
    assert widget is not None
    legacy_read = widget._file_badges["legacy-read"]
    assert legacy_read.view.title == "Чтение файла"
    assert legacy_read.view.detail == "a.py"
    assert legacy_read.view.show_inspector is True

    legacy_unknown = widget._file_badges["legacy-unknown"]
    assert legacy_unknown.view.title == "Инструмент"
    assert legacy_unknown.view.detail == "custom · шаг"

    v2_shell = widget._file_badges["v2-shell"]
    assert v2_shell.view.title == "Запуск тестов"
    assert v2_shell.view.detail == "Run tests"
    assert v2_shell.view.detail_full == "Run tests\npytest -q"
    assert v2_shell.view.status == "completed"


def test_mobile_normalize_messages_ignores_optional_dsh_step_fields():
    from mobile_server.routes.sessions import _normalize_messages

    normalized = _normalize_messages([
        {
            "role": "assistant",
            "content": "Готово",
            "steps": [
                {
                    "call_id": "call-1",
                    "status": "error",
                    "exit_code": 2,
                    "console_output": "...",
                }
            ],
            "is_error": True,
        }
    ])
    assert normalized
    assert normalized[0]["content"] == "Готово"

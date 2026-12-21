import logging
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QDialog

from services.sandbox_manager import SandboxManager
from services.tool_presentation import (
    ToolStepView,
    get_status_label,
    normalize_tool_status,
)
from ui.controllers.dsh_engineer_controller import DshEngineerControllerMixin
from ui.widgets.dsh_todo_panel import DshTodoPanel


pytestmark = pytest.mark.usefixtures("qapp")


class _FakeStep:
    def __init__(self, view: ToolStepView, step_key):
        self.view = view
        self.action_text = view.label
        self.status = view.status
        current_path = view.inspect_path or view.file_path
        self.file_path = Path(current_path) if current_path else None
        self.line_number = view.line_number
        self.step_key = step_key

    def set_status(self, status):
        canonical = normalize_tool_status(status)
        from dataclasses import replace
        self.view = replace(
            self.view,
            status=canonical,
            status_label=get_status_label(canonical),
            show_inspector=(
                self.view.show_inspector if canonical == "completed" else False
            ),
        )
        self.status = canonical
        self.action_text = self.view.label


class _FakeBubble:
    def __init__(self):
        self.reasoning_created = False
        self.reasoning_chunks = []
        self.thought_text = ""
        self.restored_thoughts = []
        self.thought_finalized = False
        self.step_calls = []
        self.step_updates = []
        self.steps = {}
        self.console = []
        self.summary = ""
        self.completed = False
        self.failed = None
        self.raw_text = ""
        self.original_text = ""
        self.steps_activity_active = False
        self.steps_activity_start_restarts = 0
        self.steps_activity_stop_calls = 0

    def start_steps_activity(self):
        if not self.steps_activity_active:
            self.steps_activity_active = True
            self.steps_activity_start_restarts += 1

    def stop_steps_activity(self):
        self.steps_activity_stop_calls += 1
        self.steps_activity_active = False

    def get_or_create_thought_spoiler(self, phase="architect"):
        self.reasoning_created = True
        return True

    def append_thought_chunk(self, chunk, phase="architect"):
        self.reasoning_chunks.append((phase, chunk))
        self.thought_text += chunk

    def restore_thought_text(self, text, phase="worker"):
        self.restored_thoughts.append((phase, text))
        self.thought_text = text

    def finalize_thought(self, duration_sec=0.0, token_count=0, phase="architect"):
        self.thought_finalized = True

    def add_step(self, view, status="completed", file_path=None, on_run=None, step_key=None):
        if not isinstance(view, ToolStepView):
            view = ToolStepView(
                tool_name=str(view or ""),
                title="Инструмент",
                detail=str(view or ""),
                status=normalize_tool_status(status),
                status_label=get_status_label(status),
            )
        key = step_key or view.tool_name or view.label
        self.step_calls.append({
            "action_text": view.label,
            "view": view,
            "status": view.status,
            "file_path": (
                Path(view.inspect_path or view.file_path)
                if (view.inspect_path or view.file_path)
                else file_path
            ),
            "step_key": key,
            "on_run": on_run,
        })
        step = _FakeStep(view, key)
        self.steps[key] = step
        return step

    def update_step(self, step_key, view):
        self.step_updates.append({
            "step_key": step_key,
            "view": view,
        })
        step = self.steps.get(step_key)
        if step is not None:
            step.view = view
            step.action_text = view.label
            step.status = view.status
            current_path = view.inspect_path or view.file_path
            step.file_path = Path(current_path) if current_path else None
            step.line_number = view.line_number

    def add_console_spoiler(self, title="", output="", is_error=False, return_code=0):
        self.console.append({
            "title": title,
            "output": output,
            "is_error": is_error,
            "return_code": return_code,
        })

    def _set_summary_text(self, text):
        self.summary = text

    def mark_completed(self):
        self.completed = True

    def mark_failed(self, error_text=""):
        self.failed = error_text


class _DeliverableFakeBubble(_FakeBubble):
    def __init__(self):
        super().__init__()
        self.deliverable_blocks = []

    def add_deliverable_block(
        self,
        paths,
        *,
        step_key=None,
        title="",
        label=None,
        descriptions=None,
    ):
        self.deliverable_blocks.append({
            "step_key": step_key,
            "paths": list(paths or []),
            "title": title,
            "label": label,
            "descriptions": list(descriptions or []),
        })


class _FakeStatusBar:
    def __init__(self):
        self.messages = []

    def showMessage(self, message, timeout=0):
        self.messages.append((message, timeout))


class _FakeSignal:
    def __init__(self, callback):
        self._callback = callback

    def emit(self, *args):
        self._callback(*args)


class _FakeRuntime:
    def __init__(self):
        self.stopped = threading.Event()

    def stop(self):
        self.stopped.set()


class _FakeWindow(DshEngineerControllerMixin):
    def __init__(self):
        self.current_session = {"id": "session-1"}
        self.lm_client = object()
        self._status_bar = _FakeStatusBar()
        self.synced = []
        self.appended_messages = 0
        self._sig_dsh_live_delta = _FakeSignal(self._on_dsh_live_delta)
        self._init_dsh_engineer_controller()
        self._dsh_session_id = "session-1"
        self._dsh_bubble = _FakeBubble()

    def statusBar(self):
        return self._status_bar

    def _sync_turn(self, **kwargs):
        self.synced.append(kwargs)

    def _force_reset_busy_state(self, task_id=None):
        self.is_busy = False

    def _get_current_avatar_path(self):
        return None

    def _scroll_to_bottom(self):
        return None

    def _execute_workspace_script(self, path):
        return None

    def _append_message(self, *args, **kwargs):
        self.appended_messages += 1
        self._dsh_bubble = _FakeBubble()
        return self._dsh_bubble


def test_dsh_events_render_through_existing_widget_api():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "assistant/message",
            "data": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "reasoning", "text": "plan"},
                        {"type": "text", "text": "Начинаю работу."},
                    ],
                }
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-1",
                "name": "read",
                "arguments": '{"file_path": "victim.txt"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "call-1",
                    "content": [{"type": "text", "text": "file body"}],
                    "isError": False,
                }
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "assistant/message",
            "data": {
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Готово."}],
                }
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )

    assert bubble.reasoning_created
    # Промежуточная реплика модели перед tool/call уходит в thought-спойлер,
    # а не в итоговый ответ (см. scripts/test_dsh_steps_thoughts_stand.py).
    assert bubble.reasoning_chunks == [
        ("worker", "plan"),
        ("worker", "\n\nНачинаю работу."),
    ]
    assert bubble.thought_finalized
    assert len(bubble.step_calls) == 1
    assert bubble.step_calls[0]["step_key"] == "call-1"
    assert bubble.step_calls[0]["file_path"] == (
        SandboxManager.get_workspace_dir() / "victim.txt"
    ).resolve()
    assert bubble.steps["call-1"].status == "completed"
    assert bubble.step_calls[0]["view"].title == "Чтение файла"
    assert bubble.completed
    assert window.synced
    # В итоговый ответ попадает только финальный текст после инструментов.
    assert window.synced[-1]["content"] == "Готово."
    assert window.synced[-1]["replace_last"] is True
    assert window.synced[-1]["mode"] == "assistant"
    assert window.synced[-1]["thought"]["content"] == "plan\n\nНачинаю работу."
    assert window.synced[-1]["thought"]["phase"] == "worker"
    assert bubble.summary == "Готово."


def test_dsh_text_tool_tags_are_not_parsed_as_tool_calls():
    window = _FakeWindow()
    window._on_dsh_event(
        "session-1",
        {
            "type": "assistant/message",
            "data": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "text",
                            "text": "<<TOOL:write_file filename='x.py'>>print(1)",
                        }
                    ],
                }
            },
        },
    )
    assert not window._dsh_bubble.step_calls
    assert "write_file" in window._dsh_bubble.summary


def test_dsh_tool_error_and_shell_result_render_console(monkeypatch):
    window = _FakeWindow()
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-shell",
                "name": "pwsh",
                "arguments": '{"description": "run", "command": "Write-Output test"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "call-shell",
                    "content": [{"type": "text", "text": "test"}],
                    "isError": False,
                }
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-err",
                "name": "read",
                "arguments": '{"file_path": "missing.txt"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "call-err",
                    "content": [{"type": "text", "text": "cannot read"}],
                    "isError": True,
                }
            },
        },
    )
    assert [item["output"] for item in window._dsh_bubble.console] == ["test", "cannot read"]
    assert window._dsh_bubble.console[0]["is_error"] is False
    assert window._dsh_bubble.console[1]["is_error"] is True
    assert window._dsh_bubble.steps["call-err"].status == "error"


def test_dsh_host_request_resolves_waiter(monkeypatch):
    window = _FakeWindow()
    monkeypatch.setattr(
        window,
        "_dsh_show_question_dialog",
        lambda params: {"answers": [{"id": "q", "selected": ["A"]}]},
    )
    waiter = {"event": threading.Event(), "result": None}
    window._dsh_pending_host_requests["token"] = waiter
    window._on_dsh_host_request("token", {"kind": "question", "params": {"questions": []}})
    assert waiter["event"].is_set()
    assert waiter["result"] == {"answers": [{"id": "q", "selected": ["A"]}]}


def test_dsh_request_host_input_round_trip(monkeypatch):
    window = _FakeWindow()
    window._sig_dsh_host_request = _FakeSignal(window._on_dsh_host_request)
    monkeypatch.setattr(
        window,
        "_dsh_show_question_dialog",
        lambda params: {"answers": [{"id": "q", "selected": ["A"]}]},
    )
    result = window._dsh_request_host_input("question", {"questions": []})
    assert result == {"answers": [{"id": "q", "selected": ["A"]}]}
    assert not window._dsh_pending_host_requests


def test_dsh_approval_dialog_mapping(monkeypatch):
    calls = {}

    class FakeConfirmDialog:
        def __init__(self, title, content, parent=None, yes_text="", cancel_text=""):
            calls.update({
                "title": title,
                "content": content,
                "yes_text": yes_text,
                "cancel_text": cancel_text,
            })
            self.contentLabel = type("Label", (), {"setTextFormat": lambda self, fmt: None})()

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr("ui.common.isolated_frameless_dialog.ConfirmDialog", FakeConfirmDialog)
    window = _FakeWindow()
    outcome = window._dsh_show_approval_dialog({
        "toolName": "pwsh",
        "reason": "нужен более широкий доступ",
    })
    assert outcome == "allowed-once"
    assert calls["title"] == "DSH запрашивает разрешение"
    assert "Команда PowerShell" in calls["content"]
    assert "pwsh" not in calls["content"]
    assert "более широкий доступ" in calls["content"]


def test_dsh_cancel_stops_runtime_and_pending_requests():
    window = _FakeWindow()
    runtime = _FakeRuntime()
    window._dsh_runtime = runtime
    pending = {"event": threading.Event(), "result": None}
    window._dsh_pending_host_requests["token"] = pending
    window._cancel_dsh_engineer()
    assert runtime.stopped.wait(timeout=2.0)
    assert pending["event"].is_set()
    assert pending["result"] == "cancelled"


def test_dsh_dispatch_creates_workspace_and_passes_session_snapshot(monkeypatch, tmp_path):
    window = _FakeWindow()
    window.current_session = {
        "id": "session-2",
        "mode": "engineer",
        "type": "engineering",
        "is_custom_model": True,
        "model_id": "engineer-session.gguf",
    }
    window.active_lms_model = "engineer-session.gguf"
    workspace = tmp_path / "project"
    monkeypatch.setattr(
        "services.sandbox_manager.SandboxManager.get_workspace_dir",
        staticmethod(lambda *args, **kwargs: workspace),
    )
    started = {}

    class FakeThread:
        def __init__(self, target=None, args=(), name=None, daemon=None):
            started["target"] = target
            started["args"] = args
            started["name"] = name

        def start(self):
            started["started"] = True

        def is_alive(self):
            return False

    monkeypatch.setattr(
        "ui.controllers.dsh_engineer_controller.threading.Thread",
        FakeThread,
    )

    ok = window._dispatch_dsh_engineer_worker(
        "Сделай отчёт",
        attached_files=[tmp_path / "report.docx"],
        image_path=str(tmp_path / "mockup.png"),
    )

    assert ok is True
    assert workspace.is_dir()
    assert started["started"] is True
    assert started["name"] == "DSHEngineerPrompt"
    session_id, prompt, ws, snapshot, fallback = started["args"]
    assert session_id == "session-2"
    assert "Сделай отчёт" in prompt
    assert str((tmp_path / "report.docx").resolve()) in prompt
    assert str((tmp_path / "mockup.png").resolve()) in prompt
    assert ws == workspace
    assert snapshot["model_id"] == "engineer-session.gguf"
    assert fallback == "engineer-session.gguf"
    assert window.is_busy is True
    SandboxManager.set_active_session_id(None)


def test_dsh_max_tokens_empty_blocks_produces_fallback_summary_and_persists_thought():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event('session-1', {'type': 'turn/start', 'data': {'turn': 1}})
    window._on_dsh_event('session-1', {'type': 'assistant/message', 'data': {'message': {'role': 'assistant', 'content': [{'type': 'reasoning', 'text': 'writing mario_game.py'}]}}})
    window._on_dsh_event('session-1', {'type': 'tool/call', 'data': {'callId': 'c-max', 'name': 'write', 'arguments': '{"file_path": "mario_game.py"}'}})
    window._on_dsh_event('session-1', {'type': 'assistant/message', 'data': {'message': {'role': 'assistant', 'content': []}}})
    window._on_dsh_event('session-1', {'type': 'turn/end', 'data': {'turn': 1, 'reason': {'kind': 'max-tokens'}, 'stopReason': 'length', 'usage': {'outputTokens': 4096}}})
    assert bubble.completed
    assert 'max-tokens' in bubble.summary
    assert 'mario_game.py' in bubble.summary
    assert 'writing mario_game.py' not in bubble.summary
    assert window.synced
    assert window.synced[-1]['thought']['content'] == 'writing mario_game.py'
    assert window.synced[-1]['thought']['phase'] == 'worker'
    assert len(window.synced[-1]['steps']) == 1


def test_dsh_stream_delta_and_reasoning_fallback_stay_isolated():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event('session-1', {'type': 'turn/start', 'data': {'turn': 1}})
    window._on_dsh_event('session-1', {'type': 'assistant/message', 'data': {'stream': True, 'message': {'role': 'assistant', 'reasoning_content': 'check', 'content': [{'type': 'text', 'text': 'При'}]}}})
    window._on_dsh_event('session-1', {'type': 'assistant/message', 'data': {'stream': True, 'delta': {'type': 'text', 'text': 'вет!'}}})
    window._on_dsh_event('session-1', {'type': 'turn/end', 'data': {'turn': 1, 'reason': {'kind': 'completed'}}})
    assert bubble.reasoning_chunks == [('worker', 'check')]
    assert bubble.summary == 'Привет!'
    assert window.synced[-1]['content'] == 'Привет!'


def test_dsh_live_chunk_streams_final_text_without_reasoning_or_tool_args():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event('session-1', {'type': 'turn/start', 'data': {'turn': 1}})
    window._on_dsh_event('session-1', {'type': 'assistant/live-chunk', 'data': {'step': 1, 'chunk': {'type': 'reasoning-delta', 'index': 0, 'text': 'secret plan'}}})
    window._on_dsh_event('session-1', {'type': 'assistant/live-chunk', 'data': {'step': 1, 'chunk': {'type': 'tool-call-delta', 'index': 1, 'text': 'def draft(): pass'}}})
    window._on_dsh_event('session-1', {'type': 'assistant/live-chunk', 'data': {'step': 2, 'chunk': {'type': 'text-delta', 'index': 0, 'text': 'Готово! '}}})
    window._on_dsh_event('session-1', {'type': 'assistant/live-chunk', 'data': {'step': 2, 'chunk': {'type': 'text-delta', 'index': 0, 'text': 'Файл создан.'}}})
    window._dsh_flush_stream_step(force=True)
    assert bubble.summary == 'Готово! Файл создан.'
    assert 'secret plan' not in bubble.summary
    assert 'draft' not in bubble.summary
    window._on_dsh_event('session-1', {'type': 'assistant/message', 'data': {'message': {'role': 'assistant', 'content': [{'type': 'reasoning', 'text': 'secret plan'}, {'type': 'text', 'text': 'Готово! Файл создан.'}]}}})
    window._on_dsh_event('session-1', {'type': 'turn/end', 'data': {'turn': 1, 'reason': {'kind': 'completed'}}})
    assert bubble.summary == 'Готово! Файл создан.'
    assert window.synced[-1]['content'] == 'Готово! Файл создан.'
    assert window.synced[-1]['thought']['content'] == 'secret plan'


def test_dsh_max_tokens_preserves_already_streamed_text():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event('session-1', {'type': 'turn/start', 'data': {'turn': 1}})
    window._on_dsh_event('session-1', {'type': 'assistant/live-chunk', 'data': {'step': 1, 'chunk': {'type': 'text-delta', 'index': 0, 'text': 'Частичный ответ'}}})
    window._on_dsh_event('session-1', {'type': 'turn/end', 'data': {'turn': 1, 'reason': {'kind': 'max-tokens'}, 'stopReason': 'length'}})
    assert bubble.completed
    assert bubble.summary == 'Частичный ответ'
    assert window.synced[-1]['content'] == 'Частичный ответ'


def test_dsh_pytest_exit_code_marks_step_error_and_test_run():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-tests",
                "name": "pwsh",
                "arguments": '{"description": "Run tests", "command": "pytest -q"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "call-tests",
                    "isError": False,
                    "content": [{"type": "text", "text": "1 failed\n[exit code: 1]"}],
                }
            },
        },
    )
    assert bubble.steps["call-tests"].status == "error"
    assert bubble.steps["call-tests"].view.title == "Запуск тестов"
    assert window._dsh_recorded_steps["call-tests"]["is_test_run"] is True
    assert bubble.console[-1]["is_error"] is True
    assert bubble.console[-1]["output"] == "1 failed"
    assert bubble.console[-1]["return_code"] == 1
    assert bubble.console[-1]["title"] == "Ошибка: Запуск тестов"
    normalized = window._dsh_normalized_steps["call-tests"]
    assert normalized.is_error is True
    assert normalized.exit_code == 1
    assert normalized.is_test_run is True


def test_dsh_events_ignore_foreign_session_and_stale_turns():
    window = _FakeWindow()
    bubble = window._dsh_bubble

    window._on_dsh_event(
        "other-session",
        {
            "type": "tool/call",
            "data": {
                "callId": "foreign",
                "name": "read",
                "arguments": '{"file_path": "foreign.txt"}',
            },
        },
    )
    assert bubble.step_calls == []

    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "live",
                "name": "read",
                "arguments": '{"file_path": "live.txt"}',
            },
        },
    )
    assert len(bubble.step_calls) == 1

    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "turn": 1,
                "callId": "stale-turn",
                "name": "read",
                "arguments": '{"file_path": "stale.txt"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "stale-after-end",
                "name": "read",
                "arguments": '{"file_path": "stale2.txt"}',
            },
        },
    )
    assert len(bubble.step_calls) == 1

    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 2}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "next",
                "name": "read",
                "arguments": '{"file_path": "next.txt"}',
            },
        },
    )
    assert len(bubble.step_calls) == 2


def test_dsh_cancel_drops_late_tool_events():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._cancel_dsh_engineer()
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "late",
                "name": "read",
                "arguments": '{"file_path": "late.txt"}',
            },
        },
    )
    assert bubble.step_calls == []


def test_dsh_diff_and_console_blocks_bind_step_key_and_partial_is_error():
    class StepAwareBubble(_FakeBubble):
        def add_console_spoiler(self, title="", output="", is_error=False, return_code=0, step_key=None):
            self.console.append({
                "title": title,
                "output": output,
                "is_error": is_error,
                "return_code": return_code,
                "step_key": step_key,
            })

    window = _FakeWindow()
    bubble = StepAwareBubble()
    window._dsh_bubble = bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})

    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "patch-ok",
                "name": "apply_patch",
                "arguments": '{"input": "*** Begin Patch\\n*** Update File: a.py\\n@@\\n-old\\n+new\\n*** End Patch"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "patch-ok",
                    "isError": False,
                    "content": [{"type": "text", "text": "Success. Updated the following files:\\nM a.py"}],
                },
                "meta": {
                    "diffs": [{"path": "a.py", "oldText": "old", "newText": "new"}],
                    "stopped": False,
                },
            },
        },
    )
    assert bubble.steps["patch-ok"].status == "completed"
    assert bubble.console[-1]["step_key"] == "patch-ok"
    assert bubble.console[-1]["title"].startswith("Diff")
    assert "--- a.py" in bubble.console[-1]["output"]
    assert bubble.console[-1]["is_error"] is False

    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "patch-partial",
                "name": "apply_patch",
                "arguments": '{"input": "*** Begin Patch\\n*** Update File: a.py\\n@@\\n-old\\n+new\\n*** Update File: b.py\\n@@\\n-old\\n+new\\n*** End Patch"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "patch-partial",
                    "isError": False,
                    "content": [{"type": "text", "text": "Patch stopped after 1 of 2 operations."}],
                },
                "meta": {
                    "diffs": [{"path": "a.py", "oldText": "old", "newText": "new"}],
                    "stopped": True,
                },
            },
        },
    )
    assert bubble.steps["patch-partial"].status == "error"
    assert bubble.console[-1]["step_key"] == "patch-partial"
    assert "частично" in bubble.console[-1]["title"].lower()
    assert bubble.console[-1]["is_error"] is True
    assert "a.py" in bubble.console[-1]["title"]


def test_dsh_cancel_and_error_finalize_running_steps():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-cancel",
                "name": "read",
                "arguments": '{"file_path": "cancel.txt"}',
            },
        },
    )
    window._cancel_dsh_engineer()
    assert bubble.steps["call-cancel"].status == "cancelled"
    assert window._dsh_recorded_steps["call-cancel"]["status"] == "cancelled"
    assert window._dsh_normalized_steps["call-cancel"].status == "cancelled"

    window2 = _FakeWindow()
    bubble2 = window2._dsh_bubble
    window2._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window2._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-error",
                "name": "read",
                "arguments": '{"file_path": "error.txt"}',
            },
        },
    )
    window2._on_dsh_run_finished("session-1", {"error": "runtime failed"})
    assert bubble2.steps["call-error"].status == "error"
    assert window2._dsh_recorded_steps["call-error"]["status"] == "error"
    assert window2._dsh_normalized_steps["call-error"].status == "error"


def test_dsh_turn_end_error_finalizes_running_steps():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-turn-error",
                "name": "pwsh",
                "arguments": '{"description": "Run tests", "command": "pytest"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "turn/end",
            "data": {"turn": 1, "reason": {"kind": "error"}},
        },
    )
    assert bubble.steps["call-turn-error"].status == "error"
    assert window._dsh_recorded_steps["call-turn-error"]["status"] == "error"
    assert window._dsh_normalized_steps["call-turn-error"].status == "error"


def test_dsh_console_widget_errors_are_logged_with_step_context(caplog):
    class RaisingBubble(_FakeBubble):
        def add_console_spoiler(self, *args, **kwargs):
            raise TypeError("broken console widget")

    window = _FakeWindow()
    window._dsh_bubble = RaisingBubble()
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})

    with caplog.at_level(logging.ERROR, logger="NeonRoute.DshEngineerController"):
        window._on_dsh_event(
            "session-1",
            {
                "type": "tool/call",
                "data": {
                    "callId": "patch-boom",
                    "name": "apply_patch",
                    "arguments": '{"input": "*** Begin Patch\\n*** Update File: a.py\\n@@\\n-old\\n+new\\n*** End Patch"}',
                },
            },
        )
        window._on_dsh_event(
            "session-1",
            {
                "type": "tool/result",
                "data": {
                    "message": {
                        "role": "tool",
                        "toolCallId": "patch-boom",
                        "isError": False,
                        "content": [{"type": "text", "text": "done"}],
                    },
                    "meta": {
                        "diffs": [{"path": "a.py", "oldText": "old", "newText": "new"}],
                        "stopped": False,
                    },
                },
            },
        )
        window._on_dsh_event(
            "session-1",
            {
                "type": "tool/call",
                "data": {
                    "callId": "pwsh-boom",
                    "name": "pwsh",
                    "arguments": '{"description": "Run tests", "command": "pytest"}',
                },
            },
        )
        window._on_dsh_event(
            "session-1",
            {
                "type": "tool/result",
                "data": {
                    "message": {
                        "role": "tool",
                        "toolCallId": "pwsh-boom",
                        "isError": False,
                        "content": [{"type": "text", "text": "boom output"}],
                    },
                    "meta": {"exitCode": 0},
                },
            },
        )

    messages = [record.getMessage() for record in caplog.records]
    assert any("diff-блок" in message and "patch-boom" in message for message in messages)
    assert any("консольный блок" in message and "pwsh-boom" in message for message in messages)
    assert any(
        "broken console widget" in str(record.exc_info[1])
        for record in caplog.records
        if record.exc_info
    )


def test_dsh_format_diffs_truncates_large_patch_with_note():
    window = _FakeWindow()
    diffs = [
        {"path": f"file{i}.py", "oldText": "old", "newText": "new"}
        for i in range(25)
    ]
    output = window._dsh_format_diffs(diffs)
    assert "Diff усечён" in output
    assert "показано 20 из 25 файлов" in output
    assert "file0.py" in output
    assert "file24.py" not in output

    huge = [
        {
            "path": "huge.py",
            "oldText": "",
            "newText": "\n".join(f"added {i}" for i in range(2000)),
        }
    ]
    huge_output = window._dsh_format_diffs(huge)
    assert "Diff усечён" in huge_output
    assert "added 0" in huge_output
    assert "added 1999" not in huge_output


def test_dsh_failed_turn_persists_step_metadata_and_compact_console_output():
    window = _FakeWindow()
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-big",
                "name": "pwsh",
                "arguments": '{"description": "Run tests", "command": "pytest -q"}',
            },
        },
    )
    big_output = "\n".join(f"line {i}" for i in range(3000))
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "call-big",
                    "isError": False,
                    "content": [{"type": "text", "text": f"{big_output}\n[exit code: 2]"}],
                }
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-patch",
                "name": "apply_patch",
                "arguments": '{"input": "*** Begin Patch\\n*** Update File: src/a.py\\n@@\\n-old\\n+new\\n*** End Patch"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "call-patch",
                    "isError": True,
                    "content": [{"type": "text", "text": "Error: Invalid patch at line 4"}],
                },
                "error": {"name": "PatchToolError", "code": "PATCH_SYNTAX"},
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "turn/end",
            "data": {
                "turn": 1,
                "reason": {"kind": "error", "error": {"message": "loop failed"}},
            },
        },
    )

    assert len(window.synced) == 1
    sync = window.synced[-1]
    assert sync["is_error"] is True
    assert sync["error"] == "loop failed"
    assert sync["schema_version"] == 2
    assert "loop failed" in sync["content"]
    steps = {step["call_id"]: step for step in sync["steps"]}
    big_step = steps["call-big"]
    assert big_step["status"] == "error"
    assert big_step["is_error"] is True
    assert big_step["exit_code"] == 2
    assert big_step["console_output"].startswith("line 0")
    assert "усечён" in big_step["console_output"]
    assert "line 2999" not in big_step["console_output"]
    assert len(big_step["console_output"]) < len(big_output)

    patch_step = steps["call-patch"]
    assert patch_step["status"] == "error"
    assert patch_step["is_error"] is True
    assert patch_step["error_code"] == "PATCH_SYNTAX"
    assert "Invalid patch" in patch_step["console_output"]

    window._on_dsh_run_finished("session-1", {"error": "loop failed"})
    assert len(window.synced) == 1


def test_dsh_success_turn_persists_completed_step_status():
    window = _FakeWindow()
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-ok-save",
                "name": "read",
                "arguments": '{"file_path": "a.py"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "call-ok-save",
                    "isError": False,
                    "content": [{"type": "text", "text": "ok"}],
                }
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "assistant/message",
            "data": {
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Готово."}],
                }
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert window.synced
    sync = window.synced[-1]
    assert sync["is_error"] is False
    assert sync["steps"][0]["status"] == "completed"
    step = sync["steps"][0]
    assert step["schema_version"] == 2
    assert step["tool_name"] == "read"
    assert step["title"] == "Чтение файла"
    assert step["detail"] == "a.py"
    assert step["action_text"] == "Чтение файла · a.py"
    assert step["is_test_run"] is False


def test_dsh_aborted_turn_end_persists_cancelled_step():
    window = _FakeWindow()
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-aborted",
                "name": "read",
                "arguments": '{"file_path": "a.py"}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "aborted"}}},
    )
    assert len(window.synced) == 1
    sync = window.synced[-1]
    assert sync["is_error"] is True
    assert sync["error"] == "aborted"
    assert "остановлено" in sync["content"]
    assert sync["steps"][0]["status"] == "cancelled"


def test_dsh_cancel_finish_persists_failed_turn():
    window = _FakeWindow()
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-cancel-save",
                "name": "read",
                "arguments": '{"file_path": "a.py"}',
            },
        },
    )
    window._cancel_dsh_engineer()
    window._dsh_active_session_id = "session-1"
    window._dsh_busy = True
    window._on_dsh_run_finished(
        "session-1",
        {"cancelled": True, "dsh_session_id": "session-1", "turn": 1},
    )
    assert window._dsh_busy is False
    assert len(window.synced) == 1
    sync = window.synced[-1]
    assert sync["is_error"] is True
    assert "остановлено" in sync["content"]
    assert sync["steps"][0]["status"] == "cancelled"


def test_dsh_cancel_while_busy_persists_failed_turn_immediately():
    window = _FakeWindow()
    window._dsh_busy = True
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "call-cancel-now",
                "name": "read",
                "arguments": '{"file_path": "a.py"}',
            },
        },
    )
    assert window.synced == []
    window._cancel_dsh_engineer()
    assert len(window.synced) == 1
    sync = window.synced[-1]
    assert sync["is_error"] is True
    assert "остановлено" in sync["content"]
    assert sync["steps"][0]["status"] == "cancelled"


def test_dsh_stale_events_and_finish_are_rejected_by_run_identity():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._dsh_active_session_id = "dsh-current"
    window._dsh_active_turn = 2
    window._dsh_busy = True

    window._on_dsh_event(
        "dsh-old",
        {
            "type": "tool/call",
            "data": {
                "turn": 2,
                "callId": "old-dsh",
                "name": "read",
                "arguments": '{"file_path": "old.py"}',
            },
        },
    )
    window._on_dsh_event(
        "dsh-current",
        {
            "type": "tool/call",
            "data": {
                "turn": 1,
                "callId": "old-turn",
                "name": "read",
                "arguments": '{"file_path": "turn.py"}',
            },
        },
    )
    assert bubble.step_calls == []

    window._on_dsh_event(
        "dsh-current",
        {
            "type": "tool/call",
            "data": {
                "turn": 2,
                "callId": "current",
                "name": "read",
                "arguments": '{"file_path": "current.py"}',
            },
        },
    )
    assert len(bubble.step_calls) == 1

    window._on_dsh_run_finished(
        "session-1",
        {"error": "old", "dsh_session_id": "dsh-old", "turn": 2},
    )
    window._on_dsh_run_finished(
        "session-1",
        {"error": "old", "dsh_session_id": "dsh-current", "turn": 1},
    )
    assert window._dsh_busy is True
    assert window.synced == []
    assert bubble.failed is None

    window._on_dsh_run_finished(
        "session-1",
        {"error": "", "dsh_session_id": "dsh-current", "turn": 2},
    )
    assert window._dsh_busy is False


def test_dsh_stream_flush_does_not_scroll_when_user_is_scrolled_up():
    window = _FakeWindow()
    scroll_calls = []
    window._scroll_to_bottom = lambda: scroll_calls.append(True)
    window._is_at_bottom = False
    window._dsh_stream_target_text = "a" * 200
    window._dsh_stream_rendered_len = 0

    window._dsh_flush_stream_step()
    assert scroll_calls == []
    assert window._dsh_stream_rendered_len > 0

    window._is_at_bottom = True
    window._dsh_flush_stream_step()
    assert scroll_calls == [True]


def test_dsh_deliverables_presented_enriches_existing_present_step(tmp_path):
    window = _FakeWindow()
    bubble = _DeliverableFakeBubble()
    window._dsh_bubble = bubble
    game_path = tmp_path / "game.py"
    game_path.write_text("print('ok')\n", encoding="utf-8")
    expected_path = str(game_path.resolve())

    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/call",
            "data": {
                "callId": "present-1",
                "name": "present",
                "arguments": '{"files": []}',
            },
        },
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "deliverables/presented",
            "data": {
                "turn": 1,
                "callId": "present-1",
                "files": [
                    {
                        "path": str(game_path),
                        "description": "Готовый файл",
                    }
                ],
            },
        },
    )

    recorded = window._dsh_recorded_steps["present-1"]
    assert recorded["file_path"] == expected_path
    assert recorded["affected_paths"] == [expected_path]
    assert recorded["deliverable_paths"] == [expected_path]
    assert recorded["deliverable_label"] == "game.py"
    assert bubble.step_calls[-1]["step_key"] == "present-1"

    updated = bubble.step_updates[-1]
    assert updated["step_key"] == "present-1"
    assert updated["view"].title == "Файлы результата"
    assert updated["view"].detail == "1 файл: game.py"
    assert updated["view"].show_inspector is True
    assert updated["view"].inspect_path == expected_path

    block = bubble.deliverable_blocks[-1]
    assert block["step_key"] == "present-1"
    assert block["title"] == "Файлы результата"
    assert block["label"] == "game.py"
    assert block["paths"] == [game_path.resolve()]
    assert block["descriptions"] == ["Готовый файл"]

    window._on_dsh_event(
        "session-1",
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "present-1",
                    "isError": False,
                    "content": [{"type": "text", "text": f"Presented {expected_path}"}],
                }
            },
        },
    )
    recorded = window._dsh_recorded_steps["present-1"]
    assert recorded["affected_paths"] == [expected_path]
    assert recorded["deliverable_paths"] == [expected_path]
    assert bubble.step_updates[-1]["view"].show_inspector is True


def test_dsh_deliverables_presented_without_step_uses_fallback_and_persists(tmp_path):
    window = _FakeWindow()
    bubble = _DeliverableFakeBubble()
    window._dsh_bubble = bubble
    file_paths = [tmp_path / f"file{index}.txt" for index in range(10)]

    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "deliverables/presented",
            "data": {
                "turn": 1,
                "call_id": "present-without-step",
                "files": [
                    {"path": str(path), "description": f"desc {index}"}
                    for index, path in enumerate(file_paths)
                ],
            },
        },
    )

    expected_paths = [str(path.resolve()) for path in file_paths[:8]]
    assert window._dsh_result_files == expected_paths
    assert window._dsh_result_files_label == "file0.txt, file1.txt, file2.txt +5"
    assert len(window._dsh_result_files_label) <= 120
    assert bubble.step_calls == []
    assert bubble.step_updates == []
    assert len(bubble.deliverable_blocks) == 1
    block = bubble.deliverable_blocks[-1]
    assert block["step_key"] is None
    assert [str(path) for path in block["paths"]] == expected_paths
    assert block["descriptions"] == [f"desc {index}" for index in range(8)]

    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert window.synced
    sync = window.synced[-1]
    assert sync["steps"] == []
    assert sync["deliverable_paths"] == expected_paths
    assert sync["deliverable_label"] == "file0.txt, file1.txt, file2.txt +5"


def _attach_todo_panel(window):
    panel = DshTodoPanel()
    window.input_panel = SimpleNamespace(todo_panel=panel)
    return panel


def test_dsh_todo_write_replaces_snapshot_and_clears_only_on_empty_or_turn_start():
    window = _FakeWindow()
    panel = _attach_todo_panel(window)
    try:
        window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
        assert panel.isHidden()
        assert window.current_session["dsh_todo_snapshot"] is None

        first = [
            {"content": "Проверить код", "status": "in_progress"},
            {"content": "Написать тест", "status": "in_progress"},
            {"content": "Собрать отчёт", "status": "pending"},
            {"content": "Подготовить окружение", "status": "completed"},
        ]
        window._on_dsh_event(
            "session-1",
            {"type": "todo/write", "data": {"todos": first}},
        )
        assert panel.todos == first
        assert panel._header.counts.text() == "2 в процессе · 1 в ожидании · 1 выполнено"
        snapshot = window.current_session["dsh_todo_snapshot"]
        assert snapshot["schema_version"] == 1
        assert snapshot["owner_session_id"] == "session-1"
        assert snapshot["todos"] == first
        assert isinstance(snapshot["updated_at"], float)

        replacement = [
            {"content": "Остался один пункт", "status": "pending"},
        ]
        window._on_dsh_event(
            "session-1",
            {"type": "todo/write", "data": {"todos": replacement}},
        )
        assert panel.todos == replacement
        assert panel._header.counts.text() == "1 в ожидании"

        window._on_dsh_event("session-1", {"type": "todo/write", "data": {"todos": []}})
        assert panel.isHidden()
        assert panel.todos == []
        assert window.current_session["dsh_todo_snapshot"]["todos"] == []

        window._on_dsh_event(
            "session-1",
            {"type": "todo/write", "data": {"todos": replacement}},
        )
        assert panel.isVisible()
        window._on_dsh_event(
            "session-1",
            {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
        )
        assert panel.isVisible()
        assert panel.todos == replacement

        window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 2}})
        assert panel.isHidden()
        assert window.current_session["dsh_todo_snapshot"] is None
    finally:
        panel.cleanup()
        panel.deleteLater()


def test_dsh_turn_end_keeps_todo_statuses_but_stops_todo_spinners():
    window = _FakeWindow()
    panel = _attach_todo_panel(window)
    todos = [
        {"content": "В работе", "status": "in_progress"},
        {"content": "Ждёт", "status": "pending"},
    ]
    try:
        window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
        window._on_dsh_event("session-1", {"type": "todo/write", "data": {"todos": todos}})
        assert panel.is_activity_active is True

        window._on_dsh_event(
            "session-1",
            {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "aborted"}}},
        )
        assert panel.is_activity_active is False
        assert panel.todos == todos
        assert window.current_session["dsh_todo_snapshot"]["todos"] == todos
    finally:
        panel.cleanup()
        panel.deleteLater()


def test_dsh_invalid_todo_tool_call_does_not_replace_snapshot():
    window = _FakeWindow()
    panel = _attach_todo_panel(window)
    todos = [{"content": "Канонический пункт", "status": "pending"}]
    try:
        window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
        window._on_dsh_event("session-1", {"type": "todo/write", "data": {"todos": todos}})
        before = window._dsh_todo_snapshots_by_session["session-1"]
        window._on_dsh_event(
            "session-1",
            {
                "type": "tool/call",
                "data": {
                    "callId": "bad-todo",
                    "name": "todo_write",
                    "arguments": '{"todos": [{"content": "", "status": "broken"}]}',
                },
            },
        )
        assert window._dsh_todo_snapshots_by_session["session-1"] is before
        assert panel.todos == todos
        assert panel.isVisible()
    finally:
        panel.cleanup()
        panel.deleteLater()


def test_dsh_old_worker_does_not_touch_new_session_but_keeps_owner_snapshot():
    window = _FakeWindow()
    panel = _attach_todo_panel(window)
    try:
        window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
        window._on_dsh_event(
            "session-1",
            {
                "type": "todo/write",
                "data": {"todos": [{"content": "Старая задача", "status": "in_progress"}]},
            },
        )
        window.current_session = {
            "id": "session-2",
            "mode": "engineer",
            "type": "engineering",
            "dsh_todo_snapshot": {
                "schema_version": 1,
                "owner_session_id": "session-2",
                "todos": [{"content": "Новая задача", "status": "pending"}],
                "updated_at": 1.0,
            },
        }
        window._dsh_bubble = None
        appended_before = window.appended_messages
        window._dsh_refresh_todo_panel()
        assert panel.todos == [{"content": "Новая задача", "status": "pending"}]

        window._on_dsh_event("session-1", {"type": "step/start", "data": {"turn": 1, "step": 1}})
        window._on_dsh_event(
            "session-1",
            {
                "type": "assistant/message",
                "data": {"message": {"content": [{"type": "text", "text": "Чужой ответ"}]}},
            },
        )
        window._on_dsh_event(
            "session-1",
            {
                "type": "tool/call",
                "data": {"callId": "old-call", "name": "read", "arguments": '{"file_path": "x.py"}'},
            },
        )
        window._on_dsh_event(
            "session-1",
            {"type": "todo/write", "data": {"todos": [{"content": "Обновление старой", "status": "pending"}]}},
        )
        window._on_dsh_event(
            "session-1",
            {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
        )
        assert window.appended_messages == appended_before
        assert window._dsh_bubble is None
        assert window.current_session["dsh_todo_snapshot"]["owner_session_id"] == "session-2"
        assert window.current_session["dsh_todo_snapshot"]["todos"][0]["content"] == "Новая задача"
        assert window._dsh_todo_snapshots_by_session["session-1"]["todos"] == [
            {"content": "Обновление старой", "status": "pending"}
        ]
    finally:
        panel.cleanup()
        panel.deleteLater()


def test_dsh_activity_starts_without_tools_or_todo_and_survives_step_end():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    assert bubble.steps_activity_active is True
    assert bubble.steps_activity_start_restarts == 1
    assert bubble.step_calls == []

    window._on_dsh_event("session-1", {"type": "step/start", "data": {"turn": 1, "step": 1}})
    window._on_dsh_event(
        "session-1",
        {
            "type": "assistant/message",
            "data": {"message": {"content": [{"type": "text", "text": "Только текст"}]}},
        },
    )
    window._on_dsh_event("session-1", {"type": "step/end", "data": {"turn": 1, "step": 1}})
    assert bubble.steps_activity_active is True
    assert bubble.steps_activity_start_restarts == 1

    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert bubble.steps_activity_active is False


def test_dsh_activity_stays_active_for_parallel_tools_and_step_end():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    for call_id in ("call-a", "call-b"):
        window._on_dsh_event(
            "session-1",
            {
                "type": "tool/call",
                "data": {"callId": call_id, "name": "read", "arguments": '{"file_path": "x.py"}'},
            },
        )
    for call_id in ("call-a", "call-b"):
        window._on_dsh_event(
            "session-1",
            {
                "type": "tool/result",
                "data": {
                    "message": {
                        "role": "tool",
                        "toolCallId": call_id,
                        "isError": False,
                        "content": [{"type": "text", "text": "ok"}],
                    }
                },
            },
        )
    window._on_dsh_event("session-1", {"type": "step/end", "data": {"turn": 1, "step": 1}})
    assert bubble.steps_activity_active is True
    assert bubble.steps_activity_start_restarts == 1
    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert bubble.steps_activity_active is False


@pytest.mark.parametrize(
    "reason_kind",
    ["completed", "error", "aborted", "max-tokens", "blocked", "interrupted"],
)
def test_dsh_activity_stops_for_every_turn_end_reason(reason_kind):
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    assert bubble.steps_activity_active is True
    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": reason_kind}}},
    )
    assert bubble.steps_activity_active is False
    assert bubble.steps_activity_start_restarts == 1


def test_dsh_activity_stops_on_worker_error_and_cancel():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_run_finished(
        "session-1",
        {"error": "runtime failed", "dsh_session_id": window._dsh_active_session_id},
    )
    assert bubble.steps_activity_active is False

    window2 = _FakeWindow()
    bubble2 = window2._dsh_bubble
    window2._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window2._cancel_dsh_engineer()
    assert bubble2.steps_activity_active is False


def test_dsh_live_deltas_deduplicate_following_assistant_message():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event("session-1", {"type": "step/start", "data": {"turn": 1, "step": 1}})
    window._dsh_emit_live_delta("session-1", "reasoning-delta", "План")
    window._dsh_emit_live_delta("session-1", "text-delta", "Привет")
    assert window._dsh_live_attempt_open is True
    assert window._dsh_live_attempt_reasoning == "План"
    assert window._dsh_live_attempt_text == "Привет"
    assert window._dsh_stream_timer.interval() == 30

    window._on_dsh_event(
        "session-1",
        {
            "type": "assistant/message",
            "data": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "reasoning", "text": "План"},
                        {"type": "text", "text": "Привет"},
                    ],
                }
            },
        },
    )
    assert bubble.reasoning_chunks == [("worker", "План")]
    assert window._dsh_final_text == "Привет"
    assert window._dsh_live_attempt_open is False
    assert window._dsh_live_attempt_text == ""
    assert window._dsh_live_attempt_reasoning == ""
    assert window._dsh_live_stream_received_text is False
    assert window._dsh_live_stream_received_reasoning is False

    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert bubble.summary == "Привет"
    assert bubble.reasoning_chunks == [("worker", "План")]


def test_dsh_assistant_message_stream_array_is_not_boolean_stream_flag(monkeypatch):
    window = _FakeWindow()
    recorded = []
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    monkeypatch.setattr(
        window,
        "_dsh_route_message_text",
        lambda text, is_stream=False, is_tool_step=False: recorded.append(
            (text, is_stream, is_tool_step)
        ),
    )
    window._on_dsh_event(
        "session-1",
        {
            "type": "assistant/message",
            "data": {
                "step": 1,
                "stream": [
                    {
                        "type": "text-chunks",
                        "time0": 1,
                        "index": 0,
                        "dt": [0],
                        "texts": ["Целый"],
                    }
                ],
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Целый"}],
                },
            },
        },
    )
    assert recorded == [("Целый", False, False)]


def _dsh_assistant_message(content):
    return {
        "type": "assistant/message",
        "data": {
            "message": {
                "role": "assistant",
                "content": content,
            }
        },
    }


def test_dsh_gateway_deltas_outside_step_are_ignored():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._dsh_emit_live_delta("session-1", "reasoning-delta", "Служебная мысль")
    window._dsh_emit_live_delta("session-1", "text-delta", "# Context Checkpoint")
    assert window._dsh_live_attempt_text == ""
    assert window._dsh_live_attempt_reasoning == ""
    assert window._dsh_final_text == ""
    assert bubble.thought_text == ""

    window._on_dsh_event(
        "session-1",
        _dsh_assistant_message([{"type": "text", "text": "Настоящий ответ"}]),
    )
    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert bubble.summary == "Настоящий ответ"
    assert "Context Checkpoint" not in bubble.thought_text


def test_dsh_compaction_output_between_steps_does_not_leak_into_preview_or_history():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event("session-1", {"type": "step/start", "data": {"turn": 1, "step": 1}})
    window._dsh_emit_live_delta("session-1", "reasoning-delta", "Мысль шага")
    window._dsh_emit_live_delta("session-1", "text-delta", "Промежуточный черновик")
    window._on_dsh_event(
        "session-1",
        _dsh_assistant_message(
            [
                {"type": "reasoning", "text": "Мысль шага"},
                {"type": "text", "text": "Промежуточный черновик"},
                {"type": "tool-call", "toolName": "read"},
            ]
        ),
    )
    window._on_dsh_event("session-1", {"type": "step/end", "data": {"turn": 1, "step": 1}})
    assert window._dsh_live_attempt_open is False

    window._on_dsh_event(
        "session-1",
        {"type": "compaction/start", "data": {"turn": 1, "compactionId": "compact-1"}},
    )
    window._dsh_emit_live_delta("session-1", "reasoning-delta", "I need to summarize")
    window._dsh_emit_live_delta(
        "session-1",
        "text-delta",
        "# Context Checkpoint - Space Shooter Game Documentation",
    )
    assert window._dsh_live_attempt_text == ""
    assert window._dsh_live_attempt_reasoning == ""
    assert window._dsh_final_text == ""
    assert "Context Checkpoint" not in bubble.thought_text
    window._on_dsh_event(
        "session-1",
        {
            "type": "compaction/end",
            "data": {
                "turn": 1,
                "compactionId": "compact-1",
                "error": "summary is not smaller than the shadowed content",
            },
        },
    )

    window._on_dsh_event("session-1", {"type": "step/start", "data": {"turn": 1, "step": 2}})
    window._dsh_emit_live_delta("session-1", "reasoning-delta", "Финальная мысль")
    window._dsh_emit_live_delta("session-1", "text-delta", "Готово")
    assert window._dsh_stream_target_text == "Готово"
    assert "Context Checkpoint" not in window._dsh_stream_target_text
    window._on_dsh_event(
        "session-1",
        _dsh_assistant_message(
            [
                {"type": "reasoning", "text": "Финальная мысль"},
                {"type": "text", "text": "Готово"},
            ]
        ),
    )
    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert bubble.summary == "Готово"
    assert window.synced[-1]["content"] == "Готово"
    assert "Context Checkpoint" not in window.synced[-1]["content"]
    assert "Context Checkpoint" not in bubble.thought_text
    assert "I need to summarize" not in bubble.thought_text


def test_dsh_compaction_start_rolls_back_open_attempt_and_closes_gate():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event("session-1", {"type": "step/start", "data": {"turn": 1, "step": 1}})
    window._dsh_emit_live_delta("session-1", "reasoning-delta", "Служебное")
    window._dsh_emit_live_delta("session-1", "text-delta", "Незавершённый ответ")
    assert window._dsh_final_text == "Незавершённый ответ"

    window._on_dsh_event("session-1", {"type": "compaction/start", "data": {"turn": 1}})
    assert window._dsh_live_attempt_open is False
    assert window._dsh_final_text == ""
    assert window._dsh_reasoning_text == ""
    assert bubble.thought_text == ""
    assert bubble.restored_thoughts[-1] == ("worker", "")
    window._dsh_emit_live_delta("session-1", "text-delta", "Ещё утечка")
    assert window._dsh_final_text == ""


def test_dsh_canonical_message_replaces_mismatched_live_preview():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event("session-1", {"type": "step/start", "data": {"turn": 1, "step": 1}})
    window._dsh_emit_live_delta("session-1", "reasoning-delta", "Черновая мысль")
    window._dsh_emit_live_delta("session-1", "text-delta", "Черновой ответ")
    window._on_dsh_event(
        "session-1",
        _dsh_assistant_message(
            [
                {"type": "reasoning", "text": "Каноническая мысль"},
                {"type": "text", "text": "Канонический ответ"},
            ]
        ),
    )
    assert bubble.restored_thoughts
    assert window._dsh_reasoning_text == "Каноническая мысль"
    assert bubble.thought_text == "Каноническая мысль"
    assert window._dsh_final_text == "Канонический ответ"
    assert "Черновой" not in window._dsh_final_text
    assert "Черновой" not in bubble.thought_text

    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert bubble.summary == "Канонический ответ"
    assert window.synced[-1]["content"] == "Канонический ответ"


def test_dsh_failed_attempt_rolls_back_preview_and_allows_retry_in_same_step():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event("session-1", {"type": "step/start", "data": {"turn": 1, "step": 1}})
    window._dsh_emit_live_delta("session-1", "reasoning-delta", "Бракованная мысль")
    window._dsh_emit_live_delta("session-1", "text-delta", "Черновик неудачной попытки")
    window._on_dsh_event("session-1", {"type": "assistant/attempt", "data": {"step": 1}})

    assert window._dsh_live_attempt_open is True
    assert window._dsh_live_attempt_text == ""
    assert window._dsh_live_attempt_reasoning == ""
    assert window._dsh_final_text == ""
    assert window._dsh_reasoning_text == ""
    assert bubble.thought_text == ""
    assert bubble.restored_thoughts[-1] == ("worker", "")

    window._dsh_emit_live_delta("session-1", "reasoning-delta", "Рабочая мысль")
    window._dsh_emit_live_delta("session-1", "text-delta", "Рабочий ответ")
    window._on_dsh_event(
        "session-1",
        _dsh_assistant_message(
            [
                {"type": "reasoning", "text": "Рабочая мысль"},
                {"type": "text", "text": "Рабочий ответ"},
            ]
        ),
    )
    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert bubble.summary == "Рабочий ответ"
    assert bubble.thought_text == "Рабочая мысль"
    assert window.synced[-1]["content"] == "Рабочий ответ"


def test_dsh_turn_end_discards_uncommitted_live_preview_before_persistence():
    window = _FakeWindow()
    bubble = window._dsh_bubble
    window._on_dsh_event("session-1", {"type": "turn/start", "data": {"turn": 1}})
    window._on_dsh_event("session-1", {"type": "step/start", "data": {"turn": 1, "step": 1}})
    window._dsh_emit_live_delta("session-1", "reasoning-delta", "Незакоммиченная мысль")
    window._dsh_emit_live_delta("session-1", "text-delta", "Незакоммиченный черновик")
    assert window._dsh_final_text == "Незакоммиченный черновик"

    window._on_dsh_event(
        "session-1",
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
    )
    assert window._dsh_live_attempt_open is False
    assert window.synced
    assert "Незакоммиченный" not in window.synced[-1]["content"]
    assert "Незакоммиченный" not in bubble.summary
    assert "Незакоммиченная" not in bubble.thought_text

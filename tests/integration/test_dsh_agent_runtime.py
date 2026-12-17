import json
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from services.dsh_agent_runtime import DshAgentRuntime
from services.lm_studio import LMStudioClient


class _FakeProcessManager:
    def has_headless_server(self) -> bool:
        return True


def test_runtime_uses_session_model_thinking_and_sampling(tmp_path, monkeypatch):
    """DSH-рантайм сохраняет per-session модель, thinking и sampling NeonRoute."""
    client = MagicMock()
    client.process_manager = _FakeProcessManager()
    client._resolve_cloud_target.return_value = None
    client._resolve_target_context.return_value = 8192
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {
            "temperature": 0.44,
            "max_tokens": 333,
            "context_length": 8192,
        },
    )
    runtime = DshAgentRuntime(
        client,
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh_home",
        dsh_install_dir=tmp_path / "dsh",
        dsh_node_executable="node",
        session={
            "id": "sess-1",
            "is_custom_model": True,
            "model_id": "session-engineer.gguf",
            "thinking_enabled": False,
        },
    )

    assert runtime.local_model == "session-engineer.gguf"
    context_window, max_tokens = runtime._resolve_generation_profile()
    assert context_window == 8192
    assert max_tokens == 333


def _sse_chunk(delta, finish_reason=None):
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "neonroute-engineer",
        "choices": [
            {
                "index": 0,
                "delta": delta,
                "finish_reason": finish_reason,
            }
        ],
    }


def _start_tool_cycle_upstream(marker: str, victim_file: Path):
    state = {
        "requests": [],
        "stop": threading.Event(),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            state["requests"].append(body)

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            if marker in json.dumps(body, ensure_ascii=False):
                chunks = [
                    _sse_chunk({"content": "READ_OK"}),
                    _sse_chunk({}, "stop"),
                ]
            else:
                args = json.dumps({"file_path": str(victim_file)}, ensure_ascii=False)
                chunks = [
                    _sse_chunk(
                        {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_read_1",
                                    "type": "function",
                                    "function": {"name": "read", "arguments": args},
                                }
                            ]
                        }
                    ),
                    _sse_chunk({}, "tool_calls"),
                ]

            for chunk in chunks:
                self.wfile.write(
                    f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                )
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, state


def _start_single_tool_upstream(tool_name: str, arguments: dict, final_text: str):
    state = {"requests": [], "stop": threading.Event()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            state["requests"].append(body)

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            if len(state["requests"]) == 1:
                chunks = [
                    _sse_chunk(
                        {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": tool_name,
                                        "arguments": json.dumps(arguments, ensure_ascii=False),
                                    },
                                }
                            ]
                        }
                    ),
                    _sse_chunk({}, "tool_calls"),
                ]
            else:
                chunks = [
                    _sse_chunk({"content": final_text}),
                    _sse_chunk({}, "stop"),
                ]

            for chunk in chunks:
                self.wfile.write(
                    f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                )
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, state


def _start_hanging_upstream():
    state = {
        "requests": [],
        "started": threading.Event(),
        "stop": threading.Event(),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            state["requests"].append(body)
            state["started"].set()

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            chunk = _sse_chunk({"content": "partial"})
            try:
                self.wfile.write(
                    f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                )
                self.wfile.flush()
                state["stop"].wait(timeout=30.0)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, state


@pytest.mark.skipif(
    not (os.environ.get("DSH_INSTALL_DIR") and (os.environ.get("DSH_NODE_EXECUTABLE") or shutil.which("node"))),
    reason="DSH runtime 0.3.0-rc.3 не установлен в окружении",
)
def test_dsh_base_cycle_executes_read_tool_through_loopback_gateway(
    tmp_path,
    monkeypatch,
):
    victim = tmp_path / "victim.txt"
    marker = "DSH_TOOL_RESULT_MARKER_7F3A"
    victim.write_text(marker, encoding="utf-8")

    upstream, upstream_thread, upstream_state = _start_tool_cycle_upstream(marker, victim)

    cfg = {
        "engineer_model_name": "fake-engineer.gguf",
        "context_length_engineer": 4096,
    }
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: cfg)
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {
            "temperature": 0.2,
            "top_p": 0.95,
            "min_p": 0.05,
            "max_tokens": 512,
            "repeat_penalty": 1.0,
            "dry_multiplier": 0.0,
            "xtc_probability": 0.0,
        },
    )

    previous_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient(f"http://127.0.0.1:{upstream.server_address[1]}/v1")
    client.process_manager = _FakeProcessManager()
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)

    events = []
    runtime = DshAgentRuntime(
        client,
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh_home",
        gateway_prepare_task=lambda: None,
        event_callback=lambda session_id, event: events.append((session_id, event)),
        initialize_timeout=120.0,
    )

    try:
        runtime.start()
        assert runtime.is_running
        assert runtime.gateway.is_running

        prompt_events = runtime.prompt(
            "test-session",
            "Read the file victim.txt and report the result.",
            timeout=120.0,
        )

        assert upstream_state["requests"], "DSH не отправил запрос к модели"
        tool_names = [
            tool.get("function", {}).get("name")
            for tool in upstream_state["requests"][0].get("tools", [])
            if isinstance(tool, dict)
        ]
        assert "read" in tool_names
        assert any(
            marker in json.dumps(request, ensure_ascii=False)
            for request in upstream_state["requests"][1:]
        ), "DSH не передал результат read-инструмента обратно модели"
        assert "READ_OK" in json.dumps(prompt_events, ensure_ascii=False)
        assert "DSH_TOOL_RESULT_MARKER_7F3A" in json.dumps(prompt_events, ensure_ascii=False)

        profile = runtime.dsh_home / "profiles" / "sdk"
        assert (profile / "package.json").is_file()
        assert (profile / "cordis.patch.yml").is_file()
        assert "@deepseek-ai/dsh-base" in (profile / "package.json").read_text(encoding="utf-8")
        assert runtime.gateway.base_url in (profile / "cordis.patch.yml").read_text(encoding="utf-8")
    finally:
        try:
            runtime.stop()
        finally:
            try:
                client._persistent_session.close()
            except Exception:
                pass
            LMStudioClient._instance = previous_instance
            upstream_state["stop"].set()
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=2.0)

    assert not runtime.gateway.is_running


@pytest.mark.skipif(
    not (os.environ.get("DSH_INSTALL_DIR") and (os.environ.get("DSH_NODE_EXECUTABLE") or shutil.which("node"))),
    reason="DSH runtime 0.3.0-rc.3 не установлен в окружении",
)
def test_dsh_user_question_round_trip(tmp_path, monkeypatch):
    question_options = [
        {"label": "USER_ANSWER_MARKER", "description": "test answer"},
        {"label": "Другой вариант"},
    ]
    upstream, upstream_thread, _ = _start_single_tool_upstream(
        "ask_user_question",
        {
            "questions": [
                {
                    "id": "test_question",
                    "header": "Test",
                    "question": "Выберите вариант",
                    "options": question_options,
                }
            ]
        },
        "QUESTION_OK",
    )
    cfg = {
        "engineer_model_name": "fake-engineer.gguf",
        "context_length_engineer": 4096,
    }
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: cfg)
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {
            "temperature": 0.2,
            "max_tokens": 512,
        },
    )

    previous_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient(f"http://127.0.0.1:{upstream.server_address[1]}/v1")
    client.process_manager = _FakeProcessManager()
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    received = []
    runtime = DshAgentRuntime(
        client,
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh_home",
        gateway_prepare_task=lambda: None,
        question_handler=lambda params: (
            received.append(params)
            or {
                "answers": [
                    {
                        "id": "test_question",
                        "selected": ["USER_ANSWER_MARKER"],
                    }
                ]
            }
        ),
        initialize_timeout=120.0,
    )

    try:
        runtime.start()
        events = runtime.prompt("question-session", "Ask the user.", timeout=120.0)
        assert received, "DSH не отправил user-question/ask"
        assert "USER_ANSWER_MARKER" in json.dumps(received[0], ensure_ascii=False)
        assert "QUESTION_OK" in json.dumps(events, ensure_ascii=False)
    finally:
        try:
            runtime.stop()
        finally:
            try:
                client._persistent_session.close()
            except Exception:
                pass
            LMStudioClient._instance = previous_instance
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=2.0)


@pytest.mark.skipif(
    not (os.environ.get("DSH_INSTALL_DIR") and (os.environ.get("DSH_NODE_EXECUTABLE") or shutil.which("node"))),
    reason="DSH runtime 0.3.0-rc.3 не установлен в окружении",
)
def test_dsh_approval_rejection_round_trip(tmp_path, monkeypatch):
    upstream, upstream_thread, _ = _start_single_tool_upstream(
        "pwsh",
        {
            "description": "Check approval flow",
            "command": "Write-Output approval-test",
            "sandbox_permissions": "danger-full-access",
            "justification": "Проверка отказа в расширении прав DSH.",
        },
        "APPROVAL_REJECTED_OK",
    )
    cfg = {
        "engineer_model_name": "fake-engineer.gguf",
        "context_length_engineer": 4096,
    }
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: cfg)
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {
            "temperature": 0.2,
            "max_tokens": 512,
        },
    )

    previous_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient(f"http://127.0.0.1:{upstream.server_address[1]}/v1")
    client.process_manager = _FakeProcessManager()
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    approvals = []
    runtime = DshAgentRuntime(
        client,
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh_home",
        gateway_prepare_task=lambda: None,
        approval_handler=lambda params: approvals.append(params) or "rejected",
        initialize_timeout=120.0,
    )

    try:
        runtime.start()
        events = runtime.prompt("approval-session", "Try a wider command.", timeout=120.0)
        assert approvals, "DSH не отправил approval/request"
        assert approvals[0].get("toolName") == "pwsh"
        assert "APPROVAL_REJECTED_OK" in json.dumps(events, ensure_ascii=False)
    finally:
        try:
            runtime.stop()
        finally:
            try:
                client._persistent_session.close()
            except Exception:
                pass
            LMStudioClient._instance = previous_instance
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=2.0)


@pytest.mark.skipif(
    not (os.environ.get("DSH_INSTALL_DIR") and (os.environ.get("DSH_NODE_EXECUTABLE") or shutil.which("node"))),
    reason="DSH runtime 0.3.0-rc.3 не установлен в окружении",
)
def test_dsh_native_tool_error_is_returned_to_model(tmp_path, monkeypatch):
    """Ошибка штатного инструмента DSH возвращается модели как tool result."""
    missing = tmp_path / "missing.txt"
    upstream, upstream_thread, state = _start_single_tool_upstream(
        "read",
        {"file_path": str(missing)},
        "TOOL_ERROR_OK",
    )
    cfg = {
        "engineer_model_name": "fake-engineer.gguf",
        "context_length_engineer": 4096,
    }
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: cfg)
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {
            "temperature": 0.2,
            "max_tokens": 512,
        },
    )

    previous_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient(f"http://127.0.0.1:{upstream.server_address[1]}/v1")
    client.process_manager = _FakeProcessManager()
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    runtime = DshAgentRuntime(
        client,
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh_home",
        gateway_prepare_task=lambda: None,
        initialize_timeout=120.0,
    )

    try:
        runtime.start()
        events = runtime.prompt("tool-error-session", "Read missing.txt.", timeout=120.0)
        assert "TOOL_ERROR_OK" in json.dumps(events, ensure_ascii=False)
        assert len(state["requests"]) >= 2
        second_request = json.dumps(state["requests"][1], ensure_ascii=False)
        assert "missing.txt" in second_request
        assert "error" in second_request.lower()
    finally:
        try:
            runtime.stop()
        finally:
            try:
                client._persistent_session.close()
            except Exception:
                pass
            LMStudioClient._instance = previous_instance
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=2.0)


@pytest.mark.skipif(
    not (os.environ.get("DSH_INSTALL_DIR") and (os.environ.get("DSH_NODE_EXECUTABLE") or shutil.which("node"))),
    reason="DSH runtime 0.3.0-rc.3 не установлен в окружении",
)
def test_dsh_approval_allowed_once_executes_native_tool(tmp_path, monkeypatch):
    """Штатное разрешение DSH 'allowed-once' действительно исполняет инструмент."""
    upstream, upstream_thread, state = _start_single_tool_upstream(
        "pwsh",
        {
            "description": "Check approval allow flow",
            "command": "Write-Output APPROVED_OUTPUT",
            "sandbox_permissions": "danger-full-access",
            "justification": "Проверка разрешения DSH.",
        },
        "APPROVAL_ALLOWED_OK",
    )
    cfg = {
        "engineer_model_name": "fake-engineer.gguf",
        "context_length_engineer": 4096,
    }
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: cfg)
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {
            "temperature": 0.2,
            "max_tokens": 512,
        },
    )

    previous_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient(f"http://127.0.0.1:{upstream.server_address[1]}/v1")
    client.process_manager = _FakeProcessManager()
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    approvals = []
    runtime = DshAgentRuntime(
        client,
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh_home",
        gateway_prepare_task=lambda: None,
        approval_handler=lambda params: approvals.append(params) or "allowed-once",
        initialize_timeout=120.0,
    )

    try:
        runtime.start()
        events = runtime.prompt("approval-allow-session", "Run the command.", timeout=120.0)
        assert approvals
        assert "APPROVAL_ALLOWED_OK" in json.dumps(events, ensure_ascii=False)
        assert len(state["requests"]) >= 2
        assert "APPROVED_OUTPUT" in json.dumps(state["requests"][1], ensure_ascii=False)
    finally:
        try:
            runtime.stop()
        finally:
            try:
                client._persistent_session.close()
            except Exception:
                pass
            LMStudioClient._instance = previous_instance
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=2.0)


@pytest.mark.skipif(
    not (os.environ.get("DSH_INSTALL_DIR") and (os.environ.get("DSH_NODE_EXECUTABLE") or shutil.which("node"))),
    reason="DSH runtime 0.3.0-rc.3 не установлен в окружении",
)
def test_dsh_runtime_cancel_closes_gateway_and_process(tmp_path, monkeypatch):
    upstream, upstream_thread, state = _start_hanging_upstream()
    cfg = {
        "engineer_model_name": "fake-engineer.gguf",
        "context_length_engineer": 4096,
    }
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: cfg)
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {
            "temperature": 0.2,
            "max_tokens": 512,
        },
    )

    previous_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    client = LMStudioClient(f"http://127.0.0.1:{upstream.server_address[1]}/v1")
    client.process_manager = _FakeProcessManager()
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    runtime = DshAgentRuntime(
        client,
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh_home",
        gateway_prepare_task=lambda: None,
        initialize_timeout=120.0,
    )
    def _prompt():
        try:
            runtime.prompt("cancel-session", "Wait forever.", timeout=30.0)
        except Exception:
            pass

    try:
        runtime.start()
        prompt_thread = threading.Thread(target=_prompt, daemon=True)
        prompt_thread.start()
        assert state["started"].wait(timeout=10.0), "DSH не дошёл до model request"
        runtime.cancel()
        prompt_thread.join(timeout=15.0)
        assert not prompt_thread.is_alive()
        assert not runtime.is_running
        assert not runtime.gateway.is_running
    finally:
        try:
            runtime.stop()
        finally:
            try:
                client._persistent_session.close()
            except Exception:
                pass
            LMStudioClient._instance = previous_instance
            state["stop"].set()
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=2.0)

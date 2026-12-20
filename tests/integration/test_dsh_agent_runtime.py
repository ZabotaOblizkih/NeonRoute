import json
import os
import shutil
import threading
import time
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


def _is_compaction_request(body) -> bool:
    """DSH просит модель о checkpoint-пересказе отдельным служебным запросом."""
    try:
        return "CONTEXT CHECKPOINT COMPACTION" in json.dumps(body, ensure_ascii=False)
    except (TypeError, ValueError):
        return False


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

            if _is_compaction_request(body):
                chunks = [
                    _sse_chunk({"content": "COMPACTED_SUMMARY_OK"}),
                    _sse_chunk({}, "stop"),
                ]
            elif marker in json.dumps(body, ensure_ascii=False):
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

            if _is_compaction_request(body):
                chunks = [
                    _sse_chunk({"content": "COMPACTED_SUMMARY_OK"}),
                    _sse_chunk({}, "stop"),
                ]
            elif len(state["requests"]) == 1:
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
        assert any(
            _is_compaction_request(request)
            for request in upstream_state["requests"]
        ), "DSH не запросил штатное сжатие контекста"
        assert "READ_OK" in json.dumps(prompt_events, ensure_ascii=False)
        assert "DSH_TOOL_RESULT_MARKER_7F3A" in json.dumps(prompt_events, ensure_ascii=False)

        profile = runtime.dsh_home / "profiles" / "sdk"
        assert (profile / "package.json").is_file()
        assert (profile / "cordis.patch.yml").is_file()
        assert "@deepseek-ai/dsh-base" in (profile / "package.json").read_text(encoding="utf-8")
        profile_patch = (profile / "cordis.patch.yml").read_text(encoding="utf-8")
        assert runtime.gateway.base_url in profile_patch
        assert "contextWindow: 4096" in profile_patch
        assert "- id: compaction-basic" in profile_patch
        assert "auto: true" in profile_patch
        assert "provider: neonroute" in profile_patch
        assert "model: neonroute-engineer" in profile_patch
        assert "headroomTokens: 65536" not in profile_patch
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
        later_requests = "\n".join(
            json.dumps(request, ensure_ascii=False)
            for request in state["requests"][1:]
        )
        assert "missing.txt" in later_requests
        assert "error" in later_requests.lower()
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
        later_requests = "\n".join(
            json.dumps(request, ensure_ascii=False)
            for request in state["requests"][1:]
        )
        assert "APPROVED_OUTPUT" in later_requests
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


class _FakeTelemetrySignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, value):
        for slot in list(self._slots):
            slot(value)


class _FakeTelemetryLmClient:
    def __init__(self):
        self.generation_telemetry = _FakeTelemetrySignal()


def _agent_call_metrics(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    decode_ms: float,
    ttft_ms: float,
    cache_n: int,
    prompt_n: int,
):
    from services.telemetry import build_cache_state

    now = time.time()
    return {
        "model_id": "fake-engineer.gguf",
        "backend_kind": "llama_server",
        "usage_source": "server_usage",
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cache_n": cache_n,
        "prompt_n": prompt_n,
        "cached_tokens": None,
        "cache_state": build_cache_state(
            session_id="__dsh_agent_call__",
            model_id="fake-engineer.gguf",
            backend_kind="llama_server",
            is_cloud=False,
            cache_n=cache_n,
            prompt_n=prompt_n,
            cache_n_known=True,
            prompt_n_known=True,
            prompt_tokens=prompt_tokens,
            cached_tokens=None,
            updated_at=now,
        ),
        "ttft_ms": ttft_ms,
        "decode_ms": decode_ms,
        "total_ms": decode_ms + ttft_ms,
        "tokens_per_second": completion_tokens / (decode_ms / 1000.0),
        "is_cloud": False,
        "context_limit": 4096,
        "context_limit_source": "mode_config",
        "runtime_limit_tokens": 4096,
        "reserved_output_tokens": 512,
        "estimated_prompt_tokens": prompt_tokens,
        "system_tokens": 20,
        "history_tokens": max(0, prompt_tokens - 20),
        "started_at": now,
        "finished_at": now,
    }


def _engineer_turn_events():
    return [
        {"type": "turn/start", "data": {"turn": 1}},
        {
            "type": "assistant/live-chunk",
            "data": {
                "step": 1,
                "chunk": {
                    "type": "reasoning-delta",
                    "index": 0,
                    "text": "plan",
                },
            },
        },
        {
            "type": "tool/call",
            "time": 1000,
            "data": {
                "callId": "call-1",
                "name": "read",
                "arguments": '{"file_path": "x.txt"}',
                "step": 1,
            },
        },
        {
            "type": "tool/result",
            "time": 1250,
            "data": {
                "message": {
                    "role": "tool",
                    "toolCallId": "call-1",
                    "content": [{"type": "text", "text": "body"}],
                    "isError": False,
                },
                "step": 1,
            },
        },
        {
            "type": "assistant/live-chunk",
            "data": {
                "step": 2,
                "chunk": {"type": "text-delta", "index": 0, "text": "Готово"},
            },
        },
        {
            "type": "turn/end",
            "data": {
                "turn": 1,
                "reason": {"kind": "completed"},
                "usage": {},
            },
        },
    ]


def _make_telemetry_runtime(
    tmp_path,
    monkeypatch,
    *,
    session_id,
    calls,
    events,
    fail_on_prompt=False,
):
    from services.session_manager import SessionManager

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
            "context_length": 4096,
            "context_source": "mode_config",
        },
    )
    monkeypatch.setattr(
        SessionManager,
        "record_turn_metrics",
        staticmethod(lambda turn: None),
    )
    client = _FakeTelemetryLmClient()
    runtime = DshAgentRuntime(
        client,
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh_home",
        dsh_install_dir=tmp_path / "dsh",
        dsh_node_executable="node",
        session={
            "id": session_id,
            "mode": "assistant",
            "type": "engineering",
            "model_id": "fake-engineer.gguf",
        },
        neonroute_session_id=session_id,
    )
    runtime._initialized = True

    def _fake_request(method, params=None, *, timeout=120.0):
        if method == "session/prompt":
            for metric in calls:
                runtime._on_gateway_call_metrics(metric)
            with runtime._event_log_lock:
                for event in events:
                    runtime._event_log.append(
                        {"sessionId": "dsh-session-uuid", "event": event}
                    )
            if fail_on_prompt:
                raise RuntimeError("simulated prompt failure")
        return {}

    monkeypatch.setattr(runtime, "request", _fake_request)
    return runtime, client


def test_runtime_aggregates_llm_calls_into_one_turn_and_updates_store(
    tmp_path,
    monkeypatch,
):
    from services.service_state import ServiceStateStore
    from services.telemetry_store import TelemetryStore

    calls = [
        _agent_call_metrics(
            prompt_tokens=100,
            completion_tokens=10,
            decode_ms=100.0,
            ttft_ms=50.0,
            cache_n=0,
            prompt_n=100,
        ),
        _agent_call_metrics(
            prompt_tokens=200,
            completion_tokens=20,
            decode_ms=200.0,
            ttft_ms=80.0,
            cache_n=150,
            prompt_n=50,
        ),
    ]
    runtime, client = _make_telemetry_runtime(
        tmp_path,
        monkeypatch,
        session_id="neon-session",
        calls=calls,
        events=_engineer_turn_events(),
    )
    store = TelemetryStore(ServiceStateStore())
    store.bind_session(
        {
            "id": "neon-session",
            "mode": "assistant",
            "type": "engineering",
            "model_id": "fake-engineer.gguf",
        }
    )
    client.generation_telemetry.connect(store.record_turn_metrics)

    events = runtime.prompt("dsh-session-uuid", "do the work", timeout=1.0)

    assert events
    snapshot = store.snapshot()
    assert snapshot.session_id == "neon-session"
    assert snapshot.session.turns == 1
    assert snapshot.session.total_prompt_tokens == 300
    assert snapshot.session.total_completion_tokens == 30
    assert snapshot.session.total_steps == 2
    assert snapshot.session.total_tool_ms == pytest.approx(250.0)
    turn = snapshot.session.last_turn
    assert turn is not None
    assert turn.session_id == "neon-session"
    assert turn.purpose == "engineer"
    assert turn.is_service is False
    assert turn.prompt_tokens == 300
    assert turn.completion_tokens == 30
    assert turn.decode_ms == pytest.approx(300.0)
    assert turn.ttft_ms == pytest.approx(50.0)
    assert turn.tokens_per_second == pytest.approx(100.0)
    assert turn.usage_source == "server_usage"
    assert turn.cache is not None
    assert turn.cache.session_id == "neon-session"
    assert turn.cache.source == "server_usage"
    assert turn.cache.hit_rate == pytest.approx(0.75)
    assert snapshot.cache is not None
    assert snapshot.cache.hit_rate == pytest.approx(0.75)
    assert turn.context is not None
    assert turn.context.session_id == "neon-session"
    assert turn.context.limit_tokens == 4096
    assert turn.context.limit_source == "mode_config"
    assert turn.context.used_tokens == 200
    assert turn.context.source == "server_usage"
    assert snapshot.context is not None
    assert snapshot.context.used_tokens == 200
    assert turn.steps == 2
    assert turn.tool_calls == 1
    assert turn.tool_duration_ms == pytest.approx(250.0)


def test_runtime_turn_metrics_use_neonroute_session_id_not_dsh_uuid(
    tmp_path,
    monkeypatch,
):
    runtime, client = _make_telemetry_runtime(
        tmp_path,
        monkeypatch,
        session_id="neon-session",
        calls=[
            _agent_call_metrics(
                prompt_tokens=50,
                completion_tokens=5,
                decode_ms=50.0,
                ttft_ms=20.0,
                cache_n=30,
                prompt_n=20,
            )
        ],
        events=_engineer_turn_events(),
    )
    emitted = []
    client.generation_telemetry.connect(emitted.append)

    runtime.prompt("dsh-session-uuid", "do the work", timeout=1.0)

    assert len(emitted) == 1
    turn = emitted[0]
    assert turn.session_id == "neon-session"
    assert turn.session_id != "dsh-session-uuid"
    assert turn.context is not None
    assert turn.context.session_id == "neon-session"
    assert turn.cache is not None
    assert turn.cache.session_id == "neon-session"


def test_runtime_emits_metrics_when_prompt_fails_after_model_call(
    tmp_path,
    monkeypatch,
):
    runtime, client = _make_telemetry_runtime(
        tmp_path,
        monkeypatch,
        session_id="neon-session",
        calls=[
            _agent_call_metrics(
                prompt_tokens=40,
                completion_tokens=4,
                decode_ms=40.0,
                ttft_ms=10.0,
                cache_n=0,
                prompt_n=40,
            )
        ],
        events=_engineer_turn_events(),
        fail_on_prompt=True,
    )
    emitted = []
    client.generation_telemetry.connect(emitted.append)

    with pytest.raises(RuntimeError, match="simulated prompt failure"):
        runtime.prompt("dsh-session-uuid", "do the work", timeout=1.0)

    assert len(emitted) == 1
    assert emitted[0].session_id == "neon-session"
    assert emitted[0].is_service is False

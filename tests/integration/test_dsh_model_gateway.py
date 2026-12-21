import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from services.dsh_model_gateway import DshModelGateway
from services.lm_studio import LMStudioClient


class _FakeProcessManager:
    def has_headless_server(self) -> bool:
        return True


def _start_sse_upstream(chunks, *, delay: float = 0.0, endless: bool = False):
    state = {
        "payloads": [],
        "aborted": threading.Event(),
        "stop": threading.Event(),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            state["payloads"].append(json.loads(raw_body.decode("utf-8")))

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            index = 0
            try:
                while not state["stop"].is_set():
                    if endless:
                        chunk = {"id": "chunk", "choices": [{"delta": {"content": str(index)}}]}
                    elif index < len(chunks):
                        chunk = chunks[index]
                    else:
                        break
                    self.wfile.write(
                        f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                    )
                    self.wfile.flush()
                    index += 1
                    if delay:
                        time.sleep(delay)

                if not state["stop"].is_set():
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                state["aborted"].set()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, state


def _stop_upstream(server, thread, state):
    state["stop"].set()
    server.shutdown()
    server.server_close()
    thread.join(timeout=2.0)


@pytest.fixture
def lm_client_factory():
    previous_instance = LMStudioClient._instance
    LMStudioClient._instance = None
    created = []

    def _create(base_url: str) -> LMStudioClient:
        client = LMStudioClient(base_url)
        client.process_manager = _FakeProcessManager()
        created.append(client)
        return client

    try:
        yield _create
    finally:
        for client in created:
            try:
                client._persistent_session.close()
            except Exception:
                pass
        LMStudioClient._instance = previous_instance


@pytest.fixture
def dsh_model_config(monkeypatch):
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
    return cfg


def _messages():
    return [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "read file"},
    ]


def _tools():
    return [
        {
            "type": "function",
            "function": {
                "name": "read",
                "description": "read file",
                "parameters": {
                    "type": "object",
                    "properties": {"file_path": {"type": "string"}},
                    "required": ["file_path"],
                },
            },
        }
    ]


def _tool_choice():
    return {"type": "function", "function": {"name": "read"}}


def test_stream_agent_completion_preserves_tools_and_tool_calls(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    chunks = [
        {"id": "c1", "choices": [{"delta": {"reasoning_content": "plan"}}]},
        {
            "id": "c1",
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "read", "arguments": '{"file_path":'},
                            }
                        ]
                    }
                }
            ],
        },
        {
            "id": "c1",
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '"x.py"}'}}
                        ]
                    }
                }
            ],
        },
        {"id": "c1", "choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        {"id": "c1", "choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 4}},
    ]
    server, thread, state = _start_sse_upstream(chunks)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    ensure_calls = []
    monkeypatch.setattr(
        client,
        "ensure_model_loaded",
        lambda **kwargs: ensure_calls.append(kwargs) or True,
    )

    try:
        tools = _tools()
        tool_choice = _tool_choice()
        messages = _messages()
        result = list(
            client.stream_agent_completion(
                messages,
                tools=tools,
                tool_choice=tool_choice,
                context_length=2048,
                gpu_ratio="0.9",
                enable_thinking=True,
            )
        )
    finally:
        _stop_upstream(server, thread, state)

    assert result == chunks
    assert ensure_calls
    assert ensure_calls[0]["preferred_model"] == "fake-engineer.gguf"
    assert ensure_calls[0]["context_length"] == 2048
    assert ensure_calls[0]["gpu_ratio"] == "0.9"

    payload = state["payloads"][0]
    assert payload["messages"] == messages
    assert payload["tools"] == tools
    assert payload["tool_choice"] == tool_choice
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["temperature"] == pytest.approx(0.2)
    assert payload["top_p"] == pytest.approx(0.95)
    assert payload["min_p"] == 0.05
    assert payload["max_tokens"] == 512
    assert payload["id_slot"] == 0
    assert payload["cache_prompt"] is True
    assert payload["chat_template_kwargs"] == {
        "enable_thinking": True,
        "thinking": True,
    }
    assert any(
        chunk.get("choices", [{}])[0].get("delta", {}).get("tool_calls")
        for chunk in result
        if chunk.get("choices")
    )
    assert "<<TOOL:" not in json.dumps(result, ensure_ascii=False)


def test_stream_agent_completion_abort_closes_upstream(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    server, thread, state = _start_sse_upstream([], delay=0.03, endless=True)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    abort_event = threading.Event()
    stream = client.stream_agent_completion(
        _messages(),
        tools=_tools(),
        abort_event=abort_event,
        enable_thinking=False,
    )

    try:
        first = next(stream)
        assert "choices" in first
        abort_event.set()
        with pytest.raises(InterruptedError):
            next(stream)
        assert state["aborted"].wait(timeout=3.0), "upstream не увидел отмену"
    finally:
        stream.close()
        _stop_upstream(server, thread, state)


def test_stream_agent_completion_reports_usage_timings_and_cache_metrics(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    chunks = [
        {"id": "c1", "choices": [{"delta": {"content": "ok"}}]},
        {"id": "c1", "choices": [{"delta": {}, "finish_reason": "stop"}]},
        {
            "id": "c1",
            "choices": [],
            "usage": {"prompt_tokens": 120, "completion_tokens": 8},
            "timings": {"cache_n": 90, "prompt_n": 30},
        },
    ]
    server, thread, state = _start_sse_upstream(chunks, delay=0.005)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    captured = []

    try:
        result = list(
            client.stream_agent_completion(
                _messages(),
                tools=_tools(),
                context_length=2048,
                enable_thinking=False,
                on_call_metrics=captured.append,
            )
        )
    finally:
        _stop_upstream(server, thread, state)

    assert result == chunks
    assert len(captured) == 1
    metrics = captured[0]
    assert metrics["model_id"] == "fake-engineer.gguf"
    assert metrics["backend_kind"] == "llama_server"
    assert metrics["prompt_tokens"] == 120
    assert metrics["completion_tokens"] == 8
    assert metrics["usage_source"] == "server_usage"
    assert metrics["cache_n"] == 90
    assert metrics["prompt_n"] == 30
    assert metrics["cache_state"].source == "server_usage"
    assert metrics["cache_state"].hit_rate == pytest.approx(90 / 120.0)
    assert metrics["context_limit"] == 2048
    assert metrics["ttft_ms"] is not None
    assert metrics["decode_ms"] is not None
    assert metrics["total_ms"] is not None
    assert metrics["decode_ms"] > 0
    assert metrics["tokens_per_second"] == pytest.approx(
        8.0 / (metrics["decode_ms"] / 1000.0)
    )


def test_stream_agent_completion_without_usage_does_not_invent_zeros(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    chunks = [
        {"id": "c1", "choices": [{"delta": {"content": "ok"}}]},
        {"id": "c1", "choices": [{"delta": {}, "finish_reason": "stop"}]},
    ]
    server, thread, state = _start_sse_upstream(chunks)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    captured = []

    try:
        list(
            client.stream_agent_completion(
                _messages(),
                enable_thinking=False,
                on_call_metrics=captured.append,
            )
        )
    finally:
        _stop_upstream(server, thread, state)

    assert len(captured) == 1
    metrics = captured[0]
    assert metrics["prompt_tokens"] is None
    assert metrics["completion_tokens"] is None
    assert metrics["cache_n"] is None
    assert metrics["prompt_n"] is None
    assert metrics["usage_source"] == "none"
    assert metrics["tokens_per_second"] is None
    assert metrics["cache_state"].source == "none"
    assert metrics["cache_state"].hit_rate is None
    assert metrics["estimated_prompt_tokens"] is not None
    assert metrics["ttft_ms"] is not None


def test_gateway_forwards_upstream_call_metrics(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    chunks = [
        {"id": "c1", "choices": [{"delta": {"content": "ok"}}]},
        {"id": "c1", "choices": [{"delta": {}, "finish_reason": "stop"}]},
        {
            "id": "c1",
            "choices": [],
            "usage": {"prompt_tokens": 33, "completion_tokens": 7},
            "timings": {"cache_n": 20, "prompt_n": 13},
        },
    ]
    server, thread, state = _start_sse_upstream(chunks)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    captured = []
    gateway = DshModelGateway(
        client,
        prepare_task=lambda: None,
        on_call_metrics=captured.append,
    )

    try:
        base_url = gateway.start()
        response = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {gateway.token}"},
            json={"messages": _messages(), "stream": True},
            timeout=10.0,
        )
        response.close()
        assert gateway.wait_for_idle(timeout=5.0)
    finally:
        gateway.stop()
        _stop_upstream(server, thread, state)

    assert len(captured) == 1
    assert captured[0]["prompt_tokens"] == 33
    assert captured[0]["completion_tokens"] == 7
    assert captured[0]["cache_state"].source == "server_usage"


def test_gateway_delta_callback_receives_text_and_reasoning_in_order(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    chunks = [
        {"id": "c1", "choices": [{"delta": {"reasoning_content": "План "}}]},
        {"id": "c1", "choices": [{"delta": {"reasoning": "готов"}}]},
        {"id": "c1", "choices": [{"delta": {"content": "Привет"}}]},
        {"id": "c1", "choices": [{"delta": {"content": ", мир"}}]},
        {
            "id": "c1",
            "choices": [{"delta": {"tool_calls": [{"index": 0, "id": "t1"}]}}],
        },
        {"id": "c1", "choices": [{"delta": {}, "finish_reason": "stop"}]},
    ]
    server, thread, state = _start_sse_upstream(chunks)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    received = []
    gateway = DshModelGateway(
        client,
        prepare_task=lambda: None,
        delta_callback=lambda chunk_type, text: received.append((chunk_type, text)),
    )
    try:
        base_url = gateway.start()
        response = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {gateway.token}"},
            json={"messages": _messages(), "stream": True},
            timeout=10.0,
        )
        response.close()
        assert gateway.wait_for_idle(timeout=5.0)
    finally:
        gateway.stop()
        _stop_upstream(server, thread, state)

    assert received == [
        ("reasoning-delta", "План "),
        ("reasoning-delta", "готов"),
        ("text-delta", "Привет"),
        ("text-delta", ", мир"),
    ]


def test_gateway_requires_token_streams_tools_and_ignores_generation_fields(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    chunks = [
        {
            "id": "c1",
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "read", "arguments": "{}"},
                            }
                        ]
                    }
                }
            ],
        },
        {"id": "c1", "choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    server, thread, state = _start_sse_upstream(chunks)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    gateway = DshModelGateway(client, prepare_task=lambda: None)

    try:
        base_url = gateway.start()
        request_body = {
            "model": "dsht-local",
            "messages": _messages(),
            "tools": _tools(),
            "tool_choice": _tool_choice(),
            "parallel_tool_calls": False,
            "stream": True,
            "temperature": 1.7,
            "top_p": 0.1,
            "max_tokens": 999999,
            "reasoning_effort": "high",
        }
        url = f"{base_url}/chat/completions"

        unauthorized = requests.post(url, json=request_body, timeout=5.0)
        assert unauthorized.status_code == 401

        response = requests.post(
            url,
            headers={"Authorization": f"Bearer {gateway.token}"},
            json=request_body,
            stream=True,
            timeout=10.0,
        )
        try:
            assert response.status_code == 200
            lines = [
                line
                for line in response.iter_lines(decode_unicode=True)
                if line and line.startswith("data:")
            ]
        finally:
            response.close()

        data_payloads = [line[5:].strip() for line in lines]
        assert data_payloads[-1] == "[DONE]"
        parsed = [json.loads(item) for item in data_payloads[:-1]]
        assert parsed == chunks

        payload = state["payloads"][0]
        assert payload["messages"] == request_body["messages"]
        assert payload["tools"] == request_body["tools"]
        assert payload["tool_choice"] == request_body["tool_choice"]
        assert payload["parallel_tool_calls"] is False
        assert payload["temperature"] == pytest.approx(0.2)
        assert payload["top_p"] == pytest.approx(0.95)
        assert payload["max_tokens"] == 512
        assert "reasoning_effort" not in payload
        assert payload["id_slot"] == 0
    finally:
        gateway.stop()
        _stop_upstream(server, thread, state)


def test_gateway_applies_neonroute_session_generation_options(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    """Модель, thinking и sampling берутся из сессии NeonRoute, а не из DSH."""
    chunks = [{"id": "c1", "choices": [{"delta": {"content": "ok"}}]}]
    server, thread, state = _start_sse_upstream(chunks)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    ensure_calls = []
    monkeypatch.setattr(
        client,
        "ensure_model_loaded",
        lambda **kwargs: ensure_calls.append(kwargs) or True,
    )
    prepare_calls = []
    gateway = DshModelGateway(
        client,
        prepare_task=lambda: prepare_calls.append(True),
        model="session-engineer.gguf",
        enable_thinking=False,
        sampling_params={
            "temperature": 0.31,
            "top_p": 0.77,
            "min_p": 0.02,
            "max_tokens": 777,
            "repeat_penalty": 1.03,
            "dry_multiplier": 0.0,
            "xtc_probability": 0.0,
        },
    )

    try:
        base_url = gateway.start()
        response = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {gateway.token}"},
            json={
                "model": "dsht-local",
                "messages": _messages(),
                "stream": True,
                "temperature": 1.9,
                "max_tokens": 999999,
                "reasoning_effort": "high",
            },
            timeout=10.0,
        )
        assert response.status_code == 200
        response.close()
    finally:
        gateway.stop()
        _stop_upstream(server, thread, state)

    assert ensure_calls
    assert ensure_calls[0]["preferred_model"] == "session-engineer.gguf"
    assert ensure_calls[0]["is_engineer"] is True
    assert prepare_calls == [True]
    payload = state["payloads"][0]
    assert payload["model"] == "session-engineer.gguf"
    assert payload["temperature"] == pytest.approx(0.31)
    assert payload["top_p"] == pytest.approx(0.77)
    assert payload["max_tokens"] == 777
    assert payload["chat_template_kwargs"] == {
        "enable_thinking": False,
        "thinking": False,
    }
    assert "reasoning_effort" not in payload


def test_gateway_client_disconnect_cancels_upstream(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    server, thread, state = _start_sse_upstream([], delay=0.05, endless=True)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    gateway = DshModelGateway(client, prepare_task=lambda: None)

    try:
        base_url = gateway.start()
        response = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {gateway.token}"},
            json={
                "messages": _messages(),
                "stream": True,
            },
            stream=True,
            timeout=10.0,
        )
        try:
            first = next(response.iter_lines(decode_unicode=True))
            assert first is not None
        finally:
            response.close()

        assert state["aborted"].wait(timeout=3.0), "gateway не отменил upstream при обрыве"
    finally:
        gateway.stop()
        _stop_upstream(server, thread, state)


def test_gateway_stop_cancels_active_upstream(
    lm_client_factory,
    dsh_model_config,
    monkeypatch,
):
    server, thread, state = _start_sse_upstream([], delay=0.05, endless=True)
    client = lm_client_factory(f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setattr(client, "ensure_model_loaded", lambda **kwargs: True)
    gateway = DshModelGateway(client, prepare_task=lambda: None)

    try:
        base_url = gateway.start()
        response = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {gateway.token}"},
            json={
                "messages": _messages(),
                "stream": True,
            },
            stream=True,
            timeout=10.0,
        )
        try:
            first = next(response.iter_lines(decode_unicode=True))
            assert first is not None
            gateway.stop()
            assert state["aborted"].wait(timeout=3.0), "gateway stop не отменил upstream"
        finally:
            response.close()
    finally:
        gateway.stop()
        _stop_upstream(server, thread, state)

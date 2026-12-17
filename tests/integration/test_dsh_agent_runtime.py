import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from services.dsh_agent_runtime import DshAgentRuntime
from services.lm_studio import LMStudioClient


class _FakeProcessManager:
    def has_headless_server(self) -> bool:
        return True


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


@pytest.mark.skipif(
    not (os.environ.get("DSH_INSTALL_DIR") and os.environ.get("DSH_NODE_EXECUTABLE")),
    reason="DSH runtime 0.3.0-rc.2 не установлен в окружении",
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

"""Hard-gate tests: disabling web_search removes the tool and blocks execution."""

from __future__ import annotations

import copy
import json

from services.assistant_flow import (
    _execute_assistant_tool_call,
    run_assistant_tool_loop,
)
from services.lm_studio import ChatCompletionResult, ToolCallDTO


class _FakeClient:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def chat_completion(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if not self.results:
            raise AssertionError("Unexpected extra model call")
        return self.results.pop(0)


def _final(content: str = "Готово") -> ChatCompletionResult:
    return ChatCompletionResult(
        content=content,
        tool_calls=[],
        finish_reason="stop",
    )


def _tool_call(name: str = "web_search", arguments: str = '{"query":"night raid cast"}') -> ToolCallDTO:
    return ToolCallDTO(id="call_1", name=name, arguments=arguments, index=0)


def _sent_tool_names(call: dict) -> list[str]:
    return [
        str((schema.get("function") or {}).get("name") or "")
        for schema in (call.get("tools") or [])
    ]


def test_tool_loop_excludes_web_search_schema_when_disabled(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_ENABLED", "false")
    fake = _FakeClient([_final()])

    answer = run_assistant_tool_loop(
        fake,
        [{"role": "user", "content": "Найди состав Ночного рейда"}],
        {},
    )

    assert answer == "Готово"
    assert fake.calls
    names = _sent_tool_names(fake.calls[0])
    assert "web_search" not in names
    assert "fetch_webpage" in names


def test_tool_loop_keeps_web_search_schema_when_enabled(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_ENABLED", "true")
    fake = _FakeClient([_final()])

    run_assistant_tool_loop(
        fake,
        [{"role": "user", "content": "Найди состав Ночного рейда"}],
        {},
    )

    assert "web_search" in _sent_tool_names(fake.calls[0])


def test_tool_execution_gate_blocks_web_search_without_network(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_ENABLED", "false")

    import services.web_search as web_search_module

    def fail_network(*args, **kwargs):
        raise AssertionError("network access must not happen while disabled")

    monkeypatch.setattr(web_search_module.requests, "get", fail_network)
    monkeypatch.setattr(web_search_module.requests, "post", fail_network)

    raw = _execute_assistant_tool_call(
        "web_search",
        '{"query":"night raid cast"}',
        {},
        {},
    )
    payload = json.loads(raw)

    assert payload["status"] == "disabled"
    assert payload["error"] == "WEB_SEARCH_DISABLED"
    assert payload["results"] == []
    assert payload["fetch_candidates"] == []
    assert payload["needs_fetch"] is False


def test_tool_loop_execution_gate_blocks_model_initiated_search_without_request(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_ENABLED", "false")

    import services.web_search as web_search_module

    def fail_network(*args, **kwargs):
        raise AssertionError("network access must not happen while disabled")

    monkeypatch.setattr(web_search_module.requests, "get", fail_network)
    monkeypatch.setattr(web_search_module.requests, "post", fail_network)

    first = ChatCompletionResult(
        content="",
        tool_calls=[_tool_call("web_search", '{"query":"night raid cast"}')],
        finish_reason="tool_calls",
    )
    fake = _FakeClient([first, _final("Поиск выключен.")])

    answer = run_assistant_tool_loop(
        fake,
        [{"role": "user", "content": "Ночной рейд состав"}],
        {},
    )

    assert answer == "Поиск выключен."
    # The schema never advertised web_search while disabled.
    assert "web_search" not in _sent_tool_names(fake.calls[0])
    # The tool message returned to the model is the disabled guard, not results.
    second_call_messages = fake.calls[1]["messages"]
    tool_messages = [m for m in second_call_messages if m.get("role") == "tool"]
    assert tool_messages
    payload = json.loads(tool_messages[-1]["content"])
    assert payload["status"] == "disabled"
    assert payload["error"] == "WEB_SEARCH_DISABLED"

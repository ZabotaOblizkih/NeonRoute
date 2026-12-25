"""Bounded Assistant tool loop and set_reminder contract tests."""

import copy
import threading

import pytest

from services.assistant_flow import (
    _build_tool_degradation_source,
    run_assistant_inference_deferred,
)
from services.lm_studio import ChatCompletionResult, ToolCallDTO
from services.tool_engine import ToolEngine, ToolResult
from services.tool_specs import (
    build_tool_schemas,
    parse_set_reminder_arguments,
    render_tools_prompt,
)


class _FakeClient:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def chat_completion(self, **kwargs):
        snapshot = dict(kwargs)
        snapshot.pop("abort_event", None)
        self.calls.append(copy.deepcopy(snapshot))
        if not self.results:
            raise AssertionError("Unexpected model call")
        return self.results.pop(0)


class _Controller:
    _pending_assistant_tool_trace = None
    _pending_assistant_tool_degradation = None


def _tool_call(tool_id="call_1", name="set_reminder", arguments='{"text":"tea","time":"+5m"}'):
    return ToolCallDTO(id=tool_id, name=name, arguments=arguments, index=0)


def _result(content="", tools=None, finish_reason=None):
    tool_list = list(tools or [])
    if finish_reason is None:
        finish_reason = "tool_calls" if tool_list else "stop"
    return ChatCompletionResult(
        content=content,
        tool_calls=tool_list,
        finish_reason=finish_reason,
    )


def _tool_result(output="Напоминание #7 установлено на 2026-12-20 10:00:00."):
    return ToolResult(tool_name="set_reminder", success=True, output=output)


def test_assistant_tool_schemas_are_limited_to_allowlist():
    schemas = build_tool_schemas(mode="assistant")

    assert [schema["function"]["name"] for schema in schemas] == [
        "set_reminder",
        "inspect_pc",
        "web_search",
        "get_weather",
        "search_in_files",
        "manage_reminders",
        "fetch_webpage",
    ]
    parameters = schemas[0]["function"]["parameters"]
    assert parameters["required"] == ["text", "time"]
    assert parameters["additionalProperties"] is False
    prompt_block = render_tools_prompt("assistant")
    assert "inspect_pc" not in prompt_block
    assert "web_search" not in prompt_block
    assert "get_weather" not in prompt_block
    assert "search_in_files" not in prompt_block
    assert "manage_reminders" not in prompt_block
    assert "fetch_webpage" not in prompt_block


def test_parse_set_reminder_arguments_handles_valid_and_broken_json():
    parsed, error = parse_set_reminder_arguments('{"text":" tea ","time":"+5m"}')
    assert error is None
    assert parsed == {"text": "tea", "time": "+5m"}

    parsed, error = parse_set_reminder_arguments("{broken")
    assert parsed is None
    assert error == "invalid JSON"

    parsed, error = parse_set_reminder_arguments('{"text":"tea"}')
    assert parsed is None
    assert error == "time must be a non-empty string"


def test_tools_disabled_keeps_single_call_path():
    fake = _FakeClient(["обычный ответ"])

    answer = run_assistant_inference_deferred(
        messages=[{"role": "user", "content": "Привет"}],
        lm_client=fake,
        assistant_tools_enabled=False,
        stream=False,
    )

    assert answer == "обычный ответ"
    assert len(fake.calls) == 1
    assert "tools" not in fake.calls[0]
    assert "return_tool_dto" not in fake.calls[0]


def test_structured_output_bypasses_tool_loop_and_never_sends_tools():
    fake = _FakeClient(['{"reply_ru":"Рисую кадр."}'])
    controller = _Controller()

    answer = run_assistant_inference_deferred(
        messages=[{"role": "user", "content": "Нарисуй кинокадр"}],
        lm_client=fake,
        controller=controller,
        assistant_tools_enabled=True,
        max_tool_steps=2,
        stream=False,
        response_format={"type": "json_object"},
    )

    assert answer == '{"reply_ru":"Рисую кадр."}'
    assert len(fake.calls) == 1
    assert fake.calls[0]["response_format"] == {"type": "json_object"}
    assert "tools" not in fake.calls[0]
    assert "tool_choice" not in fake.calls[0]
    assert "return_tool_dto" not in fake.calls[0]
    assert controller._pending_assistant_tool_trace is None
    assert controller._pending_assistant_tool_degradation is None


def test_tool_fallback_publishes_degraded_marker_for_controller():
    fake = _FakeClient(
        [
            ChatCompletionResult(
                content="Ответ без поиска.",
                degraded_no_tools=True,
                fallback_reason="HTTP 400: tools/parameters are not supported by server",
            )
        ]
    )
    controller = _Controller()

    answer = run_assistant_inference_deferred(
        messages=[{"role": "user", "content": "Найди факт"}],
        lm_client=fake,
        controller=controller,
        assistant_tools_enabled=True,
        stream=False,
    )

    assert answer == "Ответ без поиска."
    assert controller._pending_assistant_tool_degradation == {
        "degraded_no_tools": True,
        "reason": "HTTP 400: tools/parameters are not supported by server",
    }


def test_degraded_source_is_safe_and_uses_no_emoji():
    source = _build_tool_degradation_source(
        {
            "degraded_no_tools": True,
            "reason": r"HTTP 400: invalid tools; C:\Users\Alice\secret hf_abcdefghijklmnop",
        }
    )

    assert source is not None
    assert source["kind"] == "tool_status"
    assert source["label"] == "Ответ без инструментов"
    assert "Alice" not in source["snippet"]
    assert "hf_abcdefghijklmnop" not in source["snippet"]
    assert not any(ch in source["label"] for ch in ("🛠", "⚠", "🧠", "🎨"))


def test_loop_executes_set_reminder_and_returns_final_answer(monkeypatch):
    fake = _FakeClient(
        [
            _result(
                content="",
                tools=[_tool_call()],
                finish_reason="tool_calls",
            ),
            _result(content="Напоминание установлено."),
        ]
    )
    executed = []

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        executed.append((call.name, dict(call.params), mode))
        return _tool_result()

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))
    controller = _Controller()

    answer = run_assistant_inference_deferred(
        messages=[{"role": "user", "content": "Напомни про чай"}],
        lm_client=fake,
        controller=controller,
        assistant_tools_enabled=True,
        max_tool_steps=2,
        stream=False,
    )

    assert answer == "Напоминание установлено."
    assert len(fake.calls) == 2
    assert fake.calls[0]["tools"][0]["function"]["name"] == "set_reminder"
    assert fake.calls[0]["return_tool_dto"] is True
    assert fake.calls[1]["messages"][1]["role"] == "assistant"
    assert fake.calls[1]["messages"][1]["tool_calls"][0]["id"] == "call_1"
    assert fake.calls[1]["messages"][2] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "name": "set_reminder",
        "content": fake.calls[1]["messages"][2]["content"],
    }
    assert fake.calls[1]["messages"][2]["content"].startswith("scheduled:")
    assert executed == [
        ("set_reminder", {"text": "tea", "time": "+5m"}, "assistant")
    ]
    assert [message["role"] for message in controller._pending_assistant_tool_trace] == [
        "assistant",
        "tool",
    ]


def test_max_tool_steps_forces_final_without_tools(monkeypatch, caplog):
    fake = _FakeClient(
        [
            _result(tools=[_tool_call("call_1", arguments='{"text":"one","time":"+5m"}')]),
            _result(tools=[_tool_call("call_2", arguments='{"text":"two","time":"+6m"}')]),
            _result(content="Финальный ответ."),
        ]
    )
    executed = []

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        executed.append(call.params["text"])
        return _tool_result()

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))
    controller = _Controller()

    with caplog.at_level("WARNING", logger="NeonRoute.AssistantFlow"):
        answer = run_assistant_inference_deferred(
            messages=[{"role": "user", "content": "two reminders"}],
            lm_client=fake,
            controller=controller,
            assistant_tools_enabled=True,
            max_tool_steps=2,
            stream=False,
        )

    assert answer == "Финальный ответ."
    assert len(fake.calls) == 3
    assert "tools" not in fake.calls[2]
    assert "tool_choice" not in fake.calls[2]
    assert executed == ["one", "two"]
    assert "Лимит шагов исчерпан" in caplog.text


def test_duplicate_set_reminder_on_second_step_is_already_scheduled(monkeypatch):
    duplicate_args = '{"text":"tea","time":"+5m"}'
    fake = _FakeClient(
        [
            _result(tools=[_tool_call("call_1", arguments=duplicate_args)]),
            _result(tools=[_tool_call("call_2", arguments=duplicate_args)]),
            _result(content="Готово."),
        ]
    )
    executed = []

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        executed.append(call.params)
        return _tool_result()

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))
    controller = _Controller()

    answer = run_assistant_inference_deferred(
        messages=[{"role": "user", "content": "Напомни про чай"}],
        lm_client=fake,
        controller=controller,
        assistant_tools_enabled=True,
        max_tool_steps=3,
        stream=False,
    )

    assert answer == "Готово."
    assert executed == [{"text": "tea", "time": "+5m"}]
    tool_messages = [
        message
        for message in controller._pending_assistant_tool_trace
        if message.get("role") == "tool"
    ]
    assert len(tool_messages) == 2
    assert tool_messages[1]["content"].startswith("already_scheduled:")


def test_broken_tool_arguments_return_invalid_args_without_execution(monkeypatch):
    fake = _FakeClient(
        [
            _result(tools=[_tool_call(arguments="{broken")]),
            _result(content="Не получилось, но я рядом."),
        ]
    )
    executed = []

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        executed.append(call)
        return _tool_result()

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))
    controller = _Controller()

    answer = run_assistant_inference_deferred(
        messages=[{"role": "user", "content": "Напомни"}],
        lm_client=fake,
        controller=controller,
        assistant_tools_enabled=True,
        max_tool_steps=2,
        stream=False,
    )

    assert answer == "Не получилось, но я рядом."
    assert executed == []
    assert controller._pending_assistant_tool_trace[1]["content"].startswith(
        "INVALID_ARGS:"
    )


def test_duplicate_web_search_query_is_cached_within_turn(monkeypatch, caplog):
    args = '{"query":"secret-query","scope":"web"}'
    fake = _FakeClient(
        [
            _result(tools=[_tool_call("call_1", name="web_search", arguments=args)]),
            _result(tools=[_tool_call("call_2", name="web_search", arguments=args)]),
            _result(content="Готово."),
        ]
    )
    search_calls = []

    def fake_search(query, scope="web", *, timeout=None, max_results=None, abort_event=None):
        search_calls.append((query, scope))
        return {
            "status": "ok",
            "query": query,
            "scope": scope,
            "results": [{"title": "T", "url": "https://example.com", "snippet": "S"}],
            "truncated": False,
        }

    monkeypatch.setattr("services.web_search.search_web", fake_search)
    controller = _Controller()

    with caplog.at_level("INFO", logger="NeonRoute.ToolAudit"):
        answer = run_assistant_inference_deferred(
            messages=[{"role": "user", "content": "search"}],
            lm_client=fake,
            controller=controller,
            assistant_tools_enabled=True,
            max_tool_steps=3,
            stream=False,
        )

    assert answer == "Готово."
    assert search_calls == [("secret-query", "web")]
    tool_messages = [
        message
        for message in controller._pending_assistant_tool_trace
        if message.get("role") == "tool"
    ]
    assert len(tool_messages) == 2
    assert tool_messages[0]["content"] == tool_messages[1]["content"]
    assert '"status": "ok"' in tool_messages[0]["content"]
    assert "secret-query" not in caplog.text


def test_abort_stops_loop_before_repeat_request(monkeypatch):
    abort_event = threading.Event()
    fake = _FakeClient(
        [
            _result(tools=[_tool_call()]),
            _result(content="must not be requested"),
        ]
    )

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        abort_event.set()
        return _tool_result()

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))

    with pytest.raises(InterruptedError):
        run_assistant_inference_deferred(
            messages=[{"role": "user", "content": "Напомни"}],
            lm_client=fake,
            assistant_tools_enabled=True,
            max_tool_steps=2,
            abort_event=abort_event,
            stream=False,
        )

    assert len(fake.calls) == 1


def test_stale_client_aborted_does_not_abort_new_task_before_first_call(caplog):
    class _StickyAbortClient(_FakeClient):
        def __init__(self, results):
            super().__init__(results)
            self._is_aborted = True

        def _is_call_aborted(self, abort_event=None):
            return bool(self._is_aborted or (abort_event is not None and abort_event.is_set()))

        def chat_completion(self, **kwargs):
            # Mirrors LMStudioClient.chat_completion resetting _is_aborted on entry.
            self._is_aborted = False
            return super().chat_completion(**kwargs)

    fake = _StickyAbortClient([_result(content="Ответ после отмены.")])
    fresh_abort_event = threading.Event()

    with caplog.at_level("INFO", logger="NeonRoute.AssistantFlow"):
        answer = run_assistant_inference_deferred(
            messages=[{"role": "user", "content": "SECRET_PROMPT_TEXT"}],
            lm_client=fake,
            assistant_tools_enabled=True,
            max_tool_steps=2,
            abort_event=fresh_abort_event,
            task_id="task-retry-1",
            stream=False,
        )

    assert answer == "Ответ после отмены."
    assert len(fake.calls) == 1
    assert fake._is_aborted is False
    assert "Ignoring stale client._is_aborted before first call" in caplog.text
    assert "abort_event_set=False" in caplog.text
    assert "task_id=task-retry-1" in caplog.text
    assert "caller=run_assistant_inference_deferred" in caplog.text
    assert "tools=7" in caplog.text
    assert "est_tokens=" in caplog.text
    assert "messages_count=1" in caplog.text
    assert "SECRET_PROMPT_TEXT" not in caplog.text


def test_preset_abort_event_aborts_before_first_call_with_diagnostics(caplog):
    fake = _FakeClient([_result(content="must not be requested")])
    abort_event = threading.Event()
    abort_event.set()

    with caplog.at_level("WARNING", logger="NeonRoute.AssistantFlow"):
        with pytest.raises(InterruptedError, match="LLM call aborted \\(assistant-tools\\)"):
            run_assistant_inference_deferred(
                messages=[{"role": "user", "content": "SECRET_PROMPT_TEXT"}],
                lm_client=fake,
                assistant_tools_enabled=True,
                max_tool_steps=2,
                abort_event=abort_event,
                task_id="task-aborted-1",
                stream=False,
            )

    assert fake.calls == []
    assert "Aborting tool loop" in caplog.text
    assert "abort_event_set=True" in caplog.text
    assert "task_id=task-aborted-1" in caplog.text
    assert "caller=run_assistant_inference_deferred" in caplog.text
    assert "tools=7" in caplog.text
    assert "est_tokens=" in caplog.text
    assert "messages_count=1" in caplog.text
    assert "SECRET_PROMPT_TEXT" not in caplog.text


def test_tool_audit_logs_safe_error_code_for_inspect_pc(monkeypatch, caplog):
    import json

    fake = _FakeClient(
        [
            _result(
                tools=[
                    _tool_call(
                        "call_1",
                        name="inspect_pc",
                        arguments='{"scope":"docs","path":"secret.docx"}',
                    ),
                    _tool_call(
                        "call_2",
                        name="inspect_pc",
                        arguments='{"scope":"docs","path":"secret.docx"}',
                    ),
                ]
            ),
            _result(content="Не удалось прочитать файл."),
        ]
    )
    executed = []

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        executed.append(call.name)
        return ToolResult(
            tool_name="inspect_pc",
            success=False,
            output=json.dumps(
                {
                    "status": "error",
                    "error": "INVALID_PATH",
                    "message": r"C:\Users\Secret\Documents\secret.docx",
                    "truncated": False,
                },
                ensure_ascii=False,
            ),
        )

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))

    with caplog.at_level("INFO", logger="NeonRoute.ToolAudit"):
        answer = run_assistant_inference_deferred(
            messages=[{"role": "user", "content": "Проверь файл"}],
            lm_client=fake,
            assistant_tools_enabled=True,
            max_tool_steps=2,
            stream=False,
        )

    assert answer == "Не удалось прочитать файл."
    assert executed == ["inspect_pc"]
    assert "status=error" in caplog.text
    assert "error=INVALID_PATH" in caplog.text
    assert "status=deduplicated" in caplog.text
    assert r"C:\Users\Secret" not in caplog.text
    assert "secret.docx" not in caplog.text


def test_tool_audit_redacts_unsafe_error_value():
    import json
    from services.assistant_flow import _tool_result_meta

    raw = json.dumps(
        {"status": "error", "error": r"C:\Users\Secret\token.txt failed", "truncated": False}
    )
    status, truncated, error_code = _tool_result_meta(raw)
    assert status == "error"
    assert truncated is False
    assert error_code == "ERROR_DETAIL_REDACTED"


def test_get_weather_cache_audit_and_hud_source(monkeypatch, caplog):
    import json
    from services.assistant_flow import _build_tool_trace_sources

    fake = _FakeClient(
        [
            _result(
                tools=[
                    _tool_call("call_1", name="get_weather", arguments='{"location":"Москва"}'),
                    _tool_call("call_2", name="get_weather", arguments='{"location":"москва","units":"metric","days":1}'),
                ]
            ),
            _result(content="В Москве +1°C, пасмурно."),
        ]
    )
    executed = []

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        executed.append((call.name, dict(call.params)))
        return ToolResult(
            tool_name="get_weather",
            success=True,
            output=json.dumps(
                {
                    "status": "ok",
                    "location": "Москва",
                    "current": {"temperature": 1, "condition": "пасмурно", "temp_unit": "°C"},
                    "truncated": False,
                },
                ensure_ascii=False,
            ),
        )

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))
    controller = _Controller()

    with caplog.at_level("INFO", logger="NeonRoute.ToolAudit"):
        answer = run_assistant_inference_deferred(
            messages=[{"role": "user", "content": "Какая погода в Москве?"}],
            lm_client=fake,
            controller=controller,
            assistant_tools_enabled=True,
            max_tool_steps=2,
            stream=False,
        )

    assert answer == "В Москве +1°C, пасмурно."
    assert executed == [("get_weather", {"location": "Москва", "units": "metric", "days": 1})]
    assert "tool=get_weather status=ok" in caplog.text
    assert "status=deduplicated" in caplog.text

    hud_sources = _build_tool_trace_sources(controller._pending_assistant_tool_trace)
    assert [(s["kind"], s["label"]) for s in hud_sources] == [("weather", "Погода: Москва")]
    assert "1°C, пасмурно" in hud_sources[0]["snippet"]


def test_search_in_files_cache_audit_and_hud_source(monkeypatch, caplog):
    import json
    from services.assistant_flow import _build_tool_trace_sources

    fake = _FakeClient(
        [
            _result(
                tools=[
                    _tool_call("call_1", name="search_in_files", arguments='{"query":"calc","scope":"workspace"}'),
                    _tool_call("call_2", name="search_in_files", arguments='{"query":"CALC","scope":"workspace","max_results":10}'),
                ]
            ),
            _result(content="Нашла совпадения."),
        ]
    )
    executed = []

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        executed.append((call.name, dict(call.params)))
        return ToolResult(
            tool_name="search_in_files",
            success=True,
            output=json.dumps(
                {
                    "status": "ok",
                    "scope": "workspace",
                    "matches": [{"path": "test_calc.py", "line": 1, "snippet": "def calc():"}],
                    "scanned_files": 4,
                    "truncated": False,
                },
                ensure_ascii=False,
            ),
        )

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))
    controller = _Controller()

    with caplog.at_level("INFO", logger="NeonRoute.ToolAudit"):
        answer = run_assistant_inference_deferred(
            messages=[{"role": "user", "content": "Найди calc в workspace"}],
            lm_client=fake,
            controller=controller,
            assistant_tools_enabled=True,
            max_tool_steps=2,
            stream=False,
        )

    assert answer == "Нашла совпадения."
    assert executed == [
        ("search_in_files", {"query": "calc", "scope": "workspace", "path": "", "glob": "", "max_results": 10})
    ]
    assert "tool=search_in_files status=ok" in caplog.text
    assert "status=deduplicated" in caplog.text

    hud_sources = _build_tool_trace_sources(controller._pending_assistant_tool_trace)
    assert [(s["kind"], s["label"]) for s in hud_sources] == [("pc", "Рабочая папка · test_calc.py")]
    assert hud_sources[0]["scope"] == "workspace"
    assert hud_sources[0]["path"] == "test_calc.py"
    assert "Совпадений: 1" in hud_sources[0]["snippet"]


def test_manage_reminders_mutations_are_not_cached_and_audit_error(monkeypatch, caplog):
    import json
    from services.assistant_flow import _build_tool_trace_sources

    fake = _FakeClient(
        [
            _result(
                tools=[
                    _tool_call("call_1", name="manage_reminders", arguments='{"action":"delete","id":5}'),
                    _tool_call("call_2", name="manage_reminders", arguments='{"action":"delete","id":5}'),
                ]
            ),
            _result(content="Готово."),
        ]
    )
    executed = []

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        executed.append((call.name, dict(call.params)))
        if len(executed) == 1:
            return ToolResult(
                tool_name="manage_reminders",
                success=True,
                output=json.dumps({"status": "ok", "action": "delete", "id": 5, "truncated": False}),
            )
        return ToolResult(
            tool_name="manage_reminders",
            success=False,
            output=json.dumps({"status": "error", "error": "NOT_FOUND", "message": "missing", "truncated": False}),
        )

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))
    controller = _Controller()

    with caplog.at_level("INFO", logger="NeonRoute.ToolAudit"):
        answer = run_assistant_inference_deferred(
            messages=[{"role": "user", "content": "Удали напоминание 5"}],
            lm_client=fake,
            controller=controller,
            assistant_tools_enabled=True,
            max_tool_steps=2,
            stream=False,
        )

    assert answer == "Готово."
    assert len(executed) == 2
    assert "tool=manage_reminders status=ok" in caplog.text
    assert "tool=manage_reminders status=error" in caplog.text
    assert "error=NOT_FOUND" in caplog.text

    hud_sources = _build_tool_trace_sources(controller._pending_assistant_tool_trace)
    assert [(s["kind"], s["label"]) for s in hud_sources] == [("reminder", "Напоминание удалено")]


def test_fetch_webpage_cache_audit_and_hud_source(monkeypatch, caplog):
    import json
    from services.assistant_flow import _build_tool_trace_sources

    fake = _FakeClient(
        [
            _result(
                tools=[
                    _tool_call("call_1", name="fetch_webpage", arguments='{"url":"https://example.com/page"}'),
                    _tool_call("call_2", name="fetch_webpage", arguments='{"url":"https://example.com/page","max_chars":3000}'),
                ]
            ),
            _result(content="Краткая сводка страницы."),
        ]
    )
    executed = []

    def fake_execute(call, session_id=None, mode=None, abort_event=None):
        executed.append((call.name, dict(call.params)))
        return ToolResult(
            tool_name="fetch_webpage",
            success=True,
            output=json.dumps(
                {
                    "status": "ok",
                    "url": "https://example.com/page",
                    "title": "Example Page",
                    "content": "Текст статьи",
                    "content_type": "text/html",
                    "truncated": False,
                },
                ensure_ascii=False,
            ),
        )

    monkeypatch.setattr(ToolEngine, "execute_tool_call", staticmethod(fake_execute))
    controller = _Controller()

    with caplog.at_level("INFO", logger="NeonRoute.ToolAudit"):
        answer = run_assistant_inference_deferred(
            messages=[{"role": "user", "content": "Открой страницу"}],
            lm_client=fake,
            controller=controller,
            assistant_tools_enabled=True,
            max_tool_steps=2,
            stream=False,
        )

    assert answer == "Краткая сводка страницы."
    assert executed == [("fetch_webpage", {"url": "https://example.com/page", "max_chars": 3000})]
    assert "tool=fetch_webpage status=ok" in caplog.text
    assert "status=deduplicated" in caplog.text

    hud_sources = _build_tool_trace_sources(controller._pending_assistant_tool_trace)
    assert [(s["kind"], s["label"]) for s in hud_sources] == [("web", "example.com")]
    assert hud_sources[0]["url"] == "https://example.com/page"


def test_append_assistant_tool_trace_updates_chat_history():
    from ui.controllers.chat_flow_controller import ChatFlowControllerMixin

    class _HistoryOwner:
        def __init__(self):
            self.chat_history = [{"role": "user", "content": "Напомни"}]
            self.current_session = {"messages": [], "chat_history": []}

    trace = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "set_reminder", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "name": "set_reminder",
            "content": "INVALID_ARGS: test",
        },
    ]
    owner = _HistoryOwner()

    ChatFlowControllerMixin._append_assistant_tool_trace(owner, trace)

    assert owner.chat_history[-2:] == trace
    assert owner.current_session["chat_history"] == owner.chat_history
    assert owner.current_session["messages"] == []


def test_sync_turn_keeps_tool_trace_before_final_assistant(monkeypatch):
    from services.session_manager import SessionManager
    from ui.controllers.chat_flow_controller import ChatFlowControllerMixin

    class _HistoryOwner:
        def __init__(self):
            self.chat_history = [{"role": "user", "content": "Напомни"}]
            self.current_session = {
                "id": "s1",
                "messages": [
                    {"role": "user", "text": "Напомни", "is_user": True}
                ],
                "chat_history": [],
            }
            self.current_mode = "assistant"

        def get_effective_mode(self):
            return "assistant"

    monkeypatch.setattr(SessionManager, "save_session", staticmethod(lambda *a, **k: None))
    owner = _HistoryOwner()
    trace = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "set_reminder", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "name": "set_reminder",
            "content": "INVALID_ARGS: test",
        },
    ]

    ChatFlowControllerMixin._append_assistant_tool_trace(owner, trace)
    ChatFlowControllerMixin._sync_turn(
        owner,
        role="assistant",
        content="Готово",
        replace_last=True,
    )

    assert [message["role"] for message in owner.chat_history] == [
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert owner.chat_history[-1]["content"] == "Готово"
    assert owner.current_session["chat_history"] == owner.chat_history


def test_sync_turn_persists_degraded_no_tools_metadata(monkeypatch):
    from services.session_manager import SessionManager
    from ui.controllers.chat_flow_controller import ChatFlowControllerMixin

    class _HistoryOwner:
        def __init__(self):
            self.chat_history = [{"role": "user", "content": "Найди факт"}]
            self.current_session = {
                "id": "s1",
                "messages": [{"role": "user", "text": "Найди факт", "is_user": True}],
                "chat_history": [],
            }
            self.current_mode = "assistant"

        def get_effective_mode(self):
            return "assistant"

    monkeypatch.setattr(SessionManager, "save_session", staticmethod(lambda *a, **k: None))
    owner = _HistoryOwner()

    ChatFlowControllerMixin._sync_turn(
        owner,
        role="assistant",
        content="Ответ без поиска",
        replace_last=True,
        knowledge_sources=[
            {
                "kind": "tool_status",
                "filename": "tool_status:degraded_no_tools",
                "label": "Ответ без инструментов",
                "chunk_id": "degraded_no_tools",
                "snippet": "Сервер отклонил вызов инструментов.",
                "score": 0.0,
            }
        ],
        degraded_no_tools=True,
        degraded_reason="HTTP 400: tools/parameters are not supported by server",
    )

    saved = owner.current_session["messages"][-1]
    assert saved["degraded_no_tools"] is True
    assert saved["degraded_reason"].startswith("HTTP 400")
    assert saved["knowledge_sources"][0]["label"] == "Ответ без инструментов"

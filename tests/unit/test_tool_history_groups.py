"""Atomic assistant(tool_calls) + tool groups in history trimming."""

from services.assistant_prompt_builder import AssistantPromptBuilder
from services.context_window_builder import ContextWindowBuilder
from services.context_resolver import (
    CONTEXT_SAFETY_TOKENS,
    MIN_RESPONSE_RESERVE_TOKENS,
)
from services.tool_specs import build_tool_schemas
from services.token_budget_manager import TokenBudgetManager


def _tool_call(call_id="call_1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": "set_reminder", "arguments": '{"text":"tea","time":"+5m"}'},
    }


def _tool_result(call_id="call_1", content="reminder stored"):
    return {
        "role": "tool",
        "content": content,
        "tool_call_id": call_id,
        "name": "set_reminder",
    }


def test_prepare_history_preserves_empty_assistant_and_tool_fields():
    history = [
        {"role": "user", "content": "Remind me"},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call()]},
        _tool_result(),
        {"role": "assistant", "content": "Done"},
    ]

    result = ContextWindowBuilder.prepare_history_for_llm(history, mode="assistant")

    assert result[1] == {
        "role": "assistant",
        "content": "",
        "tool_calls": [_tool_call()],
    }
    assert result[2] == _tool_result()


def test_prepare_history_keeps_plain_messages_unchanged():
    history = [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi"},
    ]

    result = ContextWindowBuilder.prepare_history_for_llm(history, mode="assistant")

    assert result == history
    assert all(set(message) == {"role", "content"} for message in result)


def test_slice_history_does_not_start_with_orphan_tool():
    history = [
        {"role": "user", "content": "zero"},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("call_0")]},
        _tool_result("call_0", "result zero"),
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("call_1")]},
        _tool_result("call_1", "result one"),
    ]

    result = AssistantPromptBuilder.slice_history(history, max_history_messages=4)

    assert [message["role"] for message in result] == ["user", "assistant", "tool"]
    assert result[1]["tool_calls"][0]["id"] == "call_1"
    assert result[2]["tool_call_id"] == "call_1"


def test_token_trim_keeps_last_tool_group_intact(monkeypatch):
    monkeypatch.setattr(
        ContextWindowBuilder,
        "build_system_prompt",
        staticmethod(lambda **kwargs: "SYS"),
    )
    system_tokens = TokenBudgetManager.estimate_message_tokens(
        {"role": "system", "content": "SYS"}
    )
    last_group = [
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("call_last")]},
        _tool_result("call_last", "last result"),
    ]
    group_tokens = sum(
        TokenBudgetManager.estimate_message_tokens(message)
        for message in last_group
    )
    trim_threshold = system_tokens + group_tokens
    history = [
        {"role": "user", "content": "old " * 200},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("call_old")]},
        _tool_result("call_old", "old result " * 200),
        *last_group,
    ]

    messages = ContextWindowBuilder.get_lm_studio_messages(
        history=history,
        mode="assistant",
        is_roleplay=False,
        user_name="Tester",
        include_memory=False,
        relevant_facts=[],
        configured_limit=trim_threshold,
        max_context_tokens=trim_threshold,
        trim_threshold=trim_threshold,
        response_reserve_tokens=0,
    )

    assert messages[0]["content"] == "SYS"
    assert [message["role"] for message in messages[1:]] == ["assistant", "tool"]
    assert messages[1]["tool_calls"][0]["id"] == "call_last"
    assert messages[2]["tool_call_id"] == "call_last"


def test_normalize_keeps_leading_tool_group_and_does_not_merge_tool_results():
    history = [
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("call_1")]},
        _tool_result("call_1", "first"),
        _tool_result("call_2", "second"),
        {"role": "user", "content": "continue"},
    ]

    result = ContextWindowBuilder.normalize_role_alternation(
        history,
        strip_leading_assistant=True,
    )

    assert [message["role"] for message in result] == [
        "assistant",
        "tool",
        "tool",
        "user",
    ]
    assert result[0]["tool_calls"][0]["id"] == "call_1"
    assert [message["tool_call_id"] for message in result[1:3]] == [
        "call_1",
        "call_2",
    ]


def test_normalize_still_strips_ordinary_leading_assistant():
    history = [
        {"role": "assistant", "content": "UI greeting"},
        {"role": "user", "content": "Hello"},
    ]

    result = ContextWindowBuilder.normalize_role_alternation(history)

    assert result == [{"role": "user", "content": "Hello"}]


def test_strict_template_preserves_tool_group():
    messages = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "Remind me"},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call()]},
        _tool_result(),
        {"role": "assistant", "content": "Done"},
    ]

    result = ContextWindowBuilder.sanitize_messages_for_strict_template(
        messages,
        prepend_scene_start_for_assistant=False,
    )

    assert result[2]["tool_calls"][0]["id"] == "call_1"
    assert result[3]["tool_call_id"] == "call_1"


def test_fit_messages_reserves_tool_schema_tokens_and_keeps_latest_group():
    tools = build_tool_schemas(mode="assistant")
    system = {"role": "system", "content": "SYS"}
    old_user = {"role": "user", "content": "old " * 200}
    latest_group = [
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("call_last")]},
        _tool_result("call_last", "latest result"),
    ]
    system_tokens = TokenBudgetManager.estimate_message_tokens(system)
    group_tokens = sum(
        TokenBudgetManager.estimate_message_tokens(message)
        for message in latest_group
    )
    tools_tokens = TokenBudgetManager.estimate_tools_tokens(tools)
    context_limit = (
        system_tokens
        + group_tokens
        + tools_tokens
        + MIN_RESPONSE_RESERVE_TOKENS
        + CONTEXT_SAFETY_TOKENS
    )

    fitted = ContextWindowBuilder.fit_messages_for_tool_budget(
        [system, old_user, *latest_group],
        tools=tools,
        context_limit=context_limit,
        response_reserve_tokens=MIN_RESPONSE_RESERVE_TOKENS,
    )

    assert [message["role"] for message in fitted] == ["system", "assistant", "tool"]
    assert fitted[1]["tool_calls"][0]["id"] == "call_last"
    assert fitted[2]["tool_call_id"] == "call_last"

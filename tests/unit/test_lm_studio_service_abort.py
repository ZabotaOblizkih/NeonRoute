import json
import logging
import threading
from unittest.mock import MagicMock
import pytest
import requests

from services.lm_studio import LMStudioClient


@pytest.fixture(autouse=True)
def _isolated_lm_studio_client(monkeypatch):
    """Не переиспользовать process_manager/check_health из чужих тестов xdist."""
    monkeypatch.setattr(LMStudioClient, "_instance", None)


def _make_client() -> LMStudioClient:
    client = LMStudioClient("http://127.0.0.1:1234/v1")
    client._last_loaded_model_id = "test-model"
    client._current_loaded_ctx = 8192
    client._current_loaded_gpu = "1.0"
    client._is_model_unloaded = False
    client.is_model_loaded = MagicMock(return_value=True)
    client.error_occurred = MagicMock()
    client.response_received = MagicMock()
    return client


def test_chat_completion_service_purpose_logs_start_and_done(caplog):
    client = _make_client()

    sse_lines = [
        b'data: {"choices":[{"delta":{"content":"OK"}}]}',
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":15,"completion_tokens":2},"timings":{"cache_n":10,"prompt_n":5}}',
        b"data: [DONE]",
    ]
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_lines.return_value = iter(sse_lines)
    client._persistent_session = MagicMock()
    client._persistent_session.post.return_value = mock_resp

    with caplog.at_level(logging.INFO, logger="NeonRoute.LMStudio"):
        res = client.chat_completion(
            messages=[{"role": "user", "content": "ping"}],
            stream=True,
            emit_signal=False,
            enable_thinking=False,
            id_slot=None,
            purpose="memory_fact_extraction",
        )

    assert res == "OK"
    assert client._persistent_session.post.call_args.kwargs["timeout"] == (3.0, 45.0)
    messages_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "[LMS-SERVICE] START purpose='memory_fact_extraction'" in messages_text
    assert "[LMS-SERVICE] DONE purpose='memory_fact_extraction'" in messages_text
    assert client._is_model_unloaded is False
    client.error_occurred.emit.assert_not_called()


def test_chat_completion_pre_request_abort_preserves_state(caplog):
    client = _make_client()
    abort_evt = threading.Event()
    abort_evt.set()
    client._persistent_session = MagicMock()

    with caplog.at_level(logging.INFO, logger="NeonRoute.LMStudio"):
        with pytest.raises(InterruptedError, match="user_returned"):
            client.chat_completion(
                messages=[{"role": "user", "content": "ping"}],
                stream=True,
                emit_signal=False,
                purpose="memory_consolidation",
                abort_event=abort_evt,
                abort_reason="user_returned",
            )

    client._persistent_session.post.assert_not_called()
    assert client._is_model_unloaded is False
    assert client._last_loaded_model_id == "test-model"
    client.error_occurred.emit.assert_not_called()
    messages_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "[LMS-SERVICE] ABORTED purpose='memory_consolidation' | reason='user_returned' | stage='pre_request'" in messages_text


def test_chat_completion_stream_connection_error_on_abort_preserves_state(caplog):
    client = _make_client()
    abort_evt = threading.Event()

    def _iter_lines_and_abort(decode_unicode=False):
        yield b'data: {"choices":[{"delta":{"content":"part"}}]}'
        abort_evt.set()
        raise requests.exceptions.ConnectionError("socket closed by abort")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_lines.side_effect = _iter_lines_and_abort
    client._persistent_session = MagicMock()
    client._persistent_session.post.return_value = mock_resp

    with caplog.at_level(logging.INFO, logger="NeonRoute.LMStudio"):
        with pytest.raises(InterruptedError, match="new_user_message"):
            client.chat_completion(
                messages=[{"role": "user", "content": "ping"}],
                stream=True,
                emit_signal=False,
                purpose="memory_consolidation",
                abort_event=abort_evt,
                abort_reason=lambda: "new_user_message",
            )

    assert client._is_model_unloaded is False
    assert client._last_loaded_model_id == "test-model"
    client.error_occurred.emit.assert_not_called()
    messages_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "[LMS-SERVICE] ABORTED purpose='memory_consolidation' | reason='new_user_message' | stage='stream_iter'" in messages_text


@pytest.mark.parametrize(
    "exc",
    [
        AttributeError("'NoneType' object has no attribute 'read'"),
        RuntimeError("LLM stream closed with 0 tokens"),
    ],
)
def test_chat_completion_stream_attribute_or_runtime_error_on_abort_preserves_state(exc):
    client = _make_client()
    client.process_manager = MagicMock()
    client.process_manager.is_oom_failure = False
    abort_evt = threading.Event()

    def _iter_lines_and_fail(decode_unicode=False):
        abort_evt.set()
        raise exc

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_lines.side_effect = _iter_lines_and_fail
    client._persistent_session = MagicMock()
    client._persistent_session.post.return_value = mock_resp

    with pytest.raises(InterruptedError, match="user_returned"):
        client.chat_completion(
            messages=[{"role": "user", "content": "ping"}],
            stream=True,
            emit_signal=False,
            purpose="memory_consolidation",
            abort_event=abort_evt,
            abort_reason="user_returned",
        )

    assert client._is_model_unloaded is False
    assert client._last_loaded_model_id == "test-model"
    assert client.process_manager.is_oom_failure is False
    client.error_occurred.emit.assert_not_called()

"""Redaction and centralized tool audit logging tests."""

import logging

from services.tool_audit import (
    log_tool_event,
    redact_tool_text,
    tool_params_fingerprint,
)


def test_redact_tool_text_masks_paths_queries_and_secrets():
    raw = (
        r"C:\Users\TestUser\private\secret.txt "
        "https://example.com/search?q=private&api_key=sk-secret12345678901234567890 "
        "sk-or-v1-secret12345678901234567890"
    )

    masked = redact_tool_text(raw, limit=500)

    assert "TestUser" not in masked
    assert "private" not in masked
    assert "q=private" not in masked
    assert "sk-secret" not in masked
    assert "sk-or-v1-secret" not in masked
    assert "<PATH>" in masked or "<APP_DIR>" in masked or "<USER_HOME>" in masked


def test_log_tool_event_does_not_emit_raw_params_or_results(caplog):
    secret_query = "private-query-value"
    secret_path = r"C:\Users\TestUser\private\file.txt"
    secret_token = "sk-secret12345678901234567890"
    params = {
        "query": secret_query,
        "path": secret_path,
        "api_key": secret_token,
    }
    result = f"{secret_path} {secret_token}"

    with caplog.at_level(logging.INFO, logger="NeonRoute.ToolAudit"):
        log_tool_event(
            "web_search",
            params,
            status="ok",
            result=result,
            duration_ms=12.34,
            truncated=False,
        )

    assert "[ToolAudit] tool=web_search" in caplog.text
    assert "params_hash=" in caplog.text
    assert "result_chars=" in caplog.text
    assert "truncated=False" in caplog.text
    assert secret_query not in caplog.text
    assert "TestUser" not in caplog.text
    assert secret_token not in caplog.text
    assert tool_params_fingerprint(params) in caplog.text

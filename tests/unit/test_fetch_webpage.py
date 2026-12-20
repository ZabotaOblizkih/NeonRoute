"""Unit tests for read-only fetch_webpage SSRF protection, redirects, schema, parser, and ToolEngine."""

import json
import socket
import threading
from unittest.mock import MagicMock

import pytest
import requests

from services.tool_engine import ToolCall, ToolEngine
from services.tool_specs import build_tool_schemas, parse_fetch_webpage_arguments
from services.webpage_fetcher import fetch_webpage


def _public_addrinfo(host, port, type=0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _make_resp(status_code=200, body=b"", headers=None, encoding="utf-8"):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
    resp.encoding = encoding
    resp.iter_content.return_value = [body] if body else []
    resp.content = body
    return resp


def test_fetch_webpage_schema_is_flat_and_assistant_only():
    assistant_schemas = {s["function"]["name"]: s for s in build_tool_schemas(mode="assistant")}
    assert "fetch_webpage" in assistant_schemas
    params = assistant_schemas["fetch_webpage"]["function"]["parameters"]
    assert params["required"] == ["url"]
    assert params["additionalProperties"] is False
    assert "anyOf" not in json.dumps(params)
    assert "oneOf" not in json.dumps(params)

    assert "fetch_webpage" not in {s["function"]["name"] for s in build_tool_schemas(mode="engineer")}
    assert "fetch_webpage" not in {s["function"]["name"] for s in build_tool_schemas(mode="roleplay")}


def test_parse_fetch_webpage_arguments_valid_and_invalid():
    parsed, error = parse_fetch_webpage_arguments('{"url": "https://example.com/article"}')
    assert error is None
    assert parsed == {"url": "https://example.com/article", "max_chars": 3000}

    parsed, error = parse_fetch_webpage_arguments({"url": "http://example.org", "max_chars": 1500})
    assert error is None
    assert parsed == {"url": "http://example.org", "max_chars": 1500}

    for bad_args in (
        "{}",
        '{"url": ""}',
        '{"url": "ftp://example.com/file"}',
        '{"url": "file:///C:/Windows/System32"}',
        '{"url": "javascript:alert(1)"}',
        '{"url": "https://example.com", "max_chars": 100}',
        '{"url": "https://example.com", "max_chars": 9000}',
        '{"url": "https://example.com", "max_chars": true}',
        '{"url": "https://example.com", "extra": 1}',
    ):
        parsed, error = parse_fetch_webpage_arguments(bad_args)
        assert parsed is None
        assert error


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://localhost/admin",
        "http://sub.localhost/",
        "http://127.0.0.1:8080/secret",
        "http://10.0.0.1/",
        "http://172.16.0.5/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://user:pass@example.com/",
        "http://printer.local/",
        "http://service.internal/",
    ],
)
def test_fetch_webpage_blocks_ssrf_targets_without_http(blocked_url, monkeypatch):
    http_called = []
    monkeypatch.setattr("services.webpage_fetcher.requests.get", lambda *a, **k: http_called.append(a))
    res = fetch_webpage(blocked_url)
    assert res["status"] == "error"
    assert res["error"] == "BLOCKED_HOST"
    assert http_called == []


def test_fetch_webpage_blocks_dns_resolving_to_private_ip(monkeypatch):
    monkeypatch.setattr(
        "services.webpage_fetcher.socket.getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))],
    )
    http_called = []
    monkeypatch.setattr("services.webpage_fetcher.requests.get", lambda *a, **k: http_called.append(a))
    res = fetch_webpage("https://evil.example.com/")
    assert res["status"] == "error"
    assert res["error"] == "BLOCKED_HOST"
    assert "127.0.0.1" not in json.dumps(res)
    assert http_called == []


def test_fetch_webpage_blocks_redirect_to_loopback(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        if host == "public.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr("services.webpage_fetcher.socket.getaddrinfo", fake_getaddrinfo)
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs.get("allow_redirects")))
        return _make_resp(302, headers={"Location": "http://127.0.0.1:9000/internal"})

    monkeypatch.setattr("services.webpage_fetcher.requests.get", fake_get)
    res = fetch_webpage("https://public.example.com/start")
    assert res["status"] == "error"
    assert res["error"] == "BLOCKED_HOST"
    assert "127.0.0.1" not in json.dumps(res)
    assert calls == [("https://public.example.com/start", False)]


def test_fetch_webpage_extracts_clean_text_and_truncates(monkeypatch):
    monkeypatch.setattr("services.webpage_fetcher.socket.getaddrinfo", _public_addrinfo)
    long_body = ("Привет мир. " * 120).encode("utf-8")
    html_doc = (
        b"<html><head><title>Test Page</title><style>.x{color:red}</style></head>"
        b"<body><script>alert('secret')</script><h1>Header</h1><p>" + long_body + b"</p></body></html>"
    )
    monkeypatch.setattr(
        "services.webpage_fetcher.requests.get",
        lambda *a, **k: _make_resp(200, body=html_doc),
    )

    res = ToolEngine.execute_tool_call(
        ToolCall(name="fetch_webpage", params={"url": "https://example.com/doc", "max_chars": 500}),
        mode="assistant",
    )
    assert res.success is True
    data = json.loads(res.output)
    assert data["status"] == "ok"
    assert data["title"] == "Test Page"
    assert "alert('secret')" not in data["content"]
    assert "color:red" not in data["content"]
    assert len(data["content"]) == 500
    assert data["truncated"] is True


def test_fetch_webpage_handles_errors_redirects_and_abort(monkeypatch):
    monkeypatch.setattr("services.webpage_fetcher.socket.getaddrinfo", _public_addrinfo)

    monkeypatch.setattr(
        "services.webpage_fetcher.requests.get",
        lambda *a, **k: _make_resp(302, headers={"Location": "/loop"}),
    )
    assert fetch_webpage("https://example.com/a", max_redirects=2)["error"] == "TOO_MANY_REDIRECTS"

    monkeypatch.setattr(
        "services.webpage_fetcher.requests.get",
        lambda *a, **k: _make_resp(200, body=b"%PDF-1.4", headers={"Content-Type": "application/pdf"}),
    )
    assert fetch_webpage("https://example.com/file.pdf")["error"] == "UNSUPPORTED_CONTENT"

    def timeout_get(*a, **k):
        raise requests.Timeout("timeout")

    monkeypatch.setattr("services.webpage_fetcher.requests.get", timeout_get)
    assert fetch_webpage("https://example.com/slow")["error"] == "TIMEOUT"

    abort_event = threading.Event()
    abort_event.set()
    res_abort = fetch_webpage("https://example.com/", abort_event=abort_event)
    assert res_abort["status"] == "aborted"
    assert res_abort["error"] == "ABORTED"

"""Read-only web_search provider, offline status and parser tests."""

import threading

import pytest
import requests

from services.web_search import WebSearchClient


class _Response:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self.text = text


def _html(*items):
    blocks = []
    for title, url, snippet in items:
        blocks.append(
            '<div class="result">'
            f'<h2><a class="result__a" href="{url}">{title}</a></h2>'
            f'<a class="result__snippet">{snippet}</a>'
            "</div>"
        )
    return "".join(blocks)


def test_searches_and_parses_ddg_html(monkeypatch):
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(
            200,
            _html(
                (
                    "Example A",
                    "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa",
                    "Snippet A",
                ),
                ("Example B", "https://example.com/b", "Snippet B"),
            ),
        ),
    )

    result = WebSearchClient(timeout=2.0, max_results=1).search("hello")

    assert result["status"] == "ok"
    assert result["truncated"] is True
    assert len(result["results"]) == 1
    assert result["results"][0] == {
        "title": "Example A",
        "url": "https://example.com/a",
        "snippet": "Snippet A",
    }


def test_timeout_returns_offline_without_raising(monkeypatch):
    def fail(*args, **kwargs):
        raise requests.Timeout("timeout")

    monkeypatch.setattr("services.web_search.requests.get", fail)

    result = WebSearchClient(timeout=1.0).search("hello")

    assert result["status"] == "offline"
    assert result["error"] == "TIMEOUT"
    assert result["results"] == []


def test_connection_error_returns_offline(monkeypatch):
    def fail(*args, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr("services.web_search.requests.get", fail)

    result = WebSearchClient().search("hello")

    assert result["status"] == "offline"
    assert result["error"] == "NO_NETWORK"


def test_provider_error_returns_error_status(monkeypatch):
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(503, "unavailable"),
    )

    result = WebSearchClient().search("hello")

    assert result["status"] == "error"
    assert result["error"] == "HTTP_503"


def test_abort_event_stops_search(monkeypatch):
    abort_event = threading.Event()
    abort_event.set()
    called = []
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: called.append(True),
    )

    with pytest.raises(InterruptedError):
        WebSearchClient().search("hello", abort_event=abort_event)

    assert called == []

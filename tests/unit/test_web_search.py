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


def test_http_202_falls_back_to_ddg_lite(monkeypatch, caplog):
    lite_html = (
        '<table><tr><td><a class="result-link" href="https://example.org/lite">Lite Result</a></td></tr>'
        '<tr><td class="result-snippet">Lite snippet</td></tr></table>'
    )
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        if "html.duckduckgo.com" in url:
            return _Response(202, "bot challenge")
        return _Response(200, lite_html)

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    with caplog.at_level("INFO", logger="NeonRoute.WebSearch"):
        result = WebSearchClient(provider="auto", searxng_url="").search("neonroute")

    assert result["status"] == "ok"
    assert result["provider"] == "duckduckgo_lite"
    assert result["results"] == [
        {
            "title": "Lite Result",
            "url": "https://example.org/lite",
            "snippet": "Lite snippet",
        }
    ]
    assert len(calls) == 2
    assert any("HTTP_202" in rec.message for rec in caplog.records)
    assert any("fallback duckduckgo -> duckduckgo_lite" in rec.message for rec in caplog.records)


def test_http_202_falls_back_to_searxng_when_configured(monkeypatch):
    class _JsonResponse(_Response):
        def json(self):
            return {
                "results": [
                    {
                        "title": "SearXNG Hit",
                        "url": "https://searx.example/hit",
                        "content": "From SearXNG",
                    }
                ]
            }

    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, params))
        if "html.duckduckgo.com" in url:
            return _Response(202, "rate limited")
        return _JsonResponse(200, "")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    result = WebSearchClient(
        provider="auto",
        searxng_url="https://searx.local/search",
    ).search("neonroute")

    assert result["status"] == "ok"
    assert result["provider"] == "searxng"
    assert result["results"][0]["title"] == "SearXNG Hit"
    assert calls[1][0] == "https://searx.local/search"
    assert calls[1][1]["format"] == "json"


def test_http_202_all_providers_returns_clear_message(monkeypatch, caplog):
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(202, "challenge"),
    )

    with caplog.at_level("WARNING", logger="NeonRoute.WebSearch"):
        result = WebSearchClient(provider="auto", searxng_url="").search("neonroute")

    assert result["status"] == "error"
    assert result["error"] == "HTTP_202"
    assert "HTTP 202" in result["message"]
    assert "ограничил" in result["message"]
    assert any("HTTP_202" in rec.message for rec in caplog.records)

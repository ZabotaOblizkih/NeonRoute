"""Smart web_search router tests: cooldowns, fallbacks, redirects, normalization, caching, logging."""

from __future__ import annotations

import json
import socket
import threading
from typing import Any, Dict, List

import pytest
import requests

from services.web_search import (
    DUCKDUCKGO_LITE_ENDPOINT,
    WebSearchClient,
    normalize_search_query,
    reset_web_search_state,
)
from services.webpage_fetcher import fetch_webpage


class _Response:
    def __init__(
        self,
        status_code: int = 200,
        text: str = "",
        headers: Dict[str, str] | None = None,
        content: bytes | None = None,
        json_data: Any = None,
    ) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        if content is not None:
            self.content = content
        else:
            self.content = text.encode("utf-8")
        self._json_data = json_data

    def json(self) -> Any:
        if self._json_data is not None:
            return self._json_data
        return json.loads(self.content.decode("utf-8"))

    def iter_content(self, chunk_size: int = 16384):
        if self.content:
            yield self.content

    def close(self) -> None:
        pass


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


@pytest.fixture(autouse=True)
def _clean_search_state(monkeypatch):
    reset_web_search_state()
    for var in ("TAVILY_API_KEY", "BRAVE_API_KEY", "EXA_API_KEY", "YANDEX_SEARCH_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    yield
    reset_web_search_state()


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
    assert result["primary_error"] is None
    assert result["truncated"] is True
    assert len(result["results"]) == 1
    assert result["results"][0] == {
        "source": "duckduckgo",
        "fallback": False,
        "title": "Example A",
        "url": "https://example.com/a",
        "snippet": "Snippet A",
    }


def test_ddg_202_sets_cooldown_no_lite_loop_and_not_cached(monkeypatch, caplog):
    """Test #1: DDG 202 -> cooldown, no html<->lite loop, never cached as no_results."""
    calls: List[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Response(202, "<html>challenge body secret-html-token</html>")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    client = WebSearchClient(
        provider="auto",
        searxng_url="",
        cooldown_seconds=300.0,
        enable_fallback=False,
    )
    with caplog.at_level("WARNING", logger="NeonRoute.WebSearch"):
        r1 = client.search("тестовый запрос")
        r2 = client.search("тестовый запрос")

    assert r1["status"] == "provider_blocked"
    assert r1["primary_error"] == "provider_blocked_http_202"
    assert r1["results"] == []
    # Only ONE call to html.duckduckgo.com; second search hits cooldown immediately
    assert calls == ["https://html.duckduckgo.com/html/"]
    assert DUCKDUCKGO_LITE_ENDPOINT not in calls
    assert r2["status"] == "provider_blocked"
    assert r2["results"] == []
    # Raw HTML body must never be logged
    assert "secret-html-token" not in caplog.text
    assert any("cooldown_set" in rec.message for rec in caplog.records)
    assert any("challenge_http_202" in rec.message for rec in caplog.records)


def test_fallback_timeout_does_not_break_second_source(monkeypatch, caplog):
    """Test #2: Timeout of the first fallback source still allows the second source."""
    calls: List[str] = []

    def fake_get(url, params=None, headers=None, timeout=None, allow_redirects=False):
        calls.append(url)
        if "html.duckduckgo.com" in url:
            return _Response(202, "bot challenge")
        if "ru.wikipedia.org" in url:
            raise requests.Timeout("ru wiki slow")
        if "en.wikipedia.org" in url:
            payload = [
                "Monstera deliciosa",
                ["Monstera deliciosa"],
                ["Species of flowering plant native to tropical forests."],
                ["https://en.wikipedia.org/wiki/Monstera_deliciosa"],
            ]
            return _Response(200, content=json.dumps(payload).encode("utf-8"))
        return _Response(404, "")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    with caplog.at_level("WARNING", logger="NeonRoute.WebSearch"):
        result = WebSearchClient(provider="auto", searxng_url="", fallback_timeout=3.0).search(
            "монстера деликатесная"
        )

    assert result["status"] == "fallback_used"
    assert result["primary_error"] == "provider_blocked_http_202"
    assert len(result["results"]) == 1
    assert result["results"][0]["source"] == "wikipedia_en"
    assert result["results"][0]["fallback"] is True
    assert result["results"][0]["url"] == "https://en.wikipedia.org/wiki/Monstera_deliciosa"
    assert any("FALLBACK_TIMEOUT" in rec.message for rec in caplog.records)


def test_normalization_and_utf8_wikipedia_opensearch(monkeypatch):
    """Test #3: Query normalization + UTF-8 decoding for Wikipedia OpenSearch."""
    assert normalize_search_query("Интерстеллар фильм озвучка рецензия отзывы смотреть онлайн") == "Интерстеллар"
    assert normalize_search_query("Дюна, фильм!") == "Дюна"

    captured_params: Dict[str, Any] = {}

    def fake_get(url, params=None, headers=None, timeout=None, allow_redirects=False):
        if "html.duckduckgo.com" in url:
            return _Response(202, "challenge")
        if "ru.wikipedia.org" in url:
            captured_params.update(params or {})
            payload = [
                "Интерстеллар",
                ["Интерстеллар"],
                ["Научно-фантастический фильм 2014 года."],
                ["https://ru.wikipedia.org/wiki/Интерстеллар"],
            ]
            return _Response(
                200,
                content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )
        return _Response(200, content=b"{}")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    result = WebSearchClient(provider="auto", searxng_url="").search("Интерстеллар смотреть онлайн")

    assert result["status"] == "fallback_used"
    assert result["query_original"] == "Интерстеллар смотреть онлайн"
    assert result["query_normalized"] == "Интерстеллар"
    assert captured_params["search"] == "Интерстеллар"
    assert result["results"][0]["title"] == "Интерстеллар"
    assert "Научно-фантастический" in result["results"][0]["snippet"]
    assert result["results"][0]["source"] == "wikipedia_ru"
    assert result["results"][0]["fallback"] is True


@pytest.mark.parametrize(
    "volatile_query",
    [
        "цена iPhone 16 Москва",
        "Дюна 2 фильм отзывы",
        "курс доллара сегодня",
        "свежие новости технологий",
    ],
)
def test_volatile_queries_on_202_return_provider_blocked_empty(monkeypatch, volatile_query):
    """Test #4: Prices/reviews/news on 202 must NOT fall back to Wikipedia."""
    calls: List[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Response(202, "challenge")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    result = WebSearchClient(provider="auto", searxng_url="").search(volatile_query)

    assert result["status"] == "provider_blocked"
    assert result["primary_error"] == "provider_blocked_http_202"
    assert result["results"] == []
    assert all("wikipedia" not in u for u in calls)
    assert all("wikidata" not in u for u in calls)


def test_redirects_307_home_passes_and_302_sso_blocked(monkeypatch):
    """Test #5: 307 -> /home/ succeeds; 302 -> SSO/captcha is blocked."""
    monkeypatch.setattr(
        "services.webpage_fetcher.socket.getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )

    def fake_fetch_get(url, **kwargs):
        if url == "https://fantlab.ru":
            return _Response(307, headers={"Location": "/home/"})
        if url == "https://fantlab.ru/home/":
            return _Response(
                200,
                text="<html><title>FantLab</title><body>Каталог фантастики</body></html>",
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        if url == "https://www.kinopoisk.ru/film/123":
            return _Response(
                302,
                headers={"Location": "https://sso.passport.yandex.ru/push?retpath=abc"},
            )
        return _Response(404, "")

    monkeypatch.setattr("services.webpage_fetcher.requests.get", fake_fetch_get)

    ok_res = fetch_webpage("https://fantlab.ru")
    assert ok_res["status"] == "ok"
    assert ok_res["url"] == "https://fantlab.ru/home/"
    assert "Каталог" in ok_res["content"]

    blocked_res = fetch_webpage("https://www.kinopoisk.ru/film/123")
    assert blocked_res["status"] == "error"
    assert blocked_res["error"] == "BLOCKED_CAPTCHA_SSO"


def test_explicit_url_routes_directly_to_fetch_webpage(monkeypatch):
    """Explicit URL in search query bypasses web search providers."""
    search_called = []
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: search_called.append(a),
    )
    monkeypatch.setattr(
        "services.web_search.fetch_webpage",
        lambda url, **k: {
            "status": "ok",
            "url": url,
            "title": "GitVerse Repo",
            "content": "Readme text",
            "truncated": False,
        },
    )

    res = WebSearchClient().search("посмотри https://gitverse.ru/user/repo")

    assert search_called == []
    assert res["status"] == "ok"
    assert res["results"][0]["source"] == "fetch_webpage"
    assert res["results"][0]["fallback"] is False
    assert res["results"][0]["url"] == "https://gitverse.ru/user/repo"


def test_fallback_items_for_github_and_openlibrary_have_source_and_flag(monkeypatch):
    """Test #6: Fallback items include explicit `source` and `fallback: True`."""

    def fake_get(url, **kwargs):
        if "html.duckduckgo.com" in url:
            return _Response(202, "challenge")
        if "api.github.com" in url:
            return _Response(
                200,
                json_data={
                    "items": [
                        {
                            "full_name": "psf/requests",
                            "html_url": "https://github.com/psf/requests",
                            "description": "HTTP for Humans",
                            "stargazers_count": 50000,
                        }
                    ]
                },
            )
        if "openlibrary.org" in url:
            return _Response(
                200,
                json_data={
                    "docs": [
                        {
                            "title": "Dune",
                            "key": "/works/OL893415W",
                            "author_name": ["Frank Herbert"],
                            "first_publish_year": 1965,
                        }
                    ]
                },
            )
        return _Response(200, json_data={})

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    gh_res = WebSearchClient(provider="auto", searxng_url="").search("python requests github")
    assert gh_res["status"] == "fallback_used"
    assert gh_res["results"][0]["source"] == "github"
    assert gh_res["results"][0]["fallback"] is True

    book_res = WebSearchClient(provider="auto", searxng_url="").search("книга Дюна автор")
    assert book_res["status"] == "fallback_used"
    assert book_res["results"][0]["source"] == "openlibrary"
    assert book_res["results"][0]["fallback"] is True


def test_http_202_falls_back_to_searxng_when_configured(monkeypatch):
    """When SearXNG is configured in auto mode, it is queried first."""
    calls: List[Any] = []

    def fake_get(url, params=None, headers=None, timeout=None, allow_redirects=False):
        calls.append((url, params))
        if "searx.local" in url:
            return _Response(
                200,
                json_data={
                    "results": [
                        {
                            "title": "SearXNG Hit",
                            "url": "https://searx.example/hit",
                            "content": "From SearXNG",
                        }
                    ]
                },
            )
        return _Response(202, "rate limited")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    result = WebSearchClient(
        provider="auto",
        searxng_url="https://searx.local/search",
    ).search("neonroute")

    assert result["status"] == "ok"
    assert result["provider"] == "searxng"
    assert result["results"][0]["title"] == "SearXNG Hit"
    assert calls[0][0] == "https://searx.local/search"
    assert calls[0][1]["format"] == "json"


def test_cache_stores_only_ok_and_fallback_used(monkeypatch, caplog):
    calls: List[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Response(200, _html(("Cached Hit", "https://example.com/1", "Snippet")))

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    client = WebSearchClient(cache_ttl_seconds=60.0)
    with caplog.at_level("INFO", logger="NeonRoute.WebSearch"):
        r1 = client.search("кэшируемый запрос")
        r2 = client.search("кэшируемый запрос")

    assert r1["status"] == "ok"
    assert r2["status"] == "ok"
    assert len(calls) == 1
    assert any("cache_hit=true" in rec.message for rec in caplog.records)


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


def test_connection_error_returns_error_status(monkeypatch):
    def fail(*args, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr("services.web_search.requests.get", fail)

    result = WebSearchClient().search("hello")

    assert result["status"] == "error"
    assert result["error"] == "NO_NETWORK"
    assert result["results"] == []


def test_optional_tavily_key_is_used_and_never_logged(monkeypatch, caplog):
    secret_key = "tvly-SUPERSECRETKEY123"
    monkeypatch.setenv("TAVILY_API_KEY", secret_key)

    def fake_get(url, **kwargs):
        return _Response(202, "challenge")

    def fake_post(url, json=None, headers=None, timeout=None):
        assert "tavily.com" in url
        assert json["api_key"] == secret_key
        return _Response(
            200,
            json_data={
                "results": [
                    {
                        "title": "Tavily Result",
                        "url": "https://tavily.example/r1",
                        "content": "Fresh answer",
                    }
                ]
            },
        )

    monkeypatch.setattr("services.web_search.requests.get", fake_get)
    monkeypatch.setattr("services.web_search.requests.post", fake_post)

    with caplog.at_level("DEBUG", logger="NeonRoute.WebSearch"):
        res = WebSearchClient().search("цена видеокарты rtx 4060")

    assert res["status"] == "ok"
    assert res["provider"] == "tavily"
    assert res["results"][0]["title"] == "Tavily Result"
    assert secret_key not in caplog.text


def test_invalid_json_in_fallback_is_logged_as_error_and_continues(monkeypatch, caplog):
    def fake_get(url, **kwargs):
        if "html.duckduckgo.com" in url:
            return _Response(202, "challenge")
        if "ru.wikipedia.org" in url:
            return _Response(200, content=b"{not-valid-json")
        if "en.wikipedia.org" in url:
            payload = ["Test", ["Test"], ["Desc"], ["https://en.wikipedia.org/wiki/Test"]]
            return _Response(200, content=json.dumps(payload).encode("utf-8"))
        return _Response(200, content=b"{}")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    with caplog.at_level("ERROR", logger="NeonRoute.WebSearch"):
        res = WebSearchClient().search("тестовая статья")

    assert res["status"] == "fallback_used"
    assert res["results"][0]["source"] == "wikipedia_en"
    assert any("INVALID_JSON" in rec.message for rec in caplog.records)


def test_deduplication_by_normalized_url(monkeypatch):
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(
            200,
            _html(
                ("First", "https://Example.com/page/", "One"),
                ("Duplicate", "https://example.com/page#section", "Two"),
                ("Second", "https://example.com/other", "Three"),
            ),
        ),
    )

    res = WebSearchClient(max_results=5).search("dedup test")

    assert res["status"] == "ok"
    assert len(res["results"]) == 2
    assert [r["title"] for r in res["results"]] == ["First", "Second"]


def test_volatile_query_does_not_collide_with_cached_fallback(monkeypatch):
    """Cached Wikipedia fallback for base query must not serve a volatile review query."""
    def fake_get(url, **kwargs):
        if "html.duckduckgo.com" in url:
            return _Response(202, "challenge")
        if "ru.wikipedia.org" in url:
            payload = ["Интерстеллар", ["Интерстеллар"], ["Фильм 2014."], ["https://ru.wikipedia.org/wiki/Интерстеллар"]]
            return _Response(200, content=json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        return _Response(200, content=b"{}")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)
    client = WebSearchClient(provider="auto", searxng_url="", cache_ttl_seconds=60.0)

    r_ref = client.search("Интерстеллар смотреть онлайн")
    assert r_ref["status"] == "fallback_used"

    r_reviews = client.search("Интерстеллар фильм отзывы")
    assert r_reviews["status"] == "provider_blocked"
    assert r_reviews["results"] == []


@pytest.mark.parametrize("query", ["рубин минерал", "Европа история"])
def test_volatile_word_boundaries_allow_encyclopedic_fallback(monkeypatch, query):
    """Short currency words ('руб', 'евро') must not block words like 'рубин' or 'Европа'."""
    def fake_get(url, **kwargs):
        if "html.duckduckgo.com" in url:
            return _Response(202, "challenge")
        if "ru.wikipedia.org" in url:
            payload = [query, [query], ["Статья"], [f"https://ru.wikipedia.org/wiki/{query.replace(' ', '_')}"]]
            return _Response(200, content=json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        return _Response(200, content=b"{}")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)
    res = WebSearchClient(provider="auto", searxng_url="").search(query)

    assert res["status"] == "fallback_used"
    assert res["results"][0]["source"] == "wikipedia_ru"

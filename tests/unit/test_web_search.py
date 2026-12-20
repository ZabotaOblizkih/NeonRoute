"""Web-search router, post-filtering, BYOK vault and hard-gate unit tests (offline only)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List

import pytest
import requests

from services import secret_vault
from services.web_search import (
    DUCKDUCKGO_LITE_ENDPOINT,
    WebSearchClient,
    clear_tavily_api_key,
    filter_domains_conditional,
    get_tavily_api_key,
    get_tavily_key_info,
    get_web_search_provider_mode,
    get_web_search_status,
    is_list_query,
    is_profile_domain,
    is_service_page,
    is_social_domain,
    is_web_search_enabled,
    mask_tavily_key,
    normalize_search_query,
    reset_web_search_state,
    save_tavily_api_key,
    search_tavily,
    search_web,
    set_web_search_enabled,
    set_web_search_provider_mode,
    test_tavily_api_key as check_tavily_api_key,
)
from utils.config_manager import ConfigManager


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


def _tavily_payload(*items):
    return {
        "results": [
            {
                "title": title,
                "url": url,
                "content": snippet,
            }
            for title, url, snippet in items
        ]
    }


@pytest.fixture(autouse=True)
def _clean_search_state(tmp_path, monkeypatch):
    reset_web_search_state()
    monkeypatch.setattr(ConfigManager, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(
        secret_vault,
        "VAULT_FILE",
        tmp_path / "secrets" / "neonroute_vault.bin",
    )
    for var in (
        "TAVILY_API_KEY",
        "WEB_SEARCH_ENABLED",
        "WEB_SEARCH_PROVIDER_MODE",
        "TAVILY_SEARCH_DEPTH",
        "BRAVE_API_KEY",
        "EXA_API_KEY",
        "YANDEX_SEARCH_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    yield
    reset_web_search_state()


# ---------------------------------------------------------------------------
# Contract and DDG primary route
# ---------------------------------------------------------------------------

def test_ddg_success_returns_unified_contract(monkeypatch):
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(
            200,
            _html(
                (
                    "Example A",
                    "https://www.Example.com/a/",
                    "Snippet A",
                ),
                ("Example B", "https://example.com/b", "Snippet B"),
            ),
        ),
    )

    result = WebSearchClient(timeout=2.0, max_results=1).search("hello")

    assert result["status"] == "ok"
    assert result["provider"] == "duckduckgo"
    assert result["blocked"] is False
    assert result["error"] is None
    assert result["needs_fetch"] is True
    assert result["fetch_candidates"]
    assert result["truncated"] is True
    assert len(result["results"]) == 1
    assert result["results"][0] == {
        "source": "duckduckgo",
        "fallback": False,
        "title": "Example A",
        "url": "https://example.com/a",
        "snippet": "Snippet A",
    }
    # Contract keys are always present, even for successful searches.
    for key in ("trace_id", "fetch_candidates", "blocked", "needs_fetch", "error"):
        assert key in result


def test_ddg_202_sets_cooldown_and_returns_blocked_contract(monkeypatch, caplog):
    calls: List[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Response(202, "<html>challenge body secret-html-token</html>")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    client = WebSearchClient(
        provider="auto",
        searxng_url="",
        cooldown_seconds=300.0,
        cache_ttl_seconds=0.0,
    )
    with caplog.at_level("WARNING", logger="NeonRoute.WebSearch"):
        r1 = client.search("тестовый запрос")
        r2 = client.search("тестовый запрос")

    assert r1["status"] == "provider_blocked"
    assert r1["blocked"] is True
    assert r1["needs_fetch"] is False
    assert r1["fetch_candidates"] == []
    assert r1["error"] == "HTTP_202"
    assert r1["primary_error"] == "provider_blocked_http_202"
    assert r1["results"] == []
    # Only ONE call to html.duckduckgo.com; second search hits cooldown immediately
    assert calls == ["https://html.duckduckgo.com/html/"]
    assert DUCKDUCKGO_LITE_ENDPOINT not in calls
    assert r2["status"] == "provider_blocked"
    assert r2["blocked"] is True
    assert r2["results"] == []
    # Raw HTML body must never be logged
    assert "secret-html-token" not in caplog.text
    assert any("cooldown_set" in rec.message for rec in caplog.records)
    assert any("challenge_http_202" in rec.message for rec in caplog.records)


def test_normalization_and_utf8_wikipedia_opensearch(monkeypatch):
    assert normalize_search_query("Интерстеллар фильм озвучка рецензия отзывы смотреть онлайн") == "Интерстеллар"
    assert normalize_search_query("Дюна, фильм!") == "Дюна"

    captured_params: Dict[str, Any] = {}

    def fake_get(url, params=None, headers=None, timeout=None, allow_redirects=False):
        captured_params.update(params or {})
        # Any provider route is fine here; only the normalized query is asserted.
        if "html.duckduckgo.com" in url:
            return _Response(200, _html(("Wiki hit", "https://ru.wikipedia.org/wiki/Интерстеллар", "Фильм")))
        return _Response(202, "challenge")

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    result = WebSearchClient(provider_mode="auto", searxng_url="").search("Интерстеллар смотреть онлайн")

    assert result["status"] == "ok"
    assert result["query_original"] == "Интерстеллар смотреть онлайн"
    assert result["query_normalized"] == "Интерстеллар"
    assert captured_params["q"] == "Интерстеллар смотреть онлайн"


def test_explicit_url_routes_directly_to_fetch_webpage(monkeypatch):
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
    assert result["blocked"] is False
    assert result["needs_fetch"] is False
    assert result["results"] == []


# ---------------------------------------------------------------------------
# Tavily BYOK routing and fallback
# ---------------------------------------------------------------------------

def test_auto_fallback_from_ddg_blocked_to_tavily_with_key(monkeypatch, caplog):
    secret_key = "tvly-SUPERSECRETKEY123"
    monkeypatch.setenv("TAVILY_API_KEY", secret_key)
    tavily_calls: List[Dict[str, Any]] = []

    def fake_get(url, **kwargs):
        return _Response(202, "challenge")

    def fake_post(url, json=None, headers=None, timeout=None):
        assert "tavily.com" in url
        assert json["api_key"] == secret_key
        assert json["search_depth"] == "basic"
        tavily_calls.append({"json": json, "headers": headers, "timeout": timeout})
        return _Response(
            200,
            json_data=_tavily_payload(
                ("Tavily Result", "https://www.tavily.example/r1/", "Fresh answer")
            ),
        )

    monkeypatch.setattr("services.web_search.requests.get", fake_get)
    monkeypatch.setattr("services.web_search.requests.post", fake_post)

    import services.web_search as web_search_module

    original_search_tavily = web_search_module.search_tavily
    fallback_flags: List[bool] = []

    def spy_search_tavily(*args, **kwargs):
        fallback_flags.append(bool(kwargs.get("fallback")))
        return original_search_tavily(*args, **kwargs)

    monkeypatch.setattr(web_search_module, "search_tavily", spy_search_tavily)

    with caplog.at_level("DEBUG", logger="NeonRoute.WebSearch"):
        res = WebSearchClient(
            provider_mode="auto",
            cache_ttl_seconds=0.0,
        ).search("цена видеокарты rtx 4060")

    assert res["status"] == "ok"
    assert res["provider"] == "tavily"
    assert res["blocked"] is False
    assert res["error"] is None
    assert res["results"][0]["fallback"] is True
    assert res["results"][0]["source"] == "tavily"
    assert res["results"][0]["url"] == "https://tavily.example/r1"
    assert fallback_flags == [True]
    assert len(tavily_calls) == 1
    assert secret_key not in caplog.text


def test_auto_without_key_returns_blocked_and_never_calls_tavily(monkeypatch):
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(202, "challenge"),
    )

    def fail_post(*args, **kwargs):
        raise AssertionError("Tavily must not be called without a key")

    monkeypatch.setattr("services.web_search.requests.post", fail_post)

    res = WebSearchClient(provider_mode="auto", cache_ttl_seconds=0.0).search("test query")

    assert res["status"] == "provider_blocked"
    assert res["blocked"] is True
    assert res["needs_fetch"] is False
    assert res["fetch_candidates"] == []
    assert res["results"] == []


def test_tavily_only_without_key_is_disabled_and_makes_no_network_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: calls.append(("get", a)),
    )
    monkeypatch.setattr(
        "services.web_search.requests.post",
        lambda *a, **k: calls.append(("post", a)),
    )

    res = WebSearchClient(provider_mode="tavily_only").search("test query")

    assert calls == []
    assert res["status"] == "disabled"
    assert res["provider"] == "tavily"
    assert res["error"] == "TAVILY_API_KEY_MISSING"
    assert res["blocked"] is False
    assert res["needs_fetch"] is False
    assert res["fetch_candidates"] == []
    assert res["results"] == []


def test_tavily_only_uses_vault_key_and_marks_items_as_primary(monkeypatch, caplog):
    saved_key = "tvly-VAULTKEY123456"
    assert save_tavily_api_key(saved_key) is True
    secret_post_keys: List[str] = []

    def fake_post(url, json=None, headers=None, timeout=None):
        secret_post_keys.append(json["api_key"])
        return _Response(
            200,
            json_data=_tavily_payload(("Vault result", "https://tavily.example/v1", "Body")),
        )

    monkeypatch.setattr("services.web_search.requests.post", fake_post)

    with caplog.at_level("DEBUG", logger="NeonRoute.WebSearch"):
        res = search_tavily("hello", search_depth="advanced", max_results=2)

    assert res["status"] == "ok"
    assert res["provider"] == "tavily"
    assert res["results"][0]["fallback"] is False
    assert secret_post_keys == [saved_key]
    assert saved_key not in caplog.text


def test_search_tavily_reports_ok_and_401(monkeypatch):
    monkeypatch.setattr(
        "services.web_search.requests.post",
        lambda *a, **k: _Response(200, json_data={"results": []}),
    )
    ok = check_tavily_api_key("tvly-TESTKEY123456")
    assert ok["ok"] is True
    assert ok["status"] == "OK"

    monkeypatch.setattr(
        "services.web_search.requests.post",
        lambda *a, **k: _Response(401, text="unauthorized"),
    )
    bad = check_tavily_api_key("tvly-TESTKEY123456")
    assert bad["ok"] is False
    assert bad["status"] == "401"


def test_provider_cooldown_uses_configured_ttl(monkeypatch):
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(202, "challenge"),
    )
    client = WebSearchClient(
        provider_mode="ddg_only",
        cooldown_seconds=120.0,
        cache_ttl_seconds=0.0,
    )
    first = client.search("cooldown ttl check")
    assert first["status"] == "provider_blocked"
    status = get_web_search_status()
    assert status["ddg_cooldown_remaining_s"] > 0


# ---------------------------------------------------------------------------
# Cache by normalized query + parameters
# ---------------------------------------------------------------------------

def test_cache_avoids_repeated_provider_calls_for_normalized_query(monkeypatch, caplog):
    calls: List[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Response(200, _html(("Cached Hit", "https://example.com/1", "Snippet")))

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    client = WebSearchClient(
        provider_mode="ddg_only",
        cache_ttl_seconds=60.0,
    )
    with caplog.at_level("INFO", logger="NeonRoute.WebSearch"):
        r1 = client.search("кэшируемый запрос")
        r2 = client.search("  Кэшируемый   запрос  ")

    assert r1["status"] == "ok"
    assert r2["status"] == "ok"
    assert r1["results"] == r2["results"]
    assert len(calls) == 1
    assert any("cache_hit=true" in rec.message for rec in caplog.records)


def test_cache_key_includes_provider_mode(monkeypatch):
    calls: List[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Response(200, _html(("Cached Hit", "https://example.com/1", "Snippet")))

    monkeypatch.setattr("services.web_search.requests.get", fake_get)

    c1 = WebSearchClient(provider_mode="ddg_only", cache_ttl_seconds=60.0)
    c2 = WebSearchClient(provider_mode="auto", cache_ttl_seconds=60.0)
    assert c1.search("same query")["status"] == "ok"
    assert c2.search("same query")["status"] == "ok"
    assert len(calls) == 2


def test_zero_cache_ttl_queries_provider_every_time(monkeypatch):
    calls: List[str] = []

    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: (
            calls.append("get"),
            _Response(200, _html(("Hit", "https://example.com/1", "Snippet"))),
        )[1],
    )
    client = WebSearchClient(provider_mode="ddg_only", cache_ttl_seconds=0.0)
    client.search("no cache")
    client.search("no cache")
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# Post-processing: canonicalization, service pages, adaptive needs_fetch
# ---------------------------------------------------------------------------

def test_canonical_dedup_and_service_page_penalty(monkeypatch):
    long_snippet = "Useful snippet " * 12
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(
            200,
            _html(
                ("First", "https://www.Example.com/page/", "One"),
                ("Duplicate", "http://example.com/page#section", "Two"),
                ("Category: Films", "https://example.com/wiki/Category:Films", "Category body"),
                ("Useful A", "https://example.com/useful-a", long_snippet),
                ("Useful B", "https://example.com/useful-b", long_snippet),
            ),
        ),
    )

    res = WebSearchClient(provider_mode="ddg_only", max_results=10).search("dedup test")

    assert res["status"] == "ok"
    urls = [r["url"] for r in res["results"]]
    assert "https://example.com/page" in urls
    assert len(urls) == len(set(urls))
    assert all("www." not in url for url in urls)
    assert "https://example.com/wiki/Category:Films" in urls
    titles = [r["title"] for r in res["results"]]
    assert "Duplicate" not in titles
    # Penalized service page sinks to the bottom and is never a fetch candidate.
    assert titles[-1] == "Category: Films"
    candidate_urls = [r["url"] for r in res["fetch_candidates"]]
    assert "https://example.com/wiki/Category:Films" not in candidate_urls
    assert is_service_page({"title": "Category: Films", "url": "https://example.com/x"})

    service_variants = [
        {"title": "Категория: Фильмы", "url": "https://example.com/x"},
        {"title": "Special: Search", "url": "https://example.com/x"},
        {"title": "Служебная: Настройки", "url": "https://example.com/x"},
        {"title": "Normal", "url": "https://example.com/wiki/tags"},
        {"title": "Normal", "url": "https://example.com/search?q=a"},
    ]
    assert all(is_service_page(item) for item in service_variants)
    assert not is_service_page({"title": "Normal", "url": "https://example.com/articles"})


def test_blocked_result_never_requests_fetch(monkeypatch):
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(202, "challenge"),
    )
    res = WebSearchClient(
        provider_mode="ddg_only",
        cache_ttl_seconds=0.0,
    ).search("blocked query")

    assert res["status"] == "provider_blocked"
    assert res["blocked"] is True
    assert res["needs_fetch"] is False
    assert res["fetch_candidates"] == []


def test_list_query_uses_higher_snippet_threshold(monkeypatch):
    # Snippets of 200 chars are enough for a base query (>140) but not for a
    # list/overview query, whose threshold is 240.
    snippet = "x" * 200
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(
            200,
            _html(("Night Raid", "https://example.com/night-raid", snippet)),
        ),
    )

    assert is_list_query("Ночной рейд состав")
    assert is_list_query("cast list")
    assert is_list_query("обзор сериала")
    assert not is_list_query("Ночной рейд")

    plain = WebSearchClient(
        provider_mode="ddg_only",
        cache_ttl_seconds=0.0,
    ).search("Ночной рейд")
    listing = WebSearchClient(
        provider_mode="ddg_only",
        cache_ttl_seconds=0.0,
    ).search("Ночной рейд состав")

    assert plain["status"] == "ok"
    assert listing["status"] == "ok"
    assert plain["needs_fetch"] is False
    assert listing["needs_fetch"] is True
    assert plain["fetch_candidates"] and listing["fetch_candidates"]


def test_long_snippet_base_query_does_not_need_fetch(monkeypatch):
    snippet = "y" * 200
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: _Response(
            200,
            _html(("Article", "https://example.com/article", snippet)),
        ),
    )
    res = WebSearchClient(provider_mode="ddg_only", cache_ttl_seconds=0.0).search("статья")
    assert res["status"] == "ok"
    assert res["needs_fetch"] is False


# ---------------------------------------------------------------------------
# Conditional domain trimming and extendable profile hints
# ---------------------------------------------------------------------------

def test_filter_domains_conditional_cuts_only_with_profile_intent_and_spare_results():
    social = {"title": "Reddit thread", "url": "https://www.reddit.com/r/x", "snippet": "s"}
    profile = {"title": "Wiki", "url": "https://en.wikipedia.org/wiki/X", "snippet": "s"}
    other_a = {"title": "A", "url": "https://example.com/a", "snippet": "s"}
    other_b = {"title": "B", "url": "https://example.org/b", "snippet": "s"}

    # profile_count > 0 and non_social_count >= min_keep (3) -> social cut.
    kept = filter_domains_conditional([profile, social, other_a, other_b])
    assert kept == [profile, other_a, other_b]

    # profile_count == 0 -> list returned without cutting.
    no_profile = filter_domains_conditional([social, other_a, other_b])
    assert no_profile == [social, other_a, other_b]

    # non_social_count < min_keep -> list returned without cutting.
    thin = filter_domains_conditional([profile, social], min_keep=2)
    assert thin == [profile, social]

    # Explicit counts allow the same contract to be exercised directly.
    explicit = filter_domains_conditional(
        [profile, social, other_a],
        profile_count=1,
        non_social_count=2,
        min_keep=2,
    )
    assert explicit == [profile, other_a]

    assert is_social_domain("https://www.reddit.com/r/x") is True
    assert is_social_domain("https://example.com/x") is False
    assert is_profile_domain("https://en.wikipedia.org/wiki/X") is True
    assert is_profile_domain("https://docs.python.org/3/") is True
    assert is_profile_domain("https://developer.mozilla.org/en-US/") is True
    assert is_profile_domain("https://imdb.com/title/tt1") is True
    assert is_profile_domain("https://example.com") is False


# ---------------------------------------------------------------------------
# Vault, masking, source priority and persistence
# ---------------------------------------------------------------------------

def test_vault_key_storage_masks_and_refuses_empty_overwrite(tmp_path):
    secret = "tvly-REALVAULTKEY123456"
    assert save_tavily_api_key(secret) is True
    assert get_tavily_api_key() == secret
    info = get_tavily_key_info()
    assert info["configured"] is True
    assert info["source"] == "vault"
    assert info["masked"] == "tvly-***..."
    assert mask_tavily_key(secret) == "tvly-***..."

    vault_path = secret_vault.get_vault_path()
    assert vault_path.is_file()
    # The plaintext key must never be present on disk.
    assert secret.encode("utf-8") not in vault_path.read_bytes()

    # Empty input must not overwrite the existing key.
    assert save_tavily_api_key("") is False
    assert save_tavily_api_key("   ") is False
    assert get_tavily_api_key() == secret

    assert clear_tavily_api_key() is True
    assert get_tavily_api_key() == ""
    assert get_tavily_key_info()["configured"] is False
    assert not vault_path.exists()


def test_env_key_takes_priority_over_vault(monkeypatch):
    assert save_tavily_api_key("tvly-VAULTKEY123456") is True
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-ENVKEY987654")
    info = get_tavily_key_info()
    assert info["configured"] is True
    assert info["source"] == "env"
    assert info["masked"] == "tvly-***..."
    assert get_tavily_api_key() == "tvly-ENVKEY987654"


def test_global_switch_and_mode_persist_without_writing_key_to_config():
    assert is_web_search_enabled() is True
    assert get_web_search_provider_mode() == "auto"

    set_web_search_enabled(False)
    set_web_search_provider_mode("tavily_only")
    save_tavily_api_key("tvly-PERSISTEDKEY123456")

    cfg_path = Path(ConfigManager.get_config_path())
    config = ConfigManager.load_config()
    assert config["web_search"]["enabled"] is False
    assert config["web_search"]["provider_mode"] == "tavily_only"
    assert config["web_search"]["provider"] == "tavily_only"
    assert is_web_search_enabled() is False
    assert get_web_search_provider_mode() == "tavily_only"
    assert "tvly-PERSISTEDKEY" not in cfg_path.read_text(encoding="utf-8")
    assert get_web_search_status()["status_text"] == "Disabled"

    set_web_search_enabled(True)
    status = get_web_search_status()
    assert status["enabled"] is True
    assert status["provider_mode"] == "tavily_only"
    assert status["key_source"] == "vault"
    assert status["status_text"] == "Tavily BYOK active"


def test_disabled_gate_returns_disabled_and_makes_no_network_calls(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_ENABLED", "false")
    calls = []
    monkeypatch.setattr(
        "services.web_search.requests.get",
        lambda *a, **k: calls.append("get"),
    )
    monkeypatch.setattr(
        "services.web_search.requests.post",
        lambda *a, **k: calls.append("post"),
    )

    res = search_web("test query")

    assert calls == []
    assert res["status"] == "disabled"
    assert res["error"] == "WEB_SEARCH_DISABLED"
    assert res["blocked"] is False
    assert res["needs_fetch"] is False
    assert res["fetch_candidates"] == []
    assert res["results"] == []


def test_provider_mode_env_override_and_validation(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_PROVIDER_MODE", "ddg_only")
    assert get_web_search_provider_mode() == "ddg_only"
    with pytest.raises(ValueError):
        set_web_search_provider_mode("unsupported")

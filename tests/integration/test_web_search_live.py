"""Opt-in live web-search integration checks (never runs in the default air-gapped suite).

Run explicitly with:
    NEONROUTE_LIVE_WEB_SEARCH=1 TAVILY_API_KEY=tvly-... pytest tests/integration/test_web_search_live.py -q

The key is read from the environment and is never written to the repository.
"""

from __future__ import annotations

import os

import pytest

from services.web_search import reset_web_search_state, search_web


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("NEONROUTE_LIVE_WEB_SEARCH") != "1",
        reason="set NEONROUTE_LIVE_WEB_SEARCH=1 to run live web-search checks",
    ),
    pytest.mark.skipif(
        not os.environ.get("TAVILY_API_KEY", "").strip(),
        reason="TAVILY_API_KEY is required for live web-search checks",
    ),
]


LIVE_QUERIES = [
    ("popculture_list", "Ночной рейд фильм состав"),
    ("tech_docs", "Python ModuleNotFoundError No module named requests как исправить"),
    ("movie", "Интерстеллар фильм 2014 режиссёр"),
]


@pytest.mark.parametrize("kind,query", LIVE_QUERIES)
def test_live_three_query_types_do_not_empty_results(kind, query, caplog):
    secret = os.environ["TAVILY_API_KEY"].strip()
    reset_web_search_state()
    with caplog.at_level("DEBUG", logger="NeonRoute.WebSearch"):
        result = search_web(
            query,
            provider_mode="tavily_only",
            max_results=5,
            search_depth="advanced",
            enabled=True,
        )

    assert result["status"] == "ok", f"{kind}: {result.get('error')}"
    assert result["provider"] == "tavily"
    assert result["blocked"] is False
    assert result["error"] is None
    assert len(result["results"]) > 0
    assert secret not in caplog.text


def test_live_control_query_returns_real_night_raid_cast():
    """The search payload must contain the known cast, not a fabricated lineup."""
    reset_web_search_state()
    result = search_web(
        "Ночной рейд 2023 актёры и роли",
        provider_mode="tavily_only",
        max_results=5,
        search_depth="advanced",
        enabled=True,
    )

    assert result["status"] == "ok"
    assert result["results"]
    corpus = " ".join(
        f"{item.get('title', '')} {item.get('snippet', '')}"
        for item in result["results"]
    ).lower()
    assert "атайде" in corpus
    assert "монтес" in corpus

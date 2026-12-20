"""Read-only web search adapter with explicit offline/error statuses."""

from __future__ import annotations

import html
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

import requests

from config import WEB_SEARCH_MAX_RESULTS, WEB_SEARCH_TIMEOUT_SECONDS


WEB_SEARCH_ENDPOINT = "https://html.duckduckgo.com/html/"


def _aborted(abort_event: Optional[Any]) -> bool:
    if abort_event is None:
        return False
    try:
        return bool(abort_event.is_set())
    except Exception:
        return False


def _normalize_url(raw_url: str) -> str:
    value = html.unescape(str(raw_url or "")).strip()
    if not value:
        return ""
    if value.startswith("//"):
        value = "https:" + value
    parsed = urlparse(value)
    if "duckduckgo.com" in parsed.netloc.lower() and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg", [""])[0]
        if target:
            value = unquote(target)
            parsed = urlparse(value)
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    return value


def _normalize_text(value: str) -> str:
    return " ".join(html.unescape(str(value or "")).split())


class _DuckDuckGoHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: List[Dict[str, str]] = []
        self._current: Optional[Dict[str, str]] = None
        self._in_title = False
        self._in_snippet = False
        self._buffer: List[str] = []

    def _flush_current(self) -> None:
        if self._current and (self._current.get("title") or self._current.get("url")):
            self.results.append(self._current)
        self._current = None

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        attrs_map = dict(attrs)
        classes = set(str(attrs_map.get("class") or "").split())
        if tag == "a" and "result__a" in classes:
            self._flush_current()
            self._current = {
                "title": "",
                "url": _normalize_url(attrs_map.get("href") or ""),
                "snippet": "",
            }
            self._in_title = True
            self._buffer = []
        elif self._current is not None and "result__snippet" in classes:
            self._in_snippet = True
            self._buffer = []

    def handle_data(self, data: str) -> None:
        if self._current is None:
            return
        if self._in_title:
            self._current["title"] += data
        elif self._in_snippet:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._in_title and tag == "a":
            self._in_title = False
            if self._current is not None:
                self._current["title"] = _normalize_text(self._current["title"])
            self._buffer = []
        elif self._in_snippet and tag in ("a", "div", "span"):
            self._in_snippet = False
            if self._current is not None:
                self._current["snippet"] = _normalize_text(" ".join(self._buffer))
            self._buffer = []

    def close(self) -> None:
        super().close()
        self._flush_current()


def _configured_limits() -> tuple[float, int]:
    timeout = float(WEB_SEARCH_TIMEOUT_SECONDS)
    max_results = int(WEB_SEARCH_MAX_RESULTS)
    try:
        from utils.config_manager import ConfigManager

        cfg = ConfigManager.load_config().get("web_search") or {}
        if isinstance(cfg, dict):
            timeout = float(cfg.get("timeout_seconds", timeout))
            max_results = int(cfg.get("max_results", max_results))
    except Exception:
        pass
    return timeout, max_results


class WebSearchClient:
    def __init__(
        self,
        timeout: Optional[float] = None,
        max_results: Optional[int] = None,
        endpoint: str = WEB_SEARCH_ENDPOINT,
    ) -> None:
        cfg_timeout, cfg_results = _configured_limits()
        try:
            self.timeout = float(timeout if timeout is not None else cfg_timeout)
        except (TypeError, ValueError):
            self.timeout = float(WEB_SEARCH_TIMEOUT_SECONDS)
        try:
            self.max_results = int(max_results if max_results is not None else cfg_results)
        except (TypeError, ValueError):
            self.max_results = int(WEB_SEARCH_MAX_RESULTS)
        self.timeout = max(1.0, min(30.0, self.timeout))
        self.max_results = max(1, min(10, self.max_results))
        self.endpoint = endpoint

    def search(
        self,
        query: str,
        scope: str = "web",
        *,
        abort_event: Optional[Any] = None,
    ) -> Dict[str, Any]:
        clean_query = _normalize_text(query)
        clean_scope = str(scope or "web").strip().lower() or "web"
        if not clean_query:
            return {
                "status": "error",
                "error": "INVALID_QUERY",
                "message": "query must be non-empty",
                "results": [],
                "truncated": False,
            }
        if _aborted(abort_event):
            raise InterruptedError("web_search aborted")

        try:
            response = requests.get(
                self.endpoint,
                params={"q": clean_query},
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/124.0 Safari/537.36 NeonRoute/1.0"
                    ),
                    "Accept": "text/html,application/xhtml+xml",
                },
                timeout=self.timeout,
            )
        except requests.Timeout:
            return {
                "status": "offline",
                "error": "TIMEOUT",
                "message": f"web search timed out after {self.timeout:g}s",
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }
        except requests.ConnectionError:
            return {
                "status": "offline",
                "error": "NO_NETWORK",
                "message": "web search network is unavailable",
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }
        except requests.RequestException as exc:
            return {
                "status": "error",
                "error": "REQUEST_FAILED",
                "message": type(exc).__name__,
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }

        if _aborted(abort_event):
            raise InterruptedError("web_search aborted")
        if response.status_code != 200:
            return {
                "status": "error",
                "error": f"HTTP_{response.status_code}",
                "message": f"provider returned HTTP {response.status_code}",
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }

        parser = _DuckDuckGoHTMLParser()
        try:
            parser.feed(response.text or "")
            parser.close()
        except Exception:
            return {
                "status": "error",
                "error": "PARSER_FAILED",
                "message": "provider response could not be parsed",
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }

        all_results = [
            result
            for result in parser.results
            if result.get("title") and result.get("url")
        ]
        results = all_results[: self.max_results]
        return {
            "status": "ok",
            "query": clean_query,
            "scope": clean_scope,
            "results": [
                {
                    "title": str(item.get("title") or "")[:300],
                    "url": str(item.get("url") or "")[:1000],
                    "snippet": str(item.get("snippet") or "")[:500],
                }
                for item in results
            ],
            "truncated": len(all_results) > self.max_results,
        }


def search_web(
    query: str,
    scope: str = "web",
    *,
    timeout: Optional[float] = None,
    max_results: Optional[int] = None,
    abort_event: Optional[Any] = None,
) -> Dict[str, Any]:
    return WebSearchClient(timeout=timeout, max_results=max_results).search(
        query,
        scope,
        abort_event=abort_event,
    )


__all__ = [
    "WEB_SEARCH_ENDPOINT",
    "WebSearchClient",
    "search_web",
]

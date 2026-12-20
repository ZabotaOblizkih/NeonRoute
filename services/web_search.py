"""Read-only web search adapter with explicit offline/error statuses."""

from __future__ import annotations

import html
import logging
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import requests

from config import WEB_SEARCH_MAX_RESULTS, WEB_SEARCH_TIMEOUT_SECONDS


logger = logging.getLogger("NeonRoute.WebSearch")

WEB_SEARCH_ENDPOINT = "https://html.duckduckgo.com/html/"
DUCKDUCKGO_LITE_ENDPOINT = "https://lite.duckduckgo.com/lite/"
_RETRIABLE_HTTP_STATUSES = frozenset({202, 403, 429, 500, 502, 503, 504})
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 NeonRoute/1.0"
)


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


class _DuckDuckGoLiteHTMLParser(HTMLParser):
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
        if tag == "a" and "result-link" in classes:
            self._flush_current()
            self._current = {
                "title": "",
                "url": _normalize_url(attrs_map.get("href") or ""),
                "snippet": "",
            }
            self._in_title = True
            self._buffer = []
        elif self._current is not None and tag == "td" and "result-snippet" in classes:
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
        elif self._in_snippet and tag == "td":
            self._in_snippet = False
            if self._current is not None:
                self._current["snippet"] = _normalize_text(" ".join(self._buffer))
            self._buffer = []

    def close(self) -> None:
        super().close()
        self._flush_current()


def _parse_searxng_json(payload: Any) -> List[Dict[str, str]]:
    if not isinstance(payload, dict):
        raise ValueError("invalid searxng response")
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return []
    parsed: List[Dict[str, str]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        url = _normalize_url(item.get("url") or "")
        title = _normalize_text(item.get("title") or "")
        snippet = _normalize_text(item.get("content") or item.get("snippet") or "")
        if title and url:
            parsed.append({"title": title, "url": url, "snippet": snippet})
    return parsed


def _http_error_message(status_code: int) -> str:
    if status_code == 202:
        return "поисковый провайдер ограничил или заблокировал запрос (HTTP 202)"
    if status_code == 429:
        return "превышен лимит запросов к поисковому провайдеру (HTTP 429)"
    if status_code == 403:
        return "доступ к поисковому провайдеру отклонён (HTTP 403)"
    return f"provider returned HTTP {status_code}"


def _configured_options() -> Tuple[float, int, str, str]:
    timeout = float(WEB_SEARCH_TIMEOUT_SECONDS)
    max_results = int(WEB_SEARCH_MAX_RESULTS)
    provider = "auto"
    searxng_url = ""
    try:
        from utils.config_manager import ConfigManager

        cfg = ConfigManager.load_config().get("web_search") or {}
        if isinstance(cfg, dict):
            timeout = float(cfg.get("timeout_seconds", timeout))
            max_results = int(cfg.get("max_results", max_results))
            provider = str(cfg.get("provider", provider) or "auto").strip().lower()
            searxng_url = str(cfg.get("searxng_url", searxng_url) or "").strip()
    except Exception:
        pass
    return timeout, max_results, provider, searxng_url


class WebSearchClient:
    def __init__(
        self,
        timeout: Optional[float] = None,
        max_results: Optional[int] = None,
        endpoint: str = WEB_SEARCH_ENDPOINT,
        provider: Optional[str] = None,
        searxng_url: Optional[str] = None,
    ) -> None:
        cfg_timeout, cfg_results, cfg_provider, cfg_searxng_url = _configured_options()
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
        self._custom_endpoint = endpoint != WEB_SEARCH_ENDPOINT
        self.provider = str(provider if provider is not None else cfg_provider or "auto").strip().lower()
        self.searxng_url = str(searxng_url if searxng_url is not None else cfg_searxng_url or "").strip()

    def _build_provider_chain(self) -> List[Tuple[str, str]]:
        if self._custom_endpoint:
            return [("duckduckgo", self.endpoint)]
        if self.provider == "searxng" and self.searxng_url:
            return [("searxng", self.searxng_url)]
        if self.provider == "duckduckgo_lite":
            return [("duckduckgo_lite", DUCKDUCKGO_LITE_ENDPOINT)]
        if self.provider == "duckduckgo":
            return [("duckduckgo", self.endpoint)]

        chain: List[Tuple[str, str]] = [("duckduckgo", self.endpoint)]
        if self.searxng_url:
            chain.append(("searxng", self.searxng_url))
        chain.append(("duckduckgo_lite", DUCKDUCKGO_LITE_ENDPOINT))
        return chain

    def _search_single(
        self,
        provider_name: str,
        endpoint: str,
        clean_query: str,
        clean_scope: str,
        *,
        abort_event: Optional[Any] = None,
    ) -> Dict[str, Any]:
        if provider_name == "searxng":
            params = {"q": clean_query, "format": "json"}
            accept = "application/json"
        else:
            params = {"q": clean_query}
            accept = "text/html,application/xhtml+xml"

        try:
            response = requests.get(
                endpoint,
                params=params,
                headers={
                    "User-Agent": _DEFAULT_USER_AGENT,
                    "Accept": accept,
                },
                timeout=self.timeout,
            )
        except requests.Timeout:
            logger.warning(
                "[WebSearch] provider=%s status=TIMEOUT reason=timeout_after_%gs query=%r",
                provider_name,
                self.timeout,
                clean_query,
            )
            return {
                "status": "offline",
                "error": "TIMEOUT",
                "message": f"web search timed out after {self.timeout:g}s",
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }
        except requests.ConnectionError:
            logger.warning(
                "[WebSearch] provider=%s status=NO_NETWORK reason=connection_error query=%r",
                provider_name,
                clean_query,
            )
            return {
                "status": "offline",
                "error": "NO_NETWORK",
                "message": "web search network is unavailable",
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }
        except requests.RequestException as exc:
            logger.warning(
                "[WebSearch] provider=%s status=REQUEST_FAILED reason=%s query=%r",
                provider_name,
                type(exc).__name__,
                clean_query,
            )
            return {
                "status": "error",
                "error": "REQUEST_FAILED",
                "message": type(exc).__name__,
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }

        if _aborted(abort_event):
            raise InterruptedError("web_search aborted")
        if response.status_code != 200:
            reason = _http_error_message(response.status_code)
            logger.warning(
                "[WebSearch] provider=%s status=HTTP_%d reason=%s query=%r",
                provider_name,
                response.status_code,
                reason,
                clean_query,
            )
            return {
                "status": "error",
                "error": f"HTTP_{response.status_code}",
                "message": reason,
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }

        try:
            if provider_name == "searxng":
                raw_results = _parse_searxng_json(response.json())
            elif provider_name == "duckduckgo_lite":
                parser = _DuckDuckGoLiteHTMLParser()
                parser.feed(response.text or "")
                parser.close()
                raw_results = parser.results
            else:
                parser = _DuckDuckGoHTMLParser()
                parser.feed(response.text or "")
                parser.close()
                raw_results = parser.results
        except Exception as exc:
            logger.warning(
                "[WebSearch] provider=%s status=PARSER_FAILED reason=%s query=%r",
                provider_name,
                type(exc).__name__,
                clean_query,
            )
            return {
                "status": "error",
                "error": "PARSER_FAILED",
                "message": "provider response could not be parsed",
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": clean_query,
                "scope": clean_scope,
            }

        all_results = [
            result
            for result in raw_results
            if result.get("title") and result.get("url")
        ]
        results = all_results[: self.max_results]
        truncated = len(all_results) > self.max_results
        logger.info(
            "[WebSearch] provider=%s status=200 results=%d truncated=%s query=%r",
            provider_name,
            len(results),
            truncated,
            clean_query,
        )
        return {
            "status": "ok",
            "provider": provider_name,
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
            "truncated": truncated,
        }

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

        chain = self._build_provider_chain()
        last_result: Optional[Dict[str, Any]] = None
        for idx, (provider_name, endpoint) in enumerate(chain):
            if _aborted(abort_event):
                raise InterruptedError("web_search aborted")
            result = self._search_single(
                provider_name,
                endpoint,
                clean_query,
                clean_scope,
                abort_event=abort_event,
            )
            if result["status"] == "ok" or result["status"] == "offline":
                return result
            last_result = result
            err_code = str(result.get("error") or "")
            is_retriable = err_code.startswith("HTTP_") and int(err_code[5:]) in _RETRIABLE_HTTP_STATUSES
            if not is_retriable or idx + 1 >= len(chain):
                return result
            next_provider = chain[idx + 1][0]
            logger.info(
                "[WebSearch] fallback %s -> %s (reason=%s)",
                provider_name,
                next_provider,
                err_code,
            )
        return last_result or {
            "status": "error",
            "error": "NO_PROVIDER",
            "message": "no web search provider available",
            "results": [],
            "truncated": False,
            "query": clean_query,
            "scope": clean_scope,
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

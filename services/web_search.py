"""Smart read-only web search router with cooldowns, API fallbacks, and explicit degradation statuses."""

from __future__ import annotations

import copy
import html
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from html.parser import HTMLParser
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse, urlunparse

import requests

from config import WEB_SEARCH_MAX_RESULTS, WEB_SEARCH_TIMEOUT_SECONDS
from services.secret_vault import (
    clear_tavily_key as _vault_clear_tavily_key,
    get_tavily_key as _vault_get_tavily_key,
    get_tavily_key_info as _vault_get_tavily_key_info,
    mask_secret,
    save_tavily_key as _vault_save_tavily_key,
)
from services.webpage_fetcher import fetch_webpage, is_captcha_or_sso_url


logger = logging.getLogger("NeonRoute.WebSearch")

WEB_SEARCH_ENDPOINT = "https://html.duckduckgo.com/html/"
DUCKDUCKGO_LITE_ENDPOINT = "https://lite.duckduckgo.com/lite/"
WIKIPEDIA_RU_API = "https://ru.wikipedia.org/w/api.php"
WIKIPEDIA_EN_API = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
OPENLIBRARY_API = "https://openlibrary.org/search.json"
GITHUB_SEARCH_API = "https://api.github.com/search/repositories"

TAVILY_API_URL = "https://api.tavily.com/search"
BRAVE_API_URL = "https://api.search.brave.com/res/v1/web/search"
EXA_API_URL = "https://api.exa.ai/search"

DEFAULT_COOLDOWN_SECONDS = 300.0
DEFAULT_CACHE_TTL_SECONDS = 300.0
DEFAULT_FALLBACK_TIMEOUT_SECONDS = 4.0
MIN_FALLBACK_TIMEOUT_SECONDS = 1.0
MAX_FALLBACK_TIMEOUT_SECONDS = 5.0
MAX_FALLBACK_SOURCES = 3

PROVIDER_MODE_AUTO = "auto"
PROVIDER_MODE_DDG_ONLY = "ddg_only"
PROVIDER_MODE_TAVILY_ONLY = "tavily_only"
PROVIDER_MODES = (PROVIDER_MODE_AUTO, PROVIDER_MODE_DDG_ONLY, PROVIDER_MODE_TAVILY_ONLY)
PROVIDER_MODE_LABELS = {
    PROVIDER_MODE_AUTO: "Авто (DDG → Tavily)",
    PROVIDER_MODE_DDG_ONLY: "Только DuckDuckGo",
    PROVIDER_MODE_TAVILY_ONLY: "Только Tavily",
}

BASE_SNIPPET_THRESHOLD = 140
LIST_SNIPPET_THRESHOLD = 240
MAX_FETCH_CANDIDATES = 3
MIN_NON_SOCIAL_KEEP = 2

WEB_SEARCH_ENABLED_ENV = "WEB_SEARCH_ENABLED"
WEB_SEARCH_PROVIDER_MODE_ENV = "WEB_SEARCH_PROVIDER_MODE"
TAVILY_SEARCH_DEPTH_ENV = "TAVILY_SEARCH_DEPTH"
TAVILY_DEPTH_BASIC = "basic"
TAVILY_DEPTH_ADVANCED = "advanced"
TAVILY_DEPTHS = (TAVILY_DEPTH_BASIC, TAVILY_DEPTH_ADVANCED)

# Social/blog domains are only removed when a reference/profile intent is
# present AND enough non-social results survive (see filter_domains_conditional).
SOCIAL_DOMAINS = frozenset(
    {
        "facebook.com",
        "blogspot.com",
        "reddit.com",
        "x.com",
        "twitter.com",
        "tiktok.com",
        "instagram.com",
        "medium.com",
        "tumblr.com",
        "vk.com",
        "dzen.ru",
        "livejournal.com",
    }
)

class _ExtendableDomainSet(set):
    """Set that also accepts list-style append/extend for configuration helpers."""

    def append(self, value: str) -> None:
        self.add(value)

    def extend(self, values: Any) -> None:
        self.update(values)


# Mutable/extendable on purpose: callers may add domains or host prefixes.
PROFILE_HINTS = _ExtendableDomainSet({
    # Encyclopedias and fan wikis
    "wikipedia.org",
    "wikiwand.com",
    "britannica.com",
    "fandom.com",
    # Technical documentation and code
    "github.com",
    "stackoverflow.com",
    "stackexchange.com",
    "docs.python.org",
    "developer.mozilla.org",
    "readthedocs.io",
    "pypi.org",
    "docs.",
    "developer.",
    # Cinema and reference databases
    "imdb.com",
    "rottentomatoes.com",
    "themoviedb.org",
    "kinopoisk.ru",
    "comicvine.gamespot.com",
    "myanimelist.net",
    "anilist.co",
})

_SERVICE_TITLE_PREFIXES = (
    "категория:",
    "category:",
    "служебная:",
    "special:",
)
_SERVICE_PATH_SEGMENTS = frozenset({"tag", "tags", "search"})
_LIST_QUERY_RE = re.compile(
    r"(?:персонаж|геро|список|состав|обзор|\bcast\b|\bcharacters?\b|\blist\b)",
    re.IGNORECASE,
)

_COOLDOWN_HTTP_STATUSES = frozenset({202, 401, 403, 429})
_REDIRECT_HTTP_STATUSES = frozenset({301, 302, 303, 307, 308})
_CACHEABLE_STATUSES = frozenset({"ok"})

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 NeonRoute/1.0"
)
_API_USER_AGENT = "NeonRoute/1.0 (local-assistant; read-only search router)"

_EXPLICIT_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.IGNORECASE)
_CYRILLIC_RE = re.compile(r"[а-яёА-ЯЁ]")
_LATIN_RE = re.compile(r"[a-zA-Z]")

_NOISE_PHRASES = (
    "смотреть онлайн",
    "в хорошем качестве",
    "watch online",
    "free download",
)
_NOISE_WORDS = frozenset(
    {
        "фильм",
        "фильма",
        "фильмы",
        "кино",
        "сериал",
        "озвучка",
        "озвучке",
        "озвучкой",
        "рецензия",
        "рецензии",
        "отзывы",
        "отзыв",
        "онлайн",
        "скачать",
        "торрент",
        "бесплатно",
        "трейлер",
        "review",
        "reviews",
        "movie",
        "trailer",
        "download",
        "dub",
        "sub",
    }
)

_VOLATILE_PATTERNS = (
    r"\bцен(?:а|ы|у|ой|е|ам|ах|ами)?\b",
    r"\bстоимост\w*",
    r"\bсколько стоит\b",
    r"\bкупить\b",
    r"\bпрайс\w*",
    r"\bскидк\w*",
    r"\bраспродаж\w*",
    r"\bруб(?:ль|ля|лей|лям|лях|лями|\.)?\b",
    r"\bдоллар\w*",
    r"\bевро\b",
    r"\bкурс(?:а|ы)?\s+(?:валют|доллара|евро|рубля)\b",
    r"\bотзыв\w*",
    r"\bрецензи\w*",
    r"\bрейтинг\w*",
    r"\bоценк\w*",
    r"\bновост\w*",
    r"\bсегодня\b",
    r"\bвчера\b",
    r"\bзавтра\b",
    r"\bсейчас\b",
    r"\bсвеж(?:ий|ая|ее|ие|их|им)\b",
    r"\bрасписани\w*",
    r"\bафиш\w*",
    r"\bпогод\w*",
    r"\bпрогноз\w*",
    r"\bprice[s]?\b",
    r"\bcost[s]?\b",
    r"\bbuy\b",
    r"\bshop\b",
    r"\bstore\b",
    r"\bdiscount[s]?\b",
    r"\breview[s]?\b",
    r"\brating[s]?\b",
    r"\bnews\b",
    r"\btoday\b",
    r"\byesterday\b",
    r"\blatest\b",
    r"\bbreaking\b",
    r"\bstock price\b",
    r"\bcurrent price\b",
)
_VOLATILE_RE = re.compile("|".join(_VOLATILE_PATTERNS), re.IGNORECASE)

_CODE_KEYWORDS = (
    "github",
    "гитхаб",
    "репозитори",
    "repo",
    "код",
    "code",
    "библиотека",
    "библиотеку",
    "library",
    "sdk",
    "api",
    "cli",
    "пакет",
    "package",
    "pip",
    "npm",
    "crate",
    "python",
    "rust",
    "typescript",
    "javascript",
    "golang",
    "c++",
    "исходник",
    "open source",
    "framework",
    "фреймворк",
    "module",
    "плагин",
    "plugin",
    "gitflic",
    "gitverse",
)

_BOOK_KEYWORDS = (
    "книга",
    "книги",
    "книгу",
    "роман",
    "автор",
    "писател",
    "повест",
    "рассказ",
    "сборник",
    "издани",
    "isbn",
    "фантастик",
    "библиограф",
    "book",
    "books",
    "novel",
    "author",
    "writer",
    "fantlab",
    "openlibrary",
)

_STATE_LOCK = threading.Lock()
_COOLDOWN_STATE: Dict[str, Tuple[float, str]] = {}
_RESULT_CACHE: Dict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]] = {}


def reset_web_search_state() -> None:
    """Clears in-memory cooldowns and result cache (intended for tests/isolation)."""
    with _STATE_LOCK:
        _COOLDOWN_STATE.clear()
        _RESULT_CACHE.clear()


def _provider_cooldown_key(provider_name: str) -> str:
    name = str(provider_name or "").strip().lower()
    if name in ("duckduckgo", "duckduckgo_lite", "ddg"):
        return "duckduckgo"
    return name


def _get_cooldown(provider_name: str) -> Optional[str]:
    key = _provider_cooldown_key(provider_name)
    now = time.monotonic()
    with _STATE_LOCK:
        entry = _COOLDOWN_STATE.get(key)
        if not entry:
            return None
        expires_at, reason = entry
        if now >= expires_at:
            _COOLDOWN_STATE.pop(key, None)
            return None
        return reason


def _set_cooldown(
    provider_name: str,
    reason: str,
    ttl_seconds: float,
    trace_id: str,
) -> None:
    key = _provider_cooldown_key(provider_name)
    ttl = max(1.0, float(ttl_seconds))
    expires_at = time.monotonic() + ttl
    with _STATE_LOCK:
        _COOLDOWN_STATE[key] = (expires_at, reason)
    logger.warning(
        "[WebSearch] trace_id=%s event=cooldown_set provider=%s reason=%s ttl_s=%.0f",
        trace_id,
        key,
        reason,
        ttl,
    )


def get_provider_cooldown_remaining(provider_name: str) -> float:
    """Seconds left in a provider cooldown (0.0 when the provider is available)."""
    key = _provider_cooldown_key(provider_name)
    now = time.monotonic()
    with _STATE_LOCK:
        entry = _COOLDOWN_STATE.get(key)
        if not entry:
            return 0.0
        expires_at, _reason = entry
        if now >= expires_at:
            _COOLDOWN_STATE.pop(key, None)
            return 0.0
        return max(0.0, expires_at - now)


def clear_provider_cooldown(provider_name: str) -> None:
    """Clears a provider cooldown (used after a BYOK key is saved or removed)."""
    key = _provider_cooldown_key(provider_name)
    with _STATE_LOCK:
        _COOLDOWN_STATE.pop(key, None)


def _get_cached_result(cache_key: Tuple[Any, ...]) -> Optional[Dict[str, Any]]:
    now = time.monotonic()
    with _STATE_LOCK:
        entry = _RESULT_CACHE.get(cache_key)
        if not entry:
            return None
        expires_at, payload = entry
        if now >= expires_at:
            _RESULT_CACHE.pop(cache_key, None)
            return None
        return copy.deepcopy(payload)


def _set_cached_result(
    cache_key: Tuple[Any, ...],
    payload: Dict[str, Any],
    ttl_seconds: float,
) -> None:
    status = str(payload.get("status") or "").strip().lower()
    if status not in _CACHEABLE_STATUSES:
        return
    ttl = max(1.0, float(ttl_seconds))
    with _STATE_LOCK:
        _RESULT_CACHE[cache_key] = (time.monotonic() + ttl, copy.deepcopy(payload))


def _aborted(abort_event: Optional[Any]) -> bool:
    if abort_event is None:
        return False
    try:
        return bool(abort_event.is_set())
    except Exception:
        return False


def _normalize_text(value: str) -> str:
    return " ".join(html.unescape(str(value or "")).split())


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


def _dedup_url_key(raw_url: str) -> str:
    parsed = urlparse(canonicalize_url(raw_url))
    if not parsed.netloc:
        return ""
    path = parsed.path.rstrip("/")
    # http/https and www variants of the same page are the same result.
    return f"{parsed.netloc.lower()}{path}?{parsed.query}"


def canonicalize_url(raw_url: str) -> str:
    """Returns an http(s) URL with a lower-case host, no ``www.`` and no trailing slash."""
    value = _normalize_url(raw_url)
    if not value:
        return ""
    try:
        parsed = urlparse(value)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            return ""
        host = (parsed.hostname or "").lower().rstrip(".")
        if host.startswith("www."):
            host = host[4:]
        if not host:
            return ""
        try:
            port = parsed.port
        except ValueError:
            return ""
        netloc = host
        if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
            netloc = f"{host}:{port}"
        path = parsed.path or ""
        if path:
            path = path.rstrip("/")
        return urlunparse((scheme, netloc, path, "", parsed.query, ""))
    except Exception:
        return ""


def _result_host(item: Dict[str, Any]) -> str:
    url = canonicalize_url(str(item.get("url") or ""))
    if not url:
        return ""
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _host_matches(host: str, domains: Any) -> bool:
    if not host:
        return False
    for raw in domains or ():
        hint = str(raw or "").strip().lower().rstrip(".")
        if not hint:
            continue
        if hint.endswith("."):
            # Host prefix hint such as "docs." or "developer.".
            if host.startswith(hint):
                return True
        elif host == hint or host.endswith("." + hint):
            return True
    return False


def is_social_domain(host_or_url: str) -> bool:
    host = str(host_or_url or "").strip().lower()
    if "://" in host:
        host = (urlparse(host).hostname or "").lower()
    host = host.removeprefix("www.")
    return _host_matches(host, SOCIAL_DOMAINS)


def is_profile_domain(host_or_url: str) -> bool:
    host = str(host_or_url or "").strip().lower()
    if "://" in host:
        host = (urlparse(host).hostname or "").lower()
    host = host.removeprefix("www.")
    return _host_matches(host, PROFILE_HINTS)


def is_service_page(item: Dict[str, Any]) -> bool:
    """Detects category/special/search/tag utility pages that are poor fetch targets."""
    title = _normalize_text(str(item.get("title") or "")).lower()
    if title.startswith(_SERVICE_TITLE_PREFIXES):
        return True
    url = canonicalize_url(str(item.get("url") or ""))
    if not url:
        return False
    path = urlparse(url).path or ""
    segments = [
        unquote(segment).strip().lower()
        for segment in path.split("/")
        if segment.strip()
    ]
    return any(segment in _SERVICE_PATH_SEGMENTS for segment in segments)


def is_list_query(query: str) -> bool:
    """List/overview queries need richer snippets before they are useful."""
    return bool(_LIST_QUERY_RE.search(str(query or "")))


def _is_technical_query(query: str) -> bool:
    low = str(query or "").lower()
    if not low:
        return False
    if any(str(keyword).lower() in low for keyword in _CODE_KEYWORDS):
        return True
    technical_terms = (
        "ошибк",
        "error",
        "traceback",
        "exception",
        "docs",
        "документац",
        "python",
        "javascript",
        "typescript",
        "sql",
        "docker",
        "linux",
        "bash",
        "powershell",
        "regex",
        "установ",
        "конфиг",
    )
    return any(term in low for term in technical_terms)


def _score_result(item: Dict[str, Any], query: str, position: int = 0) -> float:
    """Internal ranking score: utility pages and (for tech queries) social noise sink."""
    score = 1.0 - (position * 0.001)
    if is_service_page(item):
        score -= 5.0
    host = _result_host(item)
    if host and is_social_domain(host):
        score -= 0.35 if _is_technical_query(query) else 0.2
    if host and is_profile_domain(host):
        score += 0.2
    return score


def filter_domains_conditional(
    results: List[Dict[str, Any]],
    profile_count: Optional[int] = None,
    non_social_count: Optional[int] = None,
    min_keep: int = MIN_NON_SOCIAL_KEEP,
) -> List[Dict[str, Any]]:
    """Removes social/blog results only when a profile intent and safe spare list exist.

    Social results are dropped only if ``profile_count > 0`` and there are at
    least ``min_keep`` non-social results.  In every other case the input list is
    returned unchanged, which prevents over-aggressive emptying of thin SERPs.
    """
    items = list(results or [])
    if profile_count is None:
        profile_count = sum(1 for item in items if _host_matches(_result_host(item), PROFILE_HINTS))
    if non_social_count is None:
        non_social_count = sum(1 for item in items if not is_social_domain(_result_host(item)))
    try:
        keep_floor = max(0, int(min_keep))
        profiles = int(profile_count)
        non_social = int(non_social_count)
    except (TypeError, ValueError):
        keep_floor, profiles, non_social = MIN_NON_SOCIAL_KEEP, 0, 0
    if profiles <= 0 or non_social < keep_floor:
        return items
    return [item for item in items if not is_social_domain(_result_host(item))]


def select_needs_fetch(
    results: List[Dict[str, Any]],
    blocked: bool,
    query: str,
) -> Tuple[bool, List[Dict[str, Any]]]:
    """Returns (needs_fetch, fetch_candidates) using an adaptive snippet threshold."""
    if blocked or not results:
        return False, []
    eligible = [item for item in results if not is_service_page(item)]
    if not eligible:
        return False, []
    threshold = LIST_SNIPPET_THRESHOLD if is_list_query(query) else BASE_SNIPPET_THRESHOLD
    lengths = [len(str(item.get("snippet") or "")) for item in results]
    average = (sum(lengths) / len(lengths)) if lengths else 0.0
    needs_fetch = average < float(threshold)
    candidates = copy.deepcopy(eligible[:MAX_FETCH_CANDIDATES])
    return needs_fetch, candidates


def _normalize_result_item(
    item: Any,
    *,
    default_source: str = "unknown",
    force_fallback: Optional[bool] = None,
) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    url = canonicalize_url(str(item.get("url") or ""))
    title = _normalize_text(str(item.get("title") or ""))[:300]
    if not url or not title:
        return None
    fallback = bool(item.get("fallback", False)) if force_fallback is None else bool(force_fallback)
    return {
        "title": title,
        "url": url,
        "snippet": _normalize_text(str(item.get("snippet") or ""))[:500],
        "source": str(item.get("source") or default_source),
        "fallback": fallback,
    }


def _postprocess_results(
    query: str,
    raw_results: Any,
    max_results: int,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool, bool]:
    """Canonicalize/dedupe, apply conditional domain trimming, score and pick fetch candidates."""
    limit = max(1, int(max_results))
    unique: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_results if isinstance(raw_results, list) else []:
        item = _normalize_result_item(raw)
        if item is None:
            continue
        key = _dedup_url_key(item["url"])
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(item)

    profile_count = sum(1 for item in unique if is_profile_domain(_result_host(item)))
    non_social_count = sum(1 for item in unique if not is_social_domain(_result_host(item)))
    technical = _is_technical_query(query)
    # Technical/non-reference intents keep social results but rank them lower.
    filtered = unique if technical else filter_domains_conditional(
        unique,
        profile_count=profile_count,
        non_social_count=non_social_count,
    )
    scored = [
        (item, _score_result(item, query, index))
        for index, item in enumerate(filtered)
    ]
    scored.sort(key=lambda pair: pair[1], reverse=True)
    final = [item for item, _score in scored][:limit]
    truncated = len(unique) > limit or len(filtered) > limit
    needs_fetch, candidates = select_needs_fetch(final, blocked=False, query=query)
    return final, candidates, needs_fetch, truncated


def _sanitize_location_for_log(raw_location: str) -> str:
    """Strips query/fragment tokens from redirect Location before logging."""
    value = str(raw_location or "").strip()
    if not value:
        return ""
    try:
        parsed = urlparse(value)
    except Exception:
        return "<invalid_location>"
    if not parsed.scheme and not parsed.netloc:
        return parsed.path[:200]
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"[:200]


def _response_body_size(response: Any) -> int:
    raw = getattr(response, "content", None)
    if isinstance(raw, (bytes, bytearray)):
        return len(raw)
    text = getattr(response, "text", None)
    if isinstance(text, str):
        return len(text.encode("utf-8", errors="ignore"))
    return 0


def _decode_json_utf8(response: Any) -> Any:
    """Decodes JSON strictly as UTF-8 when raw bytes are available."""
    raw = getattr(response, "content", None)
    if isinstance(raw, (bytes, bytearray)) and raw:
        return json.loads(bytes(raw).decode("utf-8"))
    if hasattr(response, "json") and callable(response.json):
        return response.json()
    text = getattr(response, "text", "")
    return json.loads(text)


def _extract_explicit_url(query: str) -> Optional[str]:
    match = _EXPLICIT_URL_RE.search(query or "")
    if not match:
        return None
    candidate = match.group(0).rstrip(".,;:!?")
    parsed = urlparse(candidate)
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return candidate
    return None


def normalize_search_query(query: str) -> str:
    """Removes conversational/media noise words while preserving meaningful terms."""
    cleaned = _normalize_text(query)
    if not cleaned:
        return ""
    lowered = cleaned
    for phrase in _NOISE_PHRASES:
        lowered = re.sub(re.escape(phrase), " ", lowered, flags=re.IGNORECASE)
    tokens = lowered.split()
    kept: List[str] = []
    for token in tokens:
        bare = token.strip(".,;:!?()[]{}\"'«»—–-").lower()
        if not bare:
            continue
        if bare in _NOISE_WORDS:
            continue
        kept.append(token.strip(".,;:!?()[]{}\"'«»"))
    normalized = " ".join(kept).strip()
    return normalized or cleaned


def _is_volatile_query(query_original: str) -> bool:
    return bool(_VOLATILE_RE.search(query_original or ""))


def _select_fallback_chain(query_original: str, query_normalized: str) -> List[str]:
    """Selects up to MAX_FALLBACK_SOURCES open reference sources for the query."""
    if _is_volatile_query(query_original):
        return []

    low = f"{query_original} {query_normalized}".lower()
    if any(kw in low for kw in _CODE_KEYWORDS):
        return ["github", "wikipedia_en", "wikipedia_ru"][:MAX_FALLBACK_SOURCES]
    if any(kw in low for kw in _BOOK_KEYWORDS):
        return ["openlibrary", "wikipedia_ru", "wikidata"][:MAX_FALLBACK_SOURCES]

    cyr_count = len(_CYRILLIC_RE.findall(query_normalized))
    lat_count = len(_LATIN_RE.findall(query_normalized))
    if lat_count > cyr_count:
        return ["wikipedia_en", "wikipedia_ru", "wikidata"][:MAX_FALLBACK_SOURCES]
    return ["wikipedia_ru", "wikipedia_en", "wikidata"][:MAX_FALLBACK_SOURCES]


def _make_stub_marker(status_code: int, location: str = "") -> str:
    if status_code == 202:
        return "challenge_http_202"
    if status_code in _REDIRECT_HTTP_STATUSES and location and is_captcha_or_sso_url(location):
        return "captcha_or_sso_redirect"
    if status_code == 401:
        return "unauthorized_401"
    if status_code == 403:
        return "forbidden_403"
    if status_code == 429:
        return "rate_limited_429"
    return f"http_{status_code}"


def _http_error_message(status_code: int) -> str:
    if status_code == 202:
        return "поисковый провайдер ограничил или заблокировал запрос (HTTP 202)"
    if status_code == 429:
        return "превышен лимит запросов к поисковому провайдеру (HTTP 429)"
    if status_code == 403:
        return "доступ к поисковому провайдеру отклонён (HTTP 403)"
    if status_code == 401:
        return "доступ к поисковому провайдеру требует авторизации (HTTP 401)"
    return f"provider returned HTTP {status_code}"


def _build_item(
    *,
    source: str,
    fallback: bool,
    title: str,
    url: str,
    snippet: str,
) -> Dict[str, Any]:
    return {
        "source": source,
        "fallback": bool(fallback),
        "title": _normalize_text(title)[:300],
        "url": canonicalize_url(url)[:1000],
        "snippet": _normalize_text(snippet)[:500],
    }


def _dedup_items(items: List[Dict[str, Any]], max_results: int) -> Tuple[List[Dict[str, Any]], bool]:
    seen = set()
    unique: List[Dict[str, Any]] = []
    for item in items:
        url = item.get("url") or ""
        title = item.get("title") or ""
        if not url or not title:
            continue
        key = _dedup_url_key(url)
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(item)
    truncated = len(unique) > max_results
    return unique[:max_results], truncated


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


def _parse_wikipedia_opensearch(payload: Any, source: str) -> List[Dict[str, Any]]:
    if not isinstance(payload, list) or len(payload) < 4:
        raise ValueError("invalid wikipedia opensearch response")
    titles, descriptions, urls = payload[1], payload[2], payload[3]
    if not (isinstance(titles, list) and isinstance(descriptions, list) and isinstance(urls, list)):
        raise ValueError("invalid wikipedia opensearch fields")
    items: List[Dict[str, Any]] = []
    for title, desc, url in zip(titles, descriptions, urls):
        t = _normalize_text(title)
        u = _normalize_url(url)
        if t and u:
            items.append(
                _build_item(
                    source=source,
                    fallback=True,
                    title=t,
                    url=u,
                    snippet=str(desc or ""),
                )
            )
    return items


def _parse_wikidata_search(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError("invalid wikidata response")
    raw = payload.get("search")
    if not isinstance(raw, list):
        return []
    items: List[Dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        entity_id = str(entry.get("id") or "").strip()
        label = _normalize_text(entry.get("label") or entity_id)
        desc = _normalize_text(entry.get("description") or "")
        url = str(entry.get("concepturi") or "").strip()
        if not url and entity_id:
            url = f"https://www.wikidata.org/wiki/{entity_id}"
        if label and url:
            items.append(
                _build_item(
                    source="wikidata",
                    fallback=True,
                    title=label,
                    url=url,
                    snippet=desc,
                )
            )
    return items


def _parse_openlibrary_search(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError("invalid openlibrary response")
    docs = payload.get("docs")
    if not isinstance(docs, list):
        return []
    items: List[Dict[str, Any]] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        title = _normalize_text(doc.get("title") or "")
        key = str(doc.get("key") or "").strip()
        if not title or not key:
            continue
        url = f"https://openlibrary.org{key}" if key.startswith("/") else f"https://openlibrary.org/{key}"
        authors = doc.get("author_name") or []
        year = doc.get("first_publish_year")
        snippet_parts: List[str] = []
        if isinstance(authors, list) and authors:
            snippet_parts.append(", ".join(str(a) for a in authors[:3]))
        if year:
            snippet_parts.append(str(year))
        items.append(
            _build_item(
                source="openlibrary",
                fallback=True,
                title=title,
                url=url,
                snippet=" — ".join(snippet_parts),
            )
        )
    return items


def _parse_github_search(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError("invalid github response")
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        return []
    items: List[Dict[str, Any]] = []
    for repo in raw_items:
        if not isinstance(repo, dict):
            continue
        full_name = _normalize_text(repo.get("full_name") or repo.get("name") or "")
        html_url = _normalize_url(repo.get("html_url") or "")
        if not full_name or not html_url:
            continue
        desc = _normalize_text(repo.get("description") or "")
        stars = repo.get("stargazers_count")
        snippet = f"{desc} (★ {stars})".strip() if isinstance(stars, int) and desc else (desc or f"GitHub repository (★ {stars})" if isinstance(stars, int) else "")
        items.append(
            _build_item(
                source="github",
                fallback=True,
                title=full_name,
                url=html_url,
                snippet=snippet,
            )
        )
    return items


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on", "вкл"):
            return True
        if low in ("0", "false", "no", "off", "выкл"):
            return False
    return default


def _load_config_safe() -> Dict[str, Any]:
    try:
        from utils.config_manager import ConfigManager

        data = ConfigManager.load_config()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_web_search_config() -> Dict[str, Any]:
    cfg = _load_config_safe().get("web_search")
    return cfg if isinstance(cfg, dict) else {}


def normalize_provider_mode(value: Any, default: str = PROVIDER_MODE_AUTO) -> str:
    raw = str(value or "").strip().lower()
    aliases = {
        "auto": PROVIDER_MODE_AUTO,
        "ddg_only": PROVIDER_MODE_DDG_ONLY,
        "duckduckgo": PROVIDER_MODE_DDG_ONLY,
        "duckduckgo_lite": PROVIDER_MODE_DDG_ONLY,
        "searxng": PROVIDER_MODE_DDG_ONLY,
        "tavily_only": PROVIDER_MODE_TAVILY_ONLY,
        "tavily": PROVIDER_MODE_TAVILY_ONLY,
    }
    return aliases.get(raw, default)


def is_web_search_enabled() -> bool:
    """Global hard switch. Environment variable overrides persisted config."""
    env_value = str(os.environ.get(WEB_SEARCH_ENABLED_ENV, "") or "").strip()
    if env_value:
        return _coerce_bool(env_value, True)
    cfg = _load_config_safe()
    ws = cfg.get("web_search")
    if isinstance(ws, dict) and "enabled" in ws:
        return _coerce_bool(ws.get("enabled"), True)
    if "web_search_enabled" in cfg:
        return _coerce_bool(cfg.get("web_search_enabled"), True)
    return True


def get_web_search_provider_mode() -> str:
    """Effective route mode: auto, ddg_only or tavily_only."""
    env_value = str(os.environ.get(WEB_SEARCH_PROVIDER_MODE_ENV, "") or "").strip()
    if env_value:
        return normalize_provider_mode(env_value)
    ws = _load_web_search_config()
    if "provider_mode" in ws:
        return normalize_provider_mode(ws.get("provider_mode"))
    # Backward compatibility with the previous single "provider" setting.
    return normalize_provider_mode(ws.get("provider"), PROVIDER_MODE_AUTO)


def get_tavily_search_depth() -> str:
    env_value = str(os.environ.get(TAVILY_SEARCH_DEPTH_ENV, "") or "").strip().lower()
    if env_value in TAVILY_DEPTHS:
        return env_value
    ws = _load_web_search_config()
    value = str(ws.get("tavily_search_depth", TAVILY_DEPTH_BASIC) or TAVILY_DEPTH_BASIC).strip().lower()
    return value if value in TAVILY_DEPTHS else TAVILY_DEPTH_BASIC


def set_web_search_enabled(enabled: bool) -> bool:
    """Persists the UI switch so it survives application restarts."""
    from utils.config_manager import ConfigManager

    ConfigManager.update_web_search_settings(enabled=bool(enabled))
    return bool(enabled)


def set_web_search_provider_mode(mode: str) -> str:
    from utils.config_manager import ConfigManager

    normalized = normalize_provider_mode(mode, default="")
    if not normalized:
        raise ValueError(f"unsupported web search provider mode: {mode!r}")
    ConfigManager.update_web_search_settings(provider_mode=normalized, provider=normalized)
    return normalized


def set_tavily_search_depth(depth: str) -> str:
    from utils.config_manager import ConfigManager

    normalized = str(depth or "").strip().lower()
    if normalized not in TAVILY_DEPTHS:
        raise ValueError(f"unsupported Tavily search depth: {depth!r}")
    ConfigManager.update_web_search_settings(tavily_search_depth=normalized)
    return normalized


def get_tavily_api_key() -> str:
    """Effective Tavily key: environment variable, otherwise encrypted vault."""
    return _vault_get_tavily_key()


def get_tavily_key_info() -> Dict[str, Any]:
    """Masked key metadata for UI/status (source env/vault/none)."""
    return _vault_get_tavily_key_info()


def save_tavily_api_key(value: str) -> bool:
    """Saves a non-empty key to the vault and clears any old Tavily cooldown."""
    saved = _vault_save_tavily_key(value)
    if saved:
        clear_provider_cooldown("tavily")
    return saved


def clear_tavily_api_key() -> bool:
    cleared = _vault_clear_tavily_key()
    clear_provider_cooldown("tavily")
    return cleared


def get_web_search_status() -> Dict[str, Any]:
    """Aggregated state for the header menu and settings page."""
    enabled = is_web_search_enabled()
    mode = get_web_search_provider_mode()
    key_info = get_tavily_key_info()
    key_configured = bool(key_info.get("configured"))
    ddg_cooldown = get_provider_cooldown_remaining("duckduckgo")
    tavily_cooldown = get_provider_cooldown_remaining("tavily")
    key_source = str(key_info.get("source") or "none")
    key_source_label = {"env": "env", "vault": "vault", "none": "не задан"}.get(key_source, "не задан")

    if not enabled:
        status_text = "Disabled"
    elif ddg_cooldown > 0:
        status_text = f"DDG cooldown ({int(math.ceil(ddg_cooldown))} с)"
        if mode in (PROVIDER_MODE_AUTO, PROVIDER_MODE_TAVILY_ONLY) and key_configured:
            status_text += " · Tavily BYOK active"
    elif mode == PROVIDER_MODE_DDG_ONLY:
        status_text = "DuckDuckGo only"
    elif mode == PROVIDER_MODE_TAVILY_ONLY:
        status_text = "Tavily BYOK active" if key_configured else "Tavily key not set"
    elif key_configured:
        status_text = "DuckDuckGo primary · Tavily BYOK active (резерв)"
    else:
        status_text = "DuckDuckGo primary · Tavily key not set"
    if tavily_cooldown > 0:
        status_text += f" · Tavily cooldown ({int(math.ceil(tavily_cooldown))} с)"

    return {
        "enabled": enabled,
        "provider_mode": mode,
        "provider_mode_label": PROVIDER_MODE_LABELS.get(mode, mode),
        "status_text": status_text,
        "ddg_cooldown_remaining_s": ddg_cooldown,
        "tavily_cooldown_remaining_s": tavily_cooldown,
        "key_configured": key_configured,
        "key_source": key_source,
        "key_source_label": key_source_label,
        "key_masked": str(key_info.get("masked") or ""),
        "vault_configured": bool(key_info.get("vault_configured")),
        "env_override": bool(key_info.get("env_override")),
        "enabled_env_override": bool(str(os.environ.get(WEB_SEARCH_ENABLED_ENV, "") or "").strip()),
    }


def test_tavily_api_key(api_key: Optional[str] = None, timeout: Optional[float] = None) -> Dict[str, Any]:
    """Checks a Tavily key with a tiny request; returns OK/401 style status without leaks."""
    key = str(api_key or "").strip() or get_tavily_api_key()
    if not key:
        return {
            "ok": False,
            "status": "missing",
            "http_status": None,
            "message": "Ключ Tavily не задан.",
        }
    effective_timeout = float(timeout) if timeout is not None else float(WEB_SEARCH_TIMEOUT_SECONDS)
    try:
        response = requests.post(
            TAVILY_API_URL,
            json={
                "api_key": key,
                "query": "NeonRoute connection test",
                "search_depth": TAVILY_DEPTH_BASIC,
                "max_results": 1,
            },
            headers={"User-Agent": _API_USER_AGENT},
            timeout=max(1.0, min(30.0, effective_timeout)),
        )
    except requests.Timeout:
        return {
            "ok": False,
            "status": "timeout",
            "http_status": None,
            "message": "Проверка ключа Tavily превысила таймаут.",
        }
    except requests.RequestException as exc:
        return {
            "ok": False,
            "status": "network_error",
            "http_status": None,
            "message": f"Сеть недоступна: {type(exc).__name__}",
        }
    status_code = int(getattr(response, "status_code", 0) or 0)
    if status_code == 200:
        return {
            "ok": True,
            "status": "OK",
            "http_status": 200,
            "message": "Ключ Tavily валиден (OK).",
        }
    if status_code == 401:
        return {
            "ok": False,
            "status": "401",
            "http_status": 401,
            "message": "Недействительный ключ Tavily (HTTP 401).",
        }
    return {
        "ok": False,
        "status": str(status_code) if status_code else "error",
        "http_status": status_code or None,
        "message": f"Проверка ключа Tavily вернула HTTP {status_code or 'error'}.",
    }


def _configured_options() -> Tuple[float, int, str, str, float, float, str, str, bool]:
    timeout = float(WEB_SEARCH_TIMEOUT_SECONDS)
    max_results = int(WEB_SEARCH_MAX_RESULTS)
    provider = "auto"
    searxng_url = ""
    cooldown_seconds = DEFAULT_COOLDOWN_SECONDS
    cache_ttl_seconds = DEFAULT_CACHE_TTL_SECONDS
    ws = _load_web_search_config()
    try:
        if isinstance(ws, dict):
            timeout = float(ws.get("timeout_seconds", timeout))
            max_results = int(ws.get("max_results", max_results))
            provider = str(ws.get("provider", provider) or "auto").strip().lower()
            searxng_url = str(ws.get("searxng_url", searxng_url) or "").strip()
            cooldown_seconds = float(ws.get("cooldown_seconds", cooldown_seconds))
            cache_ttl_seconds = float(ws.get("cache_ttl_seconds", cache_ttl_seconds))
    except (TypeError, ValueError):
        pass
    provider_mode = get_web_search_provider_mode()
    search_depth = get_tavily_search_depth()
    enabled = is_web_search_enabled()
    return (
        timeout,
        max_results,
        provider,
        searxng_url,
        cooldown_seconds,
        cache_ttl_seconds,
        provider_mode,
        search_depth,
        enabled,
    )


class WebSearchClient:
    def __init__(
        self,
        timeout: Optional[float] = None,
        max_results: Optional[int] = None,
        endpoint: str = WEB_SEARCH_ENDPOINT,
        provider: Optional[str] = None,
        provider_mode: Optional[str] = None,
        searxng_url: Optional[str] = None,
        cooldown_seconds: Optional[float] = None,
        cache_ttl_seconds: Optional[float] = None,
        fallback_timeout: Optional[float] = None,
        enable_fallback: bool = False,
        search_depth: Optional[str] = None,
        enabled: Optional[bool] = None,
        tavily_api_key: Optional[str] = None,
    ) -> None:
        (
            cfg_timeout,
            cfg_results,
            cfg_provider,
            cfg_searxng_url,
            cfg_cooldown,
            cfg_cache_ttl,
            cfg_provider_mode,
            cfg_search_depth,
            cfg_enabled,
        ) = _configured_options()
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
        explicit_mode = provider_mode if provider_mode is not None else provider
        if explicit_mode is not None and normalize_provider_mode(explicit_mode, default="") in PROVIDER_MODES:
            self.provider_mode = normalize_provider_mode(explicit_mode)
        elif provider is not None and str(provider).strip().lower() in (
            "duckduckgo",
            "duckduckgo_lite",
            "searxng",
        ):
            self.provider_mode = PROVIDER_MODE_DDG_ONLY
        else:
            self.provider_mode = cfg_provider_mode
        self.search_depth = str(
            search_depth
            if search_depth is not None
            else (self.provider if self.provider in TAVILY_DEPTHS else cfg_search_depth)
        ).strip().lower()
        if self.search_depth not in TAVILY_DEPTHS:
            self.search_depth = cfg_search_depth
        self.enabled = bool(cfg_enabled) if enabled is None else bool(enabled)
        self._tavily_api_key = str(tavily_api_key or "").strip()
        self.searxng_url = str(searxng_url if searxng_url is not None else cfg_searxng_url or "").strip()
        try:
            self.cooldown_seconds = max(
                1.0,
                float(cooldown_seconds if cooldown_seconds is not None else cfg_cooldown),
            )
        except (TypeError, ValueError):
            self.cooldown_seconds = DEFAULT_COOLDOWN_SECONDS
        try:
            self.cache_ttl_seconds = max(
                0.0,
                float(cache_ttl_seconds if cache_ttl_seconds is not None else cfg_cache_ttl),
            )
        except (TypeError, ValueError):
            self.cache_ttl_seconds = DEFAULT_CACHE_TTL_SECONDS
        raw_fb_timeout = fallback_timeout if fallback_timeout is not None else min(self.timeout, DEFAULT_FALLBACK_TIMEOUT_SECONDS)
        try:
            self.fallback_timeout = max(
                MIN_FALLBACK_TIMEOUT_SECONDS,
                min(MAX_FALLBACK_TIMEOUT_SECONDS, float(raw_fb_timeout)),
            )
        except (TypeError, ValueError):
            self.fallback_timeout = DEFAULT_FALLBACK_TIMEOUT_SECONDS
        self.enable_fallback = bool(enable_fallback)

    def _build_primary_chain(self) -> List[Tuple[str, str]]:
        """Builds primary search chain without duckduckgo <-> duckduckgo_lite looping."""
        if self._custom_endpoint:
            return [("duckduckgo", self.endpoint)]
        if self.provider == "searxng" and self.searxng_url:
            return [("searxng", self.searxng_url)]
        if self.provider == "duckduckgo_lite":
            return [("duckduckgo_lite", DUCKDUCKGO_LITE_ENDPOINT)]
        if self.provider == "duckduckgo":
            return [("duckduckgo", self.endpoint)]

        # In auto mode: optional SearXNG first if configured, else single DDG endpoint.
        # Never chain duckduckgo -> duckduckgo_lite!
        chain: List[Tuple[str, str]] = []
        if self.searxng_url:
            chain.append(("searxng", self.searxng_url))
        chain.append(("duckduckgo", self.endpoint))
        return chain

    def _handle_explicit_url(
        self,
        url: str,
        query_original: str,
        query_normalized: str,
        clean_scope: str,
        trace_id: str,
        t0: float,
        abort_event: Optional[Any],
    ) -> Dict[str, Any]:
        if is_captcha_or_sso_url(url):
            latency_ms = int((time.monotonic() - t0) * 1000)
            logger.warning(
                "[WebSearch] trace_id=%s source=fetch_webpage status=provider_blocked marker=captcha_or_sso_url latency_ms=%d",
                trace_id,
                latency_ms,
            )
            return {
                "status": "provider_blocked",
                "primary_error": "provider_blocked_captcha_sso",
                "error": "BLOCKED_CAPTCHA_SSO",
                "message": "URL ведёт на страницу капчи или SSO-авторизации.",
                "provider": "fetch_webpage",
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
                "results": [],
                "truncated": False,
                "note": "Прямой переход по URL заблокирован капчей/SSO.",
                "trace_id": trace_id,
            }

        fetched = fetch_webpage(
            url,
            timeout=self.timeout,
            max_redirects=5,
            abort_event=abort_event,
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        f_status = str(fetched.get("status") or "").strip().lower()
        if f_status == "aborted":
            raise InterruptedError("web_search aborted")

        if f_status == "ok":
            item = _build_item(
                source="fetch_webpage",
                fallback=False,
                title=str(fetched.get("title") or url),
                url=str(fetched.get("url") or url),
                snippet=str(fetched.get("content") or "")[:500],
            )
            logger.info(
                "[WebSearch] trace_id=%s source=fetch_webpage status=ok results=1 latency_ms=%d",
                trace_id,
                latency_ms,
            )
            return {
                "status": "ok",
                "primary_error": None,
                "provider": "fetch_webpage",
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
                "results": [item],
                "truncated": bool(fetched.get("truncated", False)),
                "note": "Загружена страница по явному URL.",
                "trace_id": trace_id,
            }

        f_error = str(fetched.get("error") or "ERROR").strip().upper()
        if f_error == "BLOCKED_CAPTCHA_SSO":
            logger.warning(
                "[WebSearch] trace_id=%s source=fetch_webpage status=provider_blocked reason=%s latency_ms=%d",
                trace_id,
                f_error,
                latency_ms,
            )
            return {
                "status": "provider_blocked",
                "primary_error": "provider_blocked_captcha_sso",
                "error": f_error,
                "message": "Редирект на страницу капчи или SSO-авторизации.",
                "provider": "fetch_webpage",
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
                "results": [],
                "truncated": False,
                "note": "Прямой переход по URL заблокирован капчей/SSO.",
                "trace_id": trace_id,
            }

        logger.warning(
            "[WebSearch] trace_id=%s source=fetch_webpage status=error reason=%s latency_ms=%d",
            trace_id,
            f_error,
            latency_ms,
        )
        return {
            "status": "error",
            "primary_error": f_error.lower(),
            "error": f_error,
            "message": str(fetched.get("message") or "Не удалось загрузить страницу."),
            "provider": "fetch_webpage",
            "query": query_original,
            "query_original": query_original,
            "query_normalized": query_normalized,
            "scope": clean_scope,
            "results": [],
            "truncated": False,
            "note": "Не удалось загрузить указанный URL.",
            "trace_id": trace_id,
        }

    def _search_single_primary(
        self,
        provider_name: str,
        endpoint: str,
        query_original: str,
        query_normalized: str,
        clean_scope: str,
        trace_id: str,
        *,
        abort_event: Optional[Any] = None,
    ) -> Dict[str, Any]:
        if provider_name == "searxng":
            params = {"q": query_original, "format": "json"}
            accept = "application/json"
        else:
            params = {"q": query_original}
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
                allow_redirects=False,
            )
        except requests.Timeout:
            _set_cooldown(provider_name, "provider_timeout", self.cooldown_seconds, trace_id)
            return {
                "status": "provider_blocked",
                "primary_error": "provider_timeout",
                "error": "TIMEOUT",
                "message": f"web search timed out after {self.timeout:g}s",
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
            }
        except requests.ConnectionError:
            logger.warning(
                "[WebSearch] trace_id=%s provider=%s status=NO_NETWORK reason=connection_error",
                trace_id,
                provider_name,
            )
            return {
                "status": "error",
                "primary_error": "no_network",
                "error": "NO_NETWORK",
                "message": "web search network is unavailable",
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
            }
        except requests.RequestException as exc:
            logger.warning(
                "[WebSearch] trace_id=%s provider=%s status=REQUEST_FAILED reason=%s",
                trace_id,
                provider_name,
                type(exc).__name__,
            )
            return {
                "status": "error",
                "primary_error": type(exc).__name__.lower(),
                "error": "REQUEST_FAILED",
                "message": type(exc).__name__,
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
            }

        if _aborted(abort_event):
            raise InterruptedError("web_search aborted")

        status_code = int(getattr(response, "status_code", 0) or 0)
        headers = getattr(response, "headers", None) or {}
        body_bytes = _response_body_size(response)

        if status_code in _REDIRECT_HTTP_STATUSES:
            raw_location = str(headers.get("Location") or headers.get("location") or "").strip()
            safe_location = _sanitize_location_for_log(raw_location)
            marker = _make_stub_marker(status_code, raw_location)
            logger.warning(
                "[WebSearch] trace_id=%s provider=%s status=HTTP_%d location=%s bytes=%d marker=%s",
                trace_id,
                provider_name,
                status_code,
                safe_location,
                body_bytes,
                marker,
            )
            if is_captcha_or_sso_url(raw_location):
                reason = "provider_blocked_captcha_sso"
                _set_cooldown(provider_name, reason, self.cooldown_seconds, trace_id)
                return {
                    "status": "provider_blocked",
                    "primary_error": reason,
                    "error": f"HTTP_{status_code}",
                    "message": "поисковый провайдер перенаправил на капчу/SSO",
                    "provider": provider_name,
                    "results": [],
                    "truncated": False,
                    "query": query_original,
                    "query_original": query_original,
                    "query_normalized": query_normalized,
                    "scope": clean_scope,
                }
            return {
                "status": "error",
                "primary_error": f"http_{status_code}",
                "error": f"HTTP_{status_code}",
                "message": _http_error_message(status_code),
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
            }

        if status_code != 200:
            reason_msg = _http_error_message(status_code)
            marker = _make_stub_marker(status_code)
            logger.warning(
                "[WebSearch] trace_id=%s provider=%s status=HTTP_%d bytes=%d marker=%s",
                trace_id,
                provider_name,
                status_code,
                body_bytes,
                marker,
            )
            if status_code in _COOLDOWN_HTTP_STATUSES:
                block_code = f"provider_blocked_http_{status_code}"
                _set_cooldown(provider_name, block_code, self.cooldown_seconds, trace_id)
                return {
                    "status": "provider_blocked",
                    "primary_error": block_code,
                    "error": f"HTTP_{status_code}",
                    "message": reason_msg,
                    "provider": provider_name,
                    "results": [],
                    "truncated": False,
                    "query": query_original,
                    "query_original": query_original,
                    "query_normalized": query_normalized,
                    "scope": clean_scope,
                }
            return {
                "status": "error",
                "primary_error": f"http_{status_code}",
                "error": f"HTTP_{status_code}",
                "message": reason_msg,
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
            }

        try:
            if provider_name == "searxng":
                raw_results = _parse_searxng_json(_decode_json_utf8(response))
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
        except (ValueError, json.JSONDecodeError) as exc:
            logger.error(
                "[WebSearch] trace_id=%s provider=%s status=INVALID_JSON reason=%s bytes=%d",
                trace_id,
                provider_name,
                type(exc).__name__,
                body_bytes,
            )
            return {
                "status": "error",
                "primary_error": "invalid_json",
                "error": "PARSER_FAILED",
                "message": "provider response could not be parsed",
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
            }
        except Exception as exc:
            logger.error(
                "[WebSearch] trace_id=%s provider=%s status=PARSER_FAILED reason=%s bytes=%d",
                trace_id,
                provider_name,
                type(exc).__name__,
                body_bytes,
            )
            return {
                "status": "error",
                "primary_error": "parser_failed",
                "error": "PARSER_FAILED",
                "message": "provider response could not be parsed",
                "provider": provider_name,
                "results": [],
                "truncated": False,
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
            }

        built = [
            _build_item(
                source=provider_name,
                fallback=False,
                title=str(item.get("title") or ""),
                url=str(item.get("url") or ""),
                snippet=str(item.get("snippet") or ""),
            )
            for item in raw_results
            if item.get("title") and item.get("url")
        ]
        results, truncated = _dedup_items(built, self.max_results)
        if not results:
            return {
                "status": "empty",
                "primary_error": None,
                "provider": provider_name,
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
                "results": [],
                "truncated": False,
            }

        return {
            "status": "ok",
            "primary_error": None,
            "provider": provider_name,
            "query": query_original,
            "query_original": query_original,
            "query_normalized": query_normalized,
            "scope": clean_scope,
            "results": results,
            "truncated": truncated,
        }

    def _try_optional_json_apis(
        self,
        query_original: str,
        query_normalized: str,
        clean_scope: str,
        trace_id: str,
        abort_event: Optional[Any],
    ) -> Optional[Dict[str, Any]]:
        """Tries optional external JSON search APIs if API keys are set in environment."""
        candidates: List[Tuple[str, Callable[[], Optional[List[Dict[str, Any]]]]]] = []

        tavily_key = os.environ.get("TAVILY_API_KEY", "").strip()
        if tavily_key:
            candidates.append(
                (
                    "tavily",
                    lambda: self._call_tavily(tavily_key, query_original, trace_id),
                )
            )
        brave_key = os.environ.get("BRAVE_API_KEY", "").strip()
        if brave_key:
            candidates.append(
                (
                    "brave",
                    lambda: self._call_brave(brave_key, query_original, trace_id),
                )
            )
        exa_key = os.environ.get("EXA_API_KEY", "").strip()
        if exa_key:
            candidates.append(
                (
                    "exa",
                    lambda: self._call_exa(exa_key, query_original, trace_id),
                )
            )
        yandex_key = os.environ.get("YANDEX_SEARCH_API_KEY", "").strip()
        if yandex_key:
            logger.info(
                "[WebSearch] trace_id=%s provider=yandex_api status=skipped reason=not_configured_or_missing_folder",
                trace_id,
            )

        for provider_name, caller in candidates:
            if _aborted(abort_event):
                raise InterruptedError("web_search aborted")
            if _get_cooldown(provider_name):
                continue
            items = caller()
            if items:
                deduped, truncated = _dedup_items(items, self.max_results)
                if deduped:
                    return {
                        "status": "ok",
                        "primary_error": None,
                        "provider": provider_name,
                        "query": query_original,
                        "query_original": query_original,
                        "query_normalized": query_normalized,
                        "scope": clean_scope,
                        "results": deduped,
                        "truncated": truncated,
                    }
        return None

    def _call_tavily(self, api_key: str, query: str, trace_id: str) -> Optional[List[Dict[str, Any]]]:
        try:
            resp = requests.post(
                TAVILY_API_URL,
                json={"api_key": api_key, "query": query, "max_results": self.max_results},
                headers={"User-Agent": _API_USER_AGENT},
                timeout=self.timeout,
            )
        except requests.Timeout:
            _set_cooldown("tavily", "provider_timeout", self.cooldown_seconds, trace_id)
            return None
        except requests.RequestException as exc:
            logger.warning("[WebSearch] trace_id=%s provider=tavily status=REQUEST_FAILED reason=%s", trace_id, type(exc).__name__)
            return None
        if resp.status_code != 200:
            if resp.status_code in _COOLDOWN_HTTP_STATUSES:
                _set_cooldown("tavily", f"provider_blocked_http_{resp.status_code}", self.cooldown_seconds, trace_id)
            else:
                logger.warning("[WebSearch] trace_id=%s provider=tavily status=HTTP_%d", trace_id, resp.status_code)
            return None
        try:
            data = _decode_json_utf8(resp)
            raw = data.get("results") or []
            return [
                _build_item(
                    source="tavily",
                    fallback=False,
                    title=str(r.get("title") or ""),
                    url=str(r.get("url") or ""),
                    snippet=str(r.get("content") or ""),
                )
                for r in raw
                if isinstance(r, dict)
            ]
        except Exception as exc:
            logger.error("[WebSearch] trace_id=%s provider=tavily status=INVALID_JSON reason=%s", trace_id, type(exc).__name__)
            return None

    def _call_brave(self, api_key: str, query: str, trace_id: str) -> Optional[List[Dict[str, Any]]]:
        try:
            resp = requests.get(
                BRAVE_API_URL,
                params={"q": query, "count": self.max_results},
                headers={
                    "Accept": "application/json",
                    "X-Subscription-Token": api_key,
                    "User-Agent": _API_USER_AGENT,
                },
                timeout=self.timeout,
            )
        except requests.Timeout:
            _set_cooldown("brave", "provider_timeout", self.cooldown_seconds, trace_id)
            return None
        except requests.RequestException as exc:
            logger.warning("[WebSearch] trace_id=%s provider=brave status=REQUEST_FAILED reason=%s", trace_id, type(exc).__name__)
            return None
        if resp.status_code != 200:
            if resp.status_code in _COOLDOWN_HTTP_STATUSES:
                _set_cooldown("brave", f"provider_blocked_http_{resp.status_code}", self.cooldown_seconds, trace_id)
            else:
                logger.warning("[WebSearch] trace_id=%s provider=brave status=HTTP_%d", trace_id, resp.status_code)
            return None
        try:
            data = _decode_json_utf8(resp)
            raw = (data.get("web") or {}).get("results") or []
            return [
                _build_item(
                    source="brave",
                    fallback=False,
                    title=str(r.get("title") or ""),
                    url=str(r.get("url") or ""),
                    snippet=str(r.get("description") or ""),
                )
                for r in raw
                if isinstance(r, dict)
            ]
        except Exception as exc:
            logger.error("[WebSearch] trace_id=%s provider=brave status=INVALID_JSON reason=%s", trace_id, type(exc).__name__)
            return None

    def _call_exa(self, api_key: str, query: str, trace_id: str) -> Optional[List[Dict[str, Any]]]:
        try:
            resp = requests.post(
                EXA_API_URL,
                json={"query": query, "numResults": self.max_results},
                headers={
                    "Accept": "application/json",
                    "x-api-key": api_key,
                    "User-Agent": _API_USER_AGENT,
                },
                timeout=self.timeout,
            )
        except requests.Timeout:
            _set_cooldown("exa", "provider_timeout", self.cooldown_seconds, trace_id)
            return None
        except requests.RequestException as exc:
            logger.warning("[WebSearch] trace_id=%s provider=exa status=REQUEST_FAILED reason=%s", trace_id, type(exc).__name__)
            return None
        if resp.status_code != 200:
            if resp.status_code in _COOLDOWN_HTTP_STATUSES:
                _set_cooldown("exa", f"provider_blocked_http_{resp.status_code}", self.cooldown_seconds, trace_id)
            else:
                logger.warning("[WebSearch] trace_id=%s provider=exa status=HTTP_%d", trace_id, resp.status_code)
            return None
        try:
            data = _decode_json_utf8(resp)
            raw = data.get("results") or []
            return [
                _build_item(
                    source="exa",
                    fallback=False,
                    title=str(r.get("title") or ""),
                    url=str(r.get("url") or ""),
                    snippet=str(r.get("text") or r.get("summary") or ""),
                )
                for r in raw
                if isinstance(r, dict)
            ]
        except Exception as exc:
            logger.error("[WebSearch] trace_id=%s provider=exa status=INVALID_JSON reason=%s", trace_id, type(exc).__name__)
            return None

    def _call_fallback_source(
        self,
        source_name: str,
        query_normalized: str,
        trace_id: str,
    ) -> List[Dict[str, Any]]:
        if _get_cooldown(source_name):
            logger.info(
                "[WebSearch] trace_id=%s source=%s status=skipped reason=cooldown",
                trace_id,
                source_name,
            )
            return []

        if source_name == "wikipedia_ru":
            url = WIKIPEDIA_RU_API
            params: Dict[str, Any] = {
                "action": "opensearch",
                "search": query_normalized,
                "limit": self.max_results,
                "namespace": 0,
                "format": "json",
            }
            headers = {"User-Agent": _API_USER_AGENT, "Accept": "application/json"}
            parser_fn = lambda data: _parse_wikipedia_opensearch(data, "wikipedia_ru")
        elif source_name == "wikipedia_en":
            url = WIKIPEDIA_EN_API
            params = {
                "action": "opensearch",
                "search": query_normalized,
                "limit": self.max_results,
                "namespace": 0,
                "format": "json",
            }
            headers = {"User-Agent": _API_USER_AGENT, "Accept": "application/json"}
            parser_fn = lambda data: _parse_wikipedia_opensearch(data, "wikipedia_en")
        elif source_name == "wikidata":
            lang = "ru" if _CYRILLIC_RE.search(query_normalized) else "en"
            url = WIKIDATA_API
            params = {
                "action": "wbsearchentities",
                "search": query_normalized,
                "language": lang,
                "limit": self.max_results,
                "format": "json",
            }
            headers = {"User-Agent": _API_USER_AGENT, "Accept": "application/json"}
            parser_fn = _parse_wikidata_search
        elif source_name == "openlibrary":
            url = OPENLIBRARY_API
            params = {"q": query_normalized, "limit": self.max_results}
            headers = {"User-Agent": _API_USER_AGENT, "Accept": "application/json"}
            parser_fn = _parse_openlibrary_search
        elif source_name == "github":
            url = GITHUB_SEARCH_API
            params = {"q": query_normalized, "per_page": self.max_results}
            headers = {
                "User-Agent": _API_USER_AGENT,
                "Accept": "application/vnd.github+json",
            }
            parser_fn = _parse_github_search
        else:
            return []

        try:
            response = requests.get(
                url,
                params=params,
                headers=headers,
                timeout=self.fallback_timeout,
                allow_redirects=False,
            )
        except requests.Timeout:
            logger.warning(
                "[WebSearch] trace_id=%s source=%s status=FALLBACK_TIMEOUT timeout_s=%.1f",
                trace_id,
                source_name,
                self.fallback_timeout,
            )
            return []
        except requests.RequestException as exc:
            logger.warning(
                "[WebSearch] trace_id=%s source=%s status=FALLBACK_REQUEST_FAILED reason=%s",
                trace_id,
                source_name,
                type(exc).__name__,
            )
            return []

        status_code = int(getattr(response, "status_code", 0) or 0)
        body_bytes = _response_body_size(response)
        if status_code in _REDIRECT_HTTP_STATUSES:
            headers_map = getattr(response, "headers", None) or {}
            safe_loc = _sanitize_location_for_log(str(headers_map.get("Location") or headers_map.get("location") or ""))
            logger.warning(
                "[WebSearch] trace_id=%s source=%s status=HTTP_%d location=%s bytes=%d",
                trace_id,
                source_name,
                status_code,
                safe_loc,
                body_bytes,
            )
            return []
        if status_code != 200:
            marker = _make_stub_marker(status_code)
            logger.warning(
                "[WebSearch] trace_id=%s source=%s status=HTTP_%d bytes=%d marker=%s",
                trace_id,
                source_name,
                status_code,
                body_bytes,
                marker,
            )
            if status_code in _COOLDOWN_HTTP_STATUSES:
                _set_cooldown(source_name, f"fallback_http_{status_code}", self.cooldown_seconds, trace_id)
            return []

        try:
            payload = _decode_json_utf8(response)
            return parser_fn(payload)
        except (ValueError, json.JSONDecodeError) as exc:
            logger.error(
                "[WebSearch] trace_id=%s source=%s status=INVALID_JSON reason=%s bytes=%d",
                trace_id,
                source_name,
                type(exc).__name__,
                body_bytes,
            )
            return []
        except Exception as exc:
            logger.error(
                "[WebSearch] trace_id=%s source=%s status=FALLBACK_PARSE_ERROR reason=%s",
                trace_id,
                source_name,
                type(exc).__name__,
            )
            return []

    def _run_reference_fallbacks(
        self,
        query_original: str,
        query_normalized: str,
        clean_scope: str,
        primary_error: Optional[str],
        trigger_status: str,
        trace_id: str,
        abort_event: Optional[Any],
    ) -> Optional[Dict[str, Any]]:
        if not self.enable_fallback:
            return None
        chain = _select_fallback_chain(query_original, query_normalized)
        if not chain:
            logger.info(
                "[WebSearch] trace_id=%s event=fallback_skipped reason=volatile_query trigger=%s",
                trace_id,
                trigger_status,
            )
            return None

        collected: List[Dict[str, Any]] = []
        used_sources: List[str] = []
        for source_name in chain:
            if _aborted(abort_event):
                raise InterruptedError("web_search aborted")
            items = self._call_fallback_source(source_name, query_normalized, trace_id)
            if items:
                collected.extend(items)
                used_sources.append(source_name)
                deduped, _ = _dedup_items(collected, self.max_results)
                if len(deduped) >= self.max_results:
                    break

        deduped, truncated = _dedup_items(collected, self.max_results)
        if not deduped:
            return None

        primary_source = used_sources[0]
        return {
            "status": "fallback_used",
            "primary_error": primary_error,
            "provider": primary_source,
            "query": query_original,
            "query_original": query_original,
            "query_normalized": query_normalized,
            "scope": clean_scope,
            "results": deduped,
            "truncated": truncated,
            "note": (
                f"Основной веб-поиск недоступен ({primary_error or trigger_status}); "
                f"использован справочный источник: {', '.join(used_sources)}. "
                "Не выдавай эти данные за свежую поисковую выдачу."
            ),
            "trace_id": trace_id,
        }

    def _effective_tavily_key(self) -> str:
        return self._tavily_api_key or get_tavily_api_key()

    def _search_primary_chain(
        self,
        query_original: str,
        query_normalized: str,
        clean_scope: str,
        trace_id: str,
        abort_event: Optional[Any],
        *,
        allow_searxng: bool,
    ) -> Dict[str, Any]:
        """Runs the DDG primary chain (with optional SearXNG pre-step)."""
        if allow_searxng and self.provider_mode == PROVIDER_MODE_AUTO:
            primary_chain = self._build_primary_chain()
        else:
            primary_chain = [("duckduckgo", self.endpoint)]
        primary_error: Optional[str] = None
        last_result: Optional[Dict[str, Any]] = None
        for provider_name, endpoint in primary_chain:
            if _aborted(abort_event):
                raise InterruptedError("web_search aborted")
            cd_reason = _get_cooldown(provider_name)
            if cd_reason:
                primary_error = primary_error or cd_reason
                logger.info(
                    "[WebSearch] trace_id=%s provider=%s status=skipped reason=cooldown (%s)",
                    trace_id,
                    provider_name,
                    cd_reason,
                )
                last_result = {
                    "status": "provider_blocked",
                    "primary_error": cd_reason,
                    "error": "PROVIDER_COOLDOWN",
                    "message": "поисковый провайдер временно на паузе после блокировки (cooldown)",
                    "provider": provider_name,
                    "results": [],
                    "truncated": False,
                }
                continue

            result = self._search_single_primary(
                provider_name,
                endpoint,
                query_original,
                query_normalized,
                clean_scope,
                trace_id,
                abort_event=abort_event,
            )
            last_result = result
            if result.get("status") == "ok":
                return result
            if result.get("primary_error"):
                primary_error = str(result["primary_error"])
            if result.get("status") in ("provider_blocked", "empty", "error"):
                if provider_name == "searxng" and len(primary_chain) > 1:
                    continue
                break
            break
        if last_result is not None:
            if primary_error and not last_result.get("primary_error"):
                last_result["primary_error"] = primary_error
            return last_result
        return {
            "status": "error",
            "primary_error": primary_error,
            "error": "NO_PROVIDER",
            "message": "no web search provider available",
            "provider": "none",
            "results": [],
            "truncated": False,
        }

    def search(
        self,
        query: str,
        scope: str = "web",
        *,
        abort_event: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Executes one web search according to the unified NeonRoute contract."""
        t0 = time.monotonic()
        trace_id = uuid.uuid4().hex[:8]
        query_original = _normalize_text(query)
        query_normalized = normalize_search_query(query_original)
        clean_scope = str(scope or "web").strip().lower() or "web"

        def finish(result: Dict[str, Any], cache_key: Optional[Tuple[Any, ...]] = None) -> Dict[str, Any]:
            final = _finalize_search_result(
                result,
                query_original=query_original,
                query_normalized=query_normalized,
                clean_scope=clean_scope,
                trace_id=trace_id,
                max_results=self.max_results,
            )
            if final.get("status") == "ok" and self.cache_ttl_seconds > 0 and cache_key is not None:
                _set_cached_result(cache_key, final, self.cache_ttl_seconds)
            latency_ms = int((time.monotonic() - t0) * 1000)
            logger.info(
                "[WebSearch] trace_id=%s source=%s mode=%s status=%s results=%d blocked=%s latency_ms=%d",
                trace_id,
                final.get("provider"),
                self.provider_mode,
                final.get("status"),
                len(final.get("results") or []),
                bool(final.get("blocked")),
                latency_ms,
            )
            return final

        if not query_original:
            return finish(
                {
                    "status": "error",
                    "primary_error": "invalid_query",
                    "error": "INVALID_QUERY",
                    "message": "query must be non-empty",
                    "provider": "none",
                    "results": [],
                    "truncated": False,
                    "note": "Пустой поисковый запрос.",
                }
            )
        if _aborted(abort_event):
            raise InterruptedError("web_search aborted")
        if not self.enabled:
            return finish(
                {
                    "status": "disabled",
                    "primary_error": "web_search_disabled",
                    "error": "WEB_SEARCH_DISABLED",
                    "message": "веб-поиск отключён пользователем",
                    "provider": "none",
                    "results": [],
                    "truncated": False,
                    "note": "Веб-поиск выключен в настройках.",
                }
            )

        try:
            # 1. Explicit URL -> direct fetch_webpage without calling search providers.
            explicit_url = _extract_explicit_url(query_original)
            if explicit_url:
                return finish(
                    self._handle_explicit_url(
                        explicit_url,
                        query_original,
                        query_normalized,
                        clean_scope,
                        trace_id,
                        t0,
                        abort_event,
                    )
                )

            # 2. Cache check by normalized query and effective routing parameters.
            cache_key = (
                query_normalized.lower(),
                clean_scope,
                self.provider_mode,
                self.max_results,
                self.search_depth,
                self.provider,
            )
            if self.cache_ttl_seconds > 0:
                cached = _get_cached_result(cache_key)
                if cached is not None:
                    cached["trace_id"] = trace_id
                    cached["query"] = query_original
                    cached["query_original"] = query_original
                    latency_ms = int((time.monotonic() - t0) * 1000)
                    logger.info(
                        "[WebSearch] trace_id=%s cache_hit=true source=%s results=%d latency_ms=%d",
                        trace_id,
                        cached.get("provider") or "cache",
                        len(cached.get("results") or []),
                        latency_ms,
                    )
                    return cached

            # 3. tavily_only: no DuckDuckGo request is attempted.
            if self.provider_mode == PROVIDER_MODE_TAVILY_ONLY:
                if not self._effective_tavily_key():
                    return finish(
                        {
                            "status": "disabled",
                            "primary_error": "tavily_key_missing",
                            "error": "TAVILY_API_KEY_MISSING",
                            "message": "режим Tavily выбран, но ключ не задан",
                            "provider": "tavily",
                            "results": [],
                            "truncated": False,
                            "note": "Добавьте Tavily API Key в настройках веб-поиска.",
                        }
                    )
                result = search_tavily(
                    query_original,
                    api_key=self._effective_tavily_key(),
                    search_depth=self.search_depth,
                    max_results=self.max_results,
                    timeout=self.timeout,
                    fallback=False,
                    abort_event=abort_event,
                    scope=clean_scope,
                    trace_id=trace_id,
                    check_enabled=False,
                )
                return finish(result, cache_key)

            # 4. ddg_only / auto: run DDG first (optional SearXNG pre-step in auto).
            primary_result = self._search_primary_chain(
                query_original,
                query_normalized,
                clean_scope,
                trace_id,
                abort_event,
                allow_searxng=True,
            )
            if self.provider_mode == PROVIDER_MODE_DDG_ONLY:
                return finish(primary_result, cache_key)
            if primary_result.get("status") == "ok" and primary_result.get("results"):
                return finish(primary_result, cache_key)

            # 5. auto fallback: provider_blocked / HTTP 202 / error / empty results
            #    -> Tavily when a key is available.
            trigger_status = str(primary_result.get("status") or "provider_blocked")
            trigger_error = primary_result.get("primary_error")
            tavily_key = self._effective_tavily_key()
            if trigger_status in ("provider_blocked", "error", "empty") and tavily_key:
                fallback_result = search_tavily(
                    query_original,
                    api_key=tavily_key,
                    search_depth=self.search_depth,
                    max_results=self.max_results,
                    timeout=self.timeout,
                    fallback=True,
                    abort_event=abort_event,
                    scope=clean_scope,
                    trace_id=trace_id,
                    check_enabled=False,
                )
                if fallback_result.get("status") == "disabled":
                    return finish(primary_result, cache_key)
                fallback_result["primary_error"] = (
                    fallback_result.get("primary_error")
                    or trigger_error
                    or primary_result.get("error")
                )
                if fallback_result.get("status") == "ok":
                    fallback_result["provider"] = "tavily"
                    fallback_result["note"] = (
                        "Основной поиск DuckDuckGo недоступен; использован резервный "
                        "Tavily BYOK. Результаты помечены fallback=true."
                    )
                return finish(fallback_result, cache_key)

            return finish(primary_result, cache_key)

        except InterruptedError:
            raise
        except Exception as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            logger.error(
                "[WebSearch] trace_id=%s status=UNHANDLED_EXCEPTION reason=%s latency_ms=%d",
                trace_id,
                type(exc).__name__,
                latency_ms,
            )
            return finish(
                {
                    "status": "error",
                    "primary_error": type(exc).__name__.lower(),
                    "error": "INTERNAL_ERROR",
                    "message": type(exc).__name__,
                    "provider": "none",
                    "results": [],
                    "truncated": False,
                    "note": "Внутренняя ошибка маршрутизатора поиска.",
                }
            )

    def _search_legacy(
        self,
        query: str,
        scope: str = "web",
        *,
        abort_event: Optional[Any] = None,
    ) -> Dict[str, Any]:
        t0 = time.monotonic()
        trace_id = uuid.uuid4().hex[:8]
        query_original = _normalize_text(query)
        query_normalized = normalize_search_query(query_original)
        clean_scope = str(scope or "web").strip().lower() or "web"

        if not query_original:
            return {
                "status": "error",
                "primary_error": "invalid_query",
                "error": "INVALID_QUERY",
                "message": "query must be non-empty",
                "query": "",
                "query_original": "",
                "query_normalized": "",
                "scope": clean_scope,
                "results": [],
                "truncated": False,
                "note": "Пустой поисковый запрос.",
                "trace_id": trace_id,
            }
        if _aborted(abort_event):
            raise InterruptedError("web_search aborted")

        try:
            # 1. Explicit URL -> direct fetch_webpage without calling search providers
            explicit_url = _extract_explicit_url(query_original)
            if explicit_url:
                return self._handle_explicit_url(
                    explicit_url,
                    query_original,
                    query_normalized,
                    clean_scope,
                    trace_id,
                    t0,
                    abort_event,
                )

            # 2. Cache check (only ok / fallback_used are ever stored)
            # Key uses query_original so volatile queries (e.g. "... отзывы") never
            # collide with a cached reference fallback for the normalized base term.
            cache_key = (query_original.lower(), clean_scope, self.max_results)
            if self.cache_ttl_seconds > 0:
                cached = _get_cached_result(cache_key)
                if cached is not None:
                    cached["trace_id"] = trace_id
                    cached["query"] = query_original
                    cached["query_original"] = query_original
                    latency_ms = int((time.monotonic() - t0) * 1000)
                    logger.info(
                        "[WebSearch] trace_id=%s cache_hit=true source=%s results=%d latency_ms=%d",
                        trace_id,
                        cached.get("provider") or "cache",
                        len(cached.get("results") or []),
                        latency_ms,
                    )
                    return cached

            # 3. Primary search chain (respects per-provider cooldown)
            primary_chain = self._build_primary_chain()
            primary_error: Optional[str] = None
            last_result: Optional[Dict[str, Any]] = None

            for provider_name, endpoint in primary_chain:
                if _aborted(abort_event):
                    raise InterruptedError("web_search aborted")
                cd_reason = _get_cooldown(provider_name)
                if cd_reason:
                    primary_error = primary_error or cd_reason
                    logger.info(
                        "[WebSearch] trace_id=%s provider=%s status=skipped reason=cooldown (%s)",
                        trace_id,
                        provider_name,
                        cd_reason,
                    )
                    last_result = {
                        "status": "provider_blocked",
                        "primary_error": cd_reason,
                        "error": cd_reason.upper(),
                        "message": "поисковый провайдер временно на паузе после блокировки (cooldown)",
                        "provider": provider_name,
                        "query": query_original,
                        "query_original": query_original,
                        "query_normalized": query_normalized,
                        "scope": clean_scope,
                        "results": [],
                        "truncated": False,
                    }
                    continue

                result = self._search_single_primary(
                    provider_name,
                    endpoint,
                    query_original,
                    query_normalized,
                    clean_scope,
                    trace_id,
                    abort_event=abort_event,
                )
                last_result = result
                if result["status"] == "ok":
                    result["note"] = "Результаты получены из основного поискового провайдера."
                    result["trace_id"] = trace_id
                    if self.cache_ttl_seconds > 0:
                        _set_cached_result(cache_key, result, self.cache_ttl_seconds)
                    latency_ms = int((time.monotonic() - t0) * 1000)
                    logger.info(
                        "[WebSearch] trace_id=%s source=%s status=ok results=%d latency_ms=%d",
                        trace_id,
                        provider_name,
                        len(result.get("results") or []),
                        latency_ms,
                    )
                    return result

                if result.get("primary_error"):
                    primary_error = str(result["primary_error"])

                # Never loop between DDG endpoints; stop primary chain on block/no_results unless searxng->ddg
                if result["status"] in ("provider_blocked", "no_results", "error"):
                    if provider_name == "searxng" and len(primary_chain) > 1:
                        continue
                    break

            trigger_status = str((last_result or {}).get("status") or "provider_blocked")

            # 4. Optional external JSON APIs (if env keys configured)
            if trigger_status in ("provider_blocked", "no_results"):
                api_result = self._try_optional_json_apis(
                    query_original,
                    query_normalized,
                    clean_scope,
                    trace_id,
                    abort_event,
                )
                if api_result is not None:
                    api_result["primary_error"] = primary_error
                    api_result["note"] = "Результаты получены через внешний JSON API поиска."
                    api_result["trace_id"] = trace_id
                    if self.cache_ttl_seconds > 0:
                        _set_cached_result(cache_key, api_result, self.cache_ttl_seconds)
                    latency_ms = int((time.monotonic() - t0) * 1000)
                    logger.info(
                        "[WebSearch] trace_id=%s source=%s status=ok results=%d latency_ms=%d",
                        trace_id,
                        api_result.get("provider"),
                        len(api_result.get("results") or []),
                        latency_ms,
                    )
                    return api_result

            # 5. Multi-fallback over open reference APIs (only on provider_blocked / no_results)
            if trigger_status in ("provider_blocked", "no_results"):
                fb_result = self._run_reference_fallbacks(
                    query_original,
                    query_normalized,
                    clean_scope,
                    primary_error,
                    trigger_status,
                    trace_id,
                    abort_event,
                )
                if fb_result is not None:
                    if self.cache_ttl_seconds > 0:
                        _set_cached_result(cache_key, fb_result, self.cache_ttl_seconds)
                    latency_ms = int((time.monotonic() - t0) * 1000)
                    logger.info(
                        "[WebSearch] trace_id=%s source=%s status=fallback_used results=%d latency_ms=%d",
                        trace_id,
                        fb_result.get("provider"),
                        len(fb_result.get("results") or []),
                        latency_ms,
                    )
                    return fb_result

            # 6. Explicit degradation response (NEVER cached!)
            final = dict(last_result or {})
            final.setdefault("provider", "none")
            final["query"] = query_original
            final["query_original"] = query_original
            final["query_normalized"] = query_normalized
            final["scope"] = clean_scope
            final["results"] = []
            final["truncated"] = False
            final["primary_error"] = primary_error
            final["trace_id"] = trace_id

            if trigger_status == "provider_blocked":
                final["status"] = "provider_blocked"
                final.setdefault("message", "поисковый провайдер временно недоступен или заблокировал запрос")
                final["note"] = (
                    "Веб-поиск сейчас заблокирован или недоступен. "
                    "Честно сообщи об этом пользователю и не выдумывай факты, цены или отзывы."
                )
            elif trigger_status == "no_results":
                final["status"] = "no_results"
                final["note"] = "По запросу ничего не найдено."
            else:
                final["status"] = "error"
                final.setdefault("error", "NO_PROVIDER")
                final.setdefault("message", "no web search provider available")
                final["note"] = "Поиск завершился ошибкой; не выдумывай результаты."

            latency_ms = int((time.monotonic() - t0) * 1000)
            logger.info(
                "[WebSearch] trace_id=%s source=%s status=%s results=0 latency_ms=%d",
                trace_id,
                final.get("provider"),
                final.get("status"),
                latency_ms,
            )
            return final
        except InterruptedError:
            raise
        except Exception as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            logger.error(
                "[WebSearch] trace_id=%s status=UNHANDLED_EXCEPTION reason=%s latency_ms=%d",
                trace_id,
                type(exc).__name__,
                latency_ms,
            )
            return {
                "status": "error",
                "primary_error": type(exc).__name__.lower(),
                "error": "INTERNAL_ERROR",
                "message": type(exc).__name__,
                "provider": "none",
                "query": query_original,
                "query_original": query_original,
                "query_normalized": query_normalized,
                "scope": clean_scope,
                "results": [],
                "truncated": False,
                "note": "Внутренняя ошибка маршрутизатора поиска.",
                "trace_id": trace_id,
            }


def _finalize_search_result(
    result: Dict[str, Any],
    *,
    query_original: str,
    query_normalized: str,
    clean_scope: str,
    trace_id: str,
    max_results: int,
) -> Dict[str, Any]:
    """Normalizes any internal provider result into the single public contract."""
    payload = dict(result or {})
    status = str(payload.get("status") or "error").strip().lower()
    if status == "fallback_used":
        status = "ok"
    elif status == "no_results":
        status = "empty"
    elif status not in ("ok", "empty", "provider_blocked", "disabled", "error"):
        status = "error"

    raw_results = payload.get("results")
    results, fetch_candidates, _needs_fetch, truncated = _postprocess_results(
        query_original,
        raw_results if isinstance(raw_results, list) else [],
        max_results,
    )
    if results and status in ("empty", "provider_blocked", "error"):
        status = "ok"
    if status == "ok" and not results:
        status = "empty"

    blocked = status == "provider_blocked" and not results
    needs_fetch, fetch_candidates = select_needs_fetch(results, blocked, query_original)
    if status in ("disabled", "error") or not results:
        needs_fetch = False
        fetch_candidates = []

    error_value = payload.get("error") or payload.get("primary_error")
    if status in ("ok", "empty"):
        error_value = None
    elif not error_value:
        error_value = "TAVILY_API_KEY_MISSING" if status == "disabled" else status.upper()

    payload.update(
        {
            "status": status,
            "provider": str(payload.get("provider") or "none"),
            "trace_id": trace_id,
            "results": results,
            "truncated": bool(truncated or payload.get("truncated")),
            "blocked": blocked,
            "needs_fetch": needs_fetch,
            "fetch_candidates": fetch_candidates,
            "error": error_value,
            "query": query_original,
            "query_original": query_original,
            "query_normalized": query_normalized,
            "scope": clean_scope,
        }
    )
    return payload


def search_tavily(
    query: str,
    *,
    api_key: Optional[str] = None,
    search_depth: Optional[str] = None,
    max_results: Optional[int] = None,
    timeout: Optional[float] = None,
    fallback: bool = False,
    abort_event: Optional[Any] = None,
    scope: str = "web",
    trace_id: Optional[str] = None,
    check_enabled: bool = True,
) -> Dict[str, Any]:
    """Runs a Tavily search using env/vault BYOK credentials or an explicit key."""
    t0 = time.monotonic()
    trace = trace_id or uuid.uuid4().hex[:8]
    query_original = _normalize_text(query)
    query_normalized = normalize_search_query(query_original)
    clean_scope = str(scope or "web").strip().lower() or "web"
    (
        cfg_timeout,
        cfg_results,
        _cfg_provider,
        _cfg_searxng,
        cfg_cooldown,
        _cfg_cache_ttl,
        _cfg_mode,
        cfg_depth,
        _cfg_enabled,
    ) = _configured_options()
    effective_depth = str(search_depth or cfg_depth or TAVILY_DEPTH_BASIC).strip().lower()
    if effective_depth not in TAVILY_DEPTHS:
        effective_depth = cfg_depth
    try:
        effective_results = int(max_results if max_results is not None else cfg_results)
    except (TypeError, ValueError):
        effective_results = int(WEB_SEARCH_MAX_RESULTS)
    effective_results = max(1, min(10, effective_results))
    try:
        effective_timeout = float(timeout if timeout is not None else cfg_timeout)
    except (TypeError, ValueError):
        effective_timeout = float(WEB_SEARCH_TIMEOUT_SECONDS)
    effective_timeout = max(1.0, min(30.0, effective_timeout))

    def finish(result: Dict[str, Any]) -> Dict[str, Any]:
        final = _finalize_search_result(
            result,
            query_original=query_original,
            query_normalized=query_normalized,
            clean_scope=clean_scope,
            trace_id=trace,
            max_results=effective_results,
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        logger.info(
            "[WebSearch] trace_id=%s source=tavily status=%s results=%d fallback=%s latency_ms=%d",
            trace,
            final.get("status"),
            len(final.get("results") or []),
            bool(fallback),
            latency_ms,
        )
        return final

    if not query_original:
        return finish(
            {
                "status": "error",
                "primary_error": "invalid_query",
                "error": "INVALID_QUERY",
                "message": "query must be non-empty",
                "provider": "tavily",
                "results": [],
                "truncated": False,
            }
        )
    if check_enabled and not is_web_search_enabled():
        return finish(
            {
                "status": "disabled",
                "primary_error": "web_search_disabled",
                "error": "WEB_SEARCH_DISABLED",
                "message": "веб-поиск отключён пользователем",
                "provider": "tavily",
                "results": [],
                "truncated": False,
            }
        )
    key = str(api_key or "").strip() or get_tavily_api_key()
    if not key:
        return finish(
            {
                "status": "disabled",
                "primary_error": "tavily_key_missing",
                "error": "TAVILY_API_KEY_MISSING",
                "message": "ключ Tavily не задан (ни env, ни vault)",
                "provider": "tavily",
                "results": [],
                "truncated": False,
                "note": "Добавьте Tavily API Key в настройках веб-поиска.",
            }
        )
    if _aborted(abort_event):
        raise InterruptedError("web_search aborted")
    cooldown_reason = _get_cooldown("tavily")
    if cooldown_reason:
        return finish(
            {
                "status": "provider_blocked",
                "primary_error": cooldown_reason,
                "error": "PROVIDER_COOLDOWN",
                "message": "Tavily временно на паузе после ошибки/блокировки (cooldown)",
                "provider": "tavily",
                "results": [],
                "truncated": False,
            }
        )

    try:
        response = requests.post(
            TAVILY_API_URL,
            json={
                "api_key": key,
                "query": query_original,
                "search_depth": effective_depth,
                "max_results": effective_results,
            },
            headers={"User-Agent": _API_USER_AGENT},
            timeout=effective_timeout,
        )
    except requests.Timeout:
        _set_cooldown("tavily", "provider_timeout", cfg_cooldown, trace)
        return finish(
            {
                "status": "error",
                "primary_error": "provider_timeout",
                "error": "TIMEOUT",
                "message": "Tavily search timed out",
                "provider": "tavily",
                "results": [],
                "truncated": False,
            }
        )
    except requests.ConnectionError:
        return finish(
            {
                "status": "error",
                "primary_error": "no_network",
                "error": "NO_NETWORK",
                "message": "Tavily network is unavailable",
                "provider": "tavily",
                "results": [],
                "truncated": False,
            }
        )
    except requests.RequestException as exc:
        return finish(
            {
                "status": "error",
                "primary_error": type(exc).__name__.lower(),
                "error": "REQUEST_FAILED",
                "message": type(exc).__name__,
                "provider": "tavily",
                "results": [],
                "truncated": False,
            }
        )

    status_code = int(getattr(response, "status_code", 0) or 0)
    if status_code != 200:
        if status_code in _COOLDOWN_HTTP_STATUSES:
            _set_cooldown("tavily", f"provider_blocked_http_{status_code}", cfg_cooldown, trace)
        blocked_status = status_code in (202, 403, 429)
        return finish(
            {
                "status": "provider_blocked" if blocked_status else "error",
                "primary_error": (
                    f"provider_blocked_http_{status_code}"
                    if blocked_status
                    else f"http_{status_code}"
                ),
                "error": f"HTTP_{status_code}",
                "message": f"Tavily returned HTTP {status_code}",
                "provider": "tavily",
                "results": [],
                "truncated": False,
            }
        )

    try:
        data = _decode_json_utf8(response)
        raw = data.get("results") if isinstance(data, dict) else []
        built: List[Dict[str, Any]] = []
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, dict):
                continue
            item = _build_item(
                source="tavily",
                fallback=bool(fallback),
                title=str(entry.get("title") or ""),
                url=str(entry.get("url") or ""),
                snippet=str(entry.get("content") or entry.get("snippet") or ""),
            )
            if item.get("url") and item.get("title"):
                built.append(item)
    except Exception as exc:
        logger.error(
            "[WebSearch] trace_id=%s source=tavily status=INVALID_JSON reason=%s",
            trace,
            type(exc).__name__,
        )
        return finish(
            {
                "status": "error",
                "primary_error": "invalid_json",
                "error": "INVALID_JSON",
                "message": "Tavily response could not be parsed",
                "provider": "tavily",
                "results": [],
                "truncated": False,
            }
        )
    if not built:
        return finish(
            {
                "status": "empty",
                "primary_error": None,
                "provider": "tavily",
                "results": [],
                "truncated": False,
            }
        )
    return finish(
        {
            "status": "ok",
            "primary_error": None,
            "provider": "tavily",
            "results": built,
            "truncated": False,
        }
    )


def search_web(
    query: str,
    scope: str = "web",
    *,
    timeout: Optional[float] = None,
    max_results: Optional[int] = None,
    abort_event: Optional[Any] = None,
    provider_mode: Optional[str] = None,
    search_depth: Optional[str] = None,
    enabled: Optional[bool] = None,
    tavily_api_key: Optional[str] = None,
) -> Dict[str, Any]:
    return WebSearchClient(
        timeout=timeout,
        max_results=max_results,
        provider_mode=provider_mode,
        search_depth=search_depth,
        enabled=enabled,
        tavily_api_key=tavily_api_key,
    ).search(
        query,
        scope,
        abort_event=abort_event,
    )


# Convenience aliases used by the UI/settings layer and tests.
save_tavily_key = save_tavily_api_key
load_tavily_key = get_tavily_api_key
get_tavily_key = get_tavily_api_key
clear_tavily_key = clear_tavily_api_key
get_web_search_enabled = is_web_search_enabled
mask_tavily_key = mask_secret


__all__ = [
    "WEB_SEARCH_ENDPOINT",
    "DUCKDUCKGO_LITE_ENDPOINT",
    "DEFAULT_COOLDOWN_SECONDS",
    "DEFAULT_CACHE_TTL_SECONDS",
    "PROVIDER_MODE_AUTO",
    "PROVIDER_MODE_DDG_ONLY",
    "PROVIDER_MODE_TAVILY_ONLY",
    "PROVIDER_MODES",
    "PROVIDER_MODE_LABELS",
    "BASE_SNIPPET_THRESHOLD",
    "LIST_SNIPPET_THRESHOLD",
    "SOCIAL_DOMAINS",
    "PROFILE_HINTS",
    "WebSearchClient",
    "canonicalize_url",
    "clear_tavily_api_key",
    "clear_tavily_key",
    "filter_domains_conditional",
    "get_provider_cooldown_remaining",
    "get_tavily_api_key",
    "get_tavily_key",
    "get_tavily_key_info",
    "get_web_search_enabled",
    "get_web_search_provider_mode",
    "get_web_search_status",
    "is_list_query",
    "is_profile_domain",
    "is_service_page",
    "is_social_domain",
    "is_web_search_enabled",
    "load_tavily_key",
    "mask_tavily_key",
    "normalize_search_query",
    "normalize_provider_mode",
    "reset_web_search_state",
    "save_tavily_api_key",
    "save_tavily_key",
    "search_web",
    "search_tavily",
    "select_needs_fetch",
    "set_tavily_search_depth",
    "set_web_search_enabled",
    "set_web_search_provider_mode",
    "test_tavily_api_key",
]

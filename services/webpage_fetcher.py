"""Read-only webpage fetcher with strict SSRF protection and redirect validation."""

from __future__ import annotations

import html
import ipaddress
import socket
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests


FETCH_TIMEOUT_SECONDS = 6.0
FETCH_MAX_REDIRECTS = 5
FETCH_MAX_BYTES = 512 * 1024
FETCH_DEFAULT_MAX_CHARS = 3000
FETCH_MIN_CHARS = 500
FETCH_MAX_CHARS_LIMIT = 6000
FETCH_MAX_URL_LENGTH = 2048

_ALLOWED_CONTENT_TYPES = {"text/html", "application/xhtml+xml", "text/plain"}
_IGNORED_TAGS = {"script", "style", "noscript", "svg", "template", "head"}
_BLOCK_TAGS = {
    "p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
    "article", "section", "main", "header", "footer", "blockquote", "pre",
}


def _aborted(abort_event: Optional[Any]) -> bool:
    if abort_event is None:
        return False
    try:
        return bool(abort_event.is_set())
    except Exception:
        return False


def _error_payload(error_code: str, message: str) -> Dict[str, Any]:
    return {
        "status": "error",
        "error": error_code,
        "message": message,
        "truncated": False,
    }


_CAPTCHA_SSO_HOSTS = frozenset(
    {
        "sso.passport.yandex.ru",
        "passport.yandex.ru",
        "smartcaptcha.yandexcloud.net",
        "captcha.yandex.ru",
    }
)
_CAPTCHA_SSO_PATH_MARKERS = (
    "/showcaptcha",
    "/checkcaptcha",
    "/captcha",
    "/smartcaptcha",
)


def is_captcha_or_sso_url(raw_url: str) -> bool:
    """Returns True if URL points to a known CAPTCHA or SSO login gate."""
    text = str(raw_url or "").strip()
    if not text:
        return False
    try:
        parsed = urlparse(text)
    except Exception:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    path = (parsed.path or "").lower()
    if host in _CAPTCHA_SSO_HOSTS or host.endswith(".passport.yandex.ru"):
        return True
    if any(marker in path for marker in _CAPTCHA_SSO_PATH_MARKERS):
        return True
    if "passport." in host and path.startswith("/push"):
        return True
    return False


def _is_ip_blocked(addr: Any) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def _validate_target_url(raw_url: str) -> Tuple[Optional[str], Optional[str]]:
    """Validates URL scheme, host syntax, and DNS resolution against SSRF targets.

    Returns (normalized_url, error_code). Never returns internal IP details.
    """
    url = str(raw_url or "").strip()
    if not url or len(url) > FETCH_MAX_URL_LENGTH:
        return None, "INVALID_URL"
    try:
        parsed = urlparse(url)
    except Exception:
        return None, "INVALID_URL"

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None, "INVALID_URL"
    if parsed.username is not None or parsed.password is not None:
        return None, "BLOCKED_HOST"

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return None, "INVALID_URL"
    if (
        host == "localhost"
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
    ):
        return None, "BLOCKED_HOST"

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None, "INVALID_URL"

    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_ip_blocked(literal_ip):
            return None, "BLOCKED_HOST"
        return url, None

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return None, "OFFLINE"
    except Exception:
        return None, "BLOCKED_HOST"

    if not infos:
        return None, "OFFLINE"

    for info in infos:
        sockaddr = info[4] if len(info) > 4 else ()
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0])
        try:
            addr = ipaddress.ip_address(ip_str)
        except ValueError:
            return None, "BLOCKED_HOST"
        if _is_ip_blocked(addr):
            return None, "BLOCKED_HOST"

    return url, None


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: List[str] = []
        self._parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = True
            return
        if t in _IGNORED_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
            return
        if t in _IGNORED_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def get_result(self) -> Tuple[str, str]:
        title = " ".join(html.unescape("".join(self._title_parts)).split())[:160]
        raw_text = html.unescape("".join(self._parts))
        lines = [" ".join(line.split()) for line in raw_text.splitlines()]
        text = "\n".join(line for line in lines if line)
        return title, text


def _read_limited_body(resp: Any, max_bytes: int, abort_event: Optional[Any]) -> Tuple[bytes, bool, bool]:
    chunks: List[bytes] = []
    total = 0
    truncated = False
    iter_content = getattr(resp, "iter_content", None)
    if callable(iter_content):
        for chunk in iter_content(chunk_size=16384):
            if _aborted(abort_event):
                return b"", True, True
            if not chunk:
                continue
            remaining = max_bytes - total
            if len(chunk) > remaining:
                chunks.append(chunk[:remaining])
                total += remaining
                truncated = True
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks), truncated, False

    raw = getattr(resp, "content", b"") or b""
    if len(raw) > max_bytes:
        return raw[:max_bytes], True, False
    return raw, False, False


def fetch_webpage(
    url: str,
    max_chars: int = FETCH_DEFAULT_MAX_CHARS,
    *,
    timeout: float = FETCH_TIMEOUT_SECONDS,
    max_redirects: int = FETCH_MAX_REDIRECTS,
    max_bytes: int = FETCH_MAX_BYTES,
    abort_event: Optional[Any] = None,
) -> Dict[str, Any]:
    """Fetches a webpage safely with SSRF checks on the initial URL and every redirect."""
    if _aborted(abort_event):
        return {"status": "aborted", "error": "ABORTED", "message": "fetch aborted", "truncated": False}

    try:
        char_limit = max(FETCH_MIN_CHARS, min(FETCH_MAX_CHARS_LIMIT, int(max_chars)))
    except (TypeError, ValueError):
        char_limit = FETCH_DEFAULT_MAX_CHARS

    current_url, err = _validate_target_url(url)
    if err or not current_url:
        return _error_payload(err or "INVALID_URL", "URL is invalid or blocked.")

    req_timeout = max(0.5, float(timeout or FETCH_TIMEOUT_SECONDS))
    redirects_seen = 0
    resp = None

    while True:
        if _aborted(abort_event):
            return {"status": "aborted", "error": "ABORTED", "message": "fetch aborted", "truncated": False}
        try:
            resp = requests.get(
                current_url,
                headers={"User-Agent": "NeonRoute-Assistant/1.0"},
                stream=True,
                allow_redirects=False,
                timeout=req_timeout,
            )
        except requests.Timeout:
            return _error_payload("TIMEOUT", "Webpage request timed out.")
        except requests.ConnectionError:
            return _error_payload("OFFLINE", "Target host is unreachable.")
        except requests.RequestException:
            return _error_payload("NETWORK_ERROR", "Webpage request failed.")

        status_code = int(getattr(resp, "status_code", 0) or 0)
        headers = getattr(resp, "headers", None) or {}
        location = str(headers.get("Location") or headers.get("location") or "").strip()

        if 300 <= status_code < 400 and location:
            try:
                resp.close()
            except Exception:
                pass
            redirects_seen += 1
            if redirects_seen > max_redirects:
                return _error_payload("TOO_MANY_REDIRECTS", "Too many redirects.")
            next_url = urljoin(current_url, location)
            if is_captcha_or_sso_url(next_url):
                return _error_payload("BLOCKED_CAPTCHA_SSO", "Redirect target is a captcha or SSO page.")
            current_url, err = _validate_target_url(next_url)
            if err or not current_url:
                return _error_payload(err or "BLOCKED_HOST", "Redirect target is invalid or blocked.")
            continue

        break

    try:
        if status_code != 200:
            return _error_payload("HTTP_ERROR", f"Target returned HTTP {status_code}.")

        raw_ct = str(headers.get("Content-Type") or headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if raw_ct and raw_ct not in _ALLOWED_CONTENT_TYPES:
            return _error_payload("UNSUPPORTED_CONTENT", "Unsupported content type.")

        body, body_truncated, was_aborted = _read_limited_body(resp, max_bytes, abort_event)
        if was_aborted:
            return {"status": "aborted", "error": "ABORTED", "message": "fetch aborted", "truncated": True}

        encoding = str(getattr(resp, "encoding", None) or "utf-8")
        try:
            decoded = body.decode(encoding, errors="replace")
        except LookupError:
            decoded = body.decode("utf-8", errors="replace")

        if raw_ct == "text/plain":
            title = ""
            lines = [" ".join(line.split()) for line in decoded.splitlines()]
            text = "\n".join(line for line in lines if line)
        else:
            extractor = _TextExtractor()
            extractor.feed(decoded)
            extractor.close()
            title, text = extractor.get_result()

        text_truncated = len(text) > char_limit
        if text_truncated:
            text = text[:char_limit]

        return {
            "status": "ok",
            "url": current_url,
            "title": title,
            "content": text,
            "content_type": raw_ct or "text/html",
            "truncated": bool(body_truncated or text_truncated),
        }
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass


__all__ = [
    "FETCH_TIMEOUT_SECONDS",
    "FETCH_MAX_REDIRECTS",
    "FETCH_MAX_BYTES",
    "FETCH_DEFAULT_MAX_CHARS",
    "FETCH_MIN_CHARS",
    "FETCH_MAX_CHARS_LIMIT",
    "FETCH_MAX_URL_LENGTH",
    "is_captcha_or_sso_url",
    "fetch_webpage",
]

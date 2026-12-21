"""Background web research distillation cache for NeonRoute.

Captures raw `web_search` / `fetch_webpage` tool results into a durable queue
(`data/web_research_queue/pending_<ts>_<short_id>.json`), filters ephemeral
queries, distills evergreen facts into `knowledge_base/web_cache/<topic_slug>.md`
via the Assistant LLM (with `enable_thinking=False`, `id_slot=None`), and
compresses oversized notes (>3000 chars -> ~2000 chars) atomically.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from config import DATA_DIR, KNOWLEDGE_BASE_DIR
from services.markdown_chunker import strip_frontmatter
from services.task_queue import InferenceTask, PRIORITY_LOW, get_task_queue

logger = logging.getLogger("NeonRoute.WebResearchCache")

WEB_TOOLS = frozenset({"web_search", "fetch_webpage"})
MIN_RAW_OUTPUT_CHARS = 200
MAX_RAW_INPUT_CHARS = 12000
COMPRESS_THRESHOLD_CHARS = 3000
COMPRESS_TARGET_CHARS = 2000
MAX_SLUG_LENGTH = 64

EPHEMERAL_MARKER_GROUPS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "temporal",
        (
            "сегодня",
            "вчера",
            "завтра",
            "послезавтра",
            "сейчас",
            "прямо сейчас",
            "на этой неделе",
            "на выходных",
            "в этом месяце",
            "текущий",
            "последние новости",
            "свежие новости",
            "что произошло",
            "только что",
            "прямой эфир",
            "трансляция",
            "счет матча",
            "результаты матча",
        ),
    ),
    (
        "finance_prices",
        (
            "цена",
            "цены",
            "стоимость",
            "сколько стоит",
            "прайс",
            "дешево",
            "скидка",
            "акция",
            "распродажа",
            "курс",
            "котировки",
            "акции",
            "биткоин",
            "доллар",
            "евро",
            "рубль",
            "купить",
            "заказать",
            "доставка",
            "в наличии",
            "где купить",
            "магазин",
            "маркетплейс",
            "аренда",
            "снять",
        ),
    ),
    (
        "logistics_travel",
        (
            "билет",
            "билеты",
            "авиабилет",
            "авиабилеты",
            "рейс",
            "расписание",
            "поезд",
            "автобус",
            "электричка",
            "маршрут",
            "пробки",
            "заторы",
            "такси",
            "отель",
            "бронь",
            "часы работы",
            "режим работы",
            "до скольки работает",
            "когда открывается",
            "рядом со мной",
            "ближайший",
            "адрес",
            "телефон",
        ),
    ),
    (
        "weather_nature",
        (
            "погода",
            "прогноз",
            "температура",
            "дождь",
            "снег",
            "ветер",
            "давление",
            "влажность",
            "магнитные бури",
            "восход",
            "закат",
        ),
    ),
    (
        "navigation",
        (
            "дай ссылку",
            "официальный сайт",
            "перейти на",
        ),
    ),
)

# Backwards-compatible flat tuple of all ephemeral markers.
EPHEMERAL_MARKERS: Tuple[str, ...] = tuple(
    marker for _cat, markers in EPHEMERAL_MARKER_GROUPS for marker in markers
)

# Context markers indicating evergreen reference knowledge (bypass soft Stage 2 skips).
EVERGREEN_ALLOWLIST_MARKERS: Tuple[str, ...] = (
    "механика",
    "гайд",
    "как работает",
    "обзор",
    "сравнение",
    "в игре",
    "крафт",
    "лор",
    "сюжет",
    "билд",
    "характеристики",
    "оптимизация",
    "настройка",
    "архитектура",
)

# Always skipped on Stage 2 even if an allowlist marker is present.
HARD_EPHEMERAL_MARKERS: Tuple[str, ...] = (
    "погода",
    "прогноз",
    "пробки",
    "курс",
)

_THINK_PAIR_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_THINK_TAIL_RE = re.compile(r"<think>[\s\S]*$", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s\"'<>\]\)]+")
_NON_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")

DISTILL_SYSTEM_PROMPT = (
    "You are a knowledge curator for a personal local wiki. "
    "Given the user's question, an optional list of existing `topic_slug` values, and raw web tool results, "
    "decide whether the results contain concrete, verified, long-lived / evergreen facts "
    "(guides, specifications, patch notes, recipes, reference info, library APIs, hardware facts, game mechanics).\n"
    "Always reply strictly with `SKIP` (no JSON, no commentary) if ANY of the following apply:\n"
    "- ephemeral info: prices for tickets, flights, hotels, products, or services;\n"
    "- transport schedules, routes, or business opening hours;\n"
    "- daily news, weather, forecasts, exchange rates, stock/crypto quotes, live scores, or traffic;\n"
    "- no direct, verifiable answer to the user's question is present in the tool results;\n"
    "- sources are contradictory, fragmentary, promotional, or contain only vague claims without concrete facts.\n"
    "Otherwise reply strictly with valid JSON (no markdown fences, no commentary):\n"
    '{"topic_slug": "lowercase_ascii_slug", "title": "Short title", "summary": "Concise factual markdown note"}\n'
    "Rules:\n"
    "1. `topic_slug` must be lowercase ASCII letters, digits, and underscores only (max 50 chars).\n"
    "2. If new facts belong to an already existing topic from the `topic_slug` list "
    "(same game, project, technology, product, or domain), REUSE that existing `topic_slug` to append to the note "
    "instead of creating a narrower slug. Create a new `topic_slug` only for a genuinely new topic.\n"
    "3. Strict grounding: base `summary` ONLY on explicit claims in the tool results. "
    "Do NOT add facts from memory, guess, or interpret ambiguous snippets. "
    "Preserve names, titles, terms, commands, numbers, and dates exactly as stated in the sources; "
    "if an entity is not explicitly confirmed in the text, omit it.\n"
    "4. Zero fluff: exclude intros, opinions, tautologies, obvious statements, and generic placeholders. "
    "Every sentence or bullet must state a verifiable fact (parameter, rule, reason, limit, version, step, or condition). "
    "If that is not possible, reply `SKIP`.\n"
    "5. Write `summary` in the language of the user's query, dense and structured (bullet points, key versions/numbers/commands)."
)

COMPRESS_SYSTEM_PROMPT = (
    "You are a concise wiki editor. Merge and compress the provided Markdown note body "
    f"to approximately {COMPRESS_TARGET_CHARS} characters (strictly shorter than the input). "
    "Remove duplicates, obsolete contradictions (prefer newer dated sections), and filler. "
    "Preserve key facts, versions, numbers, commands, and URLs/references. "
    "Return ONLY the compressed Markdown body (no YAML frontmatter, no commentary, no `<think>` tags)."
)

_STATE_LOCK = threading.Lock()
_ACTIVE_TASK_COUNT = 0
_IDLE_EVENT = threading.Event()
_IDLE_EVENT.set()


def get_queue_dir(custom_queue_dir: Optional[Path] = None) -> Path:
    return Path(custom_queue_dir) if custom_queue_dir is not None else (DATA_DIR / "web_research_queue")


def get_cache_dir(custom_cache_dir: Optional[Path] = None) -> Path:
    return Path(custom_cache_dir) if custom_cache_dir is not None else (KNOWLEDGE_BASE_DIR / "web_cache")


def sanitize_topic_slug(raw_slug: str, fallback: str = "web_note") -> str:
    """Normalizes a topic slug to safe lowercase `[a-z0-9_]` without path traversal."""
    text = str(raw_slug or "").strip().lower()
    text = text.replace("\\", "_").replace("/", "_").replace("..", "_")
    text = text.replace("-", "_").replace(" ", "_")
    text = _NON_SLUG_RE.sub("_", text)
    text = _MULTI_UNDERSCORE_RE.sub("_", text).strip("_")
    if len(text) > MAX_SLUG_LENGTH:
        text = text[:MAX_SLUG_LENGTH].rstrip("_")
    return text or fallback


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _strip_think_tags(text: str) -> str:
    cleaned = _THINK_PAIR_RE.sub("", str(text or ""))
    cleaned = re.sub(r"</think>", "", cleaned, flags=re.IGNORECASE)
    cleaned = _THINK_TAIL_RE.sub("", cleaned)
    return cleaned.strip()


def _extract_urls_from_text(text: str) -> List[str]:
    urls: List[str] = []
    seen = set()
    for match in _URL_RE.findall(str(text or "")):
        url = match.rstrip(".,;:!?")
        try:
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                continue
        except Exception:
            continue
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def _collect_web_tool_messages(tool_trace: Optional[List[Dict[str, Any]]]) -> Tuple[List[str], List[Dict[str, str]], List[str]]:
    """Returns `(all_tool_names, web_entries, unique_urls)` from an assistant tool trace."""
    all_tools: List[str] = []
    web_entries: List[Dict[str, str]] = []
    urls: List[str] = []
    seen_urls = set()

    for item in tool_trace or []:
        if not isinstance(item, dict):
            continue
        if item.get("role") != "tool":
            continue
        name = str(item.get("name") or "").strip().lower()
        if not name:
            continue
        all_tools.append(name)
        if name not in WEB_TOOLS:
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        # Skip failed/disabled tool outputs
        lower_head = content[:200].lower()
        if content.startswith("INVALID_ARGS"):
            continue
        if '"status": "disabled"' in lower_head or '"status":"disabled"' in lower_head:
            continue
        if '"status": "error"' in lower_head or '"status":"error"' in lower_head:
            continue
        if '"status": "cancelled"' in lower_head or '"status":"cancelled"' in lower_head:
            continue

        web_entries.append({"name": name, "content": content})
        for u in _extract_urls_from_text(content):
            if u not in seen_urls:
                seen_urls.add(u)
                urls.append(u)

    return all_tools, web_entries, urls


def has_web_research_tools(tool_trace: Optional[List[Dict[str, Any]]]) -> bool:
    """Fast check for whether a tool trace contains usable `web_search`/`fetch_webpage` outputs."""
    _all, web_entries, _urls = _collect_web_tool_messages(tool_trace)
    return bool(web_entries)


def evaluate_pre_filter(
    user_query: str,
    tool_trace: Optional[List[Dict[str, Any]]],
    *,
    had_error: bool = False,
    aborted: bool = False,
) -> Tuple[bool, str, List[Dict[str, str]], List[str], int]:
    """
    Stages 1 & 2 of the 3-stage filter (free, CPU-only).
    Returns `(should_queue, reason, web_entries, urls, total_raw_chars)`.
    """
    if had_error or aborted:
        return False, "turn_error_or_aborted", [], [], 0

    all_tools, web_entries, urls = _collect_web_tool_messages(tool_trace)
    if not web_entries:
        if all_tools and set(all_tools) <= {"get_weather"}:
            return False, "weather_only", [], [], 0
        return False, "no_web_tools", [], [], 0

    total_chars = sum(len(e["content"]) for e in web_entries)
    if total_chars < MIN_RAW_OUTPUT_CHARS:
        return False, "output_too_short", web_entries, urls, total_chars

    query_lower = str(user_query or "").lower().replace("ё", "е")
    matched_category: Optional[str] = None
    has_hard_marker = any(marker in query_lower for marker in HARD_EPHEMERAL_MARKERS)

    for category, markers in EPHEMERAL_MARKER_GROUPS:
        for marker in markers:
            if marker in query_lower:
                matched_category = category
                break
        if matched_category is not None:
            break

    if matched_category is not None:
        if has_hard_marker or not any(allow in query_lower for allow in EVERGREEN_ALLOWLIST_MARKERS):
            return False, f"ephemeral_keyword:{matched_category}", web_entries, urls, total_chars

    return True, "passed_prefilter", web_entries, urls, total_chars


def _format_frontmatter(topic: str, updated_at: str, urls: List[str]) -> str:
    unique_urls: List[str] = []
    seen = set()
    for u in urls:
        u_clean = str(u or "").strip()
        if u_clean and u_clean not in seen:
            seen.add(u_clean)
            unique_urls.append(u_clean)

    lines = [
        "---",
        "source: web_research",
        f"topic: {topic}",
        f"updated_at: {updated_at}",
    ]
    if unique_urls:
        lines.append("urls:")
        for u in unique_urls:
            lines.append(f"  - {u}")
    else:
        lines.append("urls: []")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def _parse_distill_response(raw_response: str) -> Tuple[str, Optional[Dict[str, str]]]:
    """Returns `(status, payload)` where status is `skip`, `ok`, or `parse_error`."""
    cleaned = _strip_think_tags(raw_response)
    if not cleaned:
        return "parse_error", None

    # Handle explicit SKIP
    upper = cleaned.strip().strip("`").strip().upper()
    if upper == "SKIP" or upper.startswith("SKIP\n") or upper.startswith("SKIP "):
        return "skip", None

    # Strip optional markdown code fences around JSON
    json_text = cleaned
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence_match:
        json_text = fence_match.group(1).strip()

    parsed: Any = None
    try:
        parsed = json.loads(json_text)
    except json.JSONDecodeError:
        s_idx = json_text.find("{")
        e_idx = json_text.rfind("}")
        if s_idx != -1 and e_idx > s_idx:
            try:
                parsed = json.loads(json_text[s_idx : e_idx + 1])
            except Exception:
                return "parse_error", None
        else:
            return "parse_error", None

    if not isinstance(parsed, dict):
        return "parse_error", None

    slug = sanitize_topic_slug(str(parsed.get("topic_slug") or ""), fallback="")
    title = str(parsed.get("title") or "").strip()
    summary = str(parsed.get("summary") or "").strip()
    if not slug or not summary:
        return "parse_error", None

    return "ok", {"topic_slug": slug, "title": title or slug, "summary": summary}


def _resolve_default_lm_client(lm_client: Optional[Any] = None) -> Optional[Any]:
    if lm_client is not None:
        return lm_client
    try:
        from services.vram_arbiter import VRAMArbiter
        arbiter = VRAMArbiter.get_instance()
        client = getattr(arbiter, "lm_client", None)
        if client is not None:
            return client
    except Exception:
        pass
    try:
        from config import DEFAULT_LM_STUDIO_URL
        from services.lm_studio import LMStudioClient
        return LMStudioClient(DEFAULT_LM_STUDIO_URL)
    except Exception as exc:
        logger.debug("[WebResearchCache] lm_client_init_failed error=%s", exc)
        return None


def _list_existing_topic_slugs(cache_dir: Path, limit: int = 80) -> List[str]:
    """Returns up to `limit` existing topic slugs from `*.md` in `cache_dir`, newest first."""
    if not cache_dir.exists():
        return []
    entries: List[Tuple[float, str]] = []
    for item in cache_dir.glob("*.md"):
        if not item.is_file():
            continue
        if item.name.startswith(".") or item.name.endswith(".tmp"):
            continue
        try:
            mtime = item.stat().st_mtime
        except OSError:
            mtime = 0.0
        entries.append((mtime, item.stem))
    entries.sort(key=lambda pair: (-pair[0], pair[1]))
    return [slug for _mtime, slug in entries[: max(0, int(limit))]]


def _build_distill_messages(
    user_query: str,
    web_entries: List[Dict[str, str]],
    existing_slugs: Optional[List[str]] = None,
) -> List[Dict[str, str]]:
    parts: List[str] = []
    remaining = MAX_RAW_INPUT_CHARS
    for entry in web_entries:
        if remaining <= 0:
            break
        chunk = entry["content"][:remaining]
        parts.append(f"[{entry['name']}]\n{chunk}")
        remaining -= len(chunk)
    raw_block = "\n\n---\n\n".join(parts)
    existing_line = ""
    if existing_slugs:
        existing_line = f"Существующие темы (topic_slug): {', '.join(existing_slugs)}\n\n"
    user_payload = (
        f"{existing_line}"
        f"User question:\n{str(user_query or '').strip()[:1000]}\n\n"
        f"Raw web tool results:\n{raw_block}"
    )
    return [
        {"role": "system", "content": DISTILL_SYSTEM_PROMPT},
        {"role": "user", "content": user_payload},
    ]


def _maybe_compress_body(
    body: str,
    lm_client: Any,
    abort_event: Optional[threading.Event] = None,
) -> Tuple[str, bool]:
    """Compresses note body if > COMPRESS_THRESHOLD_CHARS. Returns `(new_body, was_compressed)`."""
    chars_before = len(body)
    if chars_before <= COMPRESS_THRESHOLD_CHARS:
        return body, False

    if abort_event is not None and abort_event.is_set():
        logger.info(
            "[WebResearchCache] action=compression_skipped reason=aborted chars_before=%d chars_after=%d duration_ms=0.0",
            chars_before,
            chars_before,
        )
        return body, False

    started = time.perf_counter()
    try:
        raw_resp = lm_client.chat_completion(
            messages=[
                {"role": "system", "content": COMPRESS_SYSTEM_PROMPT},
                {"role": "user", "content": body},
            ],
            temperature=0.1,
            max_tokens=1600,
            stream=False,
            emit_signal=False,
            enable_thinking=False,
            id_slot=None,
            purpose="web_research_compress",
            abort_event=abort_event,
        )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
    except Exception as exc:
        duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
        logger.warning(
            "[WebResearchCache] action=compression_failed reason=%s chars_before=%d chars_after=%d duration_ms=%s",
            type(exc).__name__,
            chars_before,
            chars_before,
            duration_ms,
        )
        return body, False

    compressed = _strip_think_tags(str(raw_resp or ""))
    if not compressed:
        logger.warning(
            "[WebResearchCache] action=compression_skipped reason=empty_result chars_before=%d chars_after=%d duration_ms=%s",
            chars_before,
            chars_before,
            duration_ms,
        )
        return body, False

    # Never keep output if it failed to shrink the note.
    if len(compressed) >= chars_before:
        logger.info(
            "[WebResearchCache] action=compression_skipped reason=not_smaller chars_before=%d chars_after=%d duration_ms=%s",
            chars_before,
            len(compressed),
            duration_ms,
        )
        return body, False

    logger.info(
        "[WebResearchCache] action=compressed reason=exceeded_threshold chars_before=%d chars_after=%d duration_ms=%s",
        chars_before,
        len(compressed),
        duration_ms,
    )
    return compressed, True


def _upsert_note_file(
    *,
    topic_slug: str,
    title: str,
    summary: str,
    urls: List[str],
    cache_dir: Path,
    lm_client: Any,
    abort_event: Optional[threading.Event] = None,
    today_str: Optional[str] = None,
) -> Tuple[Path, str]:
    """Creates, appends, or compresses+overwrites `web_cache/<topic_slug>.md` atomically."""
    safe_slug = sanitize_topic_slug(topic_slug)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = (cache_dir / f"{safe_slug}.md").resolve()
    if target.parent != cache_dir.resolve():
        raise ValueError(f"Unsafe topic_slug path traversal blocked: {topic_slug}")

    updated_at = today_str or datetime.now().strftime("%Y-%m-%d")
    section_text = f"## {updated_at} — {title}\n\n{summary.strip()}"

    if target.exists():
        existing_raw = target.read_text(encoding="utf-8", errors="replace")
        existing_meta, existing_body = strip_frontmatter(existing_raw)
        chars_before = len(existing_body.strip())
        existing_urls = existing_meta.get("urls") if isinstance(existing_meta.get("urls"), list) else []
        merged_urls = list(dict.fromkeys([str(u) for u in existing_urls] + [str(u) for u in urls]))
        new_body = (existing_body.strip() + "\n\n" + section_text).strip()
        action = "appended"
    else:
        chars_before = 0
        merged_urls = list(dict.fromkeys(str(u) for u in urls))
        new_body = f"# {title}\n\n{section_text}".strip()
        action = "created"

    final_body, was_compressed = _maybe_compress_body(new_body, lm_client, abort_event=abort_event)
    if was_compressed and action == "appended":
        action = "overwritten"

    frontmatter = _format_frontmatter(safe_slug, updated_at, merged_urls)
    full_content = frontmatter + final_body.strip() + "\n"
    _atomic_write_text(target, full_content)

    rel_path = f"web_cache/{safe_slug}.md"
    logger.info(
        "[WebResearchCache] action=%s path=%s chars_before=%d chars_after=%d",
        action,
        rel_path,
        chars_before,
        len(final_body),
    )
    return target, action


def _mark_active_start() -> None:
    global _ACTIVE_TASK_COUNT
    with _STATE_LOCK:
        _ACTIVE_TASK_COUNT += 1
        _IDLE_EVENT.clear()


def _mark_active_done() -> None:
    global _ACTIVE_TASK_COUNT
    with _STATE_LOCK:
        if _ACTIVE_TASK_COUNT > 0:
            _ACTIVE_TASK_COUNT -= 1
        if _ACTIVE_TASK_COUNT == 0:
            _IDLE_EVENT.set()


def wait_for_active_tasks(timeout: float = 3.5) -> bool:
    """Waits up to `timeout` seconds for any active web_research_cache task to finish."""
    return _IDLE_EVENT.wait(timeout=max(0.0, float(timeout)))


def process_pending_file(
    pending_path: Path,
    *,
    lm_client: Optional[Any] = None,
    cache_dir: Optional[Path] = None,
    abort_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """
    Processes a single `pending_*.json` file:
    runs stage 3 LLM filter/distillation, updates `.md` (and compresses if >3000 chars),
    and removes `pending_*.json` strictly on `ok` or `skip`.
    """
    _mark_active_start()
    try:
        if abort_event is not None and abort_event.is_set():
            return {"status": "aborted", "pending_path": str(pending_path)}

        if not pending_path.exists():
            return {"status": "missing", "pending_path": str(pending_path)}

        try:
            payload = json.loads(pending_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("[WebResearchCache] status=parse_error reason=bad_pending_json path=%s error=%s", pending_path.name, exc)
            return {"status": "parse_error", "pending_path": str(pending_path)}

        user_query = str(payload.get("user_query") or "")
        web_entries = payload.get("web_entries") or []
        urls = payload.get("urls") or []
        if not web_entries:
            pending_path.unlink(missing_ok=True)
            logger.info("[WebResearchCache] status=skip reason=empty_web_entries topic_slug=- summary_len=0 urls_count=0 duration_ms=0.0")
            return {"status": "skip", "reason": "empty_web_entries"}

        client = _resolve_default_lm_client(lm_client)
        if client is None:
            logger.warning("[WebResearchCache] status=llm_error reason=no_lm_client topic_slug=- summary_len=0 urls_count=%d duration_ms=0.0", len(urls))
            return {"status": "llm_error", "reason": "no_lm_client"}

        target_dir = get_cache_dir(cache_dir)
        existing_slugs = _list_existing_topic_slugs(target_dir)
        logger.debug(
            "[WebResearchCache] distill_request existing_topics=%d urls_count=%d",
            len(existing_slugs),
            len(urls),
        )
        messages = _build_distill_messages(user_query, web_entries, existing_slugs=existing_slugs)
        started = time.perf_counter()
        try:
            raw_resp = client.chat_completion(
                messages=messages,
                temperature=0.1,
                max_tokens=1200,
                stream=False,
                emit_signal=False,
                enable_thinking=False,
                id_slot=None,
                purpose="web_research_distill",
                abort_event=abort_event,
            )
            duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
        except InterruptedError:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
            logger.info("[WebResearchCache] status=timeout reason=aborted topic_slug=- summary_len=0 urls_count=%d duration_ms=%s", len(urls), duration_ms)
            return {"status": "aborted"}
        except TimeoutError as exc:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
            logger.warning("[WebResearchCache] status=timeout reason=%s topic_slug=- summary_len=0 urls_count=%d duration_ms=%s", type(exc).__name__, len(urls), duration_ms)
            return {"status": "timeout", "error": str(exc)}
        except Exception as exc:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
            logger.warning("[WebResearchCache] status=llm_error reason=%s topic_slug=- summary_len=0 urls_count=%d duration_ms=%s", type(exc).__name__, len(urls), duration_ms)
            return {"status": "llm_error", "error": str(exc)}

        status, distilled = _parse_distill_response(str(raw_resp or ""))
        if status == "skip":
            pending_path.unlink(missing_ok=True)
            logger.info("[WebResearchCache] status=skip topic_slug=- summary_len=0 urls_count=%d duration_ms=%s", len(urls), duration_ms)
            return {"status": "skip"}
        if status != "ok" or distilled is None:
            logger.warning("[WebResearchCache] status=parse_error topic_slug=- summary_len=0 urls_count=%d duration_ms=%s", len(urls), duration_ms)
            return {"status": "parse_error"}

        topic_slug = distilled["topic_slug"]
        title = distilled["title"]
        summary = distilled["summary"]
        logger.info(
            "[WebResearchCache] status=ok topic_slug=%s summary_len=%d urls_count=%d existing_topics=%d duration_ms=%s",
            topic_slug,
            len(summary),
            len(urls),
            len(existing_slugs),
            duration_ms,
        )

        try:
            note_path, action = _upsert_note_file(
                topic_slug=topic_slug,
                title=title,
                summary=summary,
                urls=urls,
                cache_dir=target_dir,
                lm_client=client,
                abort_event=abort_event,
            )
        except Exception as exc:
            logger.error(
                "[WebResearchCache] action=error path=web_cache/%s.md reason=%s",
                topic_slug,
                type(exc).__name__,
            )
            return {"status": "write_error", "error": str(exc)}

        pending_path.unlink(missing_ok=True)
        return {"status": "ok", "topic_slug": topic_slug, "path": str(note_path), "action": action}
    finally:
        _mark_active_done()


def _enqueue_pending_processing(
    pending_path: Path,
    *,
    lm_client: Optional[Any] = None,
    cache_dir: Optional[Path] = None,
) -> bool:
    tq = get_task_queue()
    if tq is not None and getattr(tq, "_running", False) and hasattr(tq, "enqueue"):
        task = InferenceTask(
            name="WebResearchCacheDistill",
            task_type="web_research_cache",
            func=process_pending_file,
            args=(pending_path,),
            kwargs={"lm_client": lm_client, "cache_dir": cache_dir},
            priority=PRIORITY_LOW,
            metadata={"silent": True},
        )
        task.kwargs["abort_event"] = task.is_aborted
        tq.enqueue(task)
        return True

    logger.debug("[WebResearchCache] task_queue_unavailable deferred=%s", pending_path.name)
    return False


def enqueue_web_research(
    user_query: str,
    tool_trace: Optional[List[Dict[str, Any]]],
    *,
    had_error: bool = False,
    aborted: bool = False,
    queue_dir: Optional[Path] = None,
    cache_dir: Optional[Path] = None,
    lm_client: Optional[Any] = None,
) -> Optional[Path]:
    """
    Runs stages 1 & 2 filter, persists `pending_<ts>_<short_id>.json` atomically,
    and enqueues background LLM distillation on `TaskQueueWorker` (`PRIORITY_LOW`).
    Returns the queued `Path`, or `None` if skipped.
    """
    should_queue, reason, web_entries, urls, total_chars = evaluate_pre_filter(
        user_query,
        tool_trace,
        had_error=had_error,
        aborted=aborted,
    )
    tool_names = ",".join(sorted({e["name"] for e in web_entries})) if web_entries else "-"
    if not should_queue:
        logger.debug(
            "[WebResearchCache] decision=skipped reason=%s tools=%s input_chars=%d",
            reason,
            tool_names,
            total_chars,
        )
        return None

    target_queue = get_queue_dir(queue_dir)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    short_id = uuid.uuid4().hex[:8]
    pending_path = target_queue / f"pending_{ts}_{short_id}.json"

    record = {
        "created_at": datetime.now().isoformat(),
        "user_query": str(user_query or "").strip()[:1000],
        "web_entries": web_entries,
        "urls": urls,
    }
    _atomic_write_text(pending_path, json.dumps(record, ensure_ascii=False, indent=2))
    logger.info(
        "[WebResearchCache] decision=queued reason=%s tools=%s input_chars=%d pending=%s",
        reason,
        tool_names,
        total_chars,
        pending_path.name,
    )

    _enqueue_pending_processing(pending_path, lm_client=lm_client, cache_dir=cache_dir)
    return pending_path


def cleanup_and_resume_on_startup(
    *,
    queue_dir: Optional[Path] = None,
    cache_dir: Optional[Path] = None,
    lm_client: Optional[Any] = None,
) -> Dict[str, int]:
    """
    Removes orphaned `.tmp` files in `web_cache/` and re-enqueues any leftover
    `pending_*.json` files in `data/web_research_queue/` for background processing.
    """
    removed_tmp = 0
    resumed = 0

    target_cache = get_cache_dir(cache_dir)
    if target_cache.exists():
        for tmp_file in target_cache.glob("*.tmp"):
            if tmp_file.is_file():
                try:
                    tmp_file.unlink()
                    removed_tmp += 1
                except OSError:
                    pass

    target_queue = get_queue_dir(queue_dir)
    if target_queue.exists():
        for pending_file in sorted(target_queue.glob("pending_*.json")):
            if pending_file.is_file():
                if _enqueue_pending_processing(pending_file, lm_client=lm_client, cache_dir=target_cache):
                    resumed += 1

    if removed_tmp or resumed:
        logger.info(
            "[WebResearchCache] action=startup_cleanup removed_tmp=%d resumed_pending=%d",
            removed_tmp,
            resumed,
        )
    return {"removed_tmp": removed_tmp, "resumed": resumed}

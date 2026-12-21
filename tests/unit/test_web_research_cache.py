"""Isolated unit tests for the web_cache distillation pipeline."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List

import pytest

from services.assistant_prompt_builder import AssistantPromptBuilder
from services.knowledge_manager import KnowledgeManager
from services.markdown_chunker import MarkdownChunker, strip_frontmatter
from services.web_research_cache import (
    cleanup_and_resume_on_startup,
    enqueue_web_research,
    evaluate_pre_filter,
    process_pending_file,
    sanitize_topic_slug,
)


class _FakeLLMClient:
    def __init__(self, responses: List[Any]):
        self._responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def chat_completion(self, **kwargs):
        self.calls.append(kwargs)
        if not self._responses:
            raise RuntimeError("No fake response queued")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _make_web_trace(text: str, name: str = "web_search") -> List[Dict[str, Any]]:
    return [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": name, "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": name, "content": text},
    ]


def test_strip_frontmatter_and_chunker_and_triggers():
    raw = (
        "---\n"
        "source: web_research\n"
        "topic: bg3_patch_info\n"
        "updated_at: 2026-12-21\n"
        "urls:\n"
        "  - https://example.com/patch7\n"
        "---\n\n"
        "# Baldur's Gate 3 Patch 7\n\n"
        "Official mod manager support and split-screen updates were released in Patch 7.\n"
    )
    meta, body = strip_frontmatter(raw)
    assert meta["source"] == "web_research"
    assert meta["topic"] == "bg3_patch_info"
    assert meta["updated_at"] == "2026-12-21"
    assert meta["urls"] == ["https://example.com/patch7"]
    assert not body.startswith("---")
    assert "urls:" not in body

    chunks = MarkdownChunker.chunk_document(raw, filename="web_cache/bg3_patch_info.md")
    assert len(chunks) == 1
    assert chunks[0]["chunk_id"] == "web_cache/bg3_patch_info.md#c0"
    assert "source: web_research" not in chunks[0]["text"]
    assert "updated_at:" not in chunks[0]["text"]

    triggers = KnowledgeManager.extract_triggers(raw, max_triggers=10)
    lowered = {t.lower() for t in triggers}
    assert "updated_at" not in lowered
    assert "web_research" not in lowered
    assert "urls" not in lowered


def test_recursive_scan_delete_and_priority(tmp_path: Path):
    kb_dir = tmp_path / "knowledge_base"
    web_dir = kb_dir / "web_cache"
    web_dir.mkdir(parents=True)

    root_doc = kb_dir / "vulkan_guide.md"
    root_doc.write_text(
        "# Vulkan Pipeline Guide\n\n"
        "Vulkan shader pipeline compilation and descriptor set binding instructions for local rendering.\n",
        encoding="utf-8",
    )
    web_doc = web_dir / "vulkan_notes.md"
    web_doc.write_text(
        "---\n"
        "source: web_research\n"
        "topic: vulkan_notes\n"
        "updated_at: 2026-12-20\n"
        "urls:\n"
        "  - https://vulkan.org/docs\n"
        "---\n\n"
        "# Vulkan Pipeline Guide\n\n"
        "Vulkan shader pipeline compilation and descriptor set binding instructions for local rendering.\n",
        encoding="utf-8",
    )
    # Hidden file must be ignored by scan_and_sync
    (web_dir / ".hidden.md").write_text("# Secret\nIgnored hidden document.", encoding="utf-8")

    reg = KnowledgeManager.scan_and_sync(custom_dir=kb_dir)
    docs = reg["documents"]
    assert "vulkan_guide.md" in docs
    assert "web_cache/vulkan_notes.md" in docs
    assert "web_cache/.hidden.md" not in docs
    assert docs["web_cache/vulkan_notes.md"]["relative_path"] == "web_cache/vulkan_notes.md"
    assert docs["web_cache/vulkan_notes.md"]["source"] == "web_research"
    assert docs["web_cache/vulkan_notes.md"]["frontmatter_updated_at"] == "2026-12-20"

    idx = json.loads((kb_dir / "search_index.json").read_text(encoding="utf-8"))
    chunk_ids = {c["chunk_id"] for c in idx["chunks"]}
    assert "web_cache/vulkan_notes.md#c0" in chunk_ids

    snippet = KnowledgeManager.get_document_knowledge_snippet("web_cache/vulkan_notes.md", custom_dir=kb_dir)
    assert snippet is not None
    assert "Vulkan shader pipeline" in snippet

    hits = KnowledgeManager.find_relevant_documents("Vulkan shader pipeline compilation", threshold=0.1, custom_dir=kb_dir)
    assert len(hits) >= 2
    assert hits[0]["filename"] == "vulkan_guide.md"
    web_hit = next(h for h in hits if h["filename"] == "web_cache/vulkan_notes.md")
    assert hits[0]["relevance_score"] > web_hit["relevance_score"]

    assert KnowledgeManager.delete_file("web_cache/vulkan_notes.md", custom_dir=kb_dir) is True
    assert not web_doc.exists()
    reg_after = KnowledgeManager.load_registry(custom_dir=kb_dir)
    assert "web_cache/vulkan_notes.md" not in reg_after["documents"]


def test_prefilter_and_llm_skip(tmp_path: Path, monkeypatch):
    # Stage 1: weather_only
    ok, reason, *_ = evaluate_pre_filter("weather in moscow", _make_web_trace("sunny +20C " * 30, name="get_weather"))
    assert ok is False
    assert reason == "weather_only"

    # Stage 1: error / aborted
    ok, reason, *_ = evaluate_pre_filter("guide", _make_web_trace("long text " * 40), had_error=True)
    assert ok is False
    assert reason == "turn_error_or_aborted"

    # Stage 2: too short
    ok, reason, *_ = evaluate_pre_filter("python typing", _make_web_trace("short result"))
    assert ok is False
    assert reason == "output_too_short"

    # Stage 2: ephemeral marker (hard block)
    ok, reason, *_ = evaluate_pre_filter("курс доллара сегодня", _make_web_trace("USD rate details " * 30))
    assert ok is False
    assert reason.startswith("ephemeral_keyword:")

    # Stage 2: flight ticket prices skipped without queueing
    ok, reason, *_ = evaluate_pre_filter(
        "Посмотри в интернете примерные цены на билет на самолет",
        _make_web_trace("Примерные цены на авиабилеты Волгоград - Санкт-Петербург " * 10),
    )
    assert ok is False
    assert reason == "ephemeral_keyword:finance_prices"

    # Stage 2: navigation query skipped
    ok, reason, *_ = evaluate_pre_filter(
        "дай ссылку на официальный сайт",
        _make_web_trace("Official website link and overview text. " * 10),
    )
    assert ok is False
    assert reason == "ephemeral_keyword:navigation"

    # Stage 2: local info query skipped
    ok, reason, *_ = evaluate_pre_filter(
        "часы работы магазина рядом со мной",
        _make_web_trace("Магазин открыт ежедневно с 9:00 до 21:00 по адресу... " * 10),
    )
    assert ok is False
    assert reason in ("ephemeral_keyword:finance_prices", "ephemeral_keyword:logistics_travel")

    # Stage 2: allowlist exception passes evergreen game/economy query to Stage 3
    ok, reason, *_ = evaluate_pre_filter(
        "стоимость крафта и механика экономики в игре BG3",
        _make_web_trace("BG3 crafting cost formulas and vendor discount mechanics " * 10),
    )
    assert ok is True
    assert reason == "passed_prefilter"

    # Stage 2: hard ephemeral marker still skipped even with allowlist keyword
    ok, reason, *_ = evaluate_pre_filter(
        "погода и обзор прогноза",
        _make_web_trace("Weather forecast details for the upcoming week " * 10),
    )
    assert ok is False
    assert reason == "ephemeral_keyword:weather_nature"

    # Stage 3: LLM SKIP deletes pending file
    queue_dir = tmp_path / "queue"
    cache_dir = tmp_path / "web_cache"
    monkeypatch.setattr("services.web_research_cache.get_task_queue", lambda: None)

    long_content = "Official documentation details and architecture notes. https://example.com/info " * 8
    pending = enqueue_web_research(
        "Explain Python asyncio TaskGroup",
        _make_web_trace(long_content),
        queue_dir=queue_dir,
        cache_dir=cache_dir,
    )
    assert pending is not None and pending.exists()

    llm = _FakeLLMClient(["SKIP"])
    res = process_pending_file(pending, lm_client=llm, cache_dir=cache_dir)
    assert res["status"] == "skip"
    assert not pending.exists()
    assert not (cache_dir.exists() and list(cache_dir.glob("*.md")))
    assert llm.calls[0]["enable_thinking"] is False
    assert llm.calls[0]["id_slot"] is None


def test_create_append_and_compress_note(tmp_path: Path, monkeypatch):
    queue_dir = tmp_path / "queue"
    cache_dir = tmp_path / "web_cache"
    monkeypatch.setattr("services.web_research_cache.get_task_queue", lambda: None)

    # 1. Create
    raw1 = "Detailed reference about Rust borrow checker lifetimes and ownership rules. https://doc.rust-lang.org/book/ " * 6
    p1 = enqueue_web_research("Rust borrow checker guide", _make_web_trace(raw1), queue_dir=queue_dir, cache_dir=cache_dir)
    assert p1 is not None
    llm1 = _FakeLLMClient([json.dumps({
        "topic_slug": "../Rust-Borrow Checker!!",
        "title": "Rust Borrow Checker",
        "summary": "A" * 1700,
    })])
    r1 = process_pending_file(p1, lm_client=llm1, cache_dir=cache_dir)
    assert r1["status"] == "ok"
    assert r1["action"] == "created"
    assert r1["topic_slug"] == "rust_borrow_checker"
    assert sanitize_topic_slug("../Rust-Borrow Checker!!") == "rust_borrow_checker"
    note = cache_dir / "rust_borrow_checker.md"
    assert note.exists()
    assert not p1.exists()

    # 2. Append + compress (>3000 -> ~2000)
    raw2 = "Additional Rust NLL lifetime rules and common compiler diagnostics. https://rust-lang.org/edition-guide/ " * 6
    p2 = enqueue_web_research("Rust NLL lifetimes", _make_web_trace(raw2), queue_dir=queue_dir, cache_dir=cache_dir)
    assert p2 is not None
    compressed_body = "<think>internal</think>\n# Rust Borrow Checker\n\n" + ("Compressed summary. " * 95)
    llm2 = _FakeLLMClient([
        json.dumps({
            "topic_slug": "rust_borrow_checker",
            "title": "Rust NLL",
            "summary": "B" * 1700,
        }),
        compressed_body,
    ])
    r2 = process_pending_file(p2, lm_client=llm2, cache_dir=cache_dir)
    assert r2["status"] == "ok"
    assert r2["action"] == "overwritten"
    assert len(llm2.calls) == 2
    assert llm2.calls[1]["enable_thinking"] is False
    assert llm2.calls[1]["id_slot"] is None
    assert not p2.exists()

    meta, body = strip_frontmatter(note.read_text(encoding="utf-8"))
    assert meta["source"] == "web_research"
    assert "https://doc.rust-lang.org/book/" in meta["urls"]
    assert "https://rust-lang.org/edition-guide/" in meta["urls"]
    assert "<think>" not in body
    assert len(body) < 2500
    assert not list(cache_dir.glob("*.tmp"))


def test_queue_resilience_and_startup_cleanup(tmp_path: Path, monkeypatch):
    queue_dir = tmp_path / "queue"
    cache_dir = tmp_path / "web_cache"
    queue_dir.mkdir(parents=True)
    cache_dir.mkdir(parents=True)

    # Orphaned .tmp in web_cache
    orphan = cache_dir / "topic.md.deadbeef.tmp"
    orphan.write_text("partial write", encoding="utf-8")

    monkeypatch.setattr("services.web_research_cache.get_task_queue", lambda: None)
    raw = "Comprehensive documentation on SQLite WAL mode durability and checkpoints. https://sqlite.org/wal.html " * 6
    pending = enqueue_web_research("SQLite WAL mode", _make_web_trace(raw), queue_dir=queue_dir, cache_dir=cache_dir)
    assert pending is not None and pending.exists()

    # Simulate LLM failure -> pending file MUST remain on disk
    llm_fail = _FakeLLMClient([RuntimeError("LLM offline")])
    res = process_pending_file(pending, lm_client=llm_fail, cache_dir=cache_dir, abort_event=threading.Event())
    assert res["status"] == "llm_error"
    assert pending.exists()

    # Startup cleanup deletes orphan .tmp and re-enqueues pending_*.json
    enqueued_tasks: List[Any] = []

    class _FakeQueue:
        _running = True

        def enqueue(self, task):
            enqueued_tasks.append(task)

    monkeypatch.setattr("services.web_research_cache.get_task_queue", lambda: _FakeQueue())
    stats = cleanup_and_resume_on_startup(queue_dir=queue_dir, cache_dir=cache_dir)
    assert stats == {"removed_tmp": 1, "resumed": 1}
    assert not orphan.exists()
    assert len(enqueued_tasks) == 1
    assert enqueued_tasks[0].task_type == "web_research_cache"
    assert enqueued_tasks[0].kwargs["abort_event"] is enqueued_tasks[0].is_aborted


def test_prompt_builder_tags_web_cache_document():
    docs = [
        {
            "filename": "web_cache/bg3_patch_info.md",
            "chunk_id": "web_cache/bg3_patch_info.md#c0",
            "content_snippet": "Patch 7 adds official mod support.",
            "frontmatter_updated_at": "2026-12-21",
        },
        {
            "filename": "manual.md",
            "chunk_id": "manual.md#c0",
            "content_snippet": "Manual instructions from root.",
        },
    ]
    ctx = AssistantPromptBuilder.build_knowledge_context(docs)
    assert 'name="web_cache/bg3_patch_info.md" source="web_cache" updated="2026-12-21"' in ctx
    assert '<Document chunk_id="manual.md#c0" name="manual.md">' in ctx
    assert 'name="manual.md" source="web_cache"' not in ctx


def test_existing_topic_slugs_passed_and_appended(tmp_path: Path, monkeypatch):
    queue_dir = tmp_path / "queue"
    cache_dir = tmp_path / "web_cache"
    cache_dir.mkdir(parents=True)
    monkeypatch.setattr("services.web_research_cache.get_task_queue", lambda: None)

    existing_note = cache_dir / "mass_effect_3.md"
    existing_note.write_text(
        "---\n"
        "source: web_research\n"
        "topic: mass_effect_3\n"
        "updated_at: 2026-12-20\n"
        "urls:\n"
        "  - https://example.com/me3-overview\n"
        "---\n\n"
        "# Mass Effect 3\n\n"
        "## 2026-12-20 — Mass Effect 3\n\n"
        "Overview of Mass Effect 3 main campaign.\n",
        encoding="utf-8",
    )
    # Hidden file should be excluded from existing slugs list
    (cache_dir / ".draft.md").write_text("# Draft\n", encoding="utf-8")

    raw = (
        "Mass Effect 3 hardest quest details: Priority Earth and Armax Arsenal Arena mirror match. "
        "https://example.com/me3-quest " * 6
    )
    pending = enqueue_web_research(
        "Самый сложный квест в Mass Effect 3",
        _make_web_trace(raw),
        queue_dir=queue_dir,
        cache_dir=cache_dir,
    )
    assert pending is not None

    llm = _FakeLLMClient([
        json.dumps({
            "topic_slug": "mass_effect_3",
            "title": "Hardest Quest",
            "summary": "Armax Arsenal Arena Mirror Match is widely considered the hardest optional fight.",
        })
    ])
    res = process_pending_file(pending, lm_client=llm, cache_dir=cache_dir)
    assert res["status"] == "ok"
    assert res["action"] == "appended"
    assert res["topic_slug"] == "mass_effect_3"

    # Prompt sent to LLM must list existing topic slugs (excluding hidden files)
    user_prompt = llm.calls[0]["messages"][1]["content"]
    assert "Существующие темы (topic_slug): mass_effect_3" in user_prompt
    assert ".draft" not in user_prompt

    # Only the original note exists (no extra narrow slug file created)
    md_files = [p.name for p in cache_dir.glob("*.md") if not p.name.startswith(".")]
    assert md_files == ["mass_effect_3.md"]
    updated_text = existing_note.read_text(encoding="utf-8")
    assert "Overview of Mass Effect 3 main campaign." in updated_text
    assert "Armax Arsenal Arena Mirror Match" in updated_text

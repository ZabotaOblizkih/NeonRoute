"""
Pure-Python text preparation and sentence segmentation for CPU TTS (Silero v5).
Keeps full text intact in SessionManager / UI while producing clean, natural spoken text.
"""

from __future__ import annotations

import re
from typing import List, Optional

_RE_THINK_BLOCK = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL | re.IGNORECASE)
_RE_TOOL_BLOCK = re.compile(r"<<TOOL:.*?>>|</?TOOL[^>]*>", re.DOTALL | re.IGNORECASE)
_RE_IMAGE_PROMPT = re.compile(r"\[IMAGE_PROMPT:[^\]]*\]", re.IGNORECASE)
_RE_SCENE_ART_TAG = re.compile(r"\[(?:SCENE_ART|ART|SCENE_BG):[^\]]*\]", re.IGNORECASE)
_RE_SYSTEM_RESULT = re.compile(r"\[Системный результат[^\]]*\][^\n]*", re.IGNORECASE)
_RE_CODE_FENCE = re.compile(r"```[\s\S]*?(?:```|$)")
_RE_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_RE_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_RE_URL = re.compile(r"https?://\S+")
_RE_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_RE_MD_HEADING = re.compile(r"(?m)^\s{0,3}#{1,6}\s+")
_RE_MD_QUOTE = re.compile(r"(?m)^\s*>\s?")
_RE_MD_LIST_BULLET = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+")
_RE_MD_EMPHASIS = re.compile(r"(\*\*|__|~~|\*|_)")
_RE_MULTI_SPACE = re.compile(r"[ \t]+")
_RE_MULTI_NEWLINE = re.compile(r"\n{2,}")
_RE_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+|\n+")


def prepare_speech_text(
    text: str,
    *,
    voice_mode: bool = False,
    compact: Optional[bool] = None,
    mode: str = "assistant",
    max_voice_chars: int = 420,
) -> str:
    """
    Sanitizes assistant/RP/engineer text for spoken TTS output.
    - Manual mode (voice_mode=False): preserves full meaning while removing code/tags/markdown noise.
    - Voice/compact mode (voice_mode=True or compact=True): summarizes long/engineer/list outputs to natural concise speech.
    """
    if compact is not None:
        voice_mode = bool(compact)
    if not text or not str(text).strip():
        return ""

    cleaned = str(text)
    cleaned = _RE_THINK_BLOCK.sub(" ", cleaned)
    cleaned = _RE_TOOL_BLOCK.sub(" ", cleaned)
    cleaned = _RE_IMAGE_PROMPT.sub(" ", cleaned)
    cleaned = _RE_SCENE_ART_TAG.sub(" ", cleaned)
    cleaned = _RE_SYSTEM_RESULT.sub(" ", cleaned)
    cleaned = _RE_MD_IMAGE.sub(" ", cleaned)
    cleaned = _RE_MD_LINK.sub(r"\1", cleaned)
    cleaned = _RE_URL.sub(" ", cleaned)

    had_code_block = bool(_RE_CODE_FENCE.search(cleaned))
    if voice_mode or mode == "engineer":
        cleaned = _RE_CODE_FENCE.sub(" ", cleaned)
    else:
        def _replace_code(match: re.Match) -> str:
            block = match.group(0)
            if "\n" in block or len(block) > 60:
                return " Блок кода. "
            inner = block.strip("`").strip()
            return f" {inner} " if inner else " "
        cleaned = _RE_CODE_FENCE.sub(_replace_code, cleaned)

    cleaned = _RE_INLINE_CODE.sub(r"\1", cleaned)
    cleaned = _RE_MD_HEADING.sub("", cleaned)
    cleaned = _RE_MD_QUOTE.sub("", cleaned)
    cleaned = _RE_MD_LIST_BULLET.sub("", cleaned)
    cleaned = _RE_MD_EMPHASIS.sub("", cleaned)

    lines = [_RE_MULTI_SPACE.sub(" ", ln).strip() for ln in cleaned.splitlines()]
    cleaned = "\n".join(ln for ln in lines if ln)
    cleaned = _RE_MULTI_NEWLINE.sub("\n", cleaned).strip()

    if not cleaned:
        if had_code_block:
            return "Готово, код и детали приведены в чате." if voice_mode else "Блок кода приведён в сообщении."
        return ""

    if voice_mode and (len(cleaned) > max_voice_chars or mode == "engineer"):
        return _summarize_for_voice(cleaned, max_chars=max_voice_chars, had_code=had_code_block)

    return cleaned


def _summarize_for_voice(text: str, *, max_chars: int, had_code: bool) -> str:
    """Extracts the leading natural sentences up to max_chars without cutting mid-sentence."""
    flat = _RE_MULTI_SPACE.sub(" ", text.replace("\n", " ")).strip()
    if len(flat) <= max_chars:
        return flat

    sentences = [s.strip() for s in _RE_SENTENCE_SPLIT.split(flat) if s.strip()]
    selected: List[str] = []
    total = 0
    for sent in sentences:
        projected = total + len(sent) + (1 if selected else 0)
        if projected > max_chars:
            if not selected:
                # Truncate single very long sentence cleanly at word boundary
                cut = sent[: max_chars - 1].rsplit(" ", 1)[0].rstrip(",;:-")
                selected.append((cut or sent[: max_chars - 1]) + "…")
            break
        selected.append(sent)
        total = projected

    summary = " ".join(selected).strip()
    if had_code and "чат" not in summary.lower() and len(summary) + 28 <= max_chars + 40:
        summary = summary.rstrip(".") + ". Подробности и код в чате."
    return summary


def split_speech_segments(text: str, max_chars: int = 350) -> List[str]:
    """
    Splits prepared speech text into sentence-sized chunks suitable for Silero TTS v5.
    Guarantees every returned segment is <= max_chars (splitting long clauses on commas/spaces).
    """
    clean = _RE_MULTI_SPACE.sub(" ", (text or "").replace("\n", " ")).strip()
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]

    raw_sentences = [s.strip() for s in _RE_SENTENCE_SPLIT.split(clean) if s.strip()]
    segments: List[str] = []
    current = ""

    for sent in raw_sentences:
        if len(sent) > max_chars:
            if current:
                segments.append(current)
                current = ""
            segments.extend(_split_long_sentence(sent, max_chars=max_chars))
            continue

        candidate = f"{current} {sent}".strip() if current else sent
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                segments.append(current)
            current = sent

    if current:
        segments.append(current)
    return segments


def _split_long_sentence(sentence: str, max_chars: int) -> List[str]:
    parts: List[str] = []
    remaining = sentence.strip()
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        split_idx = max(window.rfind(", "), window.rfind("; "), window.rfind(": "))
        if split_idx < max_chars // 3:
            split_idx = window.rfind(" ")
        if split_idx <= 0:
            split_idx = max_chars
        chunk = remaining[:split_idx].strip()
        if chunk:
            parts.append(chunk)
        remaining = remaining[split_idx:].lstrip(" ,;:")
    if remaining:
        parts.append(remaining)
    return parts

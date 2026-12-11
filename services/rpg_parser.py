"""
Shared Roleplay Markup Parser (SSOT) for NeonRoute Desktop & Mobile Gateway.
Pure Python (zero PyQt6 dependencies).
Parses <thought>/<think>, <choices>/<options>, <stats>/<status>, <meters>/<affection>,
and inline <check>, <terminal>, <sms>/<phone> blocks.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


class RPGBundle:
    def __init__(
        self,
        clean_text: str,
        stats: Optional[Any] = None,
        thought: Optional[str] = None,
        choices: Optional[List[str]] = None,
        meters: Optional[Dict[str, Any]] = None,
    ):
        self.clean_text = clean_text
        self.stats = stats
        self.thought = thought
        self.choices = choices
        self.meters = meters


class RPGContentParser:
    THOUGHT_RE = re.compile(r'<(thought|think)>\s*(.*?)\s*</\1>', re.DOTALL | re.IGNORECASE)
    CHOICES_RE = re.compile(r'<(choices|options)>\s*(.*?)\s*</\1>', re.DOTALL | re.IGNORECASE)
    STATS_RE = re.compile(r'<(stats|status)>\s*(.*?)\s*</\1>', re.DOTALL | re.IGNORECASE)
    METERS_RE = re.compile(r'<(meters|affection)>\s*(.*?)\s*</\1>', re.DOTALL | re.IGNORECASE)
    CHECK_RE = re.compile(r'<check>\s*(.*?)\s*</check>', re.DOTALL | re.IGNORECASE)
    TERMINAL_RE = re.compile(r'<terminal>\s*(.*?)\s*</terminal>', re.DOTALL | re.IGNORECASE)
    SMS_RE = re.compile(r'<(sms|phone)>\s*(.*?)\s*</\1>', re.DOTALL | re.IGNORECASE)
    INLINE_ANY_RE = re.compile(
        r'<(check|terminal|sms|phone)>\s*(.*?)\s*</\1>',
        re.DOTALL | re.IGNORECASE,
    )

    @classmethod
    def parse(cls, text: str) -> RPGBundle:
        if not text or ("<" not in text and "```" not in text):
            return RPGBundle(clean_text=text)

        norm = text.replace('\u2028', '\n').replace('\u2029', '\n').replace('\r\n', '\n')

        thought_text = None
        m_th = cls.THOUGHT_RE.search(norm)
        if m_th:
            thought_text = m_th.group(2).strip()
            norm = cls.THOUGHT_RE.sub('', norm)

        choices_list = None
        m_ch = cls.CHOICES_RE.search(norm)
        if m_ch:
            raw_c = m_ch.group(2).strip()
            lines = [ln.strip() for ln in raw_c.splitlines() if ln.strip()]
            if lines:
                choices_list = lines
            norm = cls.CHOICES_RE.sub('', norm)

        stats_data = None
        m_st = cls.STATS_RE.search(norm)
        if m_st:
            raw_st = m_st.group(2).strip()
            stats_data = cls._parse_key_values(raw_st)
            norm = cls.STATS_RE.sub('', norm)

        meters_data = None
        m_mt = cls.METERS_RE.search(norm)
        if m_mt:
            raw_mt = m_mt.group(2).strip()
            meters_data = cls._parse_meters(raw_mt)
            norm = cls.METERS_RE.sub('', norm)

        clean_text = norm.strip()
        bundle = RPGBundle(clean_text, stats_data, thought_text, choices_list, meters_data)

        # Fallback: Detect raw markdown code blocks containing RPG stats if <stats> tag was omitted
        if not bundle.stats and "```" in bundle.clean_text:
            code_block_pattern = re.compile(r'```(?:[a-zA-Z0-9_-]+)?\s*\n?(.*?)```', re.DOTALL)
            stat_markers = (
                "physical status:", "inventory:", "equipment:", "level:", "lvl:",
                "уровень:", "hp:", "health:", "здоровье:", "class:", "класс:",
                "battle power:", "bp:", "gold:", "золото:", "threat level:",
                "reputation:", "skills:", "spells:", "abilities:", "objectives:"
            )
            for match in code_block_pattern.finditer(bundle.clean_text):
                block_content = match.group(1).strip()
                block_lower = block_content.lower()
                matches_count = sum(1 for marker in stat_markers if marker in block_lower)
                if matches_count >= 2:
                    bundle.stats = cls._parse_key_values(block_content) or block_content
                    start_idx, end_idx = match.span()
                    bundle.clean_text = (bundle.clean_text[:start_idx] + bundle.clean_text[end_idx:]).strip()
                    break

        return bundle

    @classmethod
    def parse_for_mobile(cls, text: str) -> Optional[Dict[str, Any]]:
        """
        Extracts structured RP elements (choices, stats, meters, inline_blocks) and clean_content
        for thin mobile clients. Returns None if no RP tags were found.
        """
        if not text:
            return None

        bundle = cls.parse(text)
        inline_blocks: List[Dict[str, str]] = []
        working = bundle.clean_text or ""

        def _collect_inline(m: re.Match) -> str:
            tag = m.group(1).lower()
            body = m.group(2).strip()
            block_type = "sms" if tag in ("sms", "phone") else tag
            status = "neutral"
            if block_type == "check":
                low = body.lower()
                if "успех" in low or "success" in low:
                    status = "success"
                elif "провал" in low or "failure" in low:
                    status = "fail"
            inline_blocks.append({
                "type": block_type,
                "status": status,
                "content": body,
            })
            return ""

        clean_content = cls.INLINE_ANY_RE.sub(_collect_inline, working)
        clean_content = re.sub(r'\n{3,}', '\n\n', clean_content).strip()

        has_any = bool(
            bundle.choices
            or bundle.stats
            or bundle.meters
            or inline_blocks
            or clean_content != text.strip()
        )
        if not has_any:
            return None

        stats_dict: Optional[Dict[str, str]] = None
        if isinstance(bundle.stats, dict):
            stats_dict = {
                str(k): (", ".join(str(x) for x in v) if isinstance(v, list) else str(v))
                for k, v in bundle.stats.items()
            }
        elif isinstance(bundle.stats, str) and bundle.stats.strip():
            stats_dict = {"Статус": bundle.stats.strip()}

        return {
            "clean_content": clean_content,
            "choices": list(bundle.choices) if bundle.choices else [],
            "stats": stats_dict or {},
            "meters": dict(bundle.meters) if isinstance(bundle.meters, dict) else {},
            "inline_blocks": inline_blocks,
        }

    @classmethod
    def format_inline_rpg_blocks(cls, escaped_html: str) -> str:
        """Formats inline XML blocks safely AFTER html.escape to prevent double-escaping bugs."""
        def _check_sub(m):
            raw_body = m.group(1).strip().replace('\n', '<br>')
            is_success = "успех" in raw_body.lower() or "success" in raw_body.lower()
            is_fail = "провал" in raw_body.lower() or "failure" in raw_body.lower()
            color = "#10B981" if is_success else ("#EF4444" if is_fail else "#F59E0B")
            badge = "✔ УСПЕХ" if is_success else ("✖ ПРОВАЛ" if is_fail else "🎲 ПРОВЕРКА")
            return (
                f"<div style='background:rgba(15, 23, 42, 0.9); border:1px solid {color}; "
                f"border-left:4px solid {color}; border-radius:6px; padding:6px 10px; margin:6px 0;'>"
                f"<div style='color:{color}; font-weight:bold; font-size:11px; margin-bottom:3px;'>🎲 {badge}</div>"
                f"<div style='color:#E2E8F0; font-size:11px; line-height:1.3;'>{raw_body}</div></div>"
            )
        escaped_html = re.sub(r'&lt;check&gt;\s*(.*?)\s*&lt;/check&gt;', _check_sub, escaped_html, flags=re.DOTALL | re.IGNORECASE)

        def _term_sub(m):
            raw_body = m.group(1).strip().replace('\n', '<br>')
            return (
                f"<div style='background:#050D0A; border:1px solid #10B981; border-radius:6px; "
                f"padding:8px 12px; margin:6px 0; font-family:Consolas, monospace;'>"
                f"<div style='color:#34D399; font-weight:bold; font-size:10px; margin-bottom:4px;'>📟 ТЕРМИНАЛ СВЯЗИ</div>"
                f"<div style='color:#A7F3D0; font-size:11px; line-height:1.3;'>{raw_body}</div></div>"
            )
        escaped_html = re.sub(r'&lt;terminal&gt;\s*(.*?)\s*&lt;/terminal&gt;', _term_sub, escaped_html, flags=re.DOTALL | re.IGNORECASE)

        def _sms_sub(m):
            raw_body = m.group(2).strip().replace('\n', '<br>')
            return (
                f"<div style='background:rgba(10, 16, 28, 0.95); border:1px solid rgba(0, 240, 255, 0.4); "
                f"border-left:3px solid #00F0FF; border-radius:6px; padding:8px 12px; margin:6px 0;'>"
                f"<div style='color:#00F0FF; font-weight:bold; font-size:10px; margin-bottom:3px;'>📱 ВХОДЯЩЕЕ СООБЩЕНИЕ</div>"
                f"<div style='color:#F1F5F9; font-size:11px; line-height:1.3;'>{raw_body}</div></div>"
            )
        escaped_html = re.sub(r'&lt;(sms|phone)&gt;\s*(.*?)\s*&lt;/\1&gt;', _sms_sub, escaped_html, flags=re.DOTALL | re.IGNORECASE)

        return escaped_html

    @staticmethod
    def _parse_key_values(raw_text: str) -> Dict[str, Any]:
        data: Dict[str, Any] = {}
        for line in raw_text.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            k, v = line.split(":", 1)
            key, val = k.strip(), v.strip().rstrip(',')
            if val.startswith('[') and val.endswith(']'):
                inner = val[1:-1].strip()
                items = []
                if inner:
                    for raw_item in re.split(r',\s*(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)', inner):
                        c = raw_item.strip().strip('\'"').strip()
                        if c:
                            items.append(c)
                data[key] = items
            else:
                data[key] = val.strip('\'"')
        return data

    @staticmethod
    def _parse_meters(raw_text: str) -> Dict[str, Dict[str, Any]]:
        meters: Dict[str, Dict[str, Any]] = {}
        for line in raw_text.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            k, v = line.split(":", 1)
            key = k.strip()
            val = v.strip()
            pct_m = re.search(r'(\d+)\s*%', val)
            pct = int(pct_m.group(1)) if pct_m else None
            if pct is None:
                slash_m = re.search(r'(\d+)\s*/\s*(\d+)', val)
                if slash_m:
                    num, den = float(slash_m.group(1)), float(slash_m.group(2))
                    pct = int((num / den) * 100) if den > 0 else 0
            if pct is None:
                filled = val.count('█') + val.count('#')
                empty = val.count('░') + val.count('-')
                if (filled + empty) > 0:
                    pct = int((filled / (filled + empty)) * 100)
            note_m = re.search(r'\((.*?)\)', val)
            note = note_m.group(1).strip() if note_m else ""
            meters[key] = {"pct": min(100, max(0, pct if pct is not None else 50)), "note": note, "raw": val}
        return meters

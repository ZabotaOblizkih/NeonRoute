"""
LLM Sampling Catalog Resolver for NeonRoute.
Pure Python service (0 PyQt6 imports) that resolves optimal sampling parameters
for a (mode, model_path_or_name) pair using:
1. Local GGUF metadata (architecture, tensor_types / extreme quant detection)
2. HuggingFace API BFS over cardData.base_model (when allow_network=True)
3. Architecture/tag-based offline fallback profiles
4. Mode-specific DRY / XTC / Temperature tuning & Quant Guard
5. Adaptive context window resolution via LayerBudgeter
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from config import MASTER_MAX_RESPONSE_TOKENS

logger = logging.getLogger("NeonRoute.LLMCatalogService")

_HF_USER_AGENT = "NeonRoute-HF-Resolver/1.0"
_HF_TIMEOUT_SEC = 2.5
_HF_TOTAL_BUDGET_SEC = 7.0
_HF_CACHE_TTL_SEC = 600.0
_HF_MAX_DEPTH = 3
_HF_MAX_VISITED = 7

_HF_CACHE_LOCK = threading.Lock()
_HF_BFS_CACHE: Dict[str, Tuple[float, Tuple[Optional[Dict[str, float]], Optional[str], List[str], List[str]]]] = {}

_REPACK_PENALTY_TOKENS = (
    "gguf", "mlx", "bnb-4bit", "bnb-8bit", "awq", "gptq", "exl2",
    "fp8", "qat", "abliterated", "uncensored", "vllm", "looped",
)

_SAMPLING_SIGNAL_KEYS = (
    "temperature", "top_p", "top_k", "min_p", "repetition_penalty", "repeat_penalty"
)

_EXTREME_QUANT_RE = re.compile(
    r"(?:^|[-_.])(PTQ1_0|IQ1(?:_[A-Z0-9]+)?|IQ2(?:_[A-Z0-9]+)?|Q2_K(?:_[A-Z0-9]+)?|ternary)(?:$|[-_.])",
    re.IGNORECASE,
)
_LOW_QUANT_RE = re.compile(
    r"(?:^|[-_.])(PTQ1_0|IQ1(?:_[A-Z0-9]+)?|IQ2(?:_[A-Z0-9]+)?|Q2_K(?:_[A-Z0-9]+)?|Q3_K_S|Q4_K_S|ternary)(?:$|[-_.])",
    re.IGNORECASE,
)

_GGUF_CLEAN_RE = re.compile(
    r"(?:[-_.](?:Q\d(?:_K(?:_[SML])?|_[01])|IQ\d(?:_[A-Z]+)?|PTQ\d_\d|BF16|F16|F32|FP16|FP8|INT[48]|GGUF|iMat(?:rix)?))+(?:\.gguf)?$",
    re.IGNORECASE,
)
_SHARD_SUFFIX_RE = re.compile(r"-\d{5}-of-\d{5}$", re.IGNORECASE)

_FALLBACK_PROFILES: Dict[str, Dict[str, Any]] = {
    "reasoning": {
        "label": "Reasoning",
        "temperature": 0.60,
        "min_p": 0.00,
        "top_p": 0.95,
        "repeat_penalty": 1.00,
    },
    "rp-merge": {
        "label": "RP-Merge",
        "temperature": 1.00,
        "min_p": 0.05,
        "top_p": 0.95,
        "repeat_penalty": 1.05,
    },
    "mistral": {
        "label": "Mistral",
        "temperature": 0.70,
        "min_p": 0.05,
        "top_p": 0.95,
        "repeat_penalty": 1.05,
    },
    "gemma": {
        "label": "Gemma",
        "temperature": 0.80,
        "min_p": 0.05,
        "top_p": 0.95,
        "repeat_penalty": 1.05,
    },
    "qwen": {
        "label": "Qwen",
        "temperature": 0.70,
        "min_p": 0.05,
        "top_p": 0.90,
        "repeat_penalty": 1.05,
    },
    "yandex-alice": {
        "label": "Yandex-Alice",
        "temperature": 0.60,
        "min_p": 0.05,
        "top_p": 0.90,
        "repeat_penalty": 1.05,
    },
    "generic": {
        "label": "Generic",
        "temperature": 0.70,
        "min_p": 0.05,
        "top_p": 0.95,
        "repeat_penalty": 1.05,
    },
}


SAMPLING_PARAM_BOUNDS: Dict[str, Tuple[float, float]] = {
    "temperature": (0.10, 2.00),
    "min_p": (0.00, 0.20),
    "top_p": (0.10, 1.00),
    "repeat_penalty": (1.00, 1.30),
    "dry_multiplier": (0.00, 1.50),
    "xtc_probability": (0.00, 1.00),
    "xtc_threshold": (0.00, 0.50),
    "max_tokens": (256, MASTER_MAX_RESPONSE_TOKENS),
    "context_length": (4096, 131072),
}


def _sanitize_sampling_params(
    raw_params: Dict[str, Any],
    fallback_params: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """
    Санитизирует числовые параметры сэмплинга строго в границах SAMPLING_PARAM_BOUNDS.
    Возвращает (sanitized_dict, invalid_fields).
    """
    sanitized: Dict[str, Any] = dict(fallback_params or {})
    invalid_fields: List[str] = []

    if not isinstance(raw_params, dict):
        return sanitized, list(SAMPLING_PARAM_BOUNDS.keys())

    # Сохраняем нечисловые служебные поля (например, is_dm_mode)
    for k, v in raw_params.items():
        if k not in SAMPLING_PARAM_BOUNDS:
            sanitized[k] = v

    for key, (min_v, max_v) in SAMPLING_PARAM_BOUNDS.items():
        if key not in raw_params:
            continue
        val = raw_params[key]

        if key == "context_length" and val is None:
            sanitized.pop("context_length", None)
            continue

        num: Optional[float] = None
        if isinstance(val, bool) or val is None:
            num = None
        elif isinstance(val, (int, float)):
            num = float(val)
        elif isinstance(val, str):
            try:
                num = float(val.strip())
            except ValueError:
                num = None

        if num is None or not math.isfinite(num):
            invalid_fields.append(key)
            if key == "context_length":
                sanitized["context_length"] = None
            elif key in fallback_params:
                sanitized[key] = fallback_params[key]
            continue

        if key == "context_length":
            if num < min_v:
                invalid_fields.append(key)
                sanitized["context_length"] = None
                continue
            if num > max_v:
                invalid_fields.append(key)
                num = float(max_v)
            from services.context_resolver import normalize_context_length
            sanitized["context_length"] = normalize_context_length(
                num,
                maximum=int(max_v),
                fallback=int(min_v),
            )
            continue

        if num < min_v or num > max_v:
            invalid_fields.append(key)
            num = max(float(min_v), min(float(max_v), num))

        if key == "max_tokens":
            sanitized[key] = int(round(num))
        else:
            sanitized[key] = round(float(num), 2)

    return sanitized, invalid_fields


def _normalize_mode(mode: str) -> str:
    norm = (mode or "assistant").strip().lower()
    if norm.startswith("eng"):
        return "engineer"
    if norm == "roleplay":
        return "roleplay"
    return "assistant"


def _clean_model_query(model_path_or_name: str) -> str:
    raw = str(model_path_or_name or "").strip()
    if not raw:
        return ""
    stem = Path(raw).name
    if stem.lower().endswith(".gguf"):
        stem = stem[:-5]
    stem = _SHARD_SUFFIX_RE.sub("", stem)
    cleaned = _GGUF_CLEAN_RE.sub("", stem)
    cleaned = cleaned.replace("_", " ").strip(" -_.")
    return cleaned or stem


def _hf_get_json(url: str, timeout: float = _HF_TIMEOUT_SEC) -> Tuple[Optional[Any], bool]:
    """Выполняет GET JSON к HF API. Возвращает (data, is_network_error)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _HF_USER_AGENT,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw), False
    except urllib.error.HTTPError as exc:
        logger.debug(f"[LLMCatalog] HF HTTP {exc.code} ({url})")
        return None, False
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning(f"[LLMCatalog] HF network/timeout ({url}): {exc}")
        return None, True
    except ValueError as exc:
        logger.warning(f"[LLMCatalog] HF invalid JSON ({url}): {exc}")
        return None, False


def _rank_hf_candidate(item: Dict[str, Any], query_lower: str) -> Tuple[int, int, int, str]:
    repo_id = str(item.get("id") or item.get("modelId") or "").strip()
    lower_id = repo_id.lower()
    penalty = sum(1 for tok in _REPACK_PENALTY_TOKENS if tok in lower_id)
    exact_bonus = 0 if query_lower and query_lower in lower_id else 1
    downloads = int(item.get("downloads") or 0)
    return (penalty, exact_bonus, -downloads, repo_id)


def _extract_valid_sampling(cfg: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(cfg, dict):
        return None
    if not any(k in cfg for k in _SAMPLING_SIGNAL_KEYS):
        return None
    out: Dict[str, Any] = {}
    for src_key, dst_key in (
        ("temperature", "temperature"),
        ("min_p", "min_p"),
        ("top_p", "top_p"),
        ("repeat_penalty", "repeat_penalty"),
        ("repetition_penalty", "repeat_penalty"),
    ):
        if src_key in cfg:
            out[dst_key] = cfg[src_key]
    return out if out else None


def _extract_base_models(info: Dict[str, Any]) -> List[str]:
    card_data = info.get("cardData") if isinstance(info.get("cardData"), dict) else {}
    raw_base = card_data.get("base_model")
    if isinstance(raw_base, str) and raw_base.strip():
        return [raw_base.strip()]
    if isinstance(raw_base, list):
        return [str(x).strip() for x in raw_base if isinstance(x, str) and x.strip()]
    return []


def _resolve_via_hf_bfs(query: str) -> Tuple[Optional[Dict[str, float]], Optional[str], List[str], List[str]]:
    if not query:
        return None, None, [], []

    now = time.monotonic()
    with _HF_CACHE_LOCK:
        cached = _HF_BFS_CACHE.get(query)
        if cached is not None:
            ts, cached_res = cached
            if (now - ts) < _HF_CACHE_TTL_SEC:
                logger.debug(f"[LLMCatalog] HF BFS cache hit: query='{query}'")
                p, r, t, c = cached_res
                return (dict(p) if p else None), r, list(t), list(c)

    deadline = now + _HF_TOTAL_BUDGET_SEC

    def _req_timeout() -> Optional[float]:
        rem = deadline - time.monotonic()
        if rem <= 0.05:
            return None
        return min(_HF_TIMEOUT_SEC, rem)

    def _save_and_return(res: Tuple[Optional[Dict[str, float]], Optional[str], List[str], List[str]]):
        with _HF_CACHE_LOCK:
            _HF_BFS_CACHE[query] = (time.monotonic(), res)
        return res

    t_search = _req_timeout()
    if t_search is None:
        return _save_and_return((None, None, [], []))

    encoded = urllib.parse.quote(query)
    search_url = f"https://huggingface.co/api/models?search={encoded}&limit=8"
    search_data, net_err = _hf_get_json(search_url, timeout=t_search)
    if net_err:
        logger.info(f"[LLMCatalog] HF BFS fast-fail (network/timeout on search): query='{query}' -> fallback")
        return None, None, [], []
    if not isinstance(search_data, list) or not search_data:
        return _save_and_return((None, None, [], []))

    query_lower = query.lower().replace(" ", "-")
    ranked = sorted(
        (x for x in search_data if isinstance(x, dict) and (x.get("id") or x.get("modelId"))),
        key=lambda item: _rank_hf_candidate(item, query_lower),
    )
    if not ranked:
        return _save_and_return((None, None, [], []))

    queue: deque[Tuple[str, int]] = deque()
    for cand in ranked[:3]:
        cid = str(cand.get("id") or cand.get("modelId")).strip()
        queue.append((cid, 0))

    visited: Set[str] = set()
    visited_chain: List[str] = []
    collected_tags: List[str] = []

    while queue and len(visited) < _HF_MAX_VISITED:
        if _req_timeout() is None:
            logger.info(f"[LLMCatalog] HF BFS budget ({_HF_TOTAL_BUDGET_SEC:.1f}s) exceeded: visited={visited_chain} -> fallback")
            break

        repo_id, depth = queue.popleft()
        if repo_id in visited or depth > _HF_MAX_DEPTH:
            continue
        visited.add(repo_id)
        visited_chain.append(repo_id)

        t_req = _req_timeout()
        if t_req is None:
            break
        info_url = f"https://huggingface.co/api/models/{urllib.parse.quote(repo_id, safe='/')}"
        info, net_err = _hf_get_json(info_url, timeout=t_req)
        if net_err:
            logger.info(f"[LLMCatalog] HF BFS fast-fail (network/timeout on {repo_id}): visited={visited_chain} -> fallback")
            break
        if isinstance(info, dict):
            tags = info.get("tags")
            if isinstance(tags, list):
                collected_tags.extend(str(t).lower() for t in tags if isinstance(t, str))

        t_req = _req_timeout()
        if t_req is None:
            break
        gen_url = f"https://huggingface.co/{urllib.parse.quote(repo_id, safe='/')}/raw/main/generation_config.json"
        gen_cfg, net_err = _hf_get_json(gen_url, timeout=t_req)
        if net_err:
            logger.info(f"[LLMCatalog] HF BFS fast-fail (network/timeout on {repo_id}): visited={visited_chain} -> fallback")
            break
        parsed = _extract_valid_sampling(gen_cfg)
        if parsed is not None:
            logger.info(f"[LLMCatalog] HF BFS hit (generation_config.json): repo='{repo_id}', chain={visited_chain}, raw_params={parsed}")
            return _save_and_return((parsed, repo_id, collected_tags, visited_chain))

        t_req = _req_timeout()
        if t_req is None:
            break
        params_url = f"https://huggingface.co/{urllib.parse.quote(repo_id, safe='/')}/raw/main/params"
        params_cfg, net_err = _hf_get_json(params_url, timeout=t_req)
        if net_err:
            logger.info(f"[LLMCatalog] HF BFS fast-fail (network/timeout on {repo_id}): visited={visited_chain} -> fallback")
            break
        parsed_params = _extract_valid_sampling(params_cfg)
        if parsed_params is not None:
            logger.info(f"[LLMCatalog] HF BFS hit (params): repo='{repo_id}', chain={visited_chain}, raw_params={parsed_params}")
            return _save_and_return((parsed_params, repo_id, collected_tags, visited_chain))

        if isinstance(info, dict) and depth < _HF_MAX_DEPTH:
            for base_id in _extract_base_models(info):
                if base_id not in visited:
                    queue.append((base_id, depth + 1))

    logger.info(f"[LLMCatalog] HF BFS miss: query='{query}', visited={visited_chain} -> fallback")
    return _save_and_return((None, None, collected_tags, visited_chain))


def _detect_family(
    model_name: str,
    gguf_arch: str,
    hf_tags: List[str],
    repo_chain: List[str],
) -> str:
    haystack = " ".join(
        [model_name.lower(), gguf_arch.lower(), " ".join(hf_tags), " ".join(r.lower() for r in repo_chain)]
    )
    if any(k in haystack for k in ("deepseek-r1", "qwq", "reasoning", "-r1-", "r1-distill")):
        return "reasoning"
    if any(k in haystack for k in ("rpmax", "violet-lotus", "lumimaid", "mahou", "stheno")):
        return "rp-merge"
    if any(k in haystack for k in ("aliceai", "yandexgpt", "yandex")):
        return "yandex-alice"
    if "mistral" in haystack or "ministral" in haystack or "mixtral" in haystack:
        return "mistral"
    if "gemma" in haystack:
        return "gemma"
    if "qwen" in haystack:
        return "qwen"
    return "generic"


def _load_local_gguf_info(model_path_or_name: str) -> Tuple[Optional[Path], str, List[int]]:
    if not model_path_or_name:
        return None, "unknown", []
    try:
        from services.layer_budgeter import LayerBudgeter

        resolved_p = LayerBudgeter._resolve_model_path_safe(model_path_or_name)
        if resolved_p is not None and resolved_p.is_file():
            meta = LayerBudgeter.parse_gguf_metadata(resolved_p)
            arch = str(meta.get("architecture") or "unknown").lower()
            ttypes = [int(t) for t in (meta.get("tensor_types") or []) if isinstance(t, (int, float))]
            return resolved_p, arch, ttypes

        # Fallback: check already-cached entries by filename
        target_name = Path(str(model_path_or_name)).name.lower()
        cache = LayerBudgeter._read_models_cache()
        for ck, entry in cache.items():
            if not isinstance(entry, dict):
                continue
            cached_path = ck.split("::", 1)[0]
            if Path(cached_path).name.lower() == target_name:
                arch = str(entry.get("architecture") or "unknown").lower()
                ttypes = [int(t) for t in (entry.get("tensor_types") or []) if isinstance(t, (int, float))]
                return None, arch, ttypes
    except Exception as exc:
        logger.warning(f"[LLMCatalog] GGUF metadata lookup skipped: {exc}", exc_info=True)
    return None, "unknown", []


def resolve_llm_sampling_preset(
    model_path_or_name: str,
    mode: str,
    *,
    allow_network: bool = True,
) -> Dict[str, Any]:
    """
    Разрешает оптимальные параметры сэмплинга и контекста для связки (mode, model_path_or_name).
    Возвращает {"params": dict, "source": str, "quant_guard_applied": bool}.
    """
    norm_mode = _normalize_mode(mode)
    raw_name = str(model_path_or_name or "").strip()
    file_name = Path(raw_name).name if raw_name else ""

    resolved_path, gguf_arch, tensor_types = _load_local_gguf_info(raw_name)

    has_extreme_tensor = any(t >= 100 for t in tensor_types)
    is_extreme_quant = bool(has_extreme_tensor or _EXTREME_QUANT_RE.search(file_name))
    is_low_quant = bool(is_extreme_quant or _LOW_QUANT_RE.search(file_name))
    logger.info(
        f"[LLMCatalog] Resolve: file='{file_name}', mode='{norm_mode}', "
        f"gguf_arch='{gguf_arch}', extreme_quant={is_extreme_quant}, low_quant={is_low_quant}"
    )

    quant_tag = ""
    m_ext = _EXTREME_QUANT_RE.search(file_name)
    if m_ext:
        quant_tag = m_ext.group(1).upper()
    elif has_extreme_tensor:
        quant_tag = "CustomQuant"

    hf_params: Optional[Dict[str, float]] = None
    hf_repo: Optional[str] = None
    hf_tags: List[str] = []
    repo_chain: List[str] = []

    if allow_network and raw_name:
        query = _clean_model_query(raw_name)
        hf_params, hf_repo, hf_tags, repo_chain = _resolve_via_hf_bfs(query)

    family = _detect_family(file_name or raw_name, gguf_arch, hf_tags, repo_chain)
    fallback_prof = _FALLBACK_PROFILES[family]

    from_hf = hf_params is not None
    invalid_fields: List[str] = []
    if from_hf:
        sanitized_hf, hf_invalid = _sanitize_sampling_params(hf_params or {}, fallback_prof)
        invalid_fields.extend(hf_invalid)
        temperature = float(sanitized_hf.get("temperature", fallback_prof["temperature"]))
        min_p = float(sanitized_hf.get("min_p", fallback_prof["min_p"]))
        top_p = float(sanitized_hf.get("top_p", fallback_prof["top_p"]))
        repeat_penalty = float(sanitized_hf.get("repeat_penalty", fallback_prof["repeat_penalty"]))
        source_label = f"HF: {hf_repo}"
    else:
        temperature = float(fallback_prof["temperature"])
        min_p = float(fallback_prof["min_p"])
        top_p = float(fallback_prof["top_p"])
        repeat_penalty = float(fallback_prof["repeat_penalty"])
        source_label = f"Профиль: {fallback_prof['label']}"

    quant_guard_applied = False
    if is_extreme_quant:
        quant_guard_applied = True
        min_p = max(min_p, 0.05)
        repeat_penalty = min(repeat_penalty, 1.06)
        if from_hf:
            temperature = min(temperature, 0.75)
        if quant_tag:
            source_label = f"{source_label} + {quant_tag} Guard"
        else:
            source_label = f"{source_label} + Quant Guard"

    is_reasoning = family == "reasoning"
    if norm_mode == "engineer":
        dry_multiplier = 0.0
        xtc_probability = 0.0
        xtc_threshold = 0.10
        temperature = min(temperature, 0.60 if is_reasoning else 0.25)
    elif norm_mode == "roleplay":
        dry_multiplier = 0.85 if is_low_quant else 0.75
        xtc_probability = 0.0 if is_extreme_quant else 0.10
        xtc_threshold = 0.10
    else:  # assistant
        dry_multiplier = 0.50 if is_low_quant else 0.0
        xtc_probability = 0.0
        xtc_threshold = 0.10

    mode_fallback: Dict[str, Any] = {
        "temperature": round(max(0.10, min(2.00, float(fallback_prof["temperature"]))), 2),
        "min_p": round(max(0.00, min(0.20, float(fallback_prof["min_p"]))), 2),
        "top_p": round(max(0.10, min(1.00, float(fallback_prof["top_p"]))), 2),
        "repeat_penalty": round(max(1.00, min(1.30, float(fallback_prof["repeat_penalty"]))), 2),
        "dry_multiplier": dry_multiplier,
        "xtc_probability": xtc_probability,
        "xtc_threshold": xtc_threshold,
    }
    raw_final: Dict[str, Any] = {
        "temperature": temperature,
        "min_p": min_p,
        "top_p": top_p,
        "repeat_penalty": repeat_penalty,
        "dry_multiplier": dry_multiplier,
        "xtc_probability": xtc_probability,
        "xtc_threshold": xtc_threshold,
    }

    if resolved_path is not None and resolved_path.is_file():
        try:
            from services.layer_budgeter import LayerBudgeter
            ctx_res = LayerBudgeter.resolve_model_adaptive_context(resolved_path)
            rec_ctx = ctx_res.get("recommended_ctx")
            if rec_ctx is not None:
                raw_final["context_length"] = rec_ctx
        except Exception as exc:
            logger.warning(f"[LLMCatalog] Adaptive context lookup failed: {exc}", exc_info=True)

    params, final_invalid = _sanitize_sampling_params(raw_final, mode_fallback)
    for fld in final_invalid:
        if fld not in invalid_fields:
            invalid_fields.append(fld)

    logger.info(
        f"[LLMCatalog] Итог: source='{source_label}', family='{family}', "
        f"has_invalid={bool(invalid_fields)}, invalid_fields={invalid_fields}, params={params}"
    )
    return {
        "params": params,
        "source": source_label,
        "quant_guard_applied": quant_guard_applied,
        "has_invalid_values": bool(invalid_fields),
        "invalid_fields": invalid_fields,
    }

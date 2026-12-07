"""
Unit tests for services/llm_catalog_service.py.
Uses local urllib.request.urlopen mocks to guarantee 100% airgap execution.
"""

import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

from services.llm_catalog_service import resolve_llm_sampling_preset


def _make_json_resp(payload):
    raw = json.dumps(payload).encode("utf-8")
    resp = MagicMock()
    resp.read.return_value = raw
    resp.__enter__ = lambda s: s
    resp.__exit__ = lambda s, *args: False
    return resp


def test_hf_bfs_skips_empty_config_and_follows_base_model():
    """BFS skips empty generation_config.json on fork and follows cardData.base_model."""
    routes = {
        "https://huggingface.co/api/models?search=Qwen3-8B&limit=8": [
            {"id": "user/Qwen3-8B-GGUF", "downloads": 5000},
            {"id": "Qwen/Qwen3-8B-Instruct", "downloads": 1000},
        ],
        "https://huggingface.co/api/models/Qwen/Qwen3-8B-Instruct": {
            "id": "Qwen/Qwen3-8B-Instruct",
            "tags": ["qwen3", "text-generation"],
            "cardData": {"base_model": "Qwen/Qwen3-8B-Base"},
        },
        "https://huggingface.co/Qwen/Qwen3-8B-Instruct/raw/main/generation_config.json": {
            "eos_token_id": [151645]  # Empty: no sampling keys
        },
        "https://huggingface.co/api/models/Qwen/Qwen3-8B-Base": {
            "id": "Qwen/Qwen3-8B-Base",
            "tags": ["qwen3"],
            "cardData": {},
        },
        "https://huggingface.co/Qwen/Qwen3-8B-Base/raw/main/generation_config.json": {
            "temperature": 0.65,
            "top_p": 0.90,
            "repetition_penalty": 1.08,
        },
    }

    def fake_urlopen(req, timeout=6.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url in routes:
            return _make_json_resp(routes[url])
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res = resolve_llm_sampling_preset("Qwen3-8B-Q4_K_M.gguf", "assistant", allow_network=True)

    assert res["source"].startswith("HF: Qwen/Qwen3-8B-Base")
    assert res["quant_guard_applied"] is False
    p = res["params"]
    assert p["temperature"] == 0.65
    assert p["top_p"] == 0.90
    assert p["repeat_penalty"] == 1.08
    assert p["dry_multiplier"] == 0.0
    assert p["xtc_probability"] == 0.0
    assert "max_tokens" not in p
    assert "top_k" not in p


def test_hf_ranking_demotes_forks_and_repacks():
    """Forks/repacks (bnb-4bit, gguf, vllm) are demoted below official repos."""
    routes = {
        "https://huggingface.co/api/models?search=Mistral-7B&limit=8": [
            {"id": "someone/Mistral-7B-bnb-4bit", "downloads": 99999},
            {"id": "someone/Mistral-7B-vllm", "downloads": 88888},
            {"id": "someone/Mistral-7B-GGUF", "downloads": 77777},
            {"id": "mistralai/Mistral-7B-Instruct-v0.3", "downloads": 100},
        ],
        "https://huggingface.co/api/models/mistralai/Mistral-7B-Instruct-v0.3": {
            "id": "mistralai/Mistral-7B-Instruct-v0.3",
            "tags": ["mistral"],
        },
        "https://huggingface.co/mistralai/Mistral-7B-Instruct-v0.3/raw/main/generation_config.json": {
            "temperature": 0.72,
            "top_p": 0.95,
            "repetition_penalty": 1.04,
        },
    }

    def fake_urlopen(req, timeout=6.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url in routes:
            return _make_json_resp(routes[url])
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res = resolve_llm_sampling_preset("Mistral-7B.gguf", "assistant", allow_network=True)

    assert res["source"] == "HF: mistralai/Mistral-7B-Instruct-v0.3"
    assert res["params"]["temperature"] == 0.72


def test_quant_guard_for_ptq1_iq2_and_ggml_type_100(monkeypatch):
    """Quant Guard clamps min_p >= 0.05, repeat_penalty <= 1.06, and HF temperature <= 0.75."""
    routes = {
        "https://huggingface.co/api/models?search=TestModel&limit=8": [
            {"id": "org/TestModel", "downloads": 100},
        ],
        "https://huggingface.co/api/models/org/TestModel": {
            "id": "org/TestModel",
            "tags": [],
        },
        "https://huggingface.co/org/TestModel/raw/main/generation_config.json": {
            "temperature": 1.20,
            "min_p": 0.01,
            "top_p": 0.95,
            "repetition_penalty": 1.18,
        },
    }

    def fake_urlopen(req, timeout=6.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url in routes:
            return _make_json_resp(routes[url])
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res_ptq = resolve_llm_sampling_preset("TestModel-PTQ1_0.gguf", "roleplay", allow_network=True)

    assert res_ptq["quant_guard_applied"] is True
    assert res_ptq["params"]["min_p"] >= 0.05
    assert res_ptq["params"]["repeat_penalty"] <= 1.06
    assert res_ptq["params"]["temperature"] <= 0.75
    assert res_ptq["params"]["dry_multiplier"] == 0.85
    assert res_ptq["params"]["xtc_probability"] == 0.0

    # Also test ggml_type >= 100 from LayerBudgeter cache in offline mode
    monkeypatch.setattr(
        "services.llm_catalog_service._load_local_gguf_info",
        lambda name: (None, "qwen2", [1, 102]),
    )
    res_ggml = resolve_llm_sampling_preset("CustomModel.gguf", "roleplay", allow_network=False)
    assert res_ggml["quant_guard_applied"] is True
    assert res_ggml["params"]["min_p"] >= 0.05
    assert res_ggml["params"]["repeat_penalty"] <= 1.06
    assert res_ggml["params"]["xtc_probability"] == 0.0


def test_mode_specific_rules_assistant_roleplay_engineer():
    """Verifies mode-specific DRY / XTC / Temperature tuning."""
    eng_std = resolve_llm_sampling_preset("Qwen2.5-Coder-7B-Q4_K_M.gguf", "engineer", allow_network=False)
    assert eng_std["params"]["dry_multiplier"] == 0.0
    assert eng_std["params"]["xtc_probability"] == 0.0
    assert eng_std["params"]["temperature"] <= 0.25

    eng_reason = resolve_llm_sampling_preset("DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf", "engineer", allow_network=False)
    assert eng_reason["params"]["dry_multiplier"] == 0.0
    assert eng_reason["params"]["xtc_probability"] == 0.0
    assert eng_reason["params"]["temperature"] <= 0.60

    rp_normal = resolve_llm_sampling_preset("Violet-Lotus-12B-Q5_K_M.gguf", "roleplay", allow_network=False)
    assert rp_normal["params"]["dry_multiplier"] == 0.75
    assert rp_normal["params"]["xtc_probability"] == 0.10
    assert rp_normal["params"]["xtc_threshold"] == 0.10

    rp_low = resolve_llm_sampling_preset("Violet-Lotus-12B-Q4_K_S.gguf", "roleplay", allow_network=False)
    assert rp_low["params"]["dry_multiplier"] == 0.85

    asst_low = resolve_llm_sampling_preset("YandexGPT-5-Lite-IQ2_XS.gguf", "assistant", allow_network=False)
    assert asst_low["params"]["dry_multiplier"] == 0.50
    assert asst_low["params"]["xtc_probability"] == 0.0


def test_offline_and_network_error_fallback():
    """Network errors gracefully fall back to architecture/tag profile."""
    with patch("urllib.request.urlopen", side_effect=OSError("Offline")):
        res = resolve_llm_sampling_preset("AliceAI-7B-Q4_K_M.gguf", "assistant", allow_network=True)
    assert res["source"] == "Профиль: Yandex-Alice"
    assert res["params"]["temperature"] == 0.60
    assert res["quant_guard_applied"] is False


def test_hf_bfs_fast_fail_and_cache():
    """TimeoutError triggers fast-fail without exhausting remaining repos, and valid results are cached."""
    import services.llm_catalog_service as cat_mod
    cat_mod._HF_BFS_CACHE.clear()

    call_count = 0

    def timeout_on_repo(req, timeout=2.5):
        nonlocal call_count
        call_count += 1
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "search=" in url:
            return _make_json_resp([
                {"id": "org/FastFail-Model-A", "downloads": 100},
                {"id": "org/FastFail-Model-B", "downloads": 50},
            ])
        raise TimeoutError("Read timed out")

    with patch("urllib.request.urlopen", side_effect=timeout_on_repo):
        res_ff = resolve_llm_sampling_preset("FastFail-Model-Q4_K_M.gguf", "assistant", allow_network=True)
    # 1 search + 1 info timeout -> immediate fast-fail (not 1 + 2*3 = 7 calls)
    assert call_count == 2
    assert res_ff["source"].startswith("Профиль:")

    # Cache hit on repeated successful query
    cache_calls = 0

    def cached_ok(req, timeout=2.5):
        nonlocal cache_calls
        cache_calls += 1
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "search=" in url:
            return _make_json_resp([{"id": "org/CachedModel-9B", "downloads": 100}])
        if url.endswith("/api/models/org/CachedModel-9B"):
            return _make_json_resp({"id": "org/CachedModel-9B", "tags": ["qwen"]})
        if url.endswith("/generation_config.json"):
            return _make_json_resp({"temperature": 0.66, "top_p": 0.92})
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    with patch("urllib.request.urlopen", side_effect=cached_ok):
        res1 = resolve_llm_sampling_preset("CachedModel-9B-Q4_K_M.gguf", "assistant", allow_network=True)
        calls_after_first = cache_calls
        res2 = resolve_llm_sampling_preset("CachedModel-9B-Q4_K_M.gguf", "assistant", allow_network=True)

    assert res1["source"] == "HF: org/CachedModel-9B"
    assert res2["source"] == "HF: org/CachedModel-9B"
    assert cache_calls == calls_after_first  # 0 extra HTTP requests on second call


def test_corrupted_hf_generation_config_sanitized():
    """Corrupted HF generation_config.json (NaN, out-of-range, bad string) is sanitized and flagged."""
    import math
    import services.llm_catalog_service as cat_mod
    cat_mod._HF_BFS_CACHE.clear()

    def broken_hf(req, timeout=2.5):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "search=" in url:
            return _make_json_resp([{"id": "org/BrokenCfg-7B", "downloads": 100}])
        if url.endswith("/api/models/org/BrokenCfg-7B"):
            return _make_json_resp({"id": "org/BrokenCfg-7B", "tags": ["qwen"]})
        if url.endswith("/generation_config.json"):
            raw = '{"temperature": NaN, "top_p": 5.5, "repetition_penalty": -2.0, "min_p": "bad"}'
            resp = MagicMock()
            resp.read.return_value = raw.encode("utf-8")
            resp.__enter__ = lambda s: s
            resp.__exit__ = lambda s, *args: False
            return resp
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))

    with patch("urllib.request.urlopen", side_effect=broken_hf):
        res = resolve_llm_sampling_preset("BrokenCfg-7B-Q4_K_M.gguf", "assistant", allow_network=True)

    assert res["has_invalid_values"] is True
    for fld in ("temperature", "top_p", "repeat_penalty", "min_p"):
        assert fld in res["invalid_fields"]

    p = res["params"]
    for k, (lo, hi) in cat_mod.SAMPLING_PARAM_BOUNDS.items():
        if k in p and p[k] is not None:
            assert math.isfinite(p[k])
            assert lo <= p[k] <= hi


def test_session_manager_sanitizes_corrupted_overrides():
    """get_effective_sampling_params sanitizes corrupted config/session overrides."""
    import math
    from config import MASTER_MAX_RESPONSE_TOKENS
    from services.session_manager import get_effective_sampling_params

    corrupted_cfg = {
        "model_sampling_overrides": {
            "assistant::Corrupt-7B.gguf": {
                "temperature": float("nan"),
                "top_p": 9.9,
                "min_p": -1.0,
                "repeat_penalty": "garbage",
                "max_tokens": 999999,
                "context_length": 1024,  # < 4096 -> invalid -> removed
            }
        }
    }
    p = get_effective_sampling_params("assistant", model_name="Corrupt-7B.gguf", app_config=corrupted_cfg)
    assert math.isfinite(p["temperature"]) and 0.10 <= p["temperature"] <= 2.00
    assert p["top_p"] == 1.00
    assert p["min_p"] == 0.00
    assert 1.00 <= p["repeat_penalty"] <= 1.30
    assert p["max_tokens"] == MASTER_MAX_RESPONSE_TOKENS

    valid_cfg = {
        "model_sampling_overrides": {
            "assistant::Valid-12B.gguf": {"max_tokens": 6144}
        }
    }
    p_valid = get_effective_sampling_params("assistant", model_name="Valid-12B.gguf", app_config=valid_cfg)
    assert p_valid["max_tokens"] == 6144
    assert "context_length" not in p

"""
Configuration Manager for NeonRoute
Single Source of Truth for user preferences, LLM context/sampling presets,
and visualizer settings persisted to C:\\NeonRoute\\config.json
"""

import base64
import copy
import json
import logging
import re
import sys
import threading
from pathlib import Path
from typing import Dict, Any, Optional, List, Set, Tuple

import config

logger = logging.getLogger("NeonRoute.ConfigManager")

CLOUD_MODEL_REF_PREFIX = "cloud::"


def _dpapi_protect(raw_bytes: bytes) -> Optional[bytes]:
    """Шифрует байты через Windows DPAPI (привязка к текущему пользователю ОС)."""
    import ctypes
    import ctypes.wintypes as wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
    in_blob = DATA_BLOB(len(raw_bytes), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
        return None
    try:
        out_buf = ctypes.create_string_buffer(out_blob.cbData)
        ctypes.memmove(out_buf, out_blob.pbData, out_blob.cbData)
        return out_buf.raw
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(enc_bytes: bytes) -> Optional[bytes]:
    """Расшифровывает байты, защищённые через Windows DPAPI."""
    import ctypes
    import ctypes.wintypes as wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(enc_bytes, len(enc_bytes))
    in_blob = DATA_BLOB(len(enc_bytes), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
        return None
    try:
        out_buf = ctypes.create_string_buffer(out_blob.cbData)
        ctypes.memmove(out_buf, out_blob.pbData, out_blob.cbData)
        return out_buf.raw
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_encrypt(plain: str, *, allow_plaintext_fallback: bool = False) -> str:
    """
    Шифрует строковый секрет через Windows DPAPI в формат 'dpapi:<base64>'.
    На Windows при сбое CryptProtectData выбрасывает RuntimeError (если не разрешён fallback).
    На не-Windows платформах использует безопасный фоллбэк.
    """
    clean = (plain or "").strip()
    if not clean:
        return ""

    if sys.platform == "win32":
        try:
            protected = _dpapi_protect(clean.encode("utf-8"))
        except Exception as exc:
            if allow_plaintext_fallback:
                return clean
            raise RuntimeError("Не удалось зашифровать секрет через Windows DPAPI.") from exc
        if not protected:
            if allow_plaintext_fallback:
                return clean
            raise RuntimeError("Windows DPAPI CryptProtectData вернул пустой результат.")
        return "dpapi:" + base64.b64encode(protected).decode("ascii")

    return clean


def dpapi_decrypt(stored: str) -> str:
    """Расшифровывает строковый секрет формата 'dpapi:<base64>' (с поддержкой legacy plain)."""
    raw = str(stored or "").strip()
    if not raw:
        return ""
    if raw.startswith("dpapi:"):
        try:
            enc_bytes = base64.b64decode(raw[6:].encode("ascii"))
            plain_bytes = _dpapi_unprotect(enc_bytes)
            if plain_bytes is not None:
                return plain_bytes.decode("utf-8").strip()
        except Exception:
            return ""
        return ""
    return raw


CLOUD_PROVIDER_METADATA: Dict[str, Dict[str, Any]] = {
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "key_url": "https://openrouter.ai/settings/keys",
        "free_tier_note": "Бесплатные :free модели без привязки карты",
        "requires_key": True,
    },
    "gemini": {
        "label": "Google Gemini AI Studio",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key_url": "https://aistudio.google.com/api-keys",
        "free_tier_note": "Бесплатный лимит запросов в AI Studio без карты",
        "requires_key": True,
    },
    "groq": {
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "key_url": "https://console.groq.com/keys",
        "free_tier_note": "Бесплатный тир без карты (быстрый инференс Llama/Qwen)",
        "requires_key": True,
    },
    "cerebras": {
        "label": "Cerebras",
        "base_url": "https://api.cerebras.ai/v1",
        "key_url": "https://cloud.cerebras.ai",
        "free_tier_note": "Бесплатный тир без карты (высокая скорость)",
        "requires_key": True,
    },
    "mistral": {
        "label": "Mistral AI",
        "base_url": "https://api.mistral.ai/v1",
        "key_url": "https://console.mistral.ai/api-keys",
        "free_tier_note": "Бесплатный Experiment-план (с подтверждением телефона)",
        "requires_key": True,
    },
    "huggingface": {
        "label": "Hugging Face Inference",
        "base_url": "https://router.huggingface.co/v1",
        "key_url": "https://huggingface.co/settings/tokens",
        "free_tier_note": "Бесплатные стартовые кредиты HF Inference без карты",
        "requires_key": True,
    },
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "key_url": "https://platform.deepseek.com/api_keys",
        "free_tier_note": "Платное API (без постоянного free-тира)",
        "requires_key": True,
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "key_url": "https://platform.openai.com/api-keys",
        "free_tier_note": "Платное API",
        "requires_key": True,
    },
    "custom": {
        "label": "Custom (OpenAI-compatible)",
        "base_url": "",
        "key_url": "",
        "free_tier_note": "Произвольный сервер (OpenAI-compatible / прокси)",
        "requires_key": False,
    },
}

CLOUD_PRESET_BASE_URLS: Dict[str, str] = {
    pid: str(meta.get("base_url") or "")
    for pid, meta in CLOUD_PROVIDER_METADATA.items()
}

_NON_CHAT_CLOUD_MODEL_MARKERS = (
    "-tts",
    "-image",
    "nano-banana",
    "imagen",
    "embedding",
    "whisper",
    "moderation",
    "dall-e",
    "lyria",
    "transcribe",
    "-live",
    "live-translate",
    "realtime",
    "robotics-er",
    "computer-use",
    "deep-research",
    "sora",
    "veo",
    "audio-preview",
    "native-audio",
    "decision-1",
    "genie-4",
    "orpheus",
    "prompt-guard",
    "safeguard",
    "llama-guard",
)


def is_likely_chat_cloud_model(model_id: Optional[str]) -> bool:
    """Отфильтровывает не-чатовые модели (TTS, Image, Embedding, Realtime, Audio) из списков /models."""
    mid = str(model_id or "").strip().lower()
    if not mid:
        return False
    if mid in ("aqa",):
        return False
    return not any(marker in mid for marker in _NON_CHAT_CLOUD_MODEL_MARKERS)


def infer_cloud_model_context(model_id: Optional[str], fallback: int = 65536) -> int:
    """Подбирает реальный размер контекстного окна по ID облачной модели, если /models не вернул его."""
    mid = str(model_id or "").strip().lower()
    if not mid:
        return fallback
    if any(k in mid for k in ("gemini-", "gpt-4.1", "llama-4")):
        return 1048576
    if "gemma-4" in mid or "grok-3" in mid or "grok-4" in mid:
        return 262144
    if any(k in mid for k in ("claude-", "200k")):
        return 200000
    if any(
        k in mid
        for k in (
            "gpt-4o",
            "gpt-5",
            "o1",
            "o3",
            "o4",
            "llama-3.3",
            "llama-3.1",
            "llama3",
            "qwen3",
            "qwen-3",
            "mistral",
            "codestral",
            "command-a",
            "gpt-oss",
            "deepseek-chat",
            "deepseek-reasoner",
            "deepseek-r1",
            "deepseek-v3",
        )
    ):
        return 131072
    if "gemma-3" in mid:
        return 131072
    if "deepseek" in mid:
        return 65536
    return fallback


def sanitize_api_key_input(raw_key: str) -> str:
    """Очищает введённый API-ключ от случайного префикса 'Bearer ', кавычек, пробелов и переносов строк."""
    val = str(raw_key or "").strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1].strip()
    val = re.sub(r"^(?:authorization\s*:\s*)?bearer\s+", "", val, flags=re.IGNORECASE).strip()
    val = re.sub(r"[\s\r\n]+", "", val)
    return val


def get_cloud_key_for_preset(cloud_cfg: Optional[Dict[str, Any]], preset: Optional[str]) -> str:
    """Возвращает расшифрованный API-ключ для конкретного пресета (строго без подмешивания ключей другого сервиса)."""
    if not isinstance(cloud_cfg, dict):
        return ""
    pid = str(preset or cloud_cfg.get("preset") or "openrouter").strip().lower() or "openrouter"
    keys_map = cloud_cfg.get("api_keys_by_preset")
    if isinstance(keys_map, dict):
        enc = str(keys_map.get(pid) or "").strip()
        if enc:
            return dpapi_decrypt(enc)
    cur_preset = str(cloud_cfg.get("preset") or "openrouter").strip().lower() or "openrouter"
    if pid == cur_preset:
        return dpapi_decrypt(str(cloud_cfg.get("api_key") or ""))
    return ""


def preserve_legacy_cloud_key(cloud_cfg: Any) -> Any:
    """Мигрирует legacy cloud_api['api_key'] в api_keys_by_preset[preset], чтобы смена провайдера не затирала старый ключ."""
    if not isinstance(cloud_cfg, dict):
        return cloud_cfg
    cur_preset = str(cloud_cfg.get("preset") or "").strip().lower()
    legacy_enc = str(cloud_cfg.get("api_key") or "").strip()
    if cur_preset and legacy_enc:
        keys_map = cloud_cfg.get("api_keys_by_preset")
        if not isinstance(keys_map, dict):
            keys_map = {}
        if not str(keys_map.get(cur_preset) or "").strip():
            keys_map = dict(keys_map)
            keys_map[cur_preset] = legacy_enc
            cloud_cfg["api_keys_by_preset"] = keys_map
    return cloud_cfg


def set_cloud_key_for_preset(
    cloud_cfg: Dict[str, Any],
    preset: str,
    plain_key: str,
    allow_plaintext_fallback: bool = False,
) -> str:
    """Шифрует и сохраняет API-ключ для указанного пресета в api_keys_by_preset и при совпадении в api_key."""
    preserve_legacy_cloud_key(cloud_cfg)
    pid = str(preset or "custom").strip().lower() or "custom"
    clean_key = sanitize_api_key_input(plain_key)
    enc = dpapi_encrypt(clean_key, allow_plaintext_fallback=allow_plaintext_fallback) if clean_key else ""
    keys_map = dict(cloud_cfg.get("api_keys_by_preset") or {})
    if enc:
        keys_map[pid] = enc
    else:
        keys_map.pop(pid, None)
    cloud_cfg["api_keys_by_preset"] = keys_map
    cur_preset = str(cloud_cfg.get("preset") or pid).strip().lower() or pid
    if pid == cur_preset:
        cloud_cfg["api_key"] = enc
    return enc


# =============================================================================
# Облачная генерация изображений (замена SD WebUI Forge по API)
# =============================================================================

CLOUD_IMAGE_PROVIDER_METADATA: Dict[str, Dict[str, Any]] = {
    "openrouter": {
        "label": "OpenRouter (Images / Multimodal)",
        "protocol": "openrouter_chat",
        "base_url": "https://openrouter.ai/api/v1",
        "key_url": "https://openrouter.ai/settings/keys",
        "free_tier_note": "Единый шлюз OpenRouter (большинство image-моделей платные по балансу)",
        "requires_key": True,
    },
    "gemini": {
        "label": "Google Gemini / Nano Banana (AI Studio)",
        "protocol": "gemini_native",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "key_url": "https://aistudio.google.com/api-keys",
        "free_tier_note": "Ключ AI Studio (для генерации картинок обычно нужен привязанный Cloud Billing)",
        "requires_key": True,
    },
    "huggingface": {
        "label": "Hugging Face Inference (Images)",
        "protocol": "hf_inference",
        "base_url": "https://router.huggingface.co/hf-inference/models",
        "key_url": "https://huggingface.co/settings/tokens",
        "free_tier_note": "Живой каталог hf-inference (для gated-моделей подтвердите лицензию на HF)",
        "requires_key": True,
    },
    "cloudflare": {
        "label": "Cloudflare Workers AI (10K Neurons/день бесплатно)",
        "protocol": "cloudflare_workers_ai",
        "base_url": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run",
        "key_url": "https://dash.cloudflare.com/?to=/:account/ai/workers-ai/api-quick-start",
        "free_tier_note": "10 000 Neurons/день бесплатно без карты (Lucid Origin / Phoenix 1.0 / FLUX.2 / FLUX.1 Schnell)",
        "requires_key": True,
    },
    "pollinations": {
        "label": "Pollinations.ai",
        "protocol": "openai_images",
        "base_url": "https://gen.pollinations.ai/v1",
        "key_url": "https://enter.pollinations.ai",
        "free_tier_note": "Стартовый баланс Pollen без карты (enter.pollinations.ai)",
        "requires_key": True,
    },
    "together": {
        "label": "Together AI (FLUX)",
        "protocol": "openai_images",
        "base_url": "https://api.together.xyz/v1",
        "key_url": "https://api.together.xyz/settings/api-keys",
        "free_tier_note": "Быстрый инференс FLUX (стартовые кредиты / платный тариф)",
        "requires_key": True,
    },
    "openai": {
        "label": "OpenAI (GPT Image / DALL-E)",
        "protocol": "openai_images",
        "base_url": "https://api.openai.com/v1",
        "key_url": "https://platform.openai.com/api-keys",
        "free_tier_note": "Платное API (gpt-image-1 / dall-e-3)",
        "requires_key": True,
    },
    "custom": {
        "label": "Custom (OpenAI /images/generations)",
        "protocol": "openai_images",
        "base_url": "",
        "key_url": "",
        "free_tier_note": "Произвольный OpenAI-compatible image сервер или прокси",
        "requires_key": False,
    },
}

CLOUD_IMAGE_PRESET_BASE_URLS: Dict[str, str] = {
    pid: str(meta.get("base_url") or "")
    for pid, meta in CLOUD_IMAGE_PROVIDER_METADATA.items()
}

CLOUD_IMAGE_PRESET_PROTOCOLS: Dict[str, str] = {
    pid: str(meta.get("protocol") or "openai_images")
    for pid, meta in CLOUD_IMAGE_PROVIDER_METADATA.items()
}

CLOUDFLARE_VERIFIED_IMAGE_MODELS: Tuple[Dict[str, Any], ...] = (
    {
        "model_id": "@cf/black-forest-labs/flux-1-schnell",
        "display_name": "Cloudflare: FLUX.1 Schnell (по умолчанию, только 1:1)",
        "tier_note": (
            "По умолчанию: самый экономичный (~4.8 Neurons/тайл, ~170 кадров/день на 10K Neurons); "
            "рисует только квадрат 1:1 (1024x1024), без --ar"
        ),
    },
    {
        "model_id": "@cf/black-forest-labs/flux-2-klein-4b",
        "display_name": "Cloudflare: FLUX.2 Klein 4B",
        "tier_note": (
            "Экономный FLUX.2 с поддержкой --ar (multipart/form-data, width/height; "
            "~26 Neurons за output-тайл 512x512)"
        ),
    },
    {
        "model_id": "@cf/leonardo/lucid-origin",
        "display_name": "Cloudflare: Leonardo Lucid Origin",
        "tier_note": (
            "Поддерживает --ar и negative_prompt, но высокий расход Neurons "
            "(636/тайл + 12/шаг ≈ 2–3 кадра в день на бесплатных 10K)"
        ),
    },
    {
        "model_id": "@cf/leonardo/phoenix-1.0",
        "display_name": "Cloudflare: Leonardo Phoenix 1.0",
        "tier_note": (
            "Детализированная модель Leonardo с --ar и negative_prompt "
            "(высокий расход: 530 Neurons/тайл + 10/шаг)"
        ),
    },
    {
        "model_id": "@cf/black-forest-labs/flux-2-klein-9b",
        "display_name": "Cloudflare: FLUX.2 Klein 9B",
        "tier_note": (
            "Улучшенный FLUX.2 Klein 9B с поддержкой --ar "
            "(повышенный расход ~1 364+ Neurons/кадр, multipart/form-data)"
        ),
    },
    {
        "model_id": "@cf/black-forest-labs/flux-2-dev",
        "display_name": "Cloudflare: FLUX.2 Dev",
        "tier_note": "Флагманская модель FLUX.2 Dev с высоким расходом Neurons (multipart/form-data, width/height)",
    },
)


def extract_cloudflare_account_id(raw_value: str) -> Optional[str]:
    """
    Извлекает 32-символьный Cloudflare Account ID ([0-9a-fA-F]{32})
    из голого ID, ссылки браузера dash.cloudflare.com/<id>/... или API Base URL.
    """
    val = str(raw_value or "").strip()
    if not val:
        return None
    if "<account_id>" in val.lower() or "{account_id}" in val.lower():
        return None
    m = re.search(r"(?<![0-9a-fA-F])([0-9a-fA-F]{32})(?![0-9a-fA-F])", val)
    if m:
        return m.group(1).lower()
    return None


def parse_cloudflare_ai_base_url(raw_url: str) -> Tuple[Optional[str], str, str]:
    """
    Нормализует URL Cloudflare Workers AI и извлекает Account ID (если он уже задан,
    а не является плейсхолдером '{account_id}' / '<ACCOUNT_ID>').

    Возвращает кортеж `(account_id, run_base_url, account_base_url)`:
    - `run_base_url` вида `https://api.cloudflare.com/client/v4/accounts/<id>/ai/run`
    - `account_base_url` вида `https://api.cloudflare.com/client/v4/accounts/<id>`
    """
    val = str(raw_url or "").strip().rstrip("/")
    if not val:
        return None, "", ""
    if "<account_id>" in val.lower() or "{account_id}" in val.lower():
        return None, val, ""

    m = re.match(
        r"^(https?://[^/]+(?:/client/v\d+)?)/accounts/([^/]+)(?:/ai(?:/run)?)?(?:/.*)?$",
        val,
        re.IGNORECASE,
    )
    if m:
        prefix, account_id = m.group(1), m.group(2).strip()
        if not account_id or "<" in account_id or "{" in account_id:
            return None, val, ""
        acc_base = f"{prefix}/accounts/{account_id}"
        return account_id, f"{acc_base}/ai/run", acc_base

    hex_id = extract_cloudflare_account_id(val)
    if hex_id:
        acc_base = f"https://api.cloudflare.com/client/v4/accounts/{hex_id}"
        return hex_id, f"{acc_base}/ai/run", acc_base

    return None, val, ""


def is_cloud_image_enabled(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Возвращает True, если включена облачная генерация изображений вместо локального SD Forge."""
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    cloud_img = data.get("cloud_image_api") if isinstance(data, dict) else None
    return bool(isinstance(cloud_img, dict) and cloud_img.get("enabled", False))


def get_cloud_image_key_for_preset(cloud_img_cfg: Optional[Dict[str, Any]], preset: Optional[str]) -> str:
    """Возвращает расшифрованный API-ключ для конкретного image-провайдера."""
    return get_cloud_key_for_preset(cloud_img_cfg, preset)


def set_cloud_image_key_for_preset(
    cloud_img_cfg: Dict[str, Any],
    preset: str,
    plain_key: str,
    allow_plaintext_fallback: bool = False,
) -> str:
    """Шифрует и сохраняет API-ключ для конкретного image-провайдера."""
    return set_cloud_key_for_preset(
        cloud_img_cfg,
        preset,
        plain_key,
        allow_plaintext_fallback=allow_plaintext_fallback,
    )


def get_active_cloud_image_config(cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """
    Возвращает расшифрованную конфигурацию активного облачного генератора изображений,
    если cloud_image_api.enabled == True и заданы base_url, model_id (и api_key, если требуется).
    """
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    cloud_img = data.get("cloud_image_api") if isinstance(data, dict) else None
    if not isinstance(cloud_img, dict) or not cloud_img.get("enabled", False):
        return None

    preset = str(cloud_img.get("preset") or "openrouter").strip().lower() or "openrouter"
    p_meta = CLOUD_IMAGE_PROVIDER_METADATA.get(preset, {})
    if preset in CLOUD_IMAGE_PROVIDER_METADATA and preset != "custom":
        protocol = str(p_meta.get("protocol") or "openai_images").strip().lower()
    else:
        protocol = str(cloud_img.get("protocol") or p_meta.get("protocol") or "openai_images").strip().lower()
    base_url = str(cloud_img.get("base_url") or p_meta.get("base_url") or "").strip().rstrip("/")
    model_id = str(cloud_img.get("model_id") or "").strip()
    if preset == "cloudflare" and not model_id:
        model_id = str(CLOUDFLARE_VERIFIED_IMAGE_MODELS[0]["model_id"])
    requires_key = bool(p_meta.get("requires_key", True))
    api_key = get_cloud_key_for_preset(cloud_img, preset) or dpapi_decrypt(str(cloud_img.get("api_key") or ""))

    if not base_url or not model_id:
        return None
    if requires_key and not api_key:
        return None

    display_name = str(cloud_img.get("model_display_name") or "").strip() or model_id
    aspect_ratio = str(cloud_img.get("default_aspect_ratio") or "auto").strip().lower() or "auto"
    return {
        "enabled": True,
        "preset": preset,
        "protocol": protocol,
        "base_url": base_url,
        "api_key": api_key,
        "requires_key": requires_key,
        "model_id": model_id,
        "model_display_name": display_name,
        "default_aspect_ratio": aspect_ratio,
    }


def make_cloud_model_ref(preset: str, model_id: str) -> str:
    """Формирует канонический идентификатор облачной модели вида 'cloud::<preset>::<model_id>'."""
    clean_id = str(model_id or "").strip()
    if not clean_id:
        return ""
    if is_cloud_model_ref(clean_id):
        parsed = parse_cloud_model_ref(clean_id)
        if parsed:
            p, m = parsed
            return f"{CLOUD_MODEL_REF_PREFIX}{p or 'custom'}::{m}"
    clean_preset = str(preset or "custom").strip().lower() or "custom"
    return f"{CLOUD_MODEL_REF_PREFIX}{clean_preset}::{clean_id}"


def parse_cloud_model_ref(model_ref: Optional[str]) -> Optional[Tuple[str, str]]:
    """
    Разбирает ссылку 'cloud::<preset>::<model_id>' (или legacy 'cloud::<model_id>')
    в кортеж (preset, model_id). Если строка не является облачной ссылкой — возвращает None.
    """
    if not is_cloud_model_ref(model_ref):
        return None
    rest = str(model_ref).strip()[len(CLOUD_MODEL_REF_PREFIX):].strip()
    if not rest:
        return None
    if "::" in rest:
        preset_part, model_part = rest.split("::", 1)
        mid = model_part.strip()
        if not mid:
            return None
        return (preset_part.strip().lower() or "custom", mid)
    return ("", rest)


def is_cloud_model_ref(model_ref: Optional[str]) -> bool:
    """Возвращает True, если идентификатор модели указывает на облачный профиль (префикс 'cloud::')."""
    if not model_ref:
        return False
    return str(model_ref).strip().lower().startswith(CLOUD_MODEL_REF_PREFIX)


def is_cloud_api_enabled(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Возвращает True, если глобальный режим работы по облачному API включён в конфигурации."""
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    cloud_cfg = data.get("cloud_api") if isinstance(data, dict) else None
    return bool(isinstance(cloud_cfg, dict) and cloud_cfg.get("enabled", False))


def get_cloud_model_display_name(model_ref: Optional[str], cfg: Optional[Dict[str, Any]] = None) -> str:
    """Возвращает человекочитаемое название облачной модели (display_name) из saved_models или cloud_api."""
    raw = str(model_ref or "").strip()
    if not raw:
        return ""
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    cloud_cfg = data.get("cloud_api") if isinstance(data, dict) else {}
    if not isinstance(cloud_cfg, dict):
        cloud_cfg = {}

    parsed = parse_cloud_model_ref(raw)
    target_preset, target_id = parsed if parsed else ("", raw)

    saved_models = cloud_cfg.get("saved_models") or []
    if isinstance(saved_models, list):
        for item in saved_models:
            if not isinstance(item, dict):
                continue
            item_ref = str(item.get("ref") or "").strip()
            item_id = str(item.get("model_id") or "").strip()
            item_preset = str(item.get("preset") or "").strip().lower()
            if (item_ref and item_ref == raw) or (
                item_id == target_id and (not target_preset or not item_preset or item_preset == target_preset)
            ):
                disp = str(item.get("display_name") or "").strip()
                if disp:
                    return disp

    if str(cloud_cfg.get("model_id") or "").strip() == target_id:
        active_disp = str(cloud_cfg.get("model_display_name") or "").strip()
        if active_disp:
            return active_disp

    models_by_preset = cloud_cfg.get("models_by_preset") if isinstance(cloud_cfg.get("models_by_preset"), dict) else {}
    for p_key in ([target_preset] if target_preset else list(models_by_preset.keys())):
        for item in (models_by_preset.get(p_key) or []):
            if isinstance(item, dict) and str(item.get("model_id") or "").strip() == target_id:
                disp = str(item.get("display_name") or "").strip()
                if disp:
                    return disp

    return target_id or raw


def upsert_saved_cloud_model(cloud_cfg: Dict[str, Any], entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Добавляет или обновляет запись модели в cloud_api['saved_models'] без дубликатов по ref."""
    model_id = str(entry.get("model_id") or "").strip()
    if not model_id:
        return list(cloud_cfg.get("saved_models") or [])

    preset = str(entry.get("preset") or cloud_cfg.get("preset") or "custom").strip().lower() or "custom"
    ref = str(entry.get("ref") or make_cloud_model_ref(preset, model_id)).strip()
    display_name = str(entry.get("display_name") or model_id).strip() or model_id
    base_url = str(entry.get("base_url") or CLOUD_PRESET_BASE_URLS.get(preset) or cloud_cfg.get("base_url") or "").strip().rstrip("/")
    try:
        ctx_len = max(4096, int(entry.get("context_length") or cloud_cfg.get("context_length") or 65536))
    except (ValueError, TypeError):
        ctx_len = 65536

    normalized = {
        "ref": ref,
        "model_id": model_id,
        "display_name": display_name,
        "preset": preset,
        "base_url": base_url,
        "context_length": ctx_len,
        "is_free": bool(entry.get("is_free", False)),
    }

    existing = [
        dict(item)
        for item in (cloud_cfg.get("saved_models") or [])
        if isinstance(item, dict) and str(item.get("ref") or "").strip() != ref
    ]
    existing.insert(0, normalized)
    cloud_cfg["saved_models"] = existing[:100]
    return cloud_cfg["saved_models"]


def resolve_cloud_config_for_ref(
    model_ref: Optional[str] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Разрешает параметры подключения (base_url, api_key, model_id, context_length, display_name)
    для ссылки 'cloud::<preset>::<model_id>' (работает как при enabled=True, так и при точечном
    выборе модели на конкретный режим при enabled=False).
    """
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    cloud_cfg = data.get("cloud_api") if isinstance(data, dict) else {}
    if not isinstance(cloud_cfg, dict):
        cloud_cfg = {}

    parsed = parse_cloud_model_ref(model_ref)
    if parsed is None:
        return get_active_cloud_config(data)

    req_preset, req_model_id = parsed
    saved_entry: Dict[str, Any] = {}
    for item in (cloud_cfg.get("saved_models") or []):
        if not isinstance(item, dict):
            continue
        item_ref = str(item.get("ref") or "").strip()
        item_id = str(item.get("model_id") or "").strip()
        item_preset = str(item.get("preset") or "").strip().lower()
        if (item_ref and item_ref == str(model_ref).strip()) or (
            item_id == req_model_id and (not req_preset or not item_preset or item_preset == req_preset)
        ):
            saved_entry = item
            break

    if not saved_entry:
        models_by_preset = cloud_cfg.get("models_by_preset") if isinstance(cloud_cfg.get("models_by_preset"), dict) else {}
        for p_key in ([req_preset] if req_preset else list(models_by_preset.keys())):
            for item in (models_by_preset.get(p_key) or []):
                if isinstance(item, dict) and str(item.get("model_id") or "").strip() == req_model_id:
                    saved_entry = item
                    break
            if saved_entry:
                break

    preset = req_preset or str(saved_entry.get("preset") or cloud_cfg.get("preset") or "openrouter").strip().lower()
    base_url = str(
        saved_entry.get("base_url")
        or CLOUD_PRESET_BASE_URLS.get(preset)
        or cloud_cfg.get("base_url")
        or ""
    ).strip().rstrip("/")
    api_key = get_cloud_key_for_preset(cloud_cfg, preset)
    if not base_url or not api_key or not req_model_id:
        return None

    try:
        raw_ctx = saved_entry.get("context_length")
        if not raw_ctx:
            raw_ctx = infer_cloud_model_context(
                req_model_id,
                fallback=int(cloud_cfg.get("context_length") or 65536),
            )
        ctx_len = max(4096, int(raw_ctx))
    except (ValueError, TypeError):
        ctx_len = 65536

    display_name = str(saved_entry.get("display_name") or "").strip() or get_cloud_model_display_name(model_ref, data)
    return {
        "enabled": bool(cloud_cfg.get("enabled", False)),
        "preset": preset,
        "base_url": base_url,
        "api_key": api_key,
        "model_id": req_model_id,
        "model_display_name": display_name,
        "context_length": ctx_len,
    }


def get_active_cloud_config(cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """
    Возвращает расшифрованную конфигурацию активного облачного API,
    если cloud_api.enabled == True и заданы base_url, api_key и model_id.
    """
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    cloud_cfg = data.get("cloud_api") if isinstance(data, dict) else None
    if not isinstance(cloud_cfg, dict) or not cloud_cfg.get("enabled", False):
        return None

    base_url = str(cloud_cfg.get("base_url") or "").strip().rstrip("/")
    preset = str(cloud_cfg.get("preset") or "openrouter").strip().lower() or "openrouter"
    api_key = get_cloud_key_for_preset(cloud_cfg, preset) or dpapi_decrypt(str(cloud_cfg.get("api_key") or ""))
    model_id = str(cloud_cfg.get("model_id") or "").strip()
    if not base_url or not api_key or not model_id:
        return None

    try:
        ctx_len = int(cloud_cfg.get("context_length") or 65536)
    except (ValueError, TypeError):
        ctx_len = 65536
    ctx_len = max(4096, ctx_len)

    display_name = (
        str(cloud_cfg.get("model_display_name") or "").strip()
        or get_cloud_model_display_name(make_cloud_model_ref(preset, model_id), data)
        or model_id
    )
    return {
        "enabled": True,
        "preset": preset,
        "base_url": base_url,
        "api_key": api_key,
        "model_id": model_id,
        "model_display_name": display_name,
        "context_length": ctx_len,
    }


def resolve_global_cloud_active_model_ref(cfg: Optional[Dict[str, Any]] = None) -> str:
    """
    Возвращает канонический ID 'cloud::<preset>::<model_id>' активной облачной LLM
    при включённом глобальном режиме cloud_api.enabled == True (иначе '').
    """
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    if not is_cloud_api_enabled(data):
        return ""
    cloud_cfg = data.get("cloud_api") if isinstance(data, dict) else {}
    if not isinstance(cloud_cfg, dict):
        return ""
    preset = str(cloud_cfg.get("preset") or "").strip().lower()
    model_id = str(cloud_cfg.get("model_id") or "").strip()
    if model_id:
        return make_cloud_model_ref(preset or "custom", model_id)
    return str(cloud_cfg.get("active_model") or "").strip()


def get_mode_model_from_config(cfg: Optional[Dict[str, Any]], mode: Optional[str]) -> str:
    """Единый источник правды (SSOT) для модели режима из «Выбор моделей по режимам»."""
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    if not isinstance(data, dict):
        return ""
    if is_cloud_api_enabled(data):
        global_ref = resolve_global_cloud_active_model_ref(data)
        if global_ref:
            return global_ref
    mode_key = str(mode or "assistant").strip().lower()
    if mode_key in ("roleplay", "rp", "tavern"):
        raw = data.get("rp_model_name") or data.get("roleplay_model_name") or data.get("active_model") or ""
    elif mode_key in ("engineer", "engineering"):
        raw = data.get("engineer_model_name") or data.get("engineer_model") or data.get("active_model") or ""
    else:
        raw = data.get("assistant_model_name") or data.get("active_model") or ""
    val = str(raw).strip()
    if val.lower().startswith("default"):
        return ""
    return val


def resolve_session_model(
    session: Optional[Dict[str, Any]],
    mode: Optional[str] = None,
    cfg: Optional[Dict[str, Any]] = None,
    fallback_model: str = "",
) -> str:
    """
    Единый резолвер итоговой LLM для конкретного чата (без мутации глобального config.json):
    1. Если в сессии включён явный выбор для этого чата (is_custom_model=True) и задан model_id -> возвращает его.
    2. Иначе берёт модель по умолчанию для режима через get_mode_model_from_config(cfg, mode).
    3. Fallback: модель карточки персонажа (для roleplay), model_id сессии, fallback_model, active_model.
    """
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    if not isinstance(data, dict):
        data = {}
    sess = session if isinstance(session, dict) else {}

    def _clean(val: Any) -> str:
        s = str(val or "").strip()
        return "" if s.lower().startswith("default") else s

    sess_mid = _clean(sess.get("model_id"))
    if bool(sess.get("is_custom_model", False)) and sess_mid:
        if is_cloud_model_ref(sess_mid) and resolve_cloud_config_for_ref(sess_mid, data) is None:
            pass
        else:
            return sess_mid

    mode_default = get_mode_model_from_config(data, mode)
    if mode_default:
        return mode_default

    mode_key = str(mode or sess.get("mode") or "assistant").strip().lower()
    if mode_key in ("roleplay", "rp", "tavern"):
        char_data = sess.get("character_data")
        char_model = ""
        if isinstance(char_data, dict):
            char_model = _clean(char_data.get("character_model") or char_data.get("model_id"))
        elif char_data is not None:
            char_model = _clean(
                getattr(char_data, "character_model", None) or getattr(char_data, "model_id", None)
            )
        if char_model:
            return char_model

    return sess_mid or _clean(fallback_model) or _clean(data.get("active_model"))


def resolve_session_thinking_override(
    session: Optional[Dict[str, Any]],
    model_name: str = "",
) -> Optional[bool]:
    """
    Возвращает per-chat override рассуждений из session['thinking_enabled'] (True/False/None).
    Если передан model_name и модель не поддерживает рассуждения, никогда не возвращает True.
    """
    if not isinstance(session, dict):
        return None
    raw = session.get("thinking_enabled", None)
    if raw is None:
        return None
    val = bool(raw)
    if val and model_name:
        from config import THINKING_MODEL_KEYWORDS
        low = str(model_name).lower()
        if not any(k in low for k in THINKING_MODEL_KEYWORDS):
            return None
    return val


def sync_cloud_active_model_to_modes(
    cfg: Dict[str, Any],
    active_ref: str,
    sync_modes: bool = True,
) -> str:
    """
    Единый источник правды для синхронизации cloud_api.active_model и дефолтов режимов
    (assistant_model_name, rp_model_name / roleplay_model_name, engineer_model_name, active_model).
    """
    clean_ref = str(active_ref or "").strip()
    if not isinstance(cfg, dict):
        return clean_ref
    cloud_cfg = cfg.get("cloud_api")
    if not isinstance(cloud_cfg, dict):
        cloud_cfg = {}
        cfg["cloud_api"] = cloud_cfg
    if clean_ref:
        cloud_cfg["active_model"] = clean_ref
        if sync_modes and bool(cloud_cfg.get("enabled", False)):
            cfg["active_model"] = clean_ref
            cfg["assistant_model_name"] = clean_ref
            cfg["rp_model_name"] = clean_ref
            cfg["roleplay_model_name"] = clean_ref
            cfg["engineer_model_name"] = clean_ref
            cfg["engineer_model"] = clean_ref
    return clean_ref


def fetch_cloud_models_from_endpoint(
    base_url: str,
    api_key: str,
    preset: str = "",
    timeout: float = 10.0,
) -> Tuple[bool, List[str], Dict[str, Dict[str, Any]], str]:
    """
    Запрашивает /models у OpenAI-compatible облачного провайдера и фильтрует чатовые модели.
    Возвращает (ok, models, fetched_meta, message).
    """
    clean_url = (base_url or "").strip().rstrip("/")
    clean_key = sanitize_api_key_input(api_key or "")
    clean_preset = (preset or "").strip().lower()
    if not clean_url or not (clean_url.startswith("https://") or clean_url.startswith("http://")):
        return False, [], {}, "Укажите корректный Base URL (http:// или https://)."
    if CLOUD_PROVIDER_METADATA.get(clean_preset, {}).get("requires_key", True) and not clean_key:
        return False, [], {}, "Введите API-ключ для проверки подключения."

    import requests

    endpoint = f"{clean_url}/models"
    headers: Dict[str, str] = {"Accept": "application/json"}
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"

    fetched_meta: Dict[str, Dict[str, Any]] = {}
    try:
        resp = requests.get(endpoint, headers=headers, timeout=float(timeout))
        if resp.status_code in (401, 403):
            return False, [], {}, f"Ошибка авторизации (HTTP {resp.status_code}): проверьте API-ключ."
        if resp.status_code == 429:
            return False, [], {}, "Превышен лимит запросов (HTTP 429). Повторите позже."
        if resp.status_code != 200:
            return (
                False,
                [],
                {},
                f"Сервер вернул HTTP {resp.status_code}. Вы можете указать Model ID вручную.",
            )

        payload = resp.json()
        raw_list = payload.get("data", []) if isinstance(payload, dict) else []
        all_models: List[str] = []
        chat_models: List[str] = []
        for item in raw_list:
            if isinstance(item, dict) and item.get("id"):
                raw_mid = str(item["id"]).strip()
                mid = raw_mid[7:] if raw_mid.startswith("models/") else raw_mid
                if mid and mid not in all_models:
                    all_models.append(mid)
                    if is_likely_chat_cloud_model(mid):
                        chat_models.append(mid)
                    disp = (
                        str(item.get("display_name") or item.get("displayName") or item.get("name") or "").strip()
                        or mid
                    )
                    try:
                        ctx_v = int(
                            item.get("context_length")
                            or item.get("context_window")
                            or item.get("inputTokenLimit")
                            or 0
                        )
                    except (ValueError, TypeError):
                        ctx_v = 0
                    if ctx_v <= 0:
                        ctx_v = infer_cloud_model_context(mid, fallback=0)
                    fetched_meta[mid] = {
                        "display_name": disp,
                        "context_length": ctx_v,
                        "preset": clean_preset,
                        "base_url": clean_url,
                    }
        if chat_models:
            chat_models.sort(
                key=lambda m: 1
                if 0 < int(fetched_meta.get(m, {}).get("context_length") or 0) < 16384
                else 0
            )
        models = chat_models if chat_models else all_models
        if not models:
            return True, [], fetched_meta, "Подключение успешно, но список /models пуст. Введите Model ID вручную."
        return True, models, fetched_meta, f"Подключение успешно: загружено моделей — {len(models)}."
    except requests.exceptions.Timeout:
        return False, [], {}, f"Таймаут подключения к облачному API ({int(timeout)} с)."
    except requests.exceptions.ConnectionError:
        return False, [], {}, "Не удалось подключиться к указанному Base URL."
    except Exception as exc:
        msg = str(exc)
        try:
            from services.bug_report_service import sanitize_text
            msg = sanitize_text(msg)
        except Exception:
            pass
        return False, [], {}, f"Ошибка проверки подключения: {msg[:180]}"


def get_available_cloud_model_refs(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    prune: bool = False,
) -> List[str]:
    """
    Возвращает синхронизированный список доступных ссылок 'cloud::<preset>::<model_id>'
    строго для провайдеров с рабочими ключами (и живым списком models_by_preset, если он загружен).
    При prune=True очищает устаревшие/недоступные записи из cloud_api и режимов.
    """
    data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
    if not isinstance(data, dict):
        return []
    cloud_cfg = data.get("cloud_api")
    if not isinstance(cloud_cfg, dict):
        return []

    preserve_legacy_cloud_key(cloud_cfg)
    active_preset = str(cloud_cfg.get("preset") or "openrouter").strip().lower()
    active_mid = str(cloud_cfg.get("model_id") or "").strip()
    models_by_preset = cloud_cfg.get("models_by_preset")
    saved_models = cloud_cfg.get("saved_models")

    candidate_presets: List[str] = []
    keys_map = cloud_cfg.get("api_keys_by_preset")
    if isinstance(keys_map, dict):
        for k in keys_map.keys():
            kp = str(k or "").strip().lower()
            if kp and kp not in candidate_presets:
                candidate_presets.append(kp)
    if active_preset and active_preset not in candidate_presets:
        candidate_presets.append(active_preset)
    if isinstance(models_by_preset, dict):
        for k in models_by_preset.keys():
            kp = str(k or "").strip().lower()
            if kp and kp not in candidate_presets:
                candidate_presets.append(kp)
    if isinstance(saved_models, list):
        for item in saved_models:
            if isinstance(item, dict):
                kp = str(item.get("preset") or "").strip().lower()
                if kp and kp not in candidate_presets:
                    candidate_presets.append(kp)

    configured_presets: List[str] = []
    for pid in candidate_presets:
        requires_key = bool(CLOUD_PROVIDER_METADATA.get(pid, {}).get("requires_key", True))
        if requires_key:
            if get_cloud_key_for_preset(cloud_cfg, pid):
                configured_presets.append(pid)
        else:
            has_custom_url = bool(
                (pid == active_preset and str(cloud_cfg.get("base_url") or "").strip())
                or any(
                    isinstance(it, dict)
                    and str(it.get("preset") or "").strip().lower() == pid
                    and str(it.get("base_url") or "").strip()
                    for it in (saved_models or [])
                )
            )
            if has_custom_url:
                configured_presets.append(pid)

    configured_set = set(configured_presets)
    allowed_by_preset: Dict[str, List[str]] = {}
    allowed_sets: Dict[str, Set[str]] = {}
    has_live_map = isinstance(models_by_preset, dict)

    def _extract_entry_mid(entry: Any) -> str:
        if isinstance(entry, dict):
            return str(entry.get("model_id") or "").strip()
        return str(entry or "").strip()

    for pid in configured_presets:
        ids: List[str] = []
        seen_ids: Set[str] = set()
        if has_live_map and pid in models_by_preset and isinstance(models_by_preset.get(pid), list):
            for entry in models_by_preset[pid]:
                mid = _extract_entry_mid(entry)
                if mid and is_likely_chat_cloud_model(mid) and mid not in seen_ids:
                    seen_ids.add(mid)
                    ids.append(mid)
        else:
            if pid == active_preset and active_mid and is_likely_chat_cloud_model(active_mid):
                seen_ids.add(active_mid)
                ids.append(active_mid)
            for item in (saved_models or []):
                if not isinstance(item, dict):
                    continue
                item_p = str(item.get("preset") or active_preset or "openrouter").strip().lower()
                if item_p != pid:
                    continue
                mid = str(item.get("model_id") or "").strip()
                if mid and is_likely_chat_cloud_model(mid) and mid not in seen_ids:
                    seen_ids.add(mid)
                    ids.append(mid)
            if pid == active_preset:
                for cm in (cloud_cfg.get("cached_models") or []):
                    mid = str(cm or "").strip()
                    if mid and is_likely_chat_cloud_model(mid) and mid not in seen_ids:
                        seen_ids.add(mid)
                        ids.append(mid)
        allowed_by_preset[pid] = ids
        allowed_sets[pid] = seen_ids

    refs: List[str] = []
    seen_refs: Set[str] = set()

    def _add_ref(pid: str, mid: str) -> None:
        if pid in configured_set and mid in allowed_sets.get(pid, ()):
            ref = make_cloud_model_ref(pid, mid)
            if ref and ref not in seen_refs:
                seen_refs.add(ref)
                refs.append(ref)

    if active_mid:
        _add_ref(active_preset, active_mid)
    for item in (saved_models or []):
        if not isinstance(item, dict):
            continue
        item_p = str(item.get("preset") or active_preset or "openrouter").strip().lower()
        mid = str(item.get("model_id") or "").strip()
        if item_p and mid:
            _add_ref(item_p, mid)
    ordered_pids = ([active_preset] if active_preset in configured_set else []) + [
        p for p in configured_presets if p != active_preset
    ]
    for pid in ordered_pids:
        for mid in allowed_by_preset.get(pid, []):
            _add_ref(pid, mid)

    if prune:
        if isinstance(models_by_preset, dict):
            cleaned_mbp: Dict[str, List[Any]] = {}
            for pid in list(models_by_preset.keys()):
                kp = str(pid or "").strip().lower()
                if kp not in configured_set:
                    continue
                ok_set = allowed_sets.get(kp, set())
                kept = []
                seen_k: Set[str] = set()
                for entry in (models_by_preset.get(pid) or []):
                    mid = _extract_entry_mid(entry)
                    if mid and mid in ok_set and mid not in seen_k:
                        seen_k.add(mid)
                        kept.append(entry)
                cleaned_mbp[kp] = kept
            cloud_cfg["models_by_preset"] = cleaned_mbp

        if isinstance(saved_models, list):
            cleaned_saved = []
            seen_s_refs: Set[str] = set()
            for item in saved_models:
                if not isinstance(item, dict):
                    continue
                item_p = str(item.get("preset") or active_preset or "openrouter").strip().lower()
                mid = str(item.get("model_id") or "").strip()
                if not mid or item_p not in configured_set or mid not in allowed_sets.get(item_p, set()):
                    continue
                canon_ref = make_cloud_model_ref(item_p, mid)
                if canon_ref not in seen_s_refs:
                    seen_s_refs.add(canon_ref)
                    item_copy = dict(item)
                    item_copy["ref"] = canon_ref
                    item_copy["preset"] = item_p
                    cleaned_saved.append(item_copy)
            cloud_cfg["saved_models"] = cleaned_saved

        if active_preset in configured_set:
            if has_live_map and active_preset in (cloud_cfg.get("models_by_preset") or {}):
                cloud_cfg["cached_models"] = list(allowed_by_preset.get(active_preset, []))[:200]
            else:
                cloud_cfg["cached_models"] = [
                    str(m).strip()
                    for m in (cloud_cfg.get("cached_models") or [])
                    if str(m).strip() and is_likely_chat_cloud_model(str(m).strip())
                ][:200]
        else:
            cloud_cfg["cached_models"] = []

        active_ok = bool(
            active_preset in configured_set
            and active_mid
            and active_mid in allowed_sets.get(active_preset, set())
        )
        if not active_ok:
            fallback_ref = ""
            if active_preset in configured_set and allowed_by_preset.get(active_preset):
                fallback_ref = make_cloud_model_ref(active_preset, allowed_by_preset[active_preset][0])
            elif refs:
                fallback_ref = refs[0]
            if fallback_ref:
                fb_parsed = parse_cloud_model_ref(fallback_ref)
                if fb_parsed:
                    fb_p, fb_m = fb_parsed
                    cloud_cfg["preset"] = fb_p
                    if CLOUD_PRESET_BASE_URLS.get(fb_p):
                        cloud_cfg["base_url"] = CLOUD_PRESET_BASE_URLS[fb_p]
                    fb_key = get_cloud_key_for_preset(cloud_cfg, fb_p)
                    if fb_key:
                        keys_m = cloud_cfg.get("api_keys_by_preset")
                        if isinstance(keys_m, dict) and keys_m.get(fb_p):
                            cloud_cfg["api_key"] = str(keys_m[fb_p])
                    cloud_cfg["model_id"] = fb_m
                    cloud_cfg["active_model"] = fallback_ref
                    cloud_cfg["model_display_name"] = get_cloud_model_display_name(fallback_ref, data)
            else:
                cloud_cfg["model_id"] = ""
                cloud_cfg["active_model"] = ""
                cloud_cfg["model_display_name"] = ""

        fallback_mode_ref = str(cloud_cfg.get("active_model") or "").strip() or (refs[0] if refs else "")
        for m_key in (
            "active_model",
            "assistant_model_name",
            "rp_model_name",
            "roleplay_model_name",
            "engineer_model_name",
            "engineer_model",
        ):
            cur_val = str(data.get(m_key) or "").strip()
            if is_cloud_model_ref(cur_val) and cur_val not in seen_refs:
                data[m_key] = fallback_mode_ref

    return refs


def sync_cloud_models_from_keys(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    verify_remote: bool = False,
    timeout: float = 6.0,
) -> Tuple[Dict[str, Any], List[str]]:
    """
    Синхронизирует models_by_preset / saved_models / cached_models с фактическими ключами API.
    При verify_remote=True опрашивает /models для каждого настроенного ключа и очищает недоступные.
    """
    data = copy.deepcopy(cfg) if isinstance(cfg, dict) else ConfigManager.load_config()
    if not isinstance(data, dict):
        data = {}
    cloud_cfg = dict(data.get("cloud_api") or {})
    preserve_legacy_cloud_key(cloud_cfg)
    data["cloud_api"] = cloud_cfg

    if verify_remote:
        active_preset = str(cloud_cfg.get("preset") or "").strip().lower()
        models_by_preset = dict(cloud_cfg.get("models_by_preset") or {})
        keys_map = cloud_cfg.get("api_keys_by_preset") if isinstance(cloud_cfg.get("api_keys_by_preset"), dict) else {}

        presets_to_check: List[str] = []
        for k in keys_map.keys():
            kp = str(k or "").strip().lower()
            if kp and kp not in presets_to_check:
                presets_to_check.append(kp)
        if active_preset and active_preset not in presets_to_check:
            presets_to_check.append(active_preset)

        for pid in presets_to_check:
            plain_key = get_cloud_key_for_preset(cloud_cfg, pid)
            requires_key = bool(CLOUD_PROVIDER_METADATA.get(pid, {}).get("requires_key", True))
            if requires_key and not plain_key:
                models_by_preset.pop(pid, None)
                continue
            base_url = str(
                CLOUD_PRESET_BASE_URLS.get(pid)
                or (cloud_cfg.get("base_url") if pid == active_preset else "")
                or ""
            ).strip().rstrip("/")
            if not base_url:
                continue
            ok, models, fetched_meta, _msg = fetch_cloud_models_from_endpoint(
                base_url=base_url,
                api_key=plain_key,
                preset=pid,
                timeout=timeout,
            )
            if ok:
                preset_entries = []
                for mid in models[:150]:
                    meta = fetched_meta.get(mid, {})
                    ctx_v = int(meta.get("context_length") or 0) or infer_cloud_model_context(mid, fallback=65536)
                    preset_entries.append({
                        "model_id": mid,
                        "display_name": str(meta.get("display_name") or mid).strip() or mid,
                        "context_length": ctx_v,
                        "preset": pid,
                        "base_url": base_url,
                    })
                models_by_preset[pid] = preset_entries
            else:
                models_by_preset[pid] = []

        cloud_cfg["models_by_preset"] = models_by_preset

    refs = get_available_cloud_model_refs(data, prune=True)
    return data, refs

_INITIAL_CONFIG_PATH = getattr(config, "CONFIG_PATH", getattr(config, "BASE_DIR", Path(".")) / "config.json")
CONFIG_PATH = _INITIAL_CONFIG_PATH


def get_config_path() -> Path:
    """
    Динамически разрешает актуальный путь к config.json.
    Учитывает:
    1. Переопределение на уровне класса ConfigManager.CONFIG_PATH
    2. Переопределение на уровне модуля utils.config_manager.CONFIG_PATH
    3. Динамический config.CONFIG_PATH или config.BASE_DIR / 'config.json'
    """
    cm_path = getattr(ConfigManager, "CONFIG_PATH", None)
    if cm_path is not None:
        return Path(cm_path)

    mod_path = globals().get("CONFIG_PATH")
    if mod_path is not None and mod_path != _INITIAL_CONFIG_PATH:
        return Path(mod_path)

    try:
        import config as _cfg
        if hasattr(_cfg, "CONFIG_PATH") and _cfg.CONFIG_PATH:
            return Path(_cfg.CONFIG_PATH)
        if hasattr(_cfg, "BASE_DIR") and _cfg.BASE_DIR:
            return Path(_cfg.BASE_DIR) / "config.json"
    except Exception:
        pass

    return Path(mod_path) if mod_path is not None else Path("config.json")


DEFAULT_SETTINGS: Dict[str, Any] = {
    # 1. UI & Interface Settings
    "theme": "dark",
    "chat_font_size": 13,
    "auto_translate": False,
    "check_dependencies_on_startup": True,
    "active_model": "",
    "engineer_model": "",
    "engineer_model_name": "",
    "rp_model_name": "",
    "assistant_model_name": "",
    "engineer_workspace_dir": "",
    "compute_device_mode": "Auto",
    "background_path": "",
    "background_dim_opacity": 140,
    "assistant_custom_prompt_template": "",
    "assistant_tools_enabled": True,
    "web_search": {
        "enabled": True,
        "provider_mode": "auto",
        "tavily_search_depth": "basic",
        "timeout_seconds": 6.0,
        "max_results": 5,
        "provider": "auto",
        "searxng_url": "",
        "cooldown_seconds": 300.0,
        "cache_ttl_seconds": 300.0,
    },

    # 2. LM Studio Context & Architecture (Честные контексты по режимам)
    "context_length": 24576,
    "context_length_roleplay": 24576,
    "context_length_assistant": 14336,
    "context_length_engineer": 28672,
    "model_context_overrides": {},
    "model_sampling_overrides": {},

    # 3. Default Sampling Presets (Ограничены мастер-предохранителем 4K)
    "default_sampling_roleplay": {
        "temperature": 1.10,
        "min_p": 0.05,
        "top_p": 0.95,
        "repeat_penalty": 1.02,
        "dry_multiplier": 0.80,
        "xtc_probability": 0.30,
        "xtc_threshold": 0.10,
        "max_tokens": 4096,
        "is_dm_mode": False
    },
    "default_sampling_assistant": {
        "temperature": 0.70,
        "min_p": 0.05,
        "top_p": 0.95,
        "repeat_penalty": 1.05,
        "dry_multiplier": 0.80,
        "xtc_probability": 0.20,
        "xtc_threshold": 0.10,
        "max_tokens": 1024
    },
    "default_sampling_engineer": {
        "temperature": 0.70,
        "min_p": 0.00,
        "top_p": 1.00,
        "repeat_penalty": 1.00,
        "dry_multiplier": 0.00,
        "xtc_probability": 0.00,
        "xtc_threshold": 0.10,
        "max_tokens": 4096
    },

    # 4. SD WebUI Forge / Art Director Defaults
    "auto_generate_art": False,
    "forge_sdxl_fp8_enabled": True,
    "forge_ad_no_huggingface": True,
    "forge_onboarding_shown": False,
    "forge_patch_ignored_paths": [],
    "visualizer_settings": {
        "auto_generate_art": False,
        "steps": 28,
        "cfg_scale": 6.0,
        "sampler_name": "DPM++ 2M",
        "denoising_strength": 0.35,
        "default_style": "realistic"
    },

    # 5. Translation Engine Settings
    "translation_settings": {
        "temperature": 0.20,
        "max_tokens_limit": 4096
    },

    # 6. LLM Engine & Hardware Autotune Settings
    "hardware_autotune_done": False,
    "kv_cache_type": "q8_0",             # Допустимые: "q8_0", "q4_0", "f16"
    "flash_attention_enabled": True,
    "thinking_mode": "auto",             # Допустимые: "auto", "on", "off"
    "mtp_enabled": True,                 # Включать ли встроенный Multi-Token Prediction (--spec-type draft-mtp)
    "mtp_draft_max": 3,                  # Глубина предсказания MTP (--spec-draft-n-max)

    # 7. Cloud OpenAI-Compatible API Settings
    "cloud_api": {
        "enabled": False,
        "preset": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "",
        "api_keys_by_preset": {},
        "model_id": "",
        "active_model": "",
        "model_display_name": "",
        "context_length": 65536,
        "cached_models": [],
        "models_by_preset": {},
        "saved_models": [],
    },

    # 8. Cloud Image Generation API Settings (замена SD WebUI Forge по API)
    "cloud_image_api": {
        "enabled": False,
        "preset": "cloudflare",
        "protocol": "cloudflare_workers_ai",
        "base_url": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run",
        "api_key": "",
        "api_keys_by_preset": {},
        "model_id": "@cf/black-forest-labs/flux-1-schnell",
        "model_display_name": "Cloudflare: FLUX.1 Schnell (по умолчанию, только 1:1)",
        "default_aspect_ratio": "auto",
        "cached_models": [],
        "models_by_preset": {},
        "saved_models": [],
    },
}


DEFAULT_CONFIG = DEFAULT_SETTINGS


def _deep_merge_dicts(base: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merges incoming dictionary into base defaults without dropping keys."""
    result = dict(base)
    for k, v in incoming.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge_dicts(result[k], v)
        else:
            result[k] = v
    return result


class ConfigManager:
    CONFIG_PATH: Optional[Path] = None
    _lock = threading.RLock()

    @classmethod
    def get_config_path(cls) -> Path:
        """Возвращает динамически разрешённый путь к config.json."""
        if cls.CONFIG_PATH is not None:
            return Path(cls.CONFIG_PATH)
        return get_config_path()

    @classmethod
    def load_config(cls) -> Dict[str, Any]:
        """Loads configuration from config.json with recursive fallback to default settings."""
        with cls._lock:
            config = copy.deepcopy(DEFAULT_SETTINGS)
            target_path = cls.get_config_path()
            raw_data: Optional[Dict[str, Any]] = None
            if target_path.exists():
                try:
                    with open(target_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        raw_data = data
                        config = _deep_merge_dicts(config, data)
                except Exception as e:
                    logger.warning(f"Could not load {target_path.name}: {e}")
            if raw_data is not None and not raw_data.get("assistant_tools_default_on_migrated"):
                migrated_data = dict(raw_data)
                if raw_data.get("assistant_tools_enabled") is False:
                    migrated_data["assistant_tools_enabled"] = True
                    config["assistant_tools_enabled"] = True
                migrated_data["assistant_tools_default_on_migrated"] = True
                config["assistant_tools_default_on_migrated"] = True
                try:
                    cls.save_config(migrated_data)
                except Exception as e:
                    logger.warning(
                        f"Could not persist assistant_tools_enabled migration to {target_path.name}: {e}"
                    )
            preserve_legacy_cloud_key(config.get("cloud_api"))
            preserve_legacy_cloud_key(config.get("cloud_image_api"))
            return config

    @classmethod
    def save_config(cls, config_data: Dict[str, Any]):
        """Saves configuration dict to config.json safely."""
        with cls._lock:
            from utils.file_utils import atomic_write_json
            target_path = cls.get_config_path()
            atomic_write_json(target_path, config_data)

    @classmethod
    def update_setting(cls, key: str, value: Any) -> Dict[str, Any]:
        """Обновляет единичный параметр в config.json и сохраняет файл."""
        with cls._lock:
            cfg = cls.load_config()
            cfg[key] = value
            cls.save_config(cfg)
            return cfg

    @classmethod
    def update_settings_atomic(cls, updates: Dict[str, Any]) -> Dict[str, Any]:
        """Атомарно обновляет несколько ключей верхнего уровня в config.json внутри RLock."""
        with cls._lock:
            cfg = cls.load_config()
            for k, v in (updates or {}).items():
                cfg[k] = v
            cls.save_config(cfg)
            return cfg

    @classmethod
    def update_web_search_settings(cls, **updates: Any) -> Dict[str, Any]:
        """Атомарно обновляет вложенный раздел ``web_search`` без потери других ключей."""
        with cls._lock:
            cfg = cls.load_config()
            current = cfg.get("web_search")
            settings = dict(current) if isinstance(current, dict) else {}
            settings.update(updates or {})
            cfg["web_search"] = settings
            cls.save_config(cfg)
            return cfg

    @staticmethod
    def _normalize_sampling_mode(mode: str) -> str:
        norm = str(mode or "assistant").strip().lower()
        if norm.startswith("eng"):
            return "engineer"
        if norm == "roleplay":
            return "roleplay"
        return "assistant"

    @staticmethod
    def _model_override_targets(model_path_or_name: str) -> tuple:
        """Безопасно извлекает варианты имени модели без передачи cloud:: в Path() на Windows."""
        raw = str(model_path_or_name or "").strip()
        if not raw:
            return ("", set())
        if is_cloud_model_ref(raw) or "::" in raw:
            return (raw, {raw.lower()})
        tp = Path(raw)
        return (tp.name, {raw.lower(), tp.name.lower(), tp.stem.lower()})

    @classmethod
    def _matching_sampling_override_keys(cls, overrides: Dict[str, Any], mode: str, model_path_or_name: str) -> list:
        norm_mode = cls._normalize_sampling_mode(mode)
        raw = str(model_path_or_name or "").strip()
        if not raw or not isinstance(overrides, dict):
            return []
        _, targets = cls._model_override_targets(raw)
        matched = []
        prefix = f"{norm_mode}::"
        for k in list(overrides.keys()):
            ks = str(k)
            if not ks.lower().startswith(prefix):
                continue
            model_part = ks[len(prefix):].strip()
            _, mp_targets = cls._model_override_targets(model_part)
            if targets & mp_targets:
                matched.append(k)
        return matched

    @classmethod
    def get_model_sampling_override(
        cls,
        mode: str,
        model_path_or_name: str,
        cfg: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Возвращает сохранённый оверрайд сэмплинга для (mode, model) или None."""
        raw = str(model_path_or_name or "").strip()
        if not raw:
            return None
        norm_mode = cls._normalize_sampling_mode(mode)
        data = cfg if isinstance(cfg, dict) else cls.load_config()
        overrides = data.get("model_sampling_overrides")
        if not isinstance(overrides, dict) or not overrides:
            return None

        if is_cloud_model_ref(raw) or "::" in raw:
            exact_candidates = [f"{norm_mode}::{raw}"]
        else:
            tp = Path(raw)
            exact_candidates = [
                f"{norm_mode}::{tp.name}",
                f"{norm_mode}::{raw}",
                f"{norm_mode}::{tp.stem}",
            ]
        for ck in exact_candidates:
            val = overrides.get(ck)
            if isinstance(val, dict):
                return dict(val)

        # Case-insensitive fallback по .name и .stem
        for mk in cls._matching_sampling_override_keys(overrides, norm_mode, raw):
            val = overrides.get(mk)
            if isinstance(val, dict):
                return dict(val)
        return None

    @classmethod
    def set_model_sampling_override(
        cls,
        mode: str,
        model_path_or_name: str,
        params: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Атомарно сохраняет оверрайд сэмплинга для (mode, Path(model).name), удаляя дубликаты."""
        raw = str(model_path_or_name or "").strip()
        if not raw:
            return cls.load_config()
        norm_mode = cls._normalize_sampling_mode(mode)
        canon_name, _ = cls._model_override_targets(raw)
        canon_key = f"{norm_mode}::{canon_name}"
        with cls._lock:
            cfg = cls.load_config()
            overrides = dict(cfg.get("model_sampling_overrides") or {})
            for dup_k in cls._matching_sampling_override_keys(overrides, norm_mode, raw):
                overrides.pop(dup_k, None)
            overrides[canon_key] = dict(params or {})
            cfg["model_sampling_overrides"] = overrides
            cls.save_config(cfg)
            return cfg

    @classmethod
    def remove_model_sampling_override(cls, mode: str, model_path_or_name: str) -> Dict[str, Any]:
        """Атомарно удаляет оверрайд сэмплинга для (mode, model) из config.json."""
        raw = str(model_path_or_name or "").strip()
        if not raw:
            return cls.load_config()
        norm_mode = cls._normalize_sampling_mode(mode)
        with cls._lock:
            cfg = cls.load_config()
            overrides = dict(cfg.get("model_sampling_overrides") or {})
            removed = False
            for dup_k in cls._matching_sampling_override_keys(overrides, norm_mode, raw):
                overrides.pop(dup_k, None)
                removed = True
            if removed:
                cfg["model_sampling_overrides"] = overrides
                cls.save_config(cfg)
            return cfg

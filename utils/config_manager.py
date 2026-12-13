"""
Configuration Manager for NeonRoute
Single Source of Truth for user preferences, LLM context/sampling presets,
and visualizer settings persisted to C:\\NeonRoute\\config.json
"""

import base64
import copy
import json
import logging
import sys
import threading
from pathlib import Path
from typing import Dict, Any, Optional, List, Tuple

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


CLOUD_PRESET_BASE_URLS: Dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1",
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "mistral": "https://api.mistral.ai/v1",
    "custom": "",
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

    preset = req_preset or str(saved_entry.get("preset") or cloud_cfg.get("preset") or "openrouter").strip().lower()
    base_url = str(
        saved_entry.get("base_url")
        or CLOUD_PRESET_BASE_URLS.get(preset)
        or cloud_cfg.get("base_url")
        or ""
    ).strip().rstrip("/")
    api_key = dpapi_decrypt(str(cloud_cfg.get("api_key") or ""))
    if not base_url or not api_key or not req_model_id:
        return None

    try:
        ctx_len = max(
            4096,
            int(saved_entry.get("context_length") or cloud_cfg.get("context_length") or 65536),
        )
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
    api_key = dpapi_decrypt(str(cloud_cfg.get("api_key") or ""))
    model_id = str(cloud_cfg.get("model_id") or "").strip()
    if not base_url or not api_key or not model_id:
        return None

    try:
        ctx_len = int(cloud_cfg.get("context_length") or 65536)
    except (ValueError, TypeError):
        ctx_len = 65536
    ctx_len = max(4096, ctx_len)

    preset = str(cloud_cfg.get("preset") or "openrouter").strip().lower() or "openrouter"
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
    "compute_device_mode": "Auto",
    "background_path": "",
    "background_dim_opacity": 140,
    "assistant_custom_prompt_template": "",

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
        "model_id": "",
        "model_display_name": "",
        "context_length": 65536,
        "cached_models": [],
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
            if target_path.exists():
                try:
                    with open(target_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        config = _deep_merge_dicts(config, data)
                except Exception as e:
                    logger.warning(f"Could not load {target_path.name}: {e}")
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

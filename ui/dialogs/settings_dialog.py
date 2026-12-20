"""
Settings Dialog for NeonRoute.
Modern PyQt-Fluent-Widgets (qfluentwidgets) multi-page settings window.
Refactored from legacy cascade popup menu into a unified Windows 11 Fluent Design window:
- Left-side collapsible NavigationInterface with smooth animation (48px <-> 210px)
- Top-right standard FluentTitleBar close button (min/max buttons hidden for dialog)
- Right-side QStackedWidget with SettingCardGroup and SettingCard components
- FontZoomCard inheriting from SettingCard for seamless visual consistency
- Dynamic Adaptive Palette (Material You / Fluent Tint): automatically adjusts window,
  card, and button colors to match the active wallpaper of MainWindow
- Complete CSS isolation preventing global QWidget {#0A0D14} color leaks
- Seamless delegation to MainWindow methods
"""

import os
import weakref
from typing import TYPE_CHECKING, Optional, Dict, Any, List, Tuple

from PyQt6.QtCore import Qt, QPoint, QSize, QThread, QTimer, QUrl, QEvent, QObject, pyqtSignal
from PyQt6.QtGui import QFont, QCursor, QColor, QPixmap, QImage, QDesktopServices
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QStackedWidget,
    QLabel,
    QFrame,
    QSizePolicy,
)
from qframelesswindow import FramelessDialog
from qfluentwidgets import (
    FluentTitleBar,
    NavigationInterface,
    NavigationItemPosition,
    SingleDirectionScrollArea,
    SettingCardGroup,
    SettingCard,
    PushSettingCard,
    SwitchSettingCard,
    ComboBox,
    EditableComboBox,
    LineEdit,
    PasswordLineEdit,
    SearchLineEdit,
    SegmentedWidget,
    PushButton,
    PrimaryPushButton,
    CheckBox,
    TitleLabel,
    SubtitleLabel,
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    IconWidget,
)

from ui.common.icon_utils import SafeFIF
from ui.common.palette_utils import extract_adaptive_palette
from ui.common.toast_helper import show_toast
from config import HISTORY_DIR, APP_VERSION

if TYPE_CHECKING:
    from ui.main_window import MainWindow


def _build_cloud_provider_presets() -> list:
    from utils.config_manager import CLOUD_PROVIDER_METADATA
    order = (
        "openrouter",
        "gemini",
        "groq",
        "cerebras",
        "mistral",
        "huggingface",
        "deepseek",
        "openai",
        "custom",
    )
    out = []
    for pid in order:
        meta = CLOUD_PROVIDER_METADATA.get(pid, {})
        out.append((pid, str(meta.get("label") or pid), str(meta.get("base_url") or "")))
    return out


CLOUD_PROVIDER_PRESETS = _build_cloud_provider_presets()

CLOUD_CONTEXT_PRESETS = [
    ("16K (16 384)", 16384),
    ("32K (32 768)", 32768),
    ("64K (65 536)", 65536),
    ("128K (131 072)", 131072),
    ("200K (200 000)", 200000),
    ("256K (262 144)", 262144),
    ("1M (1 048 576)", 1048576),
]

CURATED_FREE_CLOUD_MODELS = [
    {
        "model_id": "gemini-3.5-flash-lite",
        "display_name": "Google: Gemini 3.5 Flash-Lite (AI Studio Free Tier)",
        "context_length": 1048576,
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key_url": "https://aistudio.google.com/api-keys",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "gemini-flash-latest",
        "display_name": "Google: Gemini Flash Latest (AI Studio Free Tier)",
        "context_length": 1048576,
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key_url": "https://aistudio.google.com/api-keys",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "gemini-3.8-flash",
        "display_name": "Google: Gemini 3.8 Flash (AI Studio Free Tier)",
        "context_length": 1048576,
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key_url": "https://aistudio.google.com/api-keys",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "gemma-4-26b-a4b-it",
        "display_name": "Google: Gemma 4 26B A4B IT (AI Studio Free Tier)",
        "context_length": 262144,
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key_url": "https://aistudio.google.com/api-keys",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "openai/gpt-oss-120b",
        "display_name": "OpenAI: GPT OSS 120B (Groq Free Tier)",
        "context_length": 131072,
        "provider_label": "Groq",
        "preset": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "key_url": "https://console.groq.com/keys",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "qwen/qwen3.8-27b",
        "display_name": "Qwen: Qwen 3.8 27B (Groq Free Tier)",
        "context_length": 131072,
        "provider_label": "Groq",
        "preset": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "key_url": "https://console.groq.com/keys",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "openai/gpt-oss-20b",
        "display_name": "OpenAI: GPT OSS 20B (Groq Free Tier)",
        "context_length": 131072,
        "provider_label": "Groq",
        "preset": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "key_url": "https://console.groq.com/keys",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "qwen-3-32b",
        "display_name": "Qwen: Qwen3 32B (Cerebras Free Tier)",
        "context_length": 131072,
        "provider_label": "Cerebras",
        "preset": "cerebras",
        "base_url": "https://api.cerebras.ai/v1",
        "key_url": "https://cloud.cerebras.ai",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "llama3.1-8b",
        "display_name": "Meta: Llama 3.1 8B (Cerebras Free Tier)",
        "context_length": 131072,
        "provider_label": "Cerebras",
        "preset": "cerebras",
        "base_url": "https://api.cerebras.ai/v1",
        "key_url": "https://cloud.cerebras.ai",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "Qwen/Qwen2.5-72B-Instruct",
        "display_name": "Qwen: Qwen 2.5 72B Instruct (Hugging Face Free Tier)",
        "context_length": 131072,
        "provider_label": "Hugging Face Inference",
        "preset": "huggingface",
        "base_url": "https://router.huggingface.co/v1",
        "key_url": "https://huggingface.co/settings/tokens",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "mistral-small-latest",
        "display_name": "Mistral: Mistral Small Latest (Free Tier)",
        "context_length": 128000,
        "provider_label": "Mistral AI",
        "preset": "mistral",
        "base_url": "https://api.mistral.ai/v1",
        "key_url": "https://console.mistral.ai/api-keys",
        "requires_key": True,
        "is_free": True,
    },
]

_FREE_KEY_GUIDE_PRESETS = ("gemini", "openrouter", "groq", "cerebras", "huggingface")


def _build_cloud_image_provider_presets() -> list:
    from utils.config_manager import CLOUD_IMAGE_PROVIDER_METADATA
    order = (
        "cloudflare",
        "pollinations",
        "huggingface",
        "gemini",
        "openrouter",
        "together",
        "openai",
        "custom",
    )
    out = []
    for pid in order:
        meta = CLOUD_IMAGE_PROVIDER_METADATA.get(pid, {})
        out.append(
            (
                pid,
                str(meta.get("label") or pid),
                str(meta.get("base_url") or ""),
                str(meta.get("protocol") or "openai_images"),
            )
        )
    return out


CLOUD_IMAGE_PROVIDER_PRESETS = _build_cloud_image_provider_presets()

CLOUD_IMAGE_ASPECT_RATIOS = [
    ("Авто (из промпта)", "auto"),
    ("1:1 (Квадрат)", "1:1"),
    ("16:9 (Альбомный)", "16:9"),
    ("9:16 (Портретный)", "9:16"),
    ("4:3", "4:3"),
    ("3:4", "3:4"),
]

def _build_curated_cloudflare_image_models() -> List[Dict[str, Any]]:
    from utils.config_manager import CLOUDFLARE_VERIFIED_IMAGE_MODELS, CLOUD_IMAGE_PROVIDER_METADATA

    meta = CLOUD_IMAGE_PROVIDER_METADATA.get("cloudflare", {})
    base_url = str(meta.get("base_url") or "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run")
    key_url = str(meta.get("key_url") or "https://dash.cloudflare.com/?to=/:account/ai/workers-ai/api-quick-start")
    out: List[Dict[str, Any]] = []
    for item in CLOUDFLARE_VERIFIED_IMAGE_MODELS:
        out.append({
            "model_id": item["model_id"],
            "display_name": item["display_name"],
            "provider_label": "Cloudflare Workers AI",
            "preset": "cloudflare",
            "protocol": "cloudflare_workers_ai",
            "base_url": base_url,
            "key_url": key_url,
            "requires_key": True,
            "is_free": True,
            "tier_note": item["tier_note"],
        })
    return out


CURATED_FREE_CLOUD_IMAGE_MODELS = _build_curated_cloudflare_image_models() + [
    {
        "model_id": "flux",
        "display_name": "FLUX (Pollinations.ai)",
        "provider_label": "Pollinations.ai",
        "preset": "pollinations",
        "protocol": "openai_images",
        "base_url": "https://gen.pollinations.ai/v1",
        "key_url": "https://enter.pollinations.ai",
        "requires_key": True,
        "is_free": True,
        "tier_note": "Стартовый бесплатный баланс Pollen без привязки карты",
    },
    {
        "model_id": "black-forest-labs/FLUX.1-schnell-Free",
        "display_name": "Black Forest Labs: FLUX.1 Schnell Free (Together AI)",
        "provider_label": "Together AI",
        "preset": "together",
        "protocol": "openai_images",
        "base_url": "https://api.together.xyz/v1",
        "key_url": "https://api.together.xyz/settings/api-keys",
        "requires_key": True,
        "is_free": True,
        "tier_note": "Бесплатные стартовые кредиты Together AI",
    },
    {
        "model_id": "gemini-2.5-flash-image",
        "display_name": "Google: Nano Banana (Gemini 2.5 Flash Image)",
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "protocol": "gemini_native",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "key_url": "https://aistudio.google.com/api-keys",
        "requires_key": True,
        "is_free": False,
        "tier_note": "Обычно нужен привязанный Cloud Billing (иначе Google возвращает 429 / limit=0)",
    },
    {
        "model_id": "gemini-3.1-flash-image-preview",
        "display_name": "Google: Nano Banana 2 (Gemini 3.1 Flash Image)",
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "protocol": "gemini_native",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "key_url": "https://aistudio.google.com/api-keys",
        "requires_key": True,
        "is_free": False,
        "tier_note": "Требуется Cloud Billing в Google AI Studio (Preview)",
    },
    {
        "model_id": "gemini-3-pro-image-preview",
        "display_name": "Google: Nano Banana Pro (Gemini 3 Pro Image)",
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "protocol": "gemini_native",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "key_url": "https://aistudio.google.com/api-keys",
        "requires_key": True,
        "is_free": False,
        "tier_note": "Только Pay-As-You-Go / Cloud Billing в Google AI Studio (limit=0 на Free Tier)",
    },
]

_FREE_IMAGE_KEY_GUIDE_PRESETS = ("cloudflare", "pollinations", "huggingface", "together", "gemini", "openrouter")


def fetch_huggingface_live_image_models(
    base_url: str = "https://router.huggingface.co/hf-inference/models",
    api_key: str = "",
    timeout: float = 10.0,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """
    Динамически запрашивает актуальные text-to-image модели провайдера hf-inference
    через Hugging Face Hub API, чтобы не предлагать снятые с поддержки (HTTP 410) модели.
    """
    import requests

    eff_base = (base_url or "https://router.huggingface.co/hf-inference/models").strip().rstrip("/")
    headers = {"Accept": "application/json"}
    clean_key = (api_key or "").strip()
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"
    resp = requests.get(
        "https://huggingface.co/api/models?pipeline_tag=text-to-image&inference_provider=hf-inference&limit=50",
        headers=headers,
        timeout=timeout,
    )
    if resp.status_code != 200:
        return [], f"Hugging Face Hub вернул HTTP {resp.status_code}"

    raw_items = resp.json()
    if not isinstance(raw_items, list):
        return [], None

    entries: List[Dict[str, Any]] = []
    seen: set = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or item.get("modelId") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        is_gated = bool(item.get("gated"))
        short_name = mid.split("/", 1)[-1]
        entries.append({
            "model_id": mid,
            "display_name": f"HF: {short_name}",
            "provider_label": "Hugging Face (hf-inference)",
            "preset": "huggingface",
            "protocol": "hf_inference",
            "base_url": eff_base,
            "key_url": "https://huggingface.co/settings/tokens",
            "requires_key": True,
            "is_free": True,
            "gated": is_gated,
            "tier_note": (
                "Живой hf-inference • требуется подтвердить лицензию на странице модели HF"
                if is_gated
                else "Живой hf-inference • работает по бесплатному HF Token"
            ),
        })
    return entries, None


def _detect_cloud_key_provider_mismatch(base_url: str, api_key: str) -> Optional[str]:
    """Проверяет явное несоответствие формата API-ключа и выбранного Base URL."""
    url = (base_url or "").strip().lower()
    key = (api_key or "").strip()
    if not url or not key:
        return None
    if key.startswith(("AQ.", "AIza")) and "generativelanguage.googleapis.com" not in url:
        return (
            "Введён ключ Google AI Studio (AQ./AIza...), но выбран другой провайдер/URL "
            f"({base_url}). Переключите провайдера на «Google Gemini AI Studio» или введите ключ выбранного сервиса."
        )
    if key.startswith("sk-or-") and "openrouter.ai" not in url:
        return (
            "Введён ключ OpenRouter (sk-or-...), но выбран другой провайдер/URL "
            f"({base_url}). Переключите провайдера на «OpenRouter» или введите ключ выбранного сервиса."
        )
    if key.startswith("gsk_") and "groq.com" not in url:
        return (
            "Введён ключ Groq (gsk_...), но выбран другой провайдер/URL "
            f"({base_url}). Переключите провайдера на «Groq» или введите ключ выбранного сервиса."
        )
    if key.startswith("csk-") and "cerebras.ai" not in url:
        return (
            "Введён ключ Cerebras (csk-...), но выбран другой провайдер/URL "
            f"({base_url}). Переключите провайдера на «Cerebras» или введите ключ выбранного сервиса."
        )
    if key.startswith("hf_") and "huggingface.co" not in url:
        return (
            "Введён токен Hugging Face (hf_...), но выбран другой провайдер/URL "
            f"({base_url}). Переключите провайдера на «Hugging Face Inference» или введите ключ выбранного сервиса."
        )
    return None


def _is_zero_price(val) -> bool:
    if val is None or val == "":
        return False
    try:
        return float(val) == 0.0
    except (ValueError, TypeError):
        return str(val).strip() == "0"


def parse_openrouter_free_models(payload: Any) -> list:
    """
    Извлекает бесплатные модели из ответа OpenRouter GET /api/v1/models:
    фильтр: id.endswith(':free') ИЛИ (pricing.prompt == 0 и pricing.completion == 0).
    """
    raw_list = payload.get("data", []) if isinstance(payload, dict) else []
    results = []
    seen = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
        is_free_id = mid.endswith(":free")
        is_zero_pricing = bool(
            pricing
            and _is_zero_price(pricing.get("prompt"))
            and _is_zero_price(pricing.get("completion"))
        )
        if not (is_free_id or is_zero_pricing):
            continue

        seen.add(mid)
        display_name = str(item.get("name") or mid).strip() or mid
        try:
            ctx_len = max(4096, int(item.get("context_length") or 32768))
        except (ValueError, TypeError):
            ctx_len = 32768

        results.append({
            "model_id": mid,
            "display_name": display_name,
            "context_length": ctx_len,
            "provider_label": "OpenRouter",
            "preset": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "key_url": "https://openrouter.ai/settings/keys",
            "requires_key": True,
            "is_free": True,
        })
    return results


def parse_openrouter_image_models(payload: Any, only_free: bool = False) -> list:
    """
    Извлекает из ответа OpenRouter GET /api/v1/models модели с генерацией изображений
    (architecture.output_modalities содержит 'image' или modality содержит '->image').
    """
    raw_list = payload.get("data", []) if isinstance(payload, dict) else []
    results = []
    seen = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        arch = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
        out_mods = arch.get("output_modalities") or item.get("output_modalities") or []
        modality = str(arch.get("modality") or item.get("modality") or "").lower()
        has_image_out = (
            isinstance(out_mods, list) and any(str(m).lower() == "image" for m in out_mods)
        ) or ("->image" in modality) or ("+image" in modality and "text" in modality)
        if not has_image_out:
            continue

        pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
        is_free = mid.endswith(":free") or bool(
            pricing
            and _is_zero_price(pricing.get("prompt"))
            and _is_zero_price(pricing.get("completion"))
            and _is_zero_price(pricing.get("image") if "image" in pricing else 0)
        )
        if only_free and not is_free:
            continue

        seen.add(mid)
        display_name = str(item.get("name") or mid).strip() or mid
        results.append({
            "model_id": mid,
            "display_name": display_name,
            "provider_label": "OpenRouter",
            "preset": "openrouter",
            "protocol": "openrouter_chat",
            "base_url": "https://openrouter.ai/api/v1",
            "key_url": "https://openrouter.ai/settings/keys",
            "requires_key": True,
            "is_free": is_free,
        })
    return results


class FreeCloudImageModelsWorker(QThread):
    """Фоновый QThread(parent=None) для загрузки каталога облачных моделей генерации изображений."""

    finished_sig = pyqtSignal(bool, list, str)

    def __init__(
        self,
        preset: str = "openrouter",
        base_url: str = "",
        api_key: str = "",
        timeout: float = 10.0,
        extra_providers: Optional[list] = None,
    ):
        super().__init__(parent=None)
        self._preset = (preset or "openrouter").strip().lower()
        self._base_url = (base_url or "").strip().rstrip("/")
        self._api_key = (api_key or "").strip()
        self._timeout = float(timeout)
        self._extra_providers = list(extra_providers or [])

    def run(self):
        if self.isInterruptionRequested():
            return

        import requests
        collected = []
        seen_keys = set()
        notes = []
        or_ok = False

        def _append_entry(entry: dict):
            k = (str(entry.get("preset") or "").lower(), str(entry.get("model_id") or "").strip())
            if k[1] and k not in seen_keys:
                seen_keys.add(k)
                collected.append(dict(entry))

        # 1. Публичный каталог OpenRouter image-capable моделей
        try:
            or_headers = {"Accept": "application/json"}
            if self._preset == "openrouter" and self._api_key:
                or_headers["Authorization"] = f"Bearer {self._api_key}"
            resp = requests.get("https://openrouter.ai/api/v1/models", headers=or_headers, timeout=self._timeout)
            if self.isInterruptionRequested():
                return
            if resp.status_code == 200:
                or_img_models = parse_openrouter_image_models(resp.json(), only_free=False)
                free_first = [m for m in or_img_models if m.get("is_free")]
                paid_rest = [m for m in or_img_models if not m.get("is_free")]
                for entry in free_first + (paid_rest[:25] if (self._preset == "openrouter" and self._api_key) else []):
                    _append_entry(entry)
                or_ok = True
                notes.append(f"OpenRouter: {len(free_first)} free / {len(or_img_models)} img")
        except Exception:
            notes.append("OpenRouter недоступен")

        if self.isInterruptionRequested():
            return

        # 2. Живые image-модели Gemini AI Studio при наличии ключа
        probe_list = [(self._preset, self._base_url, self._api_key)] + list(self._extra_providers)
        seen_probes = set()
        for pid_c, purl_c, pkey_c in probe_list:
            pid_c = str(pid_c or "").strip().lower()
            purl_c = str(purl_c or "").strip().rstrip("/")
            pkey_c = str(pkey_c or "").strip()
            if not (pid_c and pkey_c) or pid_c in seen_probes:
                continue
            seen_probes.add(pid_c)
            if pid_c == "gemini":
                try:
                    gr = requests.get(
                        "https://generativelanguage.googleapis.com/v1beta/models",
                        headers={"x-goog-api-key": pkey_c, "Accept": "application/json"},
                        timeout=self._timeout,
                    )
                    if self.isInterruptionRequested():
                        return
                    if gr.status_code == 200:
                        g_cnt = 0
                        for item in (gr.json().get("models") or []):
                            if not isinstance(item, dict):
                                continue
                            raw_n = str(item.get("name") or "").strip()
                            cid = raw_n[7:] if raw_n.startswith("models/") else raw_n
                            low = cid.lower()
                            if not cid or not any(tok in low for tok in ("-image", "nano-banana", "imagen")):
                                continue
                            disp = str(item.get("displayName") or cid).strip()
                            _append_entry({
                                "model_id": cid,
                                "display_name": f"Google: {disp}" if not disp.startswith("Google") else disp,
                                "provider_label": "Google Gemini AI Studio",
                                "preset": "gemini",
                                "protocol": "gemini_native",
                                "base_url": "https://generativelanguage.googleapis.com/v1beta",
                                "key_url": "https://aistudio.google.com/api-keys",
                                "requires_key": True,
                                "is_free": False,
                                "tier_note": "Квота image-моделей Google зависит от Cloud Billing (при limit=0 вернётся HTTP 429)",
                            })
                            g_cnt += 1
                        if g_cnt:
                            notes.append(f"Gemini Image: {g_cnt}")
                except Exception:
                    pass
            elif pid_c == "cloudflare":
                try:
                    cf_entries, _cf_res_url, cf_err = fetch_cloudflare_live_image_models(
                        base_url=purl_c,
                        api_key=pkey_c,
                        timeout=self._timeout,
                    )
                    if self.isInterruptionRequested():
                        return
                    if not cf_err and cf_entries:
                        for cf_e in cf_entries:
                            _append_entry(cf_e)
                        notes.append(f"Cloudflare: {len(cf_entries)}")
                except Exception:
                    pass

        # 2.5. Динамический список живых text-to-image моделей Hugging Face (hf-inference)
        hf_key = ""
        for pid_c, _purl_c, pkey_c in probe_list:
            if str(pid_c or "").strip().lower() == "huggingface" and str(pkey_c or "").strip():
                hf_key = str(pkey_c).strip()
                break
        try:
            hf_live, hf_err = fetch_huggingface_live_image_models(api_key=hf_key, timeout=self._timeout)
            if self.isInterruptionRequested():
                return
            if hf_live:
                for hf_entry in hf_live:
                    _append_entry(hf_entry)
                notes.append(f"Hugging Face (live): {len(hf_live)}")
            elif hf_err:
                notes.append("HF Hub недоступен")
            else:
                notes.append("HF (hf-inference): 0")
        except Exception:
            notes.append("HF Hub недоступен")

        # 3. Курируемый справочник стартовых и популярных image-моделей
        for cur in CURATED_FREE_CLOUD_IMAGE_MODELS:
            _append_entry(cur)

        summary = f"Найдено image-моделей: {len(collected)} ({', '.join(notes)})" if notes else f"Image-моделей: {len(collected)}"
        self.finished_sig.emit(or_ok or bool(collected), collected, summary)


def fetch_cloudflare_live_image_models(
    base_url: str,
    api_key: str,
    timeout: float = 10.0,
) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str]]:
    """
    Запрашивает живые Text-to-Image модели из Cloudflare Workers AI по API токену.
    Если Account ID в base_url ещё не указан, пытается автоматически получить его через /accounts.
    Если токен имеет права только на запуск Workers AI (401/403 на /ai/models/search),
    выполняет фоллбэк на /tokens/verify и возвращает встроенный список проверенных моделей.

    Возвращает `(entries, resolved_run_base_url, error_message)`.
    """
    import requests
    from utils.config_manager import (
        CLOUDFLARE_VERIFIED_IMAGE_MODELS,
        CLOUD_IMAGE_PROVIDER_METADATA,
        parse_cloudflare_ai_base_url,
        sanitize_api_key_input,
    )

    clean_key = sanitize_api_key_input(api_key)
    if not clean_key:
        return [], None, "Введите API Token Cloudflare Workers AI."

    cf_key_url = str(
        CLOUD_IMAGE_PROVIDER_METADATA.get("cloudflare", {}).get("key_url")
        or "https://dash.cloudflare.com/?to=/:account/ai/workers-ai/api-quick-start"
    )
    headers = {"Authorization": f"Bearer {clean_key}", "Accept": "application/json"}
    acc_id, run_base, acc_base = parse_cloudflare_ai_base_url(base_url)
    resolved_url: Optional[str] = run_base if (acc_id and run_base and run_base != (base_url or "").strip().rstrip("/")) else None

    if not acc_id:
        acc_resp = requests.get("https://api.cloudflare.com/client/v4/accounts", headers=headers, timeout=timeout)
        if acc_resp.status_code in (401, 403):
            return [], None, f"Ошибка авторизации Cloudflare Token (HTTP {acc_resp.status_code})."
        if acc_resp.status_code == 200:
            acc_items = (acc_resp.json() or {}).get("result") or []
            if isinstance(acc_items, list) and acc_items and isinstance(acc_items[0], dict):
                acc_id = str(acc_items[0].get("id") or "").strip()
        if not acc_id:
            return [], None, (
                "Укажите Cloudflare Account ID (32 символа) или вставьте ссылку из браузера Cloudflare."
            )
        acc_base = f"https://api.cloudflare.com/client/v4/accounts/{acc_id}"
        run_base = f"{acc_base}/ai/run"
        resolved_url = run_base

    def _fallback_verified_entries() -> List[Dict[str, Any]]:
        return [
            {
                "model_id": item["model_id"],
                "display_name": item["display_name"],
                "provider_label": "Cloudflare Workers AI",
                "preset": "cloudflare",
                "protocol": "cloudflare_workers_ai",
                "base_url": run_base,
                "key_url": cf_key_url,
                "requires_key": True,
                "is_free": True,
                "tier_note": item["tier_note"],
            }
            for item in CLOUDFLARE_VERIFIED_IMAGE_MODELS
        ]

    search_resp = requests.get(
        f"{acc_base}/ai/models/search?task=Text-to-Image",
        headers=headers,
        timeout=timeout,
    )
    if search_resp.status_code in (400, 401, 403, 404):
        verify_resp = requests.get(f"{acc_base}/tokens/verify", headers=headers, timeout=timeout)
        if verify_resp.status_code in (400, 403, 404):
            verify_resp = requests.get(
                "https://api.cloudflare.com/client/v4/user/tokens/verify",
                headers=headers,
                timeout=timeout,
            )
        if verify_resp.status_code in (401, 403):
            return [], resolved_url, f"Ошибка авторизации Cloudflare Workers AI (HTTP {verify_resp.status_code})."
        if verify_resp.status_code != 200:
            return [], resolved_url, f"Cloudflare Workers AI вернул HTTP {search_resp.status_code}."
        v_payload = verify_resp.json() or {}
        if isinstance(v_payload, dict) and v_payload.get("success") is False:
            errs = v_payload.get("errors") or []
            msg = errs[0].get("message") if (errs and isinstance(errs[0], dict)) else "токен недействителен"
            return [], resolved_url, f"Cloudflare API: {msg}"
        v_res = v_payload.get("result") if isinstance(v_payload, dict) else None
        v_status = str(v_res.get("status") or "").strip().lower() if isinstance(v_res, dict) else ""
        if v_status and v_status != "active":
            return [], resolved_url, f"Cloudflare Token имеет статус '{v_status}' (ожидается active)."
        return _fallback_verified_entries(), resolved_url, None

    if search_resp.status_code != 200:
        return [], resolved_url, f"Cloudflare Workers AI вернул HTTP {search_resp.status_code}."

    payload = search_resp.json() or {}
    if isinstance(payload, dict) and payload.get("success") is False:
        errs = payload.get("errors") or []
        msg = errs[0].get("message") if (errs and isinstance(errs[0], dict)) else "ошибка API"
        return [], resolved_url, f"Cloudflare API: {msg}"

    raw_items = payload.get("result") if isinstance(payload, dict) else []
    entries: List[Dict[str, Any]] = []
    seen: set = set()
    for item in (raw_items or []):
        if not isinstance(item, dict):
            continue
        mid = str(item.get("name") or item.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        props = item.get("properties") or []
        is_deprecated = (
            str(item.get("deprecated") or "").strip().lower() in ("true", "1", "yes")
            or any(
                isinstance(p, dict)
                and str(p.get("property_id") or "").lower() == "deprecated"
                and str(p.get("value") or "").lower() in ("true", "1", "yes")
                for p in props
            )
            or ("deprecated" in str(item.get("tags") or "").lower())
        )
        if is_deprecated:
            continue
        seen.add(mid)
        short_name = mid.split("/", 1)[-1] if "/" in mid else mid
        entries.append({
            "model_id": mid,
            "display_name": f"Cloudflare: {short_name}",
            "provider_label": "Cloudflare Workers AI",
            "preset": "cloudflare",
            "protocol": "cloudflare_workers_ai",
            "base_url": run_base,
            "key_url": cf_key_url,
            "requires_key": True,
            "is_free": True,
            "tier_note": "10 000 Neurons/день бесплатно без карты (Cloudflare Workers AI)",
        })
    priority_order = [m["model_id"] for m in CLOUDFLARE_VERIFIED_IMAGE_MODELS]
    priority_map = {mid: idx for idx, mid in enumerate(priority_order)}
    entries.sort(key=lambda e: (priority_map.get(e["model_id"], 999), e["model_id"]))
    return entries, resolved_url, None


class _CloudImageModelsFetchWorker(QThread):
    """Фоновый QThread(parent=None) для проверки подключения и загрузки облачных image-моделей."""

    finished_sig = pyqtSignal(bool, list, str)

    def __init__(self, base_url: str, api_key: str, timeout: float = 10.0, preset: str = ""):
        super().__init__(parent=None)
        self._base_url = (base_url or "").strip().rstrip("/")
        self._api_key = (api_key or "").strip()
        self._timeout = float(timeout)
        self._preset = (preset or "").strip().lower()
        self.fetched_meta: Dict[str, Dict[str, Any]] = {}
        self.resolved_base_url: Optional[str] = None

    def run(self):
        if self.isInterruptionRequested():
            return
        if not self._base_url or not self._base_url.startswith(("https://", "http://")):
            self.finished_sig.emit(False, [], "Укажите корректный Base URL (http:// или https://).")
            return

        from utils.config_manager import CLOUD_IMAGE_PROVIDER_METADATA
        requires_key = bool(CLOUD_IMAGE_PROVIDER_METADATA.get(self._preset, {}).get("requires_key", True))
        if requires_key and not self._api_key:
            self.finished_sig.emit(False, [], "Введите API-ключ для проверки подключения.")
            return

        import requests
        try:
            # 0. Cloudflare Workers AI: /accounts/<id>/ai/models/search?task=Text-to-Image
            if self._preset == "cloudflare" or "api.cloudflare.com" in self._base_url.lower():
                cf_entries, cf_resolved_url, cf_err = fetch_cloudflare_live_image_models(
                    base_url=self._base_url,
                    api_key=self._api_key,
                    timeout=self._timeout,
                )
                if cf_resolved_url:
                    self.resolved_base_url = cf_resolved_url
                if self.isInterruptionRequested():
                    return
                if cf_err:
                    self.finished_sig.emit(False, [], cf_err)
                    return
                models = []
                for entry in cf_entries:
                    mid = entry["model_id"]
                    models.append(mid)
                    self.fetched_meta[mid] = entry
                msg = (
                    f"Cloudflare Workers AI подключён: найдено Text-to-Image моделей — {len(models)}."
                    if models
                    else "Cloudflare Workers AI подключён, но модели Text-to-Image не найдены — введите Model ID вручную."
                )
                self.finished_sig.emit(True, models, msg)
                return

            # 1. Hugging Face Inference: проверяем токен через whoami-v2 и запрашиваем живой список hf-inference
            if self._preset == "huggingface":
                resp = requests.get(
                    "https://huggingface.co/api/whoami-v2",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    timeout=self._timeout,
                )
                if resp.status_code in (401, 403):
                    self.finished_sig.emit(False, [], f"Ошибка авторизации HF Token (HTTP {resp.status_code}).")
                    return
                if resp.status_code != 200:
                    self.finished_sig.emit(False, [], f"Hugging Face вернул HTTP {resp.status_code}.")
                    return
                hf_live, hf_err = fetch_huggingface_live_image_models(
                    base_url=self._base_url,
                    api_key=self._api_key,
                    timeout=self._timeout,
                )
                if self.isInterruptionRequested():
                    return
                models = []
                for entry in hf_live:
                    mid = entry["model_id"]
                    models.append(mid)
                    self.fetched_meta[mid] = entry
                if models:
                    msg = f"Токен Hugging Face подтверждён: найдено живых моделей hf-inference — {len(models)}."
                elif hf_err:
                    msg = f"Токен Hugging Face подтверждён, но не удалось загрузить каталог ({hf_err}). Введите Model ID вручную."
                else:
                    msg = "Токен Hugging Face подтверждён, но активных text-to-image моделей на hf-inference не найдено."
                self.finished_sig.emit(True, models, msg)
                return

            # 2. Google Gemini AI Studio: /v1beta/models + фильтр -image / nano-banana / imagen
            if self._preset == "gemini" or "generativelanguage.googleapis.com" in self._base_url.lower():
                url_g = (
                    f"{self._base_url}/models"
                    if self._base_url.endswith("/v1beta")
                    else "https://generativelanguage.googleapis.com/v1beta/models"
                )
                resp = requests.get(
                    url_g,
                    headers={"x-goog-api-key": self._api_key, "Accept": "application/json"},
                    timeout=self._timeout,
                )
                if resp.status_code in (401, 403):
                    self.finished_sig.emit(False, [], f"Ошибка авторизации (HTTP {resp.status_code}): проверьте ключ Google AI Studio.")
                    return
                if resp.status_code != 200:
                    self.finished_sig.emit(False, [], f"Сервер Google вернул HTTP {resp.status_code}.")
                    return
                models = []
                for item in (resp.json().get("models") or []):
                    if not isinstance(item, dict):
                        continue
                    raw_n = str(item.get("name") or "").strip()
                    mid = raw_n[7:] if raw_n.startswith("models/") else raw_n
                    low = mid.lower()
                    if not mid or not any(tok in low for tok in ("-image", "nano-banana", "imagen")):
                        continue
                    if mid not in models:
                        models.append(mid)
                        self.fetched_meta[mid] = {
                            "display_name": str(item.get("displayName") or mid).strip(),
                            "preset": "gemini",
                            "protocol": "gemini_native",
                            "base_url": self._base_url,
                        }
                msg = (
                    f"Подключение успешно: найдено image-моделей — {len(models)}."
                    if models
                    else "Подключение успешно, но image-модели не найдены — введите Model ID вручную."
                )
                self.finished_sig.emit(True, models, msg)
                return

            # 3. OpenRouter / Pollinations / Together / OpenAI / Custom -> GET /models
            headers = {"Accept": "application/json"}
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            resp = requests.get(f"{self._base_url}/models", headers=headers, timeout=self._timeout)
            if resp.status_code in (401, 403):
                self.finished_sig.emit(False, [], f"Ошибка авторизации (HTTP {resp.status_code}): проверьте API-ключ.")
                return
            if resp.status_code == 429:
                self.finished_sig.emit(False, [], "Превышен лимит запросов (HTTP 429). Повторите позже.")
                return
            if resp.status_code != 200:
                self.finished_sig.emit(False, [], f"Сервер вернул HTTP {resp.status_code}. Укажите Model ID вручную.")
                return

            payload = resp.json()
            if self._preset == "openrouter" or "openrouter.ai" in self._base_url.lower():
                or_imgs = parse_openrouter_image_models(payload, only_free=False)
                models = []
                for entry in or_imgs:
                    mid = entry["model_id"]
                    models.append(mid)
                    self.fetched_meta[mid] = entry
                self.finished_sig.emit(
                    True,
                    models,
                    f"Подключение успешно: найдено image-моделей OpenRouter — {len(models)}."
                    if models else "Подключение успешно, но image-модели не найдены.",
                )
                return

            raw_list = payload.get("data", payload if isinstance(payload, list) else []) if isinstance(payload, (dict, list)) else []
            all_ids = []
            img_ids = []
            for item in raw_list:
                if isinstance(item, str):
                    mid = item.strip()
                    item_dict = {"id": mid}
                elif isinstance(item, dict) and item.get("id"):
                    mid = str(item["id"]).strip()
                    item_dict = item
                else:
                    continue
                if not mid or mid in all_ids:
                    continue
                all_ids.append(mid)
                mtype = str(item_dict.get("type") or "").lower()
                low = mid.lower()
                is_img = (
                    mtype == "image"
                    or any(k in low for k in ("flux", "image", "dall-e", "sdxl", "stable-diffusion", "seedream", "kolors", "recraft", "ideogram", "turbo", "kontext"))
                )
                if is_img:
                    img_ids.append(mid)
                self.fetched_meta[mid] = {
                    "display_name": str(item_dict.get("display_name") or item_dict.get("name") or mid).strip() or mid,
                    "preset": self._preset,
                    "protocol": str(CLOUD_IMAGE_PROVIDER_METADATA.get(self._preset, {}).get("protocol") or "openai_images"),
                    "base_url": self._base_url,
                }
            models = img_ids if img_ids else all_ids
            msg = (
                f"Подключение успешно: загружено моделей — {len(models)}."
                if models else "Подключение успешно, но список /models пуст. Введите Model ID вручную."
            )
            self.finished_sig.emit(True, models, msg)
        except requests.exceptions.Timeout:
            self.finished_sig.emit(False, [], "Таймаут подключения к облачному Image API (10 с).")
        except requests.exceptions.ConnectionError:
            self.finished_sig.emit(False, [], "Не удалось подключиться к указанному Base URL.")
        except Exception as exc:
            msg = str(exc)
            try:
                from services.bug_report_service import sanitize_text
                msg = sanitize_text(msg)
            except Exception:
                pass
            self.finished_sig.emit(False, [], f"Ошибка проверки подключения: {msg[:180]}")


class FreeCloudModelsWorker(QThread):
    """Фоновый QThread(parent=None) для поиска бесплатных моделей OpenRouter и других free-tier API."""

    finished_sig = pyqtSignal(bool, list, str)

    def __init__(
        self,
        preset: str = "openrouter",
        base_url: str = "",
        api_key: str = "",
        timeout: float = 10.0,
        extra_providers: Optional[list] = None,
    ):
        super().__init__(parent=None)
        self._preset = (preset or "openrouter").strip().lower()
        self._base_url = (base_url or "").strip().rstrip("/")
        self._api_key = (api_key or "").strip()
        self._timeout = float(timeout)
        self._extra_providers = list(extra_providers or [])

    def run(self):
        if self.isInterruptionRequested():
            return

        import requests
        from utils.config_manager import (
            CLOUD_PROVIDER_METADATA,
            infer_cloud_model_context,
            is_likely_chat_cloud_model,
        )

        collected = []
        seen_keys = set()
        notes = []
        openrouter_ok = False

        def _append_entry(entry: dict):
            key = (str(entry.get("preset") or "").lower(), str(entry.get("model_id") or "").strip())
            if key[1] and key not in seen_keys:
                seen_keys.add(key)
                collected.append(dict(entry))

        # 1. Публичный каталог OpenRouter (работает без ключа и с ключом)
        try:
            or_headers = {"Accept": "application/json"}
            if self._preset == "openrouter" and self._api_key:
                or_headers["Authorization"] = f"Bearer {self._api_key}"
            resp = requests.get(
                "https://openrouter.ai/api/v1/models",
                headers=or_headers,
                timeout=self._timeout,
            )
            if self.isInterruptionRequested():
                return
            if resp.status_code == 200:
                or_models = parse_openrouter_free_models(resp.json())
                for entry in or_models:
                    _append_entry(entry)
                openrouter_ok = True
                notes.append(f"OpenRouter: {len(or_models)}")
            else:
                notes.append(f"OpenRouter HTTP {resp.status_code}")
        except Exception:
            notes.append("OpenRouter недоступен")

        if self.isInterruptionRequested():
            return

        curated_by_id = {m["model_id"]: m for m in CURATED_FREE_CLOUD_MODELS}

        # 2. Доп. опрос активного и сохранённых free-tier провайдеров, где уже есть ключ
        probe_list = []
        seen_probes = set()
        for p_id, p_url, p_key in [(self._preset, self._base_url, self._api_key)] + list(self._extra_providers):
            pid_c = str(p_id or "").strip().lower()
            purl_c = str(p_url or "").strip().rstrip("/")
            pkey_c = str(p_key or "").strip()
            if (
                pid_c in ("groq", "gemini", "mistral", "cerebras", "huggingface", "custom")
                and purl_c
                and pkey_c
                and (pid_c, purl_c) not in seen_probes
            ):
                seen_probes.add((pid_c, purl_c))
                probe_list.append((pid_c, purl_c, pkey_c))

        for pid_c, purl_c, pkey_c in probe_list:
            if self.isInterruptionRequested():
                return
            try:
                prov_resp = requests.get(
                    f"{purl_c}/models",
                    headers={"Authorization": f"Bearer {pkey_c}", "Accept": "application/json"},
                    timeout=self._timeout,
                )
                if self.isInterruptionRequested():
                    return
                if prov_resp.status_code == 200:
                    pdata = prov_resp.json()
                    raw_items = pdata.get("data", []) if isinstance(pdata, dict) else []
                    added_prov = 0
                    p_meta = CLOUD_PROVIDER_METADATA.get(pid_c, {})
                    for item in raw_items:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        raw_id = str(item["id"]).strip()
                        clean_id = raw_id[7:] if raw_id.startswith("models/") else raw_id
                        if not is_likely_chat_cloud_model(clean_id):
                            continue
                        cur_meta = curated_by_id.get(clean_id) or curated_by_id.get(raw_id)
                        disp = (
                            str(item.get("displayName") or item.get("display_name") or item.get("name") or "").strip()
                            or (cur_meta["display_name"] if cur_meta else clean_id)
                        )
                        try:
                            ctx_val = int(
                                item.get("context_window")
                                or item.get("inputTokenLimit")
                                or item.get("context_length")
                                or (cur_meta["context_length"] if cur_meta else 0)
                                or infer_cloud_model_context(clean_id, fallback=65536)
                            )
                        except (ValueError, TypeError):
                            ctx_val = infer_cloud_model_context(clean_id, fallback=65536)
                        prov_lbl = (
                            cur_meta["provider_label"]
                            if cur_meta
                            else str(p_meta.get("label") or pid_c.upper())
                        )
                        _append_entry({
                            "model_id": clean_id,
                            "display_name": disp,
                            "context_length": max(4096, ctx_val),
                            "provider_label": prov_lbl,
                            "preset": pid_c,
                            "base_url": purl_c,
                            "key_url": str(p_meta.get("key_url") or ""),
                            "requires_key": bool(p_meta.get("requires_key", True)),
                            "is_free": True,
                        })
                        added_prov += 1
                    notes.append(f"{pid_c}: {added_prov}")
            except Exception:
                pass

        # 3. Курируемый справочник бесплатных эндпоинтов (Gemini AI Studio, Groq, Cerebras, HF, Mistral)
        for cur in CURATED_FREE_CLOUD_MODELS:
            _append_entry(cur)

        summary = f"Найдено бесплатных моделей: {len(collected)} ({', '.join(notes)})" if notes else f"Бесплатных моделей: {len(collected)}"
        self.finished_sig.emit(openrouter_ok or bool(collected), collected, summary)


class _CloudModelsFetchWorker(QThread):
    """Фоновый QThread(parent=None) для проверки подключения и загрузки списка моделей /models."""

    finished_sig = pyqtSignal(bool, list, str)

    def __init__(self, base_url: str, api_key: str, timeout: float = 10.0, preset: str = ""):
        super().__init__(parent=None)
        self._base_url = (base_url or "").strip().rstrip("/")
        self._api_key = (api_key or "").strip()
        self._timeout = float(timeout)
        self._preset = (preset or "").strip().lower()
        self.fetched_meta: Dict[str, Dict[str, Any]] = {}

    def run(self):
        if self.isInterruptionRequested():
            return
        from utils.config_manager import fetch_cloud_models_from_endpoint

        ok, models, fetched_meta, msg = fetch_cloud_models_from_endpoint(
            base_url=self._base_url,
            api_key=self._api_key,
            preset=self._preset,
            timeout=self._timeout,
        )
        if self.isInterruptionRequested():
            return
        self.fetched_meta.update(fetched_meta)
        self.finished_sig.emit(ok, models, msg)


class FontZoomCard(SettingCard):
    """
    Полноценная карточка настройки масштаба шрифта чата.
    Наследуется от SettingCard для идеального визуального единообразия с остальными карточками.
    """

    def __init__(self, parent=None):
        super().__init__(
            icon=FIF.ZOOM if hasattr(FIF, "ZOOM") else FIF.FONT,
            title="Масштаб шрифта чата",
            content="Быстрое масштабирование текста сообщений (Ctrl +, Ctrl -, Ctrl 0)",
            parent=parent,
        )
        self.btn_zoom_out = PushButton("Мельче (Ctrl -)", self)
        self.btn_zoom_out.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        self.btn_zoom_reset = PushButton("Сброс (13 pt)", self)
        self.btn_zoom_reset.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        self.btn_zoom_in = PushButton("Крупнее (Ctrl +)", self)
        self.btn_zoom_in.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        self.hBoxLayout.addWidget(self.btn_zoom_out)
        self.hBoxLayout.addSpacing(6)
        self.hBoxLayout.addWidget(self.btn_zoom_reset)
        self.hBoxLayout.addSpacing(6)
        self.hBoxLayout.addWidget(self.btn_zoom_in)
        self.hBoxLayout.addSpacing(16)


def _sync_wrapping_setting_card_height(card: SettingCard) -> None:
    """Пересчитывает высоту SettingCard с переносом текста, чтобы ExpandLayout не обрезал строки."""
    if getattr(card, "_syncing_card_height", False):
        return
    card._syncing_card_height = True
    try:
        card_w = card.width()
        if card_w <= 0:
            return
        margins = card.hBoxLayout.contentsMargins()
        icon_w = card.iconLabel.width() if card.iconLabel.width() > 0 else 16
        base_non_right = margins.left() + margins.right() + icon_w + 16 + 16

        right_w = 0
        right_h = 0
        right_widget = getattr(card, "_wrapping_right_widget", None)
        rw_state = None
        if right_widget is not None and not right_widget.isHidden():
            cfg_min_rw = int(getattr(card, "_wrapping_min_right_width", 210) or 0)
            cfg_max_rw = int(getattr(card, "_wrapping_max_right_width", 350) or 350)
            # Оставляем текстовой колонке минимум ~260px при широком окне и пропорционально при узком
            budget_rw = max(cfg_min_rw, card_w - base_non_right - 16 - 240)
            allowed_max_rw = min(cfg_max_rw, budget_rw) if cfg_max_rw > 0 else budget_rw
            if right_widget.maximumWidth() != allowed_max_rw:
                right_widget.setMaximumWidth(allowed_max_rw)
            hint = right_widget.sizeHint()
            rw = max(right_widget.minimumWidth(), min(allowed_max_rw, hint.width()))
            right_w = rw + 16
            right_h = max(hint.height(), right_widget.height())
            rw_state = (allowed_max_rw, right_w, right_h)
        elif hasattr(card, "switchButton"):
            sw = card.switchButton
            sh = sw.sizeHint()
            right_w = max(sh.width(), sw.width()) + 16
            right_h = max(sh.height(), sw.height())
            rw_state = ("sw", right_w, right_h)

        has_title = bool(card.titleLabel.text())
        has_content = bool(card.contentLabel.text()) and not card.contentLabel.isHidden()
        state_key = (
            card_w,
            card.titleLabel.text() if has_title else "",
            card.contentLabel.text() if has_content else "",
            has_content,
            rw_state,
            card.titleLabel.font().pointSizeF(),
            card.contentLabel.font().pointSizeF(),
            (margins.left(), margins.top(), margins.right(), margins.bottom()),
        )
        last_needed_h = getattr(card, "_last_wrap_needed_h", None)
        if (
            getattr(card, "_last_wrap_sync_key", None) == state_key
            and last_needed_h is not None
            and card.minimumHeight() == last_needed_h
            and card.height() == last_needed_h
        ):
            return

        avail_text_w = max(140, card_w - base_non_right - right_w)

        prev_t_min, prev_t_max = card.titleLabel.minimumHeight(), card.titleLabel.maximumHeight()
        prev_c_min, prev_c_max = card.contentLabel.minimumHeight(), card.contentLabel.maximumHeight()
        old_th = prev_t_min if (has_title and prev_t_min == prev_t_max) else None
        old_ch = prev_c_min if (has_content and prev_c_min == prev_c_max) else None

        # Сбрасываем ограничения высоты перед замером, чтобы узкий размер не защёлкивался
        if prev_t_min != 0 or prev_t_max != 16777215:
            card.titleLabel.setMinimumHeight(0)
            card.titleLabel.setMaximumHeight(16777215)
        if prev_c_min != 0 or prev_c_max != 16777215:
            card.contentLabel.setMinimumHeight(0)
            card.contentLabel.setMaximumHeight(16777215)

        th = card.titleLabel.heightForWidth(avail_text_w) if has_title else 0
        ch = card.contentLabel.heightForWidth(avail_text_w) if has_content else 0
        v_spacing = card.vBoxLayout.spacing() if (th > 0 and ch > 0) else 0
        text_h = th + v_spacing + ch
        base_min = 70 if has_content else 50
        needed_h = max(base_min, max(text_h, right_h) + margins.top() + margins.bottom() + 6)

        changed = False
        if has_title:
            if card.titleLabel.minimumHeight() != th or card.titleLabel.maximumHeight() != th:
                card.titleLabel.setFixedHeight(th)
            if old_th != th:
                changed = True
        if has_content:
            if card.contentLabel.minimumHeight() != ch or card.contentLabel.maximumHeight() != ch:
                card.contentLabel.setFixedHeight(ch)
            if old_ch != ch:
                changed = True

        if card.minimumHeight() != needed_h:
            card.setMinimumHeight(needed_h)
            changed = True
        if card.maximumHeight() != 16777215:
            card.setMaximumHeight(16777215)
            changed = True
        if card.height() != needed_h:
            card.resize(card_w, needed_h)
            changed = True

        card._last_wrap_sync_key = state_key
        card._last_wrap_needed_h = needed_h

        if changed:
            card.vBoxLayout.invalidate()
            card.hBoxLayout.invalidate()
            card.hBoxLayout.activate()
            card.updateGeometry()

            group = card.parentWidget()
            if group is not None and hasattr(group, "cardLayout"):
                group.cardLayout.invalidate()
                group.adjustSize()
                group.updateGeometry()
                p = group.parentWidget()
                while p is not None:
                    if isinstance(p, _AutoHeightStackedWidget):
                        p.sync_active_height()
                        break
                    p = p.parentWidget()
    finally:
        card._syncing_card_height = False


class _WrappingCardResizeFilter(QObject):
    """Отслеживает изменение ширины и показ карточки настроек, обновляя её высоту."""

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype == QEvent.Type.Resize:
            if event.size().width() != event.oldSize().width() or not getattr(obj, "_wrapping_synced_once", False):
                obj._wrapping_synced_once = True
                _sync_wrapping_setting_card_height(obj)
        elif etype == QEvent.Type.Show:
            _sync_wrapping_setting_card_height(obj)
            if not getattr(obj, "_wrapping_show_deferred", False):
                obj._wrapping_show_deferred = True
                ref = weakref.ref(obj)

                def _deferred():
                    c = ref()
                    if c is not None:
                        try:
                            c._wrapping_show_deferred = False
                            _sync_wrapping_setting_card_height(c)
                        except RuntimeError:
                            pass

                QTimer.singleShot(0, _deferred)
        return super().eventFilter(obj, event)


class _AutoHeightStackedWidget(QStackedWidget):
    """QStackedWidget, подстраивающий высоту строго под текущую активную вкладку."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.currentChanged.connect(lambda _idx: self.sync_active_height())

    def sync_active_height(self) -> None:
        cur = self.currentWidget()
        if cur is None:
            return
        w = self.width()
        if w > 0 and cur.hasHeightForWidth():
            h = cur.heightForWidth(w)
        else:
            h = cur.sizeHint().height()
        h = max(0, int(h))
        if self.maximumHeight() == h and self.minimumHeight() == h and self.height() == h:
            return
        if self.maximumHeight() != h:
            self.setMaximumHeight(h)
        if self.minimumHeight() != h:
            self.setMinimumHeight(h)
        self.updateGeometry()
        p = self.parentWidget()
        while p is not None:
            if p.layout() is not None:
                p.layout().invalidate()
            p.updateGeometry()
            if isinstance(p, SingleDirectionScrollArea):
                break
            p = p.parentWidget()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.sync_active_height()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_active_height()

    def sizeHint(self) -> QSize:
        cur = self.currentWidget()
        return cur.sizeHint() if cur is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        cur = self.currentWidget()
        return cur.minimumSizeHint() if cur is not None else super().minimumSizeHint()

    def hasHeightForWidth(self) -> bool:
        cur = self.currentWidget()
        return cur.hasHeightForWidth() if cur is not None else super().hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        cur = self.currentWidget()
        if cur is not None and cur.hasHeightForWidth():
            return cur.heightForWidth(width)
        return self.sizeHint().height()


class SettingsDialog(FramelessDialog):
    """
    Современное окно параметров и настроек NeonRoute в стиле Fluent Design.
    """

    ROUTE_SYSTEM = "system"
    ROUTE_APPEARANCE = "appearance"
    ROUTE_DIALOGS = "dialogs"
    ROUTE_HELP = "help"
    ROUTE_CLOUD = "cloud"
    ROUTE_CLOUD_IMAGE = "cloud_image"

    def __init__(self, parent: Optional[QWidget] = None):
        # Изолируем owner HWND от MainWindow (как в ImagePreviewDialog), чтобы
        # FramelessDialog не ломал DWM-композицию главного окна при сворачивании.
        super().__init__(parent=None)
        self.window = parent
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowTitle("Параметры и настройки")
        self.resize(1060, 680)
        self.setMinimumSize(780, 520)

        # 1. Custom Fluent TitleBar (кнопка закрытия [X] в правом верхнем углу)
        title_bar = FluentTitleBar(self)
        self.setTitleBar(title_bar)
        self.titleBar.setFixedHeight(46)
        # Для модального диалога скрываем свертывание и развертывание, оставляем только [X] справа
        if hasattr(self.titleBar, "minBtn") and self.titleBar.minBtn:
            self.titleBar.minBtn.hide()
        if hasattr(self.titleBar, "maxBtn") and self.titleBar.maxBtn:
            self.titleBar.maxBtn.hide()
        if hasattr(self.titleBar, "closeBtn") and self.titleBar.closeBtn:
            self.titleBar.closeBtn.setVisible(True)
            try:
                self.titleBar.closeBtn.clicked.disconnect()
            except Exception:
                pass
            self.titleBar.closeBtn.clicked.connect(self.reject)

        # 2. Мягкая и гармоничная эстетика Fluent Soft Slate / Dark Mica с адаптивной палитрой
        self.setObjectName("SettingsDialog")
        self._current_palette: Dict[str, str] = {}
        self.update_adaptive_palette()

        self._setup_ui()

    def update_adaptive_palette(self):
        """
        Адаптирует цветовую палитру окна, карточек и кнопок под активные обои главного окна.
        """
        pixmap = getattr(self.window, "background_pixmap", None)
        if not pixmap and hasattr(self.window, "_bg_render_cache"):
            pixmap = getattr(self.window, "_bg_render_cache", None)

        palette = extract_adaptive_palette(pixmap)
        self._current_palette = palette

        self.setStyleSheet(f"""
            SettingsDialog#SettingsDialog {{
                background-color: {palette['bg']};
                border: 1px solid {palette['border']};
                border-radius: 14px;
            }}
            FluentTitleBar {{
                background-color: {palette['bg']};
                border-top-left-radius: 14px;
                border-top-right-radius: 14px;
            }}
            FluentTitleBar QLabel {{
                color: #F8FAFC;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-weight: 600;
                font-size: 13px;
            }}
            QWidget#SettingsBodyWidget {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            NavigationInterface, NavigationPanel {{
                background-color: {palette['nav']};
                border: none;
                border-right: 1px solid {palette['border']};
                border-bottom-left-radius: 14px;
            }}
            #SettingsDialog QWidget {{
                background-color: transparent;
                color: #E2E8F0;
            }}
            #SettingsDialog QScrollArea,
            #SettingsDialog SingleDirectionScrollArea,
            #SettingsDialog QStackedWidget {{
                background-color: transparent;
                border: none;
            }}
            SettingCardGroup {{
                background-color: transparent;
            }}
            SettingCardGroup > QLabel {{
                color: {palette['group_title']};
                font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
                font-size: 14px;
                font-weight: 600;
                margin-top: 6px;
                margin-bottom: 6px;
            }}
            SettingCard, PushSettingCard, SwitchSettingCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            SettingCard:hover, PushSettingCard:hover, SwitchSettingCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            SettingCard QLabel#titleLabel, PushSettingCard QLabel#titleLabel, SwitchSettingCard QLabel#titleLabel {{
                color: {palette['text_primary']};
                font-weight: 600;
                font-size: 13px;
            }}
            SettingCard QLabel#contentLabel, PushSettingCard QLabel#contentLabel, SwitchSettingCard QLabel#contentLabel {{
                color: {palette['text_secondary']};
                font-size: 12px;
            }}
            SettingCard QPushButton, PushSettingCard QPushButton, PushButton, PrimaryPushButton {{
                background-color: {palette['btn']};
                border: 1px solid {palette['btn_border']};
                border-radius: 6px;
                color: #F8FAFC;
                font-weight: 500;
                font-size: 12px;
                padding: 4px 14px;
            }}
            SettingCard QPushButton:hover, PushSettingCard QPushButton:hover, PushButton:hover, PrimaryPushButton:hover {{
                background-color: {palette['btn_hover']};
                border-color: {palette['btn_hover']};
                color: {palette['btn_hover_text']};
                font-weight: 600;
            }}
            SettingCard QPushButton:pressed, PushSettingCard QPushButton:pressed, PushButton:pressed, PrimaryPushButton:pressed {{
                background-color: {palette['card_hover']};
                border-color: {palette['border']};
                color: #F8FAFC;
            }}
            #SettingsDialog LineEdit,
            #SettingsDialog PasswordLineEdit,
            #SettingsDialog SearchLineEdit,
            #SettingsDialog ComboBox,
            #SettingsDialog EditableComboBox {{
                background-color: {palette['bg']};
                color: {palette['text_primary']};
                border: 1px solid {palette['card_border']};
                border-radius: 6px;
                padding: 4px 10px;
                min-height: 28px;
                font-size: 12px;
            }}
            #SettingsDialog LineEdit:focus,
            #SettingsDialog PasswordLineEdit:focus,
            #SettingsDialog SearchLineEdit:focus,
            #SettingsDialog ComboBox:focus,
            #SettingsDialog EditableComboBox:focus {{
                border-color: {palette['accent']};
            }}
            #SettingsDialog QFrame.FreeModelCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            #SettingsDialog QFrame.FreeModelCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            NavigationToolButton {{
                background-color: transparent;
                border: none;
                border-radius: 5px;
            }}
            NavigationToolButton:hover {{
                background-color: {palette['card_hover']};
            }}
        """)

    def _setup_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Контейнер содержимого под шапкой FluentTitleBar
        body_widget = QWidget(self)
        body_widget.setObjectName("SettingsBodyWidget")
        body_layout = QHBoxLayout(body_widget)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        # --- 1. Левая панель навигации (NavigationInterface со складной анимацией) ---
        self.nav_panel = NavigationInterface(
            body_widget,
            showMenuButton=True,
            showReturnButton=False,
            collapsible=True
        )
        self.nav_panel.setExpandWidth(268)
        self.nav_panel.setMinimumExpandWidth(500)
        self.nav_panel.panel.expand(useAni=False)
        body_layout.addWidget(self.nav_panel)

        # --- 2. Правая рабочая область (QStackedWidget со скроллами) ---
        self.stacked_widget = QStackedWidget(body_widget)
        body_layout.addWidget(self.stacked_widget, 1)

        root_layout.addWidget(self.titleBar)
        root_layout.addWidget(body_widget, 1)

        # Построение 6 разделов
        self._build_system_page()
        self._build_appearance_page()
        self._build_dialogs_page()
        self._build_help_page()
        self._build_cloud_page()
        self._build_cloud_image_page()

        # Регистрация элементов навигации
        self.nav_panel.addItem(
            routeKey=self.ROUTE_SYSTEM,
            icon=FIF.SETTING,
            text="Система",
            onClick=lambda: self.switch_to_page(0)
        )
        self.nav_panel.addItem(
            routeKey=self.ROUTE_APPEARANCE,
            icon=FIF.BRUSH,
            text="Оформление",
            onClick=lambda: self.switch_to_page(1)
        )
        self.nav_panel.addItem(
            routeKey=self.ROUTE_DIALOGS,
            icon=FIF.CHAT,
            text="Диалоги",
            onClick=lambda: self.switch_to_page(2)
        )
        self.nav_panel.addItem(
            routeKey=self.ROUTE_CLOUD,
            icon=FIF.CLOUD if hasattr(FIF, "CLOUD") else FIF.GLOBE,
            text="Настройка облачных моделей",
            onClick=lambda: self.switch_to_page(4)
        )
        self.nav_panel.addItem(
            routeKey=self.ROUTE_CLOUD_IMAGE,
            icon=FIF.PHOTO,
            text="Облачные модели изображения",
            onClick=lambda: self.switch_to_page(5)
        )
        self.nav_panel.addItem(
            routeKey=self.ROUTE_HELP,
            icon=FIF.HELP,
            text="Справка",
            onClick=lambda: self.switch_to_page(3)
        )
        nav_cloud_img_item = self.nav_panel.panel.items.get(self.ROUTE_CLOUD_IMAGE)
        if nav_cloud_img_item is not None and hasattr(nav_cloud_img_item, "widget"):
            nav_cloud_img_item.widget.setToolTip("Облачные модели генерации изображения")

        # Выбираем первую категорию по умолчанию
        self.switch_to_page(0)

    def switch_to_page(self, index: int):
        """Переключает стек страниц и активный пункт навигации."""
        if 0 <= index < self.stacked_widget.count():
            self.stacked_widget.setCurrentIndex(index)
            keys = [
                self.ROUTE_SYSTEM,
                self.ROUTE_APPEARANCE,
                self.ROUTE_DIALOGS,
                self.ROUTE_HELP,
                self.ROUTE_CLOUD,
                self.ROUTE_CLOUD_IMAGE,
            ]
            if index < len(keys):
                self.nav_panel.setCurrentItem(keys[index])
            if (
                index == 4
                and not getattr(self, "_cloud_tab_auto_fetched", False)
                and not os.environ.get("PYTEST_CURRENT_TEST")
            ):
                self._cloud_tab_auto_fetched = True
                if hasattr(self, "_resolve_effective_cloud_key") and self._resolve_effective_cloud_key():
                    QTimer.singleShot(120, lambda: self._on_cloud_test_clicked(auto=True))
            elif (
                index == 5
                and not getattr(self, "_cloud_img_tab_auto_fetched", False)
                and not os.environ.get("PYTEST_CURRENT_TEST")
            ):
                self._cloud_img_tab_auto_fetched = True
                if hasattr(self, "_resolve_effective_cloud_image_key") and self._resolve_effective_cloud_image_key():
                    QTimer.singleShot(120, lambda: self._on_cloud_image_test_clicked(auto=True))

    def showEvent(self, event):
        super().showEvent(event)
        # Гарантируем видимость кнопки закрытия в правом верхнем углу
        if hasattr(self, "titleBar") and self.titleBar:
            if hasattr(self.titleBar, "minBtn") and self.titleBar.minBtn:
                self.titleBar.minBtn.hide()
            if hasattr(self.titleBar, "maxBtn") and self.titleBar.maxBtn:
                self.titleBar.maxBtn.hide()
            if hasattr(self.titleBar, "closeBtn") and self.titleBar.closeBtn:
                self.titleBar.closeBtn.setVisible(True)

        # Актуализируем адаптивную палитру при показе
        self.update_adaptive_palette()

        if not getattr(self, "_shown_once", False):
            self._shown_once = True
            ref_win = self.window
            if ref_win is not None:
                try:
                    parent_geom = ref_win.geometry()
                    x = parent_geom.x() + (parent_geom.width() - self.width()) // 2
                    y = parent_geom.y() + (parent_geom.height() - self.height()) // 2
                    self.move(max(20, x), max(20, y))
                except Exception:
                    pass
            else:
                from PyQt6.QtWidgets import QApplication
                screen = self.screen() or QApplication.primaryScreen()
                if screen:
                    avail = screen.availableGeometry()
                    geo = self.frameGeometry()
                    geo.moveCenter(avail.center())
                    self.move(geo.topLeft())

    def _stop_cloud_worker(self):
        for t_attr in ("_cloud_key_debounce_timer", "_cloud_img_key_debounce_timer"):
            deb_timer = getattr(self, t_attr, None)
            if deb_timer is not None:
                try:
                    deb_timer.stop()
                except RuntimeError:
                    pass
        for attr in (
            "_cloud_fetch_worker",
            "_free_models_worker",
            "_cloud_image_fetch_worker",
            "_free_image_models_worker",
        ):
            worker = getattr(self, attr, None)
            if worker is not None:
                try:
                    if worker.isRunning():
                        worker.requestInterruption()
                        worker.quit()
                        worker.wait(1500)
                except RuntimeError:
                    pass
                setattr(self, attr, None)
        web_search_panel = getattr(self, "_web_search_panel", None)
        if web_search_panel is not None:
            try:
                web_search_panel.shutdown()
            except Exception:
                pass

    def reject(self):
        self._stop_cloud_worker()
        from PyQt6.QtWidgets import QApplication
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        super().reject()

    def accept(self):
        self._stop_cloud_worker()
        from PyQt6.QtWidgets import QApplication
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        super().accept()

    def closeEvent(self, event):
        self._stop_cloud_worker()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
        else:
            super().keyPressEvent(event)

    # =========================================================================
    # Страница 1: Система (Модели, ядро и базы знаний)
    # =========================================================================
    def _build_system_page(self):
        from ui.components.web_search_panel import WebSearchPanel

        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(16)

        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)
        hdr_icon = IconWidget(FIF.SETTING, container)
        hdr_icon.setFixedSize(22, 22)
        hdr_row.addWidget(hdr_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr = SubtitleLabel("Параметры системы и моделей", container)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        hdr_row.addWidget(hdr, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr_row.addStretch(1)
        layout.addLayout(hdr_row)

        desc = CaptionLabel("Управление моделями инференса, профилями пользователей, базой знаний и скиллами", container)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 4px;")
        layout.addWidget(desc)

        # Группа 1: Нейросетевые модели и инференс
        group_models = SettingCardGroup("Нейросетевые модели и инференс", container)

        self.card_engineer_settings = PushSettingCard(
            text="Выбрать",
            icon=FIF.DEVELOPER_TOOLS,
            title="Выбор моделей по режимам...",
            content="Настройка постоянных LLM моделей для Ассистента, РП и Инженера",
            parent=group_models
        )
        self.card_engineer_settings.clicked.connect(
            lambda: self.window._open_mode_model_settings_dialog() if hasattr(self.window, "_open_mode_model_settings_dialog") else None
        )
        group_models.addSettingCard(self.card_engineer_settings)

        self.card_llm_engine = PushSettingCard(
            text="Настроить",
            icon=FIF.SETTING,
            title="Настройки движка LLM...",
            content="Параметры квантования KV-кэша (Q8/Q4/FP16) и Flash Attention",
            parent=group_models
        )
        self.card_llm_engine.clicked.connect(
            lambda: self.window._open_llm_engine_settings_dialog() if hasattr(self.window, "_open_llm_engine_settings_dialog") else None
        )
        group_models.addSettingCard(self.card_llm_engine)

        self.card_cloud_models = PushSettingCard(
            text="Настроить",
            icon=FIF.CLOUD if hasattr(FIF, "CLOUD") else FIF.GLOBE,
            title="Настройка облачных моделей",
            content="Подключение OpenRouter, OpenAI, DeepSeek, Groq и других OpenAI-compatible API",
            parent=group_models
        )
        self.card_cloud_models.clicked.connect(lambda: self.switch_to_page(4))
        group_models.addSettingCard(self.card_cloud_models)

        self.card_cloud_image_models = PushSettingCard(
            text="Настроить",
            icon=FIF.PHOTO,
            title="Облачные модели генерации изображения",
            content="Генерация картинок по API (Google Nano Banana, OpenRouter, FLUX) вместо SD Forge",
            parent=group_models
        )
        self.card_cloud_image_models.clicked.connect(lambda: self.switch_to_page(5))
        group_models.addSettingCard(self.card_cloud_image_models)

        self.card_forge_settings = PushSettingCard(
            text="Настроить",
            icon=FIF.PHOTO,
            title="SD Forge...",
            content="Путь установки Forge, лаунчер, FP8-квантование SDXL и совместимость",
            parent=group_models
        )
        self.card_forge_settings.clicked.connect(
            lambda: self.window._open_forge_settings_dialog() if hasattr(self.window, "_open_forge_settings_dialog") else None
        )
        group_models.addSettingCard(self.card_forge_settings)

        self.card_models_manager = PushSettingCard(
            text="Управление",
            icon=FIF.PALETTE,
            title="Модели генерации...",
            content="Настройка чекпоинтов SD Forge, Civitai AutoFill и параметров пайплайна",
            parent=group_models
        )
        self.card_models_manager.clicked.connect(
            lambda: self.window._open_models_manager_dialog() if hasattr(self.window, "_open_models_manager_dialog") else None
        )
        group_models.addSettingCard(self.card_models_manager)

        layout.addWidget(group_models)

        # Группа 2: Базы знаний и персонализация
        group_knowledge = SettingCardGroup("Базы знаний и персонализация", container)

        self.card_asst_settings = PushSettingCard(
            text="Настроить",
            icon=FIF.ROBOT,
            title="Настройки Эларии...",
            content="Параметры профиля пользователя, персоны и поведения ассистента",
            parent=group_knowledge
        )
        self.card_asst_settings.clicked.connect(
            lambda: self.window._open_user_settings_dialog(0) if hasattr(self.window, "_open_user_settings_dialog") else None
        )
        group_knowledge.addSettingCard(self.card_asst_settings)

        self.card_knowledge = PushSettingCard(
            text="Открыть",
            icon=SafeFIF.BOOK_SHELF,
            title="Знания Эларии...",
            content="Управление документами RAG, ключевыми триггерами и системным промптом",
            parent=group_knowledge
        )
        self.card_knowledge.clicked.connect(
            lambda: self.window._open_knowledge_manager_dialog() if hasattr(self.window, "_open_knowledge_manager_dialog") else None
        )
        group_knowledge.addSettingCard(self.card_knowledge)

        self.card_engineer_skills = PushSettingCard(
            text="Открыть",
            icon=FIF.CODE,
            title="Знания инженера...",
            content="Управление архитектурными скиллами (Skills Hub), TDD и тест-роутером",
            parent=group_knowledge
        )
        self.card_engineer_skills.clicked.connect(
            lambda: self.window._open_engineer_skills_dialog() if hasattr(self.window, "_open_engineer_skills_dialog") else None
        )
        group_knowledge.addSettingCard(self.card_engineer_skills)

        self.card_gallery = PushSettingCard(
            text="Открыть",
            icon=FIF.PEOPLE,
            title="Галерея персонажей...",
            content="Каталог карточек Tavern/Chub, создание сопартийцев и пошаговый перевод",
            parent=group_knowledge
        )
        self.card_gallery.clicked.connect(self._on_open_characters_gallery)
        group_knowledge.addSettingCard(self.card_gallery)

        self.card_clean_cache = PushSettingCard(
            text="Очистить",
            icon=FIF.DELETE,
            title="Очистить кэш и временные файлы",
            content="Фоновый подсчет и удаление кэша Forge, превью аватаров и компактизация памяти",
            parent=group_knowledge
        )
        self.card_clean_cache.clicked.connect(
            lambda: self.window._open_clean_cache_dialog() if hasattr(self.window, "_open_clean_cache_dialog") else None
        )
        group_knowledge.addSettingCard(self.card_clean_cache)

        layout.addWidget(group_knowledge)

        web_section = QLabel("Сеть и веб-поиск", container)
        web_section.setStyleSheet(
            "color: #94A3B8; font-size: 14px; font-weight: 600; margin-top: 6px;"
        )
        layout.addWidget(web_section)
        self._web_search_panel = WebSearchPanel(container)
        self._web_search_panel.web_search_changed.connect(self._on_web_search_settings_changed)
        layout.addWidget(self._web_search_panel)
        # Секция скрыта из UI, но оставлена созданной для сохранения логики и shutdown.
        web_section.hide()
        self._web_search_panel.hide()
        layout.addStretch(1)

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    # =========================================================================
    # Страница 2: Оформление (Визуальный стиль и масштабирование)
    # =========================================================================
    def _build_appearance_page(self):
        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(16)

        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)
        hdr_icon = IconWidget(FIF.PALETTE, container)
        hdr_icon.setFixedSize(22, 22)
        hdr_row.addWidget(hdr_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr = SubtitleLabel("Внешний вид и оформление", container)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        hdr_row.addWidget(hdr, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr_row.addStretch(1)
        layout.addLayout(hdr_row)

        desc = CaptionLabel("Настройка фонового изображения, затемнения обоев и масштабирования текста", container)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 4px;")
        layout.addWidget(desc)

        group = SettingCardGroup("Визуальный стиль и масштабирование", container)

        self.card_bg = PushSettingCard(
            text="Выбрать",
            icon=FIF.BRUSH,
            title="Обои рабочего пространства...",
            content="Выбор пользовательского фонового изображения главного окна (backgrounds/)",
            parent=group
        )

        def _open_background_dialog():
            if hasattr(self.window, "_open_background_settings_dialog"):
                self.window._open_background_settings_dialog()
            self.update_adaptive_palette()

        self.card_bg.clicked.connect(_open_background_dialog)
        group.addSettingCard(self.card_bg)

        self.card_dim = PushSettingCard(
            text="Настроить",
            icon=FIF.VIEW,
            title="Регулировка затемнения фона...",
            content="Уровень затемнения фоновых обоев от 0% до 90% для комфортного чтения",
            parent=group
        )

        def _open_dimming_dialog():
            if hasattr(self.window, "_open_background_settings_dialog"):
                self.window._open_background_settings_dialog()
            self.update_adaptive_palette()

        self.card_dim.clicked.connect(_open_dimming_dialog)
        group.addSettingCard(self.card_dim)

        self.card_reset_theme = PushSettingCard(
            text="Сбросить",
            icon=FIF.SYNC,
            title="Сбросить тему к стандартной",
            content="Сброс пользовательских обоев и возврат темы Windows 11 Mica/Acrylic",
            parent=group
        )

        def _reset_theme():
            if hasattr(self.window, "_on_background_reset"):
                self.window._on_background_reset()
            self.update_adaptive_palette()

        self.card_reset_theme.clicked.connect(_reset_theme)
        group.addSettingCard(self.card_reset_theme)

        # Карточка масштаба шрифта (на базе SettingCard для безупречного визуального стиля)
        font_card = FontZoomCard(group)
        self.btn_zoom_out = font_card.btn_zoom_out
        self.btn_zoom_reset = font_card.btn_zoom_reset
        self.btn_zoom_in = font_card.btn_zoom_in

        self.btn_zoom_out.clicked.connect(
            lambda: self.window._change_chat_font_size(-1) if hasattr(self.window, "_change_chat_font_size") else None
        )
        self.btn_zoom_reset.clicked.connect(
            lambda: self.window._reset_chat_font_size() if hasattr(self.window, "_reset_chat_font_size") else None
        )
        self.btn_zoom_in.clicked.connect(
            lambda: self.window._change_chat_font_size(1) if hasattr(self.window, "_change_chat_font_size") else None
        )

        group.addSettingCard(font_card)

        layout.addWidget(group)
        layout.addStretch(1)

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    # =========================================================================
    # Страница 3: Диалоги (Сессии, сэмплинг и история)
    # =========================================================================
    def _build_dialogs_page(self):
        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(16)

        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)
        hdr_icon = IconWidget(FIF.CHAT, container)
        hdr_icon.setFixedSize(22, 22)
        hdr_row.addWidget(hdr_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr = SubtitleLabel("Диалоги и управление сессиями", container)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        hdr_row.addWidget(hdr, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr_row.addStretch(1)
        layout.addLayout(hdr_row)

        desc = CaptionLabel("Управление сессиями, глобальными параметрами генерации и медиа архивами", container)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 4px;")
        layout.addWidget(desc)

        group = SettingCardGroup("Сессии и инференс", container)

        self.card_new_chat = PushSettingCard(
            text="Создать",
            icon=FIF.CHAT,
            title="Новый диалог (Ctrl+N)",
            content="Начать новую диалоговую сессию с выбором активного режима",
            parent=group
        )
        self.card_new_chat.clicked.connect(
            lambda: self.window._on_new_chat_clicked() if hasattr(self.window, "_on_new_chat_clicked") else None
        )
        group.addSettingCard(self.card_new_chat)

        self.card_sampling = PushSettingCard(
            text="Настроить",
            icon=FIF.SETTING,
            title="Настройка текстовой модели (по умолчанию)...",
            content="Глобальные параметры сэмплирования: температура, Top-P, Min-P, DRY, XTC",
            parent=group
        )
        self.card_sampling.clicked.connect(
            lambda: self.window._open_global_model_sampling_dialog(parent=self) if hasattr(self.window, "_open_global_model_sampling_dialog") else None
        )
        group.addSettingCard(self.card_sampling)

        self.card_media_gallery = PushSettingCard(
            text="Открыть",
            icon=FIF.PHOTO,
            title="Медиа галерея",
            content="Сводная сетка всех сгенерированных изображений из outputs/ и сессий",
            parent=group
        )
        self.card_media_gallery.clicked.connect(
            lambda: self.window._open_chat_media_gallery(parent=self) if hasattr(self.window, "_open_chat_media_gallery") else None
        )
        group.addSettingCard(self.card_media_gallery)

        def _open_history():
            HISTORY_DIR.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(str(HISTORY_DIR))
            else:
                import subprocess
                subprocess.Popen(["explorer", str(HISTORY_DIR)])

        self.card_history_dir = PushSettingCard(
            text="Открыть",
            icon=FIF.FOLDER,
            title="Папка истории сессий",
            content="Открыть каталог history/ с файлами диалогов chat_<id>.json в Проводнике",
            parent=group
        )
        self.card_history_dir.clicked.connect(_open_history)
        group.addSettingCard(self.card_history_dir)

        self.switch_auto_art = SwitchSettingCard(
            icon=FIF.PALETTE,
            title="Автоматическая генерация иллюстраций",
            content="Автоматически отправлять арт-запросы в Forge сразу при получении промпта",
            parent=group
        )
        is_auto = False
        if hasattr(self.window, "app_config") and isinstance(self.window.app_config, dict):
            is_auto = self.window.app_config.get("auto_generate_art", False)
        self.switch_auto_art.setChecked(is_auto)

        def _on_auto_art_changed(checked: bool):
            if hasattr(self.window, "app_config") and isinstance(self.window.app_config, dict):
                self.window.app_config["auto_generate_art"] = checked
                try:
                    from utils.config_manager import ConfigManager
                    ConfigManager.save_config(self.window.app_config)
                except Exception:
                    pass
            if hasattr(self.window, "statusBar") and self.window.statusBar():
                mode_str = "Автоматический" if checked else "По кнопке (Вручную)"
                try:
                    self.window.statusBar().showMessage(f"Режим генерации иллюстраций: {mode_str}", 3000)
                except Exception:
                    pass

        self.switch_auto_art.checkedChanged.connect(_on_auto_art_changed)
        group.addSettingCard(self.switch_auto_art)

        self.card_export = PushSettingCard(
            text="Экспорт",
            icon=FIF.DOWNLOAD,
            title="Экспорт текущей истории...",
            content="Сохранить текущую ветку диалога в файл JSON в каталог exports/",
            parent=group
        )
        self.card_export.clicked.connect(
            lambda: self.window._on_action_export_clicked() if hasattr(self.window, "_on_action_export_clicked") else None
        )
        group.addSettingCard(self.card_export)

        layout.addWidget(group)
        layout.addStretch(1)

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    # =========================================================================
    # Страница 4: Справка (Диагностика и система)
    # =========================================================================
    def _build_help_page(self):
        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(16)

        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)
        hdr_icon = IconWidget(FIF.HELP, container)
        hdr_icon.setFixedSize(22, 22)
        hdr_row.addWidget(hdr_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr = SubtitleLabel("Справка и системная информация", container)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        hdr_row.addWidget(hdr, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr_row.addStretch(1)
        layout.addLayout(hdr_row)

        desc = CaptionLabel("Аудит зависимостей окружения, справочник горячих клавиш и сведения о системе", container)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 4px;")
        layout.addWidget(desc)

        group = SettingCardGroup("Справка и поддержка", container)

        self.card_check_deps = PushSettingCard(
            text="Проверить",
            icon=FIF.ACCEPT,
            title="Проверка компонентов...",
            content="Диагностика Git, CUDA, PyTorch и пакетов режима Инженер (pygame, openpyxl)",
            parent=group
        )
        self.card_check_deps.clicked.connect(
            lambda: self.window.open_dependency_dialog() if hasattr(self.window, "open_dependency_dialog") else None
        )
        group.addSettingCard(self.card_check_deps)

        self.card_log_console = PushSettingCard(
            text="Открыть",
            icon=FIF.COMMAND_PROMPT,
            title="Консоль логов и отладки",
            content="Просмотр сообщений рантайма, диагностических логов и копирование трейсов",
            parent=group
        )
        self.card_log_console.clicked.connect(
            lambda: self.window._open_log_console_dialog(parent=self) if hasattr(self.window, "_open_log_console_dialog") else None
        )
        group.addSettingCard(self.card_log_console)

        self.card_help = PushSettingCard(
            text="Открыть",
            icon=FIF.HELP,
            title="Руководство пользователя",
            content="Справочник по возможностям, настройке моделей и горячим клавишам",
            parent=group
        )
        self.card_help.clicked.connect(
            lambda: self.window._open_help_dialog() if hasattr(self.window, "_open_help_dialog") else None
        )
        group.addSettingCard(self.card_help)

        self.card_about = PushSettingCard(
            text="О программе",
            icon=FIF.INFO,
            title="О программе NeonRoute",
            content=f"Сведения о версии v{APP_VERSION}, лицензии и аппаратном профиле 8 ГБ VRAM",
            parent=group
        )
        self.card_about.clicked.connect(
            lambda: self.window._open_about_dialog() if hasattr(self.window, "_open_about_dialog") else None
        )
        group.addSettingCard(self.card_about)

        self.card_updates = PushSettingCard(
            text="Проверить",
            icon=FIF.SYNC,
            title="Обновления",
            content="Проверка целостности файлов и выборочное обновление из GitHub Releases",
            parent=group
        )
        self.card_updates.clicked.connect(
            lambda: self.window._open_updates_dialog() if hasattr(self.window, "_open_updates_dialog") else None
        )
        group.addSettingCard(self.card_updates)

        self.card_bug_report = PushSettingCard(
            text="Сообщить",
            icon=FIF.FEEDBACK if hasattr(FIF, "FEEDBACK") else FIF.SEND,
            title="Сообщить об ошибке",
            content="Сформировать диагностический отчёт с предпросмотром и отправкой разработчику",
            parent=group
        )
        self.card_bug_report.clicked.connect(self._on_open_bug_report)
        group.addSettingCard(self.card_bug_report)

        self.card_exit = PushSettingCard(
            text="Выход",
            icon=FIF.POWER_BUTTON,
            title="Выход из программы",
            content="Грациозное завершение фоновых воркеров, выгрузка VRAM и выход (Ctrl+Q)",
            parent=group
        )
        self.card_exit.clicked.connect(self._on_exit_clicked)
        group.addSettingCard(self.card_exit)

        layout.addWidget(group)
        layout.addStretch(1)

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    # =========================================================================
    # Страница 5: Настройка облачных моделей (OpenAI-compatible API + Бесплатные)
    # =========================================================================
    @staticmethod
    def _configure_wrapping_setting_card(
        card: SettingCard,
        right_widget: Optional[QWidget] = None,
        min_right_width: int = 210,
        max_right_width: int = 340,
    ) -> SettingCard:
        """Разрешает перенос title/content в SettingCard и ограничивает ширину правого контрола."""
        card.setMinimumWidth(0)
        card.setMinimumHeight(70 if card.contentLabel.isVisible() else 50)
        card.setMaximumHeight(16777215)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        card.titleLabel.setWordWrap(True)
        card.contentLabel.setWordWrap(True)
        card.titleLabel.setMinimumWidth(0)
        card.contentLabel.setMinimumWidth(0)
        card.titleLabel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        card.contentLabel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        # Передобавляем без AlignLeft, чтобы перенесённый текст мог сжиматься до ширины колонки
        card.vBoxLayout.removeWidget(card.titleLabel)
        card.vBoxLayout.removeWidget(card.contentLabel)
        card.vBoxLayout.setSpacing(4)
        card.vBoxLayout.addWidget(card.titleLabel)
        card.vBoxLayout.addWidget(card.contentLabel)

        card.hBoxLayout.setContentsMargins(16, 12, 0, 12)
        if card.hBoxLayout.count() >= 5:
            card.hBoxLayout.setStretch(2, 1)
            card.hBoxLayout.setStretch(4, 0)

        card._wrapping_right_widget = right_widget
        card._wrapping_min_right_width = min_right_width
        card._wrapping_max_right_width = max_right_width
        if right_widget is not None:
            right_widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            if min_right_width > 0:
                right_widget.setMinimumWidth(min_right_width)
            if max_right_width > 0:
                right_widget.setMaximumWidth(max_right_width)
            card.hBoxLayout.addWidget(right_widget)
            card.hBoxLayout.addSpacing(16)

        if not hasattr(card, "_wrapping_resize_filter"):
            resize_filter = _WrappingCardResizeFilter(card)
            card._wrapping_resize_filter = resize_filter
            card.installEventFilter(resize_filter)

            orig_set_title = card.setTitle
            orig_set_content = card.setContent

            def _wrapped_set_title(title_text: str):
                orig_set_title(title_text)
                _sync_wrapping_setting_card_height(card)

            def _wrapped_set_content(content_text: str):
                orig_set_content(content_text)
                _sync_wrapping_setting_card_height(card)

            card.setTitle = _wrapped_set_title
            card.setContent = _wrapped_set_content

        _sync_wrapping_setting_card_height(card)
        return card

    def _build_cloud_page(self):
        from utils.config_manager import (
            CLOUD_PROVIDER_METADATA,
            ConfigManager,
            get_cloud_key_for_preset,
            get_cloud_model_display_name,
            make_cloud_model_ref,
        )

        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget()
        container.setMinimumWidth(0)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(14)

        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)
        hdr_icon = IconWidget(FIF.CLOUD, container)
        hdr_icon.setFixedSize(22, 22)
        hdr_row.addWidget(hdr_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr = SubtitleLabel("Настройка облачных моделей", container)
        hdr.setWordWrap(True)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        hdr_row.addWidget(hdr, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(hdr_row)

        desc = CaptionLabel(
            "Подключение OpenAI-compatible API (OpenRouter, Gemini AI Studio, Groq, Cerebras, Mistral, Hugging Face, DeepSeek, OpenAI) и бесплатные модели",
            container,
        )
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 2px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        cfg = ConfigManager.load_config()
        cloud_cfg = dict(cfg.get("cloud_api") or {})
        cur_preset = str(cloud_cfg.get("preset") or "openrouter").strip().lower()
        cur_plain_key = get_cloud_key_for_preset(cloud_cfg, cur_preset)
        keys_map = cloud_cfg.get("api_keys_by_preset") if isinstance(cloud_cfg.get("api_keys_by_preset"), dict) else {}
        self._cloud_saved_enc_key = str(keys_map.get(cur_preset) or cloud_cfg.get("api_key") or "").strip()
        self._cloud_model_meta: Dict[str, Dict[str, Any]] = {}
        self._free_models_catalog: list = list(CURATED_FREE_CLOUD_MODELS)
        self._free_model_cards: list = []
        self._free_tab_auto_fetched: bool = False
        self._cloud_tab_auto_fetched: bool = False
        self._cloud_test_silent: bool = False
        self._quick_key_rows: Dict[str, Dict[str, Any]] = {}
        has_saved_key = bool(cur_plain_key)

        self._cloud_key_debounce_timer = QTimer(self)
        self._cloud_key_debounce_timer.setSingleShot(True)
        self._cloud_key_debounce_timer.setInterval(750)
        self._cloud_key_debounce_timer.timeout.connect(lambda: self._on_cloud_test_clicked(auto=True))

        # Индикатор текущей активной облачной модели
        self.lbl_active_cloud_model = QLabel(container)
        self.lbl_active_cloud_model.setObjectName("ActiveCloudModelLabel")
        self.lbl_active_cloud_model.setWordWrap(True)
        self.lbl_active_cloud_model.setStyleSheet(
            "background-color: rgba(0, 240, 255, 0.08); "
            "border: 1px solid rgba(0, 240, 255, 0.25); "
            "border-radius: 8px; padding: 8px 12px; "
            "color: #E2E8F0; font-size: 12px; font-weight: 600;"
        )
        init_mid = str(cloud_cfg.get("model_id") or "").strip()
        init_disp = str(cloud_cfg.get("model_display_name") or "").strip()
        if init_mid and not init_disp:
            init_disp = get_cloud_model_display_name(
                make_cloud_model_ref(cur_preset or "openrouter", init_mid),
                cfg,
            )
        self._update_active_cloud_model_label(init_disp or init_mid, init_mid)
        layout.addWidget(self.lbl_active_cloud_model)

        # Группа 1: Глобальный переключатель режима API
        group_mode = SettingCardGroup("Режим работы", container)
        self.switch_cloud_enabled = SwitchSettingCard(
            icon=FIF.CLOUD if hasattr(FIF, "CLOUD") else FIF.GLOBE,
            title="Режим работы по API (облачные модели)",
            content="При включении все режимы и чаты работают только через выбранную облачную модель по API, а локальный движок не используется.",
            parent=group_mode,
        )
        self.switch_cloud_enabled.blockSignals(True)
        self.switch_cloud_enabled.setChecked(bool(cloud_cfg.get("enabled", False)))
        self.switch_cloud_enabled.blockSignals(False)
        self.switch_cloud_enabled.checkedChanged.connect(self._on_cloud_enabled_toggled)
        self._configure_wrapping_setting_card(self.switch_cloud_enabled)
        group_mode.addSettingCard(self.switch_cloud_enabled)
        layout.addWidget(group_mode)

        # Подвкладки: «Подключение и модель» | «Бесплатные модели»
        self.cloud_sub_nav = SegmentedWidget(container)
        self.cloud_sub_stack = _AutoHeightStackedWidget(container)

        self.cloud_sub_nav.addItem(
            routeKey="connection",
            text="Подключение и модель",
            onClick=lambda: self._switch_cloud_subtab(0),
        )
        self.cloud_sub_nav.addItem(
            routeKey="free",
            text="Бесплатные модели",
            onClick=lambda: self._switch_cloud_subtab(1),
        )
        self.cloud_sub_nav.setCurrentItem("connection")
        layout.addWidget(self.cloud_sub_nav)
        layout.addWidget(self.cloud_sub_stack, 1)

        # --- Подвкладка 0: Подключение и модель ---
        conn_widget = QWidget(container)
        conn_layout = QVBoxLayout(conn_widget)
        conn_layout.setContentsMargins(0, 4, 0, 0)
        conn_layout.setSpacing(12)

        group_conn = SettingCardGroup("Подключение провайдера и модель", conn_widget)

        def _make_field_card(
            icon,
            title: str,
            content: str,
            widget: QWidget,
            min_right_width: int = 210,
            max_right_width: int = 340,
        ) -> SettingCard:
            card = SettingCard(icon=icon, title=title, content=content, parent=group_conn)
            return self._configure_wrapping_setting_card(
                card,
                widget,
                min_right_width=min_right_width,
                max_right_width=max_right_width,
            )

        self.combo_cloud_preset = ComboBox(conn_widget)
        for _pid, label, _url in CLOUD_PROVIDER_PRESETS:
            self.combo_cloud_preset.addItem(label, userData=_pid)
        preset_idx = next(
            (i for i, (pid, _, _) in enumerate(CLOUD_PROVIDER_PRESETS) if pid == cur_preset),
            0,
        )
        self.combo_cloud_preset.blockSignals(True)
        self.combo_cloud_preset.setCurrentIndex(preset_idx)
        self.combo_cloud_preset.blockSignals(False)
        self.combo_cloud_preset.currentIndexChanged.connect(self._on_cloud_preset_changed)
        group_conn.addSettingCard(
            _make_field_card(
                FIF.GLOBE,
                "Провайдер",
                "Выберите готовый пресет или Custom; ключи каждого провайдера сохраняются отдельно",
                self.combo_cloud_preset,
            )
        )

        self.edit_cloud_url = LineEdit(conn_widget)
        self.edit_cloud_url.setPlaceholderText("https://openrouter.ai/api/v1")
        self.edit_cloud_url.setText(str(cloud_cfg.get("base_url") or "https://openrouter.ai/api/v1"))
        group_conn.addSettingCard(
            _make_field_card(
                FIF.LINK if hasattr(FIF, "LINK") else FIF.GLOBE,
                "Base URL",
                "Базовый URL OpenAI-compatible API (подставляется автоматически при смене провайдера)",
                self.edit_cloud_url,
            )
        )

        key_row_widget = QWidget(conn_widget)
        key_row_layout = QHBoxLayout(key_row_widget)
        key_row_layout.setContentsMargins(0, 0, 0, 0)
        key_row_layout.setSpacing(6)

        self.edit_cloud_api_key = PasswordLineEdit(key_row_widget)
        cur_p_label = str(CLOUD_PROVIDER_METADATA.get(cur_preset, {}).get("label") or cur_preset)
        self.edit_cloud_api_key.setPlaceholderText(
            f"Ключ {cur_p_label} сохранён в DPAPI (введите новый для замены)"
            if has_saved_key
            else f"Вставьте API-ключ {cur_p_label}..."
        )
        self._bind_api_key_sanitizer(self.edit_cloud_api_key)
        self.edit_cloud_api_key.textChanged.connect(self._on_cloud_api_key_text_changed)
        key_row_layout.addWidget(self.edit_cloud_api_key, 1)

        self.btn_cloud_get_key = PushButton("Получить ключ ↗", key_row_widget)
        self.btn_cloud_get_key.setFixedWidth(120)
        self.btn_cloud_get_key.clicked.connect(self._on_cloud_open_key_page)
        key_row_layout.addWidget(self.btn_cloud_get_key)
        self._update_cloud_get_key_button(cur_preset)

        key_card = SettingCard(
            icon=FIF.CERTIFICATE if hasattr(FIF, "CERTIFICATE") else FIF.VPN,
            title="API Key",
            content="Шифруется через Windows DPAPI; при вводе ключа список моделей подтягивается автоматически",
            parent=group_conn,
        )
        self._configure_wrapping_setting_card(
            key_card, key_row_widget, min_right_width=240, max_right_width=350
        )
        group_conn.addSettingCard(key_card)

        self.combo_cloud_model = EditableComboBox(conn_widget)
        self.combo_cloud_model.setPlaceholderText("Например: gemini-3.5-flash-lite")
        self._populate_cloud_model_combo_for_preset(cur_preset, cloud_cfg)
        self.combo_cloud_model.currentTextChanged.connect(self._on_cloud_model_text_changed)
        cloud_model_ref = weakref.ref(self.combo_cloud_model)
        self.combo_cloud_model.activated.connect(
            lambda *_: QTimer.singleShot(
                0,
                lambda: cloud_model_ref().setCursorPosition(0) if cloud_model_ref() is not None else None,
            )
        )
        group_conn.addSettingCard(
            _make_field_card(
                FIF.ROBOT,
                "Model ID",
                "Доступные по ключу чат-модели подгружаются из /models (можно ввести вручную)",
                self.combo_cloud_model,
            )
        )

        self.combo_cloud_ctx = ComboBox(conn_widget)
        for label, val in CLOUD_CONTEXT_PRESETS:
            self.combo_cloud_ctx.addItem(label, userData=val)
        try:
            saved_ctx = int(cloud_cfg.get("context_length") or 65536)
        except (ValueError, TypeError):
            saved_ctx = 65536
        self._set_cloud_context_value(saved_ctx)
        group_conn.addSettingCard(
            _make_field_card(
                FIF.ALIGNMENT if hasattr(FIF, "ALIGNMENT") else FIF.SETTING,
                "Лимит контекста",
                "Автоматически подбирается под выбранную модель (можно изменить вручную)",
                self.combo_cloud_ctx,
            )
        )

        conn_layout.addWidget(group_conn)

        # Панель действий: Проверить и загрузить модели + Сохранить
        action_row = QHBoxLayout()
        action_row.setSpacing(10)

        self.btn_cloud_test = PushButton(FIF.SYNC, "Проверить и загрузить модели", conn_widget)
        self.btn_cloud_test.clicked.connect(lambda _=False: self._on_cloud_test_clicked(auto=False))
        action_row.addWidget(self.btn_cloud_test)

        self.lbl_cloud_status = CaptionLabel("", conn_widget)
        self.lbl_cloud_status.setStyleSheet("color: #94A3B8; font-size: 12px;")
        self.lbl_cloud_status.setWordWrap(True)
        action_row.addWidget(self.lbl_cloud_status, 1)

        self.btn_cloud_save = PrimaryPushButton(FIF.ACCEPT, "Сохранить", conn_widget)
        self.btn_cloud_save.clicked.connect(self._on_cloud_save_clicked)
        action_row.addWidget(self.btn_cloud_save)

        conn_layout.addLayout(action_row)
        conn_layout.addStretch(1)
        self.cloud_sub_stack.addWidget(conn_widget)

        # --- Подвкладка 1: Бесплатные модели ---
        free_widget = QWidget(container)
        free_layout = QVBoxLayout(free_widget)
        free_layout.setContentsMargins(0, 4, 0, 0)
        free_layout.setSpacing(10)

        free_notice = CaptionLabel(
            "Крупным облачным API (Google AI Studio, OpenRouter, Groq, Cerebras, Hugging Face) требуется бесплатный "
            "API-ключ без привязки карты (~30 сек по ссылкам ниже). Официальных стабильных API совсем без регистрации "
            "сейчас нет (для локального/анонимного прокси выберите пресет Custom).",
            free_widget,
        )
        free_notice.setWordWrap(True)
        free_notice.setStyleSheet(
            "background-color: rgba(56, 189, 248, 0.08); "
            "border: 1px solid rgba(56, 189, 248, 0.24); "
            "border-radius: 8px; padding: 8px 12px; color: #CBD5E1; font-size: 12px;"
        )
        free_layout.addWidget(free_notice)

        # Блок быстрого получения и ввода бесплатных ключей (без карты)
        quick_box = QFrame(free_widget)
        quick_box.setProperty("class", "FreeModelCard")
        quick_lay = QVBoxLayout(quick_box)
        quick_lay.setContentsMargins(12, 10, 12, 10)
        quick_lay.setSpacing(6)

        quick_hdr_row = QHBoxLayout()
        quick_hdr_row.setContentsMargins(0, 0, 0, 0)
        quick_hdr_row.setSpacing(6)
        quick_icon = IconWidget(FIF.FINGERPRINT, quick_box)
        quick_icon.setFixedSize(16, 16)
        quick_hdr_row.addWidget(quick_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        quick_hdr = BodyLabel("Бесплатные провайдеры без карты — ссылка на ключ и быстрая активация", quick_box)
        quick_hdr.setWordWrap(True)
        quick_hdr.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 12px;")
        quick_hdr_row.addWidget(quick_hdr, 1, Qt.AlignmentFlag.AlignVCenter)
        quick_lay.addLayout(quick_hdr_row)

        self._build_quick_key_rows_into(
            quick_box,
            quick_lay,
            _FREE_KEY_GUIDE_PRESETS,
            CLOUD_PROVIDER_METADATA,
            cloud_cfg,
            self._quick_key_rows,
            self._on_quick_free_key_apply,
        )

        free_layout.addWidget(quick_box)

        free_toolbar = QHBoxLayout()
        free_toolbar.setSpacing(8)

        self.edit_free_search = SearchLineEdit(free_widget)
        self.edit_free_search.setPlaceholderText("Поиск бесплатной модели по названию или провайдеру...")
        self.edit_free_search.textChanged.connect(self._filter_free_models_list)
        free_toolbar.addWidget(self.edit_free_search, 1)

        self.combo_free_filter = ComboBox(free_widget)
        self.combo_free_filter.setMaximumWidth(185)
        self.combo_free_filter.addItem("Все бесплатные", userData="all")
        self.combo_free_filter.addItem("Где уже есть ключ", userData="ready")
        self.combo_free_filter.currentIndexChanged.connect(
            lambda _i=0: self._filter_free_models_list(self.edit_free_search.text())
        )
        free_toolbar.addWidget(self.combo_free_filter)

        self.btn_refresh_free_models = PushButton(FIF.SYNC, "Обновить список", free_widget)
        self.btn_refresh_free_models.clicked.connect(self._on_refresh_free_models_clicked)
        free_toolbar.addWidget(self.btn_refresh_free_models)
        free_layout.addLayout(free_toolbar)

        self.lbl_free_status = CaptionLabel(
            "Каталог бесплатных моделей OpenRouter (:free) и провайдеров с бесплатным тиром без карты",
            free_widget,
        )
        self.lbl_free_status.setStyleSheet("color: #94A3B8; font-size: 12px;")
        self.lbl_free_status.setWordWrap(True)
        free_layout.addWidget(self.lbl_free_status)

        self.free_models_container = QWidget(free_widget)
        self.free_models_list_layout = QVBoxLayout(self.free_models_container)
        self.free_models_list_layout.setContentsMargins(0, 0, 0, 0)
        self.free_models_list_layout.setSpacing(8)
        self.free_models_list_layout.addStretch(1)
        free_layout.addWidget(self.free_models_container, 1)

        self.cloud_sub_stack.addWidget(free_widget)
        self._render_free_models_list(self._free_models_catalog)
        self.cloud_sub_stack.updateGeometry()

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    @staticmethod
    def _bind_api_key_sanitizer(edit_widget: PasswordLineEdit):
        """Автоматически очищает 'Bearer ', пробелы и переносы строк при вставке в поле API Key."""
        from utils.config_manager import sanitize_api_key_input

        def _on_key_changed(raw_text: str):
            cleaned = sanitize_api_key_input(raw_text)
            if cleaned != raw_text:
                pos = edit_widget.cursorPosition()
                edit_widget.blockSignals(True)
                edit_widget.setText(cleaned)
                edit_widget.setCursorPosition(min(pos, len(cleaned)))
                edit_widget.blockSignals(False)

        edit_widget.textChanged.connect(_on_key_changed)

    @staticmethod
    def _open_external_url(url: str):
        clean = str(url or "").strip()
        if clean.startswith(("https://", "http://")):
            QDesktopServices.openUrl(QUrl(clean))

    def _update_cloud_get_key_button(self, preset: str):
        if not hasattr(self, "btn_cloud_get_key"):
            return
        from utils.config_manager import CLOUD_PROVIDER_METADATA
        meta = CLOUD_PROVIDER_METADATA.get((preset or "").strip().lower(), {})
        url = str(meta.get("key_url") or "").strip()
        self._current_cloud_key_url = url
        self.btn_cloud_get_key.setVisible(bool(url))
        if url:
            self.btn_cloud_get_key.setToolTip(f"Открыть страницу создания API-ключа: {url}")

    def _on_cloud_open_key_page(self):
        self._open_external_url(getattr(self, "_current_cloud_key_url", ""))

    def _populate_cloud_model_combo_for_preset(self, preset: str, cloud_cfg: Dict[str, Any]):
        from utils.config_manager import (
            CLOUD_PROVIDER_METADATA,
            get_cloud_key_for_preset,
            infer_cloud_model_context,
            is_likely_chat_cloud_model,
        )

        pid = (preset or "openrouter").strip().lower()
        active_preset = str(cloud_cfg.get("preset") or "openrouter").strip().lower()
        requires_key = bool(CLOUD_PROVIDER_METADATA.get(pid, {}).get("requires_key", True))
        has_key = bool(get_cloud_key_for_preset(cloud_cfg, pid))
        saved_model_id = str(cloud_cfg.get("model_id") or "").strip() if pid == active_preset else ""
        seen_models: List[str] = []

        if not (requires_key and not has_key):
            models_by_preset = cloud_cfg.get("models_by_preset") if isinstance(cloud_cfg.get("models_by_preset"), dict) else {}
            has_live_entries = pid in models_by_preset and isinstance(models_by_preset.get(pid), list)
            if has_live_entries:
                for entry in (models_by_preset.get(pid) or []):
                    if isinstance(entry, dict) and entry.get("model_id"):
                        mid = str(entry["model_id"]).strip()
                        if mid and is_likely_chat_cloud_model(mid):
                            ctx_v = int(entry.get("context_length") or 0) or infer_cloud_model_context(mid, fallback=65536)
                            self._cloud_model_meta[mid] = {
                                "display_name": str(entry.get("display_name") or mid).strip(),
                                "context_length": ctx_v,
                                "preset": pid,
                            }
                            if mid not in seen_models:
                                seen_models.append(mid)
                    elif isinstance(entry, str) and entry.strip():
                        mid = entry.strip()
                        if is_likely_chat_cloud_model(mid) and mid not in seen_models:
                            seen_models.append(mid)
                if saved_model_id and saved_model_id not in seen_models:
                    saved_model_id = ""
            else:
                if saved_model_id and is_likely_chat_cloud_model(saved_model_id):
                    seen_models.append(saved_model_id)
                for item in (cloud_cfg.get("saved_models") or []):
                    if not isinstance(item, dict) or not item.get("model_id"):
                        continue
                    item_p = str(item.get("preset") or "").strip().lower()
                    if item_p and item_p != pid:
                        continue
                    sm_id = str(item["model_id"]).strip()
                    if sm_id and is_likely_chat_cloud_model(sm_id):
                        self._cloud_model_meta[sm_id] = {
                            "display_name": str(item.get("display_name") or sm_id).strip(),
                            "context_length": int(item.get("context_length") or 65536),
                            "preset": pid,
                        }
                        if sm_id not in seen_models:
                            seen_models.append(sm_id)
                if pid == active_preset:
                    for m in (cloud_cfg.get("cached_models") or []):
                        ms = str(m or "").strip()
                        if ms and is_likely_chat_cloud_model(ms) and ms not in seen_models:
                            seen_models.append(ms)

        self.combo_cloud_model.blockSignals(True)
        self.combo_cloud_model.clear()
        if seen_models:
            self.combo_cloud_model.addItems(seen_models)
        if saved_model_id:
            self.combo_cloud_model.setText(saved_model_id)
        elif seen_models:
            self.combo_cloud_model.setText(seen_models[0])
        else:
            self.combo_cloud_model.clearEditText() if hasattr(self.combo_cloud_model, "clearEditText") else self.combo_cloud_model.setText("")
        self.combo_cloud_model.setCursorPosition(0)
        self.combo_cloud_model.blockSignals(False)

    def _on_cloud_api_key_text_changed(self, text: str):
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        clean = (text or "").strip()
        if len(clean) >= 16 and self.edit_cloud_url.text().strip().startswith(("http://", "https://")):
            self._cloud_key_debounce_timer.start()
        else:
            self._cloud_key_debounce_timer.stop()

    def _on_cloud_model_text_changed(self, text: str):
        from utils.config_manager import infer_cloud_model_context
        mid = (text or "").strip()
        if not mid:
            return
        meta = self._cloud_model_meta.get(mid, {})
        ctx = int(meta.get("context_length") or 0)
        if ctx <= 0:
            ctx = infer_cloud_model_context(mid, fallback=0)
        if ctx > 0 and hasattr(self, "combo_cloud_ctx"):
            self._set_cloud_context_value(ctx)

    def _refresh_quick_key_row_statuses(self, cloud_cfg: Dict[str, Any]):
        from utils.config_manager import get_cloud_key_for_preset
        for q_pid, widgets in getattr(self, "_quick_key_rows", {}).items():
            has_k = bool(get_cloud_key_for_preset(cloud_cfg, q_pid))
            lbl = widgets.get("label_state")
            if lbl is not None:
                lbl.setText("✅ Ключ сохранён" if has_k else "Нужен ключ")
                lbl.setStyleSheet(
                    f"color: {'#10B981' if has_q_key else '#F59E0B'}; font-size: 11px; font-weight: 600;"
                    if False else
                    f"color: {'#10B981' if has_k else '#F59E0B'}; font-size: 11px; font-weight: 600;"
                )
            ed = widgets.get("edit")
            if ed is not None:
                ed.setPlaceholderText("Ключ сохранён (заменить...)" if has_k else "Вставьте бесплатный ключ...")

    def _on_quick_free_key_apply(self, preset_id: str, key_edit: PasswordLineEdit):
        from utils.config_manager import (
            CLOUD_PROVIDER_METADATA,
            ConfigManager,
            sanitize_api_key_input,
            set_cloud_key_for_preset,
        )
        raw_key = sanitize_api_key_input(key_edit.text())
        if not raw_key:
            show_toast(self, "Пустой ключ", "Вставьте API-ключ выбранного сервиса.", kind="warning")
            return
        cfg = ConfigManager.load_config()
        cloud_cfg = dict(cfg.get("cloud_api") or {})
        try:
            enc = set_cloud_key_for_preset(cloud_cfg, preset_id, raw_key, allow_plaintext_fallback=False)
        except Exception as exc:
            show_toast(self, "Ошибка шифрования", str(exc), kind="error")
            return

        cur_preset = str(cloud_cfg.get("preset") or "").strip().lower()
        if cur_preset == preset_id:
            cloud_cfg["api_key"] = enc
            self._cloud_saved_enc_key = enc
            p_lbl = str(CLOUD_PROVIDER_METADATA.get(preset_id, {}).get("label") or preset_id)
            self.edit_cloud_api_key.setPlaceholderText(
                f"Ключ {p_lbl} сохранён в DPAPI (введите новый для замены)"
            )

        ConfigManager.update_setting("cloud_api", cloud_cfg)
        self._sync_cloud_config_to_window(cloud_cfg)
        key_edit.clear()
        self._refresh_quick_key_row_statuses(cloud_cfg)
        self._render_free_models_list(self._free_models_catalog)
        p_label = str(CLOUD_PROVIDER_METADATA.get(preset_id, {}).get("label") or preset_id)
        show_toast(self, "Ключ сохранён", f"API-ключ для {p_label} зашифрован в DPAPI.", kind="success")
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            self._on_refresh_free_models_clicked()

    def _update_active_cloud_model_label(self, display_name: str, model_id: str = ""):
        if not hasattr(self, "lbl_active_cloud_model"):
            return
        name = (display_name or model_id or "").strip()
        if name:
            suffix = f" ({model_id})" if model_id and model_id != name else ""
            self.lbl_active_cloud_model.setText(f"☁️ Текущая активная облачная модель: {name}{suffix}")
        else:
            self.lbl_active_cloud_model.setText("☁️ Текущая активная облачная модель: не выбрана")

    def _set_cloud_context_value(self, ctx_val: int):
        best_idx = 2
        best_diff = float("inf")
        for i, (_, v) in enumerate(CLOUD_CONTEXT_PRESETS):
            if v == ctx_val:
                best_idx = i
                break
            diff = abs(v - ctx_val)
            if diff < best_diff:
                best_diff = diff
                best_idx = i
        self.combo_cloud_ctx.setCurrentIndex(best_idx)

    def _switch_cloud_subtab(self, index: int):
        if not hasattr(self, "cloud_sub_stack"):
            return
        self.cloud_sub_stack.setCurrentIndex(index)
        self.cloud_sub_stack.updateGeometry()
        key = "connection" if index == 0 else "free"
        if hasattr(self, "cloud_sub_nav"):
            self.cloud_sub_nav.setCurrentItem(key)
        if index == 1 and not getattr(self, "_free_tab_auto_fetched", False):
            self._free_tab_auto_fetched = True
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                self._on_refresh_free_models_clicked()

    def _on_refresh_free_models_clicked(self):
        if getattr(self, "_free_models_worker", None) and self._free_models_worker.isRunning():
            return
        from utils.config_manager import CLOUD_PRESET_BASE_URLS, ConfigManager, get_cloud_key_for_preset

        idx_preset = self.combo_cloud_preset.currentIndex()
        preset_id = (
            CLOUD_PROVIDER_PRESETS[idx_preset][0]
            if 0 <= idx_preset < len(CLOUD_PROVIDER_PRESETS)
            else "openrouter"
        )
        base_url = self.edit_cloud_url.text().strip()
        api_key = self._resolve_effective_cloud_key()

        cfg = ConfigManager.load_config()
        cloud_cfg = dict(cfg.get("cloud_api") or {})
        extra_providers = []
        for pid in ("gemini", "groq", "cerebras", "mistral", "huggingface"):
            p_key = get_cloud_key_for_preset(cloud_cfg, pid)
            p_url = CLOUD_PRESET_BASE_URLS.get(pid, "")
            if p_key and p_url:
                extra_providers.append((pid, p_url, p_key))

        self.btn_refresh_free_models.setEnabled(False)
        self.lbl_free_status.setText("⏳ Загрузка каталога бесплатных моделей OpenRouter и free-tier API...")
        self.lbl_free_status.setStyleSheet("color: #38BDF8; font-size: 12px;")

        worker = FreeCloudModelsWorker(
            preset=preset_id,
            base_url=base_url,
            api_key=api_key,
            timeout=10.0,
            extra_providers=extra_providers,
        )
        self._free_models_worker = worker
        worker.finished_sig.connect(self._on_free_models_fetched)
        worker.start()

    def _on_free_models_fetched(self, ok: bool, models: list, message: str):
        self.btn_refresh_free_models.setEnabled(True)
        if getattr(self, "_free_models_worker", None) is not None:
            try:
                self._free_models_worker.deleteLater()
            except Exception:
                pass
            self._free_models_worker = None

        if models:
            self._free_models_catalog = list(models)
            self._render_free_models_list(self._free_models_catalog)
        if ok:
            self.lbl_free_status.setText(f"✅ {message}")
            self.lbl_free_status.setStyleSheet("color: #10B981; font-size: 12px;")
        else:
            self.lbl_free_status.setText(f"⚠️ {message}")
            self.lbl_free_status.setStyleSheet("color: #F59E0B; font-size: 12px;")

    def _render_free_models_list(self, entries: list):
        from utils.config_manager import CLOUD_PROVIDER_METADATA, ConfigManager, get_cloud_key_for_preset

        cfg = ConfigManager.load_config()
        cloud_cfg = dict(cfg.get("cloud_api") or {})

        layout = self.free_models_list_layout
        while layout.count() > 0:
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._free_model_cards = []

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            model_id = str(entry.get("model_id") or "").strip()
            display_name = str(entry.get("display_name") or model_id).strip()
            preset = str(entry.get("preset") or "openrouter").strip().lower()
            provider_label = str(entry.get("provider_label") or preset or "API").strip()
            ctx_len = int(entry.get("context_length") or 32768)
            ctx_k = f"{ctx_len // 1024}K" if ctx_len >= 1024 else str(ctx_len)
            key_url = str(
                entry.get("key_url")
                or CLOUD_PROVIDER_METADATA.get(preset, {}).get("key_url")
                or ""
            ).strip()
            requires_key = bool(entry.get("requires_key", True))
            has_prov_key = (not requires_key) or bool(get_cloud_key_for_preset(cloud_cfg, preset))

            card = QFrame(self.free_models_container)
            card.setProperty("class", "FreeModelCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 10, 14, 10)
            row.setSpacing(10)

            info_col = QVBoxLayout()
            info_col.setSpacing(4)

            lbl_name = BodyLabel(display_name, card)
            lbl_name.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 13px;")
            lbl_name.setWordWrap(True)
            lbl_name.setMinimumWidth(0)
            info_col.addWidget(lbl_name)

            title_row = QHBoxLayout()
            title_row.setSpacing(6)

            badge = CaptionLabel("FREE", card)
            badge.setStyleSheet(
                "background-color: rgba(16, 185, 129, 0.18); color: #10B981; "
                "border: 1px solid rgba(16, 185, 129, 0.45); border-radius: 4px; "
                "padding: 1px 6px; font-weight: 700; font-size: 10px;"
            )
            title_row.addWidget(badge)

            key_badge = CaptionLabel("✅ Ключ готов" if has_prov_key else "🔑 Нужен ключ", card)
            key_badge.setStyleSheet(
                (
                    "background-color: rgba(16, 185, 129, 0.12); color: #34D399; "
                    "border: 1px solid rgba(16, 185, 129, 0.35); border-radius: 4px; padding: 1px 6px; font-size: 10px;"
                )
                if has_prov_key
                else (
                    "background-color: rgba(245, 158, 11, 0.14); color: #FBBF24; "
                    "border: 1px solid rgba(245, 158, 11, 0.35); border-radius: 4px; padding: 1px 6px; font-size: 10px;"
                )
            )
            title_row.addWidget(key_badge)
            title_row.addStretch(1)
            info_col.addLayout(title_row)

            key_hint = (
                "бесплатный API-ключ сохранён"
                if (requires_key and has_prov_key)
                else ("бесплатный API-ключ без карты" if requires_key else "без ключа")
            )
            lbl_meta = CaptionLabel(f"{provider_label} • {ctx_k} ctx • {model_id} ({key_hint})", card)
            lbl_meta.setStyleSheet("color: #94A3B8; font-size: 11px;")
            lbl_meta.setWordWrap(True)
            lbl_meta.setMinimumWidth(0)
            info_col.addWidget(lbl_meta)

            row.addLayout(info_col, 1)

            btn_col = QVBoxLayout()
            btn_col.setSpacing(6)
            btn_col.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)

            btn_pick = PushButton("Выбрать и сделать активной", card)
            btn_pick.setFixedWidth(185)
            btn_pick.clicked.connect(lambda _=False, e=dict(entry): self._select_free_cloud_model(e))
            btn_col.addWidget(btn_pick)

            if key_url and not has_prov_key:
                btn_get_key = PushButton("Получить ключ ↗", card)
                btn_get_key.setFixedWidth(185)
                btn_get_key.clicked.connect(lambda _=False, u=key_url: self._open_external_url(u))
                btn_col.addWidget(btn_get_key)

            row.addLayout(btn_col)

            card._search_blob = f"{display_name} {model_id} {provider_label}".lower()
            card._has_prov_key = has_prov_key
            card._model_entry = dict(entry)
            self._free_model_cards.append(card)
            layout.addWidget(card)

        layout.addStretch(1)
        self._filter_free_models_list(self.edit_free_search.text() if hasattr(self, "edit_free_search") else "")
        if hasattr(self, "cloud_sub_stack") and isinstance(self.cloud_sub_stack, _AutoHeightStackedWidget):
            self.cloud_sub_stack.sync_active_height()

    def _filter_free_models_list(self, query: str):
        q = (query or "").strip().lower()
        only_ready = bool(
            hasattr(self, "combo_free_filter")
            and self.combo_free_filter.currentData() == "ready"
        )
        for card in getattr(self, "_free_model_cards", []):
            blob = getattr(card, "_search_blob", "")
            has_k = getattr(card, "_has_prov_key", True)
            visible = (not q or q in blob) and (not only_ready or has_k)
            card.setVisible(visible)

    def _select_free_cloud_model(self, entry: Dict[str, Any]):
        from utils.config_manager import (
            CLOUD_PRESET_BASE_URLS,
            CLOUD_PROVIDER_METADATA,
            ConfigManager,
            dpapi_encrypt,
            get_cloud_key_for_preset,
            make_cloud_model_ref,
            upsert_saved_cloud_model,
        )

        model_id = str(entry.get("model_id") or "").strip()
        if not model_id:
            return
        display_name = str(entry.get("display_name") or model_id).strip() or model_id
        preset = str(entry.get("preset") or "openrouter").strip().lower() or "openrouter"
        base_url = str(entry.get("base_url") or CLOUD_PRESET_BASE_URLS.get(preset) or "").strip().rstrip("/")
        try:
            ctx_len = max(4096, int(entry.get("context_length") or 65536))
        except (ValueError, TypeError):
            ctx_len = 65536

        cfg = ConfigManager.load_config()
        cloud_cfg = dict(cfg.get("cloud_api") or {})
        preset_plain_key = get_cloud_key_for_preset(cloud_cfg, preset)
        keys_map = cloud_cfg.get("api_keys_by_preset") if isinstance(cloud_cfg.get("api_keys_by_preset"), dict) else {}
        preset_enc_key = str(keys_map.get(preset) or "").strip()
        if not preset_enc_key and preset_plain_key:
            preset_enc_key = dpapi_encrypt(preset_plain_key)

        # Подставляем значения в контролы вкладки «Подключение и модель»
        preset_idx = next(
            (i for i, (pid, _, _) in enumerate(CLOUD_PROVIDER_PRESETS) if pid == preset),
            -1,
        )
        if preset_idx >= 0:
            self.combo_cloud_preset.blockSignals(True)
            self.combo_cloud_preset.setCurrentIndex(preset_idx)
            self.combo_cloud_preset.blockSignals(False)
        self._update_cloud_get_key_button(preset)
        if base_url:
            self.edit_cloud_url.setText(base_url)

        self._cloud_saved_enc_key = preset_enc_key
        p_label = str(CLOUD_PROVIDER_METADATA.get(preset, {}).get("label") or preset)
        self.edit_cloud_api_key.setPlaceholderText(
            f"Ключ {p_label} сохранён в DPAPI (введите новый для замены)"
            if preset_plain_key
            else f"Вставьте API-ключ {p_label}..."
        )

        self._cloud_model_meta[model_id] = {
            "display_name": display_name,
            "context_length": ctx_len,
            "preset": preset,
        }
        existing_items = [self.combo_cloud_model.itemText(i).strip() for i in range(self.combo_cloud_model.count())]
        self.combo_cloud_model.blockSignals(True)
        if model_id not in existing_items:
            self.combo_cloud_model.addItem(model_id)
        self.combo_cloud_model.setText(model_id)
        self.combo_cloud_model.blockSignals(False)
        self._set_cloud_context_value(ctx_len)

        ref = make_cloud_model_ref(preset, model_id)
        cloud_cfg["preset"] = preset
        if base_url:
            cloud_cfg["base_url"] = base_url
        if preset_enc_key or keys_map:
            cloud_cfg["api_key"] = preset_enc_key
        cloud_cfg["model_id"] = model_id
        cloud_cfg["active_model"] = ref
        cloud_cfg["model_display_name"] = display_name
        cloud_cfg["context_length"] = ctx_len

        cached = list(cloud_cfg.get("cached_models") or [])
        if model_id not in cached:
            cached.insert(0, model_id)
        cloud_cfg["cached_models"] = cached[:200]

        upsert_saved_cloud_model(
            cloud_cfg,
            {
                "ref": ref,
                "model_id": model_id,
                "display_name": display_name,
                "preset": preset,
                "base_url": base_url or str(cloud_cfg.get("base_url") or ""),
                "context_length": ctx_len,
                "is_free": True,
            },
        )

        from utils.config_manager import sync_cloud_active_model_to_modes
        cfg["cloud_api"] = cloud_cfg
        sync_cloud_active_model_to_modes(cfg, ref)
        ConfigManager.save_config(cfg)
        self._sync_cloud_config_to_window(cloud_cfg, full_cfg=cfg)
        self._update_active_cloud_model_label(display_name, model_id)
        self._refresh_quick_key_row_statuses(cloud_cfg)

        eff_key = self._resolve_effective_cloud_key()
        mismatch = _detect_cloud_key_provider_mismatch(
            str(cloud_cfg.get("base_url") or ""),
            eff_key,
        )
        if mismatch:
            show_toast(
                self,
                "Проверьте API-ключ",
                f"Выбрана модель {display_name}, но ключ не совпадает с провайдером: {mismatch}",
                kind="warning",
            )
            return

        if entry.get("requires_key", True) and not eff_key:
            key_url = str(
                entry.get("key_url") or CLOUD_PROVIDER_METADATA.get(preset, {}).get("key_url") or ""
            ).strip()
            hint = f" (ссылка: {key_url})" if key_url else ""
            show_toast(
                self,
                "Нужен бесплатный API-ключ",
                f"Модель {display_name} выбрана. Получите и вставьте ключ {p_label}{hint}.",
                kind="warning",
            )
            return

        show_toast(
            self,
            "Облачная модель выбрана",
            f"Выбрана облачная модель: {display_name}",
            kind="success",
        )

    def _on_cloud_preset_changed(self, index: int):
        if not (0 <= index < len(CLOUD_PROVIDER_PRESETS)):
            return
        from utils.config_manager import CLOUD_PROVIDER_METADATA, ConfigManager, get_cloud_key_for_preset

        pid, label, default_url = CLOUD_PROVIDER_PRESETS[index]
        if pid != "custom" and default_url:
            self.edit_cloud_url.setText(default_url)
        self._update_cloud_get_key_button(pid)

        cfg = ConfigManager.load_config()
        cloud_cfg = dict(cfg.get("cloud_api") or {})
        keys_map = cloud_cfg.get("api_keys_by_preset") if isinstance(cloud_cfg.get("api_keys_by_preset"), dict) else {}
        plain_k = get_cloud_key_for_preset(cloud_cfg, pid)
        self._cloud_saved_enc_key = str(keys_map.get(pid) or (cloud_cfg.get("api_key") if pid == cloud_cfg.get("preset") else "") or "").strip()
        if not self.edit_cloud_api_key.text().strip():
            self.edit_cloud_api_key.setPlaceholderText(
                f"Ключ {label} сохранён в DPAPI (введите новый для замены)"
                if plain_k
                else f"Вставьте API-ключ {label}..."
            )
        self._populate_cloud_model_combo_for_preset(pid, cloud_cfg)
        cur_mid = self.combo_cloud_model.currentText().strip()
        if cur_mid:
            self._on_cloud_model_text_changed(cur_mid)

        if plain_k and not os.environ.get("PYTEST_CURRENT_TEST"):
            self._on_cloud_test_clicked(auto=True)

    def _resolve_effective_cloud_key(self) -> str:
        from utils.config_manager import dpapi_decrypt, sanitize_api_key_input
        entered = sanitize_api_key_input(self.edit_cloud_api_key.text())
        if entered:
            return entered
        return sanitize_api_key_input(dpapi_decrypt(getattr(self, "_cloud_saved_enc_key", "")))

    def _on_cloud_test_clicked(self, auto: bool = False):
        if getattr(self, "_cloud_fetch_worker", None) and self._cloud_fetch_worker.isRunning():
            return
        base_url = self.edit_cloud_url.text().strip()
        api_key = self._resolve_effective_cloud_key()
        if auto and (not api_key or not base_url.startswith(("http://", "https://"))):
            return
        idx_preset = self.combo_cloud_preset.currentIndex()
        preset_id = (
            CLOUD_PROVIDER_PRESETS[idx_preset][0]
            if 0 <= idx_preset < len(CLOUD_PROVIDER_PRESETS)
            else ""
        )
        self._cloud_test_silent = bool(auto)
        self.btn_cloud_test.setEnabled(False)
        self.lbl_cloud_status.setText("⏳ Проверка подключения и загрузка доступных моделей (/models)...")
        self.lbl_cloud_status.setStyleSheet("color: #38BDF8; font-size: 12px;")

        worker = _CloudModelsFetchWorker(base_url=base_url, api_key=api_key, timeout=10.0, preset=preset_id)
        self._cloud_fetch_worker = worker
        worker.finished_sig.connect(self._on_cloud_fetch_finished)
        worker.start()

    def _on_cloud_fetch_finished(self, ok: bool, models: list, message: str):
        from utils.config_manager import (
            ConfigManager,
            get_available_cloud_model_refs,
            infer_cloud_model_context,
        )

        self.btn_cloud_test.setEnabled(True)
        silent = bool(getattr(self, "_cloud_test_silent", False))
        self._cloud_test_silent = False

        worker = getattr(self, "_cloud_fetch_worker", None)
        worker_preset = ""
        if worker is not None:
            worker_preset = str(getattr(worker, "_preset", "") or "").strip().lower()
            fetched_meta = getattr(worker, "fetched_meta", None)
            if isinstance(fetched_meta, dict):
                self._cloud_model_meta.update(fetched_meta)
            try:
                worker.deleteLater()
            except Exception:
                pass
            self._cloud_fetch_worker = None

        idx_preset = self.combo_cloud_preset.currentIndex()
        preset_id = (
            worker_preset
            or (CLOUD_PROVIDER_PRESETS[idx_preset][0] if 0 <= idx_preset < len(CLOUD_PROVIDER_PRESETS) else "custom")
        )

        if ok:
            self.lbl_cloud_status.setText(f"✅ {message}")
            self.lbl_cloud_status.setStyleSheet("color: #10B981; font-size: 12px;")
            current_text = self.combo_cloud_model.currentText().strip()
            self.combo_cloud_model.blockSignals(True)
            self.combo_cloud_model.clear()
            if models:
                self.combo_cloud_model.addItems(models)
                if current_text and current_text in models:
                    self.combo_cloud_model.setText(current_text)
                else:
                    self.combo_cloud_model.setText(models[0])
            else:
                self.combo_cloud_model.clearEditText() if hasattr(self.combo_cloud_model, "clearEditText") else self.combo_cloud_model.setText("")
            self.combo_cloud_model.blockSignals(False)

            chosen = self.combo_cloud_model.currentText().strip()
            if chosen:
                self._on_cloud_model_text_changed(chosen)

            try:
                cfg = ConfigManager.load_config()
                cloud_cfg = dict(cfg.get("cloud_api") or {})
                models_by_preset = dict(cloud_cfg.get("models_by_preset") or {})
                preset_list = []
                for mid in models[:150]:
                    meta = self._cloud_model_meta.get(mid, {})
                    ctx_v = int(meta.get("context_length") or 0) or infer_cloud_model_context(mid, fallback=65536)
                    preset_list.append({
                        "model_id": mid,
                        "display_name": str(meta.get("display_name") or mid).strip() or mid,
                        "context_length": ctx_v,
                        "preset": preset_id,
                        "base_url": str(meta.get("base_url") or self.edit_cloud_url.text().strip().rstrip("/")),
                    })
                models_by_preset[preset_id] = preset_list
                cloud_cfg["models_by_preset"] = models_by_preset
                cfg["cloud_api"] = cloud_cfg
                get_available_cloud_model_refs(cfg, prune=True)
                ConfigManager.save_config(cfg)
                self._sync_cloud_config_to_window(cfg["cloud_api"], full_cfg=cfg)
                self._update_active_cloud_model_label(
                    str(cfg["cloud_api"].get("model_display_name") or ""),
                    str(cfg["cloud_api"].get("model_id") or ""),
                )
            except Exception:
                pass
            if not silent:
                show_toast(self, "Облачные модели", message, kind="success")
        else:
            self.lbl_cloud_status.setText(f"⚠️ {message}")
            self.lbl_cloud_status.setStyleSheet("color: #F59E0B; font-size: 12px;")
            self.combo_cloud_model.blockSignals(True)
            self.combo_cloud_model.clear()
            self.combo_cloud_model.clearEditText() if hasattr(self.combo_cloud_model, "clearEditText") else self.combo_cloud_model.setText("")
            self.combo_cloud_model.blockSignals(False)
            try:
                cfg = ConfigManager.load_config()
                cloud_cfg = dict(cfg.get("cloud_api") or {})
                models_by_preset = dict(cloud_cfg.get("models_by_preset") or {})
                models_by_preset[preset_id] = []
                cloud_cfg["models_by_preset"] = models_by_preset
                cfg["cloud_api"] = cloud_cfg
                get_available_cloud_model_refs(cfg, prune=True)
                ConfigManager.save_config(cfg)
                self._sync_cloud_config_to_window(cfg["cloud_api"], full_cfg=cfg)
                self._update_active_cloud_model_label(
                    str(cfg["cloud_api"].get("model_display_name") or ""),
                    str(cfg["cloud_api"].get("model_id") or ""),
                )
            except Exception:
                pass
            if not silent:
                show_toast(self, "Ошибка подключения", message, kind="error")

    def _sync_cloud_config_to_window(
        self,
        new_cloud_cfg: Dict[str, Any],
        full_cfg: Optional[Dict[str, Any]] = None,
    ):
        if self.window is not None:
            if hasattr(self.window, "app_config") and isinstance(self.window.app_config, dict):
                self.window.app_config["cloud_api"] = dict(new_cloud_cfg)
                if isinstance(full_cfg, dict):
                    for k in (
                        "active_model",
                        "assistant_model_name",
                        "rp_model_name",
                        "roleplay_model_name",
                        "engineer_model_name",
                        "engineer_model",
                    ):
                        if k in full_cfg:
                            self.window.app_config[k] = full_cfg[k]
                elif bool(new_cloud_cfg.get("enabled", False)):
                    from utils.config_manager import sync_cloud_active_model_to_modes
                    active_ref = str(new_cloud_cfg.get("active_model") or "").strip()
                    if active_ref:
                        sync_cloud_active_model_to_modes(self.window.app_config, active_ref)
                if bool(new_cloud_cfg.get("enabled", False)) and new_cloud_cfg.get("active_model"):
                    active_ref = str(new_cloud_cfg["active_model"]).strip()
                    self.window.active_lms_model = active_ref
                    curr_sess = getattr(self.window, "current_session", None)
                    if isinstance(curr_sess, dict) and curr_sess.get("model_id") != active_ref:
                        curr_sess["model_id"] = active_ref
                        save_fn = getattr(self.window, "_save_current_session", None)
                        if callable(save_fn):
                            try:
                                save_fn()
                            except Exception:
                                pass
            if hasattr(self.window, "statusBar") and callable(self.window.statusBar):
                sb = self.window.statusBar()
                if sb and hasattr(sb, "refresh_llm_cloud_status"):
                    sb.refresh_llm_cloud_status(getattr(self.window, "app_config", None))

    @staticmethod
    def _resolve_local_mode_model_from_cfg(cfg: Dict[str, Any], mode_name: str) -> str:
        from utils.config_manager import get_mode_model_from_config, is_cloud_model_ref
        probe_cfg = dict(cfg or {})
        cloud_block = dict(probe_cfg.get("cloud_api") or {})
        cloud_block["enabled"] = False
        probe_cfg["cloud_api"] = cloud_block
        cand_str = get_mode_model_from_config(probe_cfg, mode_name)
        if not cand_str or is_cloud_model_ref(cand_str):
            return ""
        return cand_str

    def _restore_current_session_to_local_mode_model(self, cfg: Dict[str, Any]) -> None:
        win = getattr(self, "window", None)
        if win is None:
            return
        curr_sess = getattr(win, "current_session", None)
        if not isinstance(curr_sess, dict):
            return
        from utils.config_manager import is_cloud_model_ref
        if not is_cloud_model_ref(curr_sess.get("model_id")):
            return
        sess_mode = (
            curr_sess.get("mode")
            or curr_sess.get("type")
            or getattr(win, "current_mode", None)
            or "assistant"
        )
        local_model = self._resolve_local_mode_model_from_cfg(cfg, str(sess_mode))
        if not local_model:
            return
        curr_sess["model_id"] = local_model
        if hasattr(win, "active_lms_model"):
            win.active_lms_model = local_model
        if hasattr(win, "lm_combo") and win.lm_combo:
            win.lm_combo.blockSignals(True)
            try:
                idx = win.lm_combo.findText(local_model)
                if idx >= 0:
                    win.lm_combo.setCurrentIndex(idx)
                else:
                    win.lm_combo.addItem(local_model)
                    win.lm_combo.setCurrentIndex(win.lm_combo.count() - 1)
            finally:
                win.lm_combo.blockSignals(False)
        save_fn = getattr(win, "_save_current_session", None)
        if callable(save_fn):
            save_fn()
        else:
            try:
                from services.session_manager import SessionManager
                SessionManager.get_instance().save_session(curr_sess)
            except Exception:
                pass

    def _on_cloud_enabled_toggled(self, checked: bool):
        from utils.config_manager import (
            ConfigManager,
            dpapi_decrypt,
            make_cloud_model_ref,
            sync_cloud_active_model_to_modes,
        )
        try:
            cfg = ConfigManager.load_config()
            cloud_cfg = dict(cfg.get("cloud_api") or {})
            cloud_cfg["enabled"] = bool(checked)
            cfg["cloud_api"] = cloud_cfg
            if checked:
                mid = str(cloud_cfg.get("model_id") or "").strip()
                pid = str(cloud_cfg.get("preset") or "openrouter").strip().lower()
                ref = make_cloud_model_ref(pid, mid) if mid else str(cloud_cfg.get("active_model") or "").strip()
                if ref:
                    sync_cloud_active_model_to_modes(cfg, ref)
            else:
                self._restore_current_session_to_local_mode_model(cfg)
            ConfigManager.save_config(cfg)
            self._sync_cloud_config_to_window(cloud_cfg, full_cfg=cfg)
            if checked:
                has_key = bool(self.edit_cloud_api_key.text().strip() or dpapi_decrypt(cloud_cfg.get("api_key", "")))
                has_url = bool(self.edit_cloud_url.text().strip())
                has_model = bool(self.combo_cloud_model.currentText().strip())
                if not (has_key and has_url and has_model):
                    show_toast(
                        self,
                        "Режим API включён",
                        "Заполните Base URL, API Key, Model ID и нажмите «Сохранить».",
                        kind="warning",
                    )
                else:
                    show_toast(self, "Режим API включён", "Запросы LLM направлены в облачный API.", kind="info")
            else:
                show_toast(self, "Локальный режим", "Переключено на локальный движок llama-server.", kind="info")
        except Exception as exc:
            show_toast(self, "Ошибка", f"Не удалось обновить режим API: {exc}", kind="error")

    def _on_cloud_save_clicked(self):
        from utils.config_manager import (
            CLOUD_PROVIDER_METADATA,
            ConfigManager,
            dpapi_decrypt,
            get_cloud_model_display_name,
            make_cloud_model_ref,
            set_cloud_key_for_preset,
            upsert_saved_cloud_model,
        )

        idx_preset = self.combo_cloud_preset.currentIndex()
        preset_id = (
            CLOUD_PROVIDER_PRESETS[idx_preset][0]
            if 0 <= idx_preset < len(CLOUD_PROVIDER_PRESETS)
            else "custom"
        )
        base_url = self.edit_cloud_url.text().strip().rstrip("/")
        model_id = self.combo_cloud_model.currentText().strip()
        from utils.config_manager import sanitize_api_key_input
        raw_new_key = sanitize_api_key_input(self.edit_cloud_api_key.text())

        existing_cfg = ConfigManager.load_config()
        existing_cloud = dict(existing_cfg.get("cloud_api") or {})
        keys_map = dict(existing_cloud.get("api_keys_by_preset") or {})

        if raw_new_key:
            temp_cfg = {"preset": preset_id, "api_keys_by_preset": dict(keys_map)}
            try:
                stored_enc_key = set_cloud_key_for_preset(
                    temp_cfg, preset_id, raw_new_key, allow_plaintext_fallback=False
                )
            except Exception as exc:
                show_toast(self, "Ошибка шифрования", str(exc), kind="error")
                return
            keys_map = temp_cfg["api_keys_by_preset"]
            self._cloud_saved_enc_key = stored_enc_key
            self.edit_cloud_api_key.clear()
            p_label = str(CLOUD_PROVIDER_METADATA.get(preset_id, {}).get("label") or preset_id)
            self.edit_cloud_api_key.setPlaceholderText(
                f"Ключ {p_label} сохранён в DPAPI (введите новый для замены)"
            )
        else:
            stored_enc_key = getattr(self, "_cloud_saved_enc_key", "") or str(keys_map.get(preset_id) or "")
            if stored_enc_key and preset_id not in keys_map:
                keys_map[preset_id] = stored_enc_key

        ctx_idx = self.combo_cloud_ctx.currentIndex()
        ctx_val = (
            CLOUD_CONTEXT_PRESETS[ctx_idx][1]
            if 0 <= ctx_idx < len(CLOUD_CONTEXT_PRESETS)
            else 65536
        )

        cached_models = [
            self.combo_cloud_model.itemText(i).strip()
            for i in range(self.combo_cloud_model.count())
            if self.combo_cloud_model.itemText(i).strip()
        ]
        if model_id and model_id not in cached_models:
            cached_models.insert(0, model_id)

        meta_entry = self._cloud_model_meta.get(model_id, {})
        ref = make_cloud_model_ref(preset_id, model_id) if model_id else ""
        resolved_disp = (
            str(meta_entry.get("display_name") or "").strip()
            or (get_cloud_model_display_name(ref, existing_cfg) if ref else "")
            or model_id
        )

        requires_key = bool(CLOUD_PROVIDER_METADATA.get(preset_id, {}).get("requires_key", True))
        plain_key = dpapi_decrypt(stored_enc_key)
        has_plain_key = bool(plain_key)

        models_by_preset = dict(existing_cloud.get("models_by_preset") or {})
        existing_live_list = models_by_preset.get(preset_id)
        if requires_key and not has_plain_key:
            models_by_preset.pop(preset_id, None)
        elif isinstance(existing_live_list, list) and existing_live_list and preset_id != "custom":
            pass
        elif cached_models:
            models_by_preset[preset_id] = [
                {
                    "model_id": mid,
                    "display_name": str(self._cloud_model_meta.get(mid, {}).get("display_name") or mid).strip() or mid,
                    "context_length": int(self._cloud_model_meta.get(mid, {}).get("context_length") or ctx_val or 65536),
                    "preset": preset_id,
                    "base_url": base_url,
                }
                for mid in cached_models[:150]
            ]

        enabled = bool(self.switch_cloud_enabled.isChecked())
        new_cloud_cfg = {
            "enabled": enabled,
            "preset": preset_id,
            "base_url": base_url,
            "api_key": stored_enc_key,
            "api_keys_by_preset": keys_map,
            "model_id": model_id,
            "active_model": ref,
            "model_display_name": resolved_disp,
            "context_length": int(ctx_val),
            "cached_models": cached_models[:200],
            "models_by_preset": models_by_preset,
            "saved_models": list(existing_cloud.get("saved_models") or []),
        }
        if model_id and (has_plain_key or not requires_key):
            upsert_saved_cloud_model(
                new_cloud_cfg,
                {
                    "ref": ref,
                    "model_id": model_id,
                    "display_name": resolved_disp,
                    "preset": preset_id,
                    "base_url": base_url,
                    "context_length": int(ctx_val),
                    "is_free": model_id.endswith(":free"),
                },
            )

        from utils.config_manager import get_available_cloud_model_refs, sync_cloud_active_model_to_modes
        existing_cfg["cloud_api"] = new_cloud_cfg
        get_available_cloud_model_refs(existing_cfg, prune=True)
        final_ref = str(existing_cfg["cloud_api"].get("active_model") or "").strip()
        if final_ref:
            sync_cloud_active_model_to_modes(existing_cfg, final_ref)
        ConfigManager.save_config(existing_cfg)
        self._sync_cloud_config_to_window(existing_cfg["cloud_api"], full_cfg=existing_cfg)
        self._update_active_cloud_model_label(
            str(existing_cfg["cloud_api"].get("model_display_name") or resolved_disp),
            str(existing_cfg["cloud_api"].get("model_id") or model_id),
        )
        self._refresh_quick_key_row_statuses(existing_cfg["cloud_api"])

        mismatch = _detect_cloud_key_provider_mismatch(base_url, plain_key) if has_plain_key else None
        if enabled and not (base_url and has_plain_key and model_id):
            show_toast(
                self,
                "Сохранено с предупреждением",
                "Профиль сохранён, но для работы по API заполните Base URL, API Key и Model ID.",
                kind="warning",
            )
        elif mismatch:
            self.lbl_cloud_status.setText(f"⚠️ {mismatch}")
            self.lbl_cloud_status.setStyleSheet("color: #F59E0B; font-size: 12px;")
            show_toast(self, "Несоответствие ключа и провайдера", mismatch, kind="warning")
        else:
            self.lbl_cloud_status.setText("✅ Настройки облачных моделей сохранены.")
            self.lbl_cloud_status.setStyleSheet("color: #10B981; font-size: 12px;")
            show_toast(self, "Настройка облачных моделей", "Настройки успешно сохранены.", kind="success")

    # =========================================================================
    # Страница 6: Облачные модели генерации изображения (замена SD WebUI Forge)
    # =========================================================================
    def _build_quick_key_rows_into(
        self,
        quick_box: QWidget,
        quick_lay: QVBoxLayout,
        presets: tuple,
        metadata_map: Dict[str, Dict[str, Any]],
        section_cfg: Dict[str, Any],
        target_rows_dict: Dict[str, Dict[str, Any]],
        on_apply_fn,
    ):
        from utils.config_manager import get_cloud_key_for_preset
        for q_pid in presets:
            pmeta = metadata_map.get(q_pid, {})
            q_label = str(pmeta.get("label") or q_pid)
            q_url = str(pmeta.get("key_url") or "")
            q_note = str(pmeta.get("free_tier_note") or "")
            has_q_key = bool(get_cloud_key_for_preset(section_cfg, q_pid))

            q_row = QHBoxLayout()
            q_row.setSpacing(6)

            lbl_prov = CaptionLabel(f"{q_label}", quick_box)
            lbl_prov.setFixedWidth(135)
            lbl_prov.setWordWrap(True)
            lbl_prov.setStyleSheet("color: #E2E8F0; font-weight: 600; font-size: 12px;")
            lbl_prov.setToolTip(q_note)
            q_row.addWidget(lbl_prov)

            lbl_state = CaptionLabel("✅ Готов" if has_q_key else "Нужен ключ", quick_box)
            lbl_state.setFixedWidth(78)
            lbl_state.setStyleSheet(
                f"color: {'#10B981' if has_q_key else '#F59E0B'}; font-size: 11px; font-weight: 600;"
            )
            lbl_state.setToolTip(q_note)
            q_row.addWidget(lbl_state)

            btn_link = PushButton("Получить ↗", quick_box)
            btn_link.setFixedWidth(104)
            btn_link.clicked.connect(lambda _=False, u=q_url: self._open_external_url(u))
            q_row.addWidget(btn_link)

            edit_qkey = PasswordLineEdit(quick_box)
            edit_qkey.setMinimumWidth(90)
            edit_qkey.setPlaceholderText("Ключ сохранён (заменить...)" if has_q_key else "Вставьте ключ...")
            self._bind_api_key_sanitizer(edit_qkey)
            q_row.addWidget(edit_qkey, 1)

            btn_apply = PushButton("Применить", quick_box)
            btn_apply.setFixedWidth(92)
            btn_apply.clicked.connect(lambda _=False, pid=q_pid, ed=edit_qkey: on_apply_fn(pid, ed))
            q_row.addWidget(btn_apply)

            target_rows_dict[q_pid] = {"label_state": lbl_state, "edit": edit_qkey}
            quick_lay.addLayout(q_row)

    def _build_cloud_image_page(self):
        from utils.config_manager import (
            CLOUD_IMAGE_PROVIDER_METADATA,
            ConfigManager,
            get_cloud_image_key_for_preset,
        )

        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget()
        container.setMinimumWidth(0)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(14)

        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)
        hdr_icon = IconWidget(FIF.PHOTO, container)
        hdr_icon.setFixedSize(22, 22)
        hdr_row.addWidget(hdr_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr = SubtitleLabel("Облачные модели генерации изображения", container)
        hdr.setWordWrap(True)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        hdr_row.addWidget(hdr, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(hdr_row)

        desc = CaptionLabel(
            "Облачная генерация артов, фонов сцен и иллюстраций (Cloudflare Workers AI, Pollinations, Hugging Face, Gemini Nano Banana, OpenRouter, Together, OpenAI) вместо локального SD WebUI Forge",
            container,
        )
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 2px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        cfg = ConfigManager.load_config()
        cloud_img_cfg = dict(cfg.get("cloud_image_api") or {})
        cur_preset = str(cloud_img_cfg.get("preset") or "cloudflare").strip().lower()
        cur_plain_key = get_cloud_image_key_for_preset(cloud_img_cfg, cur_preset)
        keys_map = cloud_img_cfg.get("api_keys_by_preset") if isinstance(cloud_img_cfg.get("api_keys_by_preset"), dict) else {}
        self._cloud_img_saved_enc_key = str(keys_map.get(cur_preset) or cloud_img_cfg.get("api_key") or "").strip()
        self._cloud_img_model_meta: Dict[str, Dict[str, Any]] = {}
        self._free_image_models_catalog: list = list(CURATED_FREE_CLOUD_IMAGE_MODELS)
        self._free_image_model_cards: list = []
        self._free_img_tab_auto_fetched: bool = False
        self._cloud_img_tab_auto_fetched: bool = False
        self._cloud_img_test_silent: bool = False
        self._quick_image_key_rows: Dict[str, Dict[str, Any]] = {}
        has_saved_key = bool(cur_plain_key)

        self._cloud_img_key_debounce_timer = QTimer(self)
        self._cloud_img_key_debounce_timer.setSingleShot(True)
        self._cloud_img_key_debounce_timer.setInterval(750)
        self._cloud_img_key_debounce_timer.timeout.connect(lambda: self._on_cloud_image_test_clicked(auto=True))

        self.lbl_active_cloud_image_model = QLabel(container)
        self.lbl_active_cloud_image_model.setObjectName("ActiveCloudImageModelLabel")
        self.lbl_active_cloud_image_model.setWordWrap(True)
        self.lbl_active_cloud_image_model.setStyleSheet(
            "background-color: rgba(168, 85, 247, 0.10); "
            "border: 1px solid rgba(168, 85, 247, 0.30); "
            "border-radius: 8px; padding: 8px 12px; "
            "color: #E2E8F0; font-size: 12px; font-weight: 600;"
        )
        init_mid = str(cloud_img_cfg.get("model_id") or "").strip()
        init_disp = str(cloud_img_cfg.get("model_display_name") or "").strip() or init_mid
        self._update_active_cloud_image_model_label(init_disp, init_mid)
        layout.addWidget(self.lbl_active_cloud_image_model)

        group_mode = SettingCardGroup("Режим генерации изображений", container)
        self.switch_cloud_image_enabled = SwitchSettingCard(
            icon=FIF.PHOTO,
            title="Облачная генерация изображений (вместо SD Forge)",
            content="При включении все арты и фоны сцен создаются в облаке без запуска SD Forge и без выгрузки локальной LLM из VRAM.",
            parent=group_mode,
        )
        self.switch_cloud_image_enabled.blockSignals(True)
        self.switch_cloud_image_enabled.setChecked(bool(cloud_img_cfg.get("enabled", False)))
        self.switch_cloud_image_enabled.blockSignals(False)
        self.switch_cloud_image_enabled.checkedChanged.connect(self._on_cloud_image_enabled_toggled)
        self._configure_wrapping_setting_card(self.switch_cloud_image_enabled)
        group_mode.addSettingCard(self.switch_cloud_image_enabled)
        layout.addWidget(group_mode)

        self.cloud_img_sub_nav = SegmentedWidget(container)
        self.cloud_img_sub_stack = _AutoHeightStackedWidget(container)

        self.cloud_img_sub_nav.addItem(
            routeKey="img_connection",
            text="Подключение и модель",
            onClick=lambda: self._switch_cloud_image_subtab(0),
        )
        self.cloud_img_sub_nav.addItem(
            routeKey="img_free",
            text="Бесплатные модели",
            onClick=lambda: self._switch_cloud_image_subtab(1),
        )
        self.cloud_img_sub_nav.setCurrentItem("img_connection")
        layout.addWidget(self.cloud_img_sub_nav)
        layout.addWidget(self.cloud_img_sub_stack, 1)

        # --- Подвкладка 0: Подключение и модель ---
        conn_w = QWidget(container)
        conn_l = QVBoxLayout(conn_w)
        conn_l.setContentsMargins(0, 4, 0, 0)
        conn_l.setSpacing(12)

        # Пошаговая плашка-инструкция для Cloudflare Workers AI
        self.cf_image_guide_box = QFrame(conn_w)
        self.cf_image_guide_box.setProperty("class", "FreeModelCard")
        self.cf_image_guide_box.setStyleSheet(
            "background-color: rgba(56, 189, 248, 0.08); "
            "border: 1px solid rgba(56, 189, 248, 0.28); "
            "border-radius: 8px;"
        )
        cf_guide_lay = QVBoxLayout(self.cf_image_guide_box)
        cf_guide_lay.setContentsMargins(12, 10, 12, 10)
        cf_guide_lay.setSpacing(8)

        cf_guide_top = QHBoxLayout()
        cf_guide_top.setSpacing(10)
        self.btn_cf_image_open_portal = PushButton(
            "1. Открыть Cloudflare Workers AI и создать токен ↗",
            self.cf_image_guide_box,
        )
        self.btn_cf_image_open_portal.clicked.connect(
            lambda _=False: self._open_external_url(
                "https://dash.cloudflare.com/?to=/:account/ai/workers-ai/api-quick-start"
            )
        )
        cf_guide_top.addWidget(self.btn_cf_image_open_portal)
        cf_guide_top.addStretch(1)
        cf_guide_lay.addLayout(cf_guide_top)

        self.lbl_cf_image_guide = CaptionLabel(
            "1. Откройте кабинет Cloudflare по кнопке выше → нажмите «Use Workers AI REST API» → «Create a Workers AI API Token».\n"
            "2. Скопируйте ссылку из адресной строки браузера (или 32-символьный Account ID) и вставьте в поле ниже.\n"
            "3. Вставьте созданный токен в поле «Workers AI API Token» и нажмите «Проверить и загрузить модели» → «Сохранить».",
            self.cf_image_guide_box,
        )
        self.lbl_cf_image_guide.setWordWrap(True)
        self.lbl_cf_image_guide.setStyleSheet("color: #CBD5E1; font-size: 12px;")
        cf_guide_lay.addWidget(self.lbl_cf_image_guide)
        conn_l.addWidget(self.cf_image_guide_box)

        group_conn = SettingCardGroup("Провайдер и модель генерации изображений", conn_w)

        def _make_img_card(
            icon,
            title: str,
            content: str,
            widget: QWidget,
            min_right_width: int = 210,
            max_right_width: int = 350,
        ) -> SettingCard:
            card = SettingCard(icon=icon, title=title, content=content, parent=group_conn)
            return self._configure_wrapping_setting_card(
                card,
                widget,
                min_right_width=min_right_width,
                max_right_width=max_right_width,
            )

        self.combo_cloud_image_preset = ComboBox(conn_w)
        for _pid, label, _url, _proto in CLOUD_IMAGE_PROVIDER_PRESETS:
            self.combo_cloud_image_preset.addItem(label, userData=_pid)
        preset_idx = next(
            (i for i, (pid, _, _, _) in enumerate(CLOUD_IMAGE_PROVIDER_PRESETS) if pid == cur_preset),
            0,
        )
        self.combo_cloud_image_preset.blockSignals(True)
        self.combo_cloud_image_preset.setCurrentIndex(preset_idx)
        self.combo_cloud_image_preset.blockSignals(False)
        self.combo_cloud_image_preset.currentIndexChanged.connect(self._on_cloud_image_preset_changed)
        group_conn.addSettingCard(
            _make_img_card(
                FIF.GLOBE,
                "Провайдер",
                "Выберите API генерации картинок (ключи каждого сервиса сохраняются отдельно в DPAPI)",
                self.combo_cloud_image_preset,
                min_right_width=220,
                max_right_width=385,
            )
        )

        self.edit_cloud_image_cf_account = LineEdit(conn_w)
        self.edit_cloud_image_cf_account.setPlaceholderText(
            "Вставьте 32-символьный Account ID или ссылку https://dash.cloudflare.com/..."
        )
        self.edit_cloud_image_cf_account.textChanged.connect(self._on_cloud_image_cf_account_changed)
        self.card_cloud_image_cf_account = _make_img_card(
            FIF.PEOPLE if hasattr(FIF, "PEOPLE") else FIF.GLOBE,
            "Cloudflare Account ID (или вставьте ссылку из браузера)",
            "Account ID извлекается автоматически из ссылки Cloudflare и собирает URL для Workers AI",
            self.edit_cloud_image_cf_account,
            min_right_width=275,
            max_right_width=350,
        )
        group_conn.addSettingCard(self.card_cloud_image_cf_account)

        img_key_row_w = QWidget(conn_w)
        img_key_row_l = QHBoxLayout(img_key_row_w)
        img_key_row_l.setContentsMargins(0, 0, 0, 0)
        img_key_row_l.setSpacing(6)

        self.edit_cloud_image_api_key = PasswordLineEdit(img_key_row_w)
        cur_lbl = str(CLOUD_IMAGE_PROVIDER_METADATA.get(cur_preset, {}).get("label") or cur_preset)
        self.edit_cloud_image_api_key.setPlaceholderText(
            "Ключ сохранён"
            if has_saved_key
            else "Вставьте ключ..."
        )
        self.edit_cloud_image_api_key.setToolTip(
            f"Ключ {cur_lbl} сохранён в DPAPI" if has_saved_key else f"Вставьте ключ {cur_lbl}"
        )
        self._bind_api_key_sanitizer(self.edit_cloud_image_api_key)
        self.edit_cloud_image_api_key.textChanged.connect(self._on_cloud_image_api_key_text_changed)
        img_key_row_l.addWidget(self.edit_cloud_image_api_key, 1)

        self.btn_cloud_image_copy_llm_key = PushButton("Из LLM", img_key_row_w)
        self.btn_cloud_image_copy_llm_key.setFixedWidth(78)
        self.btn_cloud_image_copy_llm_key.clicked.connect(self._on_copy_cloud_llm_key_for_image)
        img_key_row_l.addWidget(self.btn_cloud_image_copy_llm_key)

        self.btn_cloud_image_get_key = PushButton("Получить ↗", img_key_row_w)
        self.btn_cloud_image_get_key.setFixedWidth(104)
        self.btn_cloud_image_get_key.clicked.connect(self._on_cloud_image_open_key_page)
        img_key_row_l.addWidget(self.btn_cloud_image_get_key)
        self._update_cloud_image_key_buttons(cur_preset, cfg)

        self.card_cloud_image_api_key = SettingCard(
            icon=FIF.CERTIFICATE if hasattr(FIF, "CERTIFICATE") else FIF.VPN,
            title="Workers AI API Token" if cur_preset == "cloudflare" else "API Key",
            content="Шифруется в DPAPI; если ключ уже добавлен в Cloud LLM (Google/OpenRouter/HF), можно скопировать в 1 клик",
            parent=group_conn,
        )
        self._configure_wrapping_setting_card(
            self.card_cloud_image_api_key, img_key_row_w, min_right_width=250, max_right_width=360
        )
        group_conn.addSettingCard(self.card_cloud_image_api_key)

        self.combo_cloud_image_model = EditableComboBox(conn_w)
        self.combo_cloud_image_model.setPlaceholderText("Например: @cf/black-forest-labs/flux-1-schnell или @cf/leonardo/lucid-origin")
        self.combo_cloud_image_model.currentTextChanged.connect(self._on_cloud_image_model_text_changed)
        cloud_img_model_ref = weakref.ref(self.combo_cloud_image_model)
        self.combo_cloud_image_model.activated.connect(
            lambda *_: QTimer.singleShot(
                0,
                lambda: cloud_img_model_ref().setCursorPosition(0) if cloud_img_model_ref() is not None else None,
            )
        )
        self._populate_cloud_image_model_combo_for_preset(cur_preset, cloud_img_cfg)
        self.card_cloud_image_model = _make_img_card(
            FIF.PALETTE,
            "Model ID",
            "Доступные image-модели подтягиваются по ключу (или введите ID вручную)",
            self.combo_cloud_image_model,
            min_right_width=275,
            max_right_width=360,
        )
        group_conn.addSettingCard(self.card_cloud_image_model)

        self.combo_cloud_image_ar = ComboBox(conn_w)
        for label, ar_val in CLOUD_IMAGE_ASPECT_RATIOS:
            self.combo_cloud_image_ar.addItem(label, userData=ar_val)
        cur_ar = str(cloud_img_cfg.get("default_aspect_ratio") or "auto").strip()
        ar_idx = next((i for i, (_, v) in enumerate(CLOUD_IMAGE_ASPECT_RATIOS) if v == cur_ar), 0)
        self.combo_cloud_image_ar.setCurrentIndex(ar_idx)
        group_conn.addSettingCard(
            _make_img_card(
                FIF.ASPECT_RATIO if hasattr(FIF, "ASPECT_RATIO") else FIF.PHOTO,
                "Соотношение сторон",
                "Автоматически из промпта Арт-директора или фиксированный формат кадра",
                self.combo_cloud_image_ar,
            )
        )

        self.edit_cloud_image_url = LineEdit(conn_w)
        self.edit_cloud_image_url.setPlaceholderText("https://openrouter.ai/api/v1")
        init_base_url = str(
            cloud_img_cfg.get("base_url")
            or CLOUD_IMAGE_PROVIDER_METADATA.get(cur_preset, {}).get("base_url")
            or "https://openrouter.ai/api/v1"
        )
        self.edit_cloud_image_url.setText(init_base_url)
        self.card_cloud_image_url = _make_img_card(
            FIF.LINK if hasattr(FIF, "LINK") else FIF.GLOBE,
            "Base URL",
            "Базовый URL выбранного сервиса (подставляется автоматически)",
            self.edit_cloud_image_url,
        )
        group_conn.addSettingCard(self.card_cloud_image_url)

        conn_l.addWidget(group_conn)

        self.chk_show_cloud_image_url = CheckBox("Показать полный Base URL (для продвинутых)", conn_w)
        self.chk_show_cloud_image_url.toggled.connect(self._on_toggle_cloud_image_url_spoiler)
        conn_l.addWidget(self.chk_show_cloud_image_url)

        self._update_cloud_image_provider_ui(cur_preset, init_base_url, reset_spoiler=True)

        img_action_row = QHBoxLayout()
        img_action_row.setSpacing(10)

        self.btn_cloud_image_test = PushButton(FIF.SYNC, "Проверить и загрузить модели", conn_w)
        self.btn_cloud_image_test.clicked.connect(lambda _=False: self._on_cloud_image_test_clicked(auto=False))
        img_action_row.addWidget(self.btn_cloud_image_test)

        self.lbl_cloud_image_status = CaptionLabel("", conn_w)
        self.lbl_cloud_image_status.setStyleSheet("color: #94A3B8; font-size: 12px;")
        self.lbl_cloud_image_status.setWordWrap(True)
        img_action_row.addWidget(self.lbl_cloud_image_status, 1)

        self.btn_cloud_image_save = PrimaryPushButton(FIF.ACCEPT, "Сохранить", conn_w)
        self.btn_cloud_image_save.clicked.connect(self._on_cloud_image_save_clicked)
        img_action_row.addWidget(self.btn_cloud_image_save)

        conn_l.addLayout(img_action_row)
        conn_l.addStretch(1)
        self.cloud_img_sub_stack.addWidget(conn_w)

        # --- Подвкладка 1: Бесплатные модели ---
        free_w = QWidget(container)
        free_l = QVBoxLayout(free_w)
        free_l.setContentsMargins(0, 4, 0, 0)
        free_l.setSpacing(10)

        free_notice = CaptionLabel(
            "Бесплатный старт без карты дают Cloudflare Workers AI (10 000 Neurons/день: FLUX.1 Schnell по умолчанию, FLUX.2 Klein 4B и Lucid Origin), "
            "Pollinations.ai (баланс Pollen) и Hugging Face (активные модели hf-inference подгружаются вживую; для gated-моделей нужно подтвердить лицензию на HF). "
            "Google AI Studio (Nano Banana) и Together AI / OpenRouter обычно требуют привязанный биллинг или баланс.",
            free_w,
        )
        free_notice.setWordWrap(True)
        free_notice.setStyleSheet(
            "background-color: rgba(168, 85, 247, 0.08); "
            "border: 1px solid rgba(168, 85, 247, 0.25); "
            "border-radius: 8px; padding: 8px 12px; color: #CBD5E1; font-size: 12px;"
        )
        free_l.addWidget(free_notice)

        quick_box = QFrame(free_w)
        quick_box.setProperty("class", "FreeModelCard")
        quick_lay = QVBoxLayout(quick_box)
        quick_lay.setContentsMargins(12, 10, 12, 10)
        quick_lay.setSpacing(6)
        quick_hdr_row = QHBoxLayout()
        quick_hdr_row.setContentsMargins(0, 0, 0, 0)
        quick_hdr_row.setSpacing(6)
        quick_icon = IconWidget(FIF.FINGERPRINT, quick_box)
        quick_icon.setFixedSize(16, 16)
        quick_hdr_row.addWidget(quick_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        quick_hdr = BodyLabel("Быстрая настройка ключей для бесплатных image-моделей", quick_box)
        quick_hdr.setWordWrap(True)
        quick_hdr.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 12px;")
        quick_hdr_row.addWidget(quick_hdr, 1, Qt.AlignmentFlag.AlignVCenter)
        quick_lay.addLayout(quick_hdr_row)

        self._build_quick_key_rows_into(
            quick_box,
            quick_lay,
            _FREE_IMAGE_KEY_GUIDE_PRESETS,
            CLOUD_IMAGE_PROVIDER_METADATA,
            cloud_img_cfg,
            self._quick_image_key_rows,
            self._on_quick_free_image_key_apply,
        )
        free_l.addWidget(quick_box)

        free_toolbar = QHBoxLayout()
        free_toolbar.setSpacing(8)

        self.edit_free_image_search = SearchLineEdit(free_w)
        self.edit_free_image_search.setPlaceholderText("Поиск image-модели (FLUX, Nano Banana, SDXL, OpenRouter)...")
        self.edit_free_image_search.textChanged.connect(self._filter_free_image_models_list)
        free_toolbar.addWidget(self.edit_free_image_search, 1)

        self.combo_free_image_filter = ComboBox(free_w)
        self.combo_free_image_filter.setMaximumWidth(185)
        self.combo_free_image_filter.addItem("Все модели", userData="all")
        self.combo_free_image_filter.addItem("Где уже есть ключ", userData="ready")
        self.combo_free_image_filter.currentIndexChanged.connect(
            lambda _i=0: self._filter_free_image_models_list(self.edit_free_image_search.text())
        )
        free_toolbar.addWidget(self.combo_free_image_filter)

        self.btn_refresh_free_image_models = PushButton(FIF.SYNC, "Обновить список", free_w)
        self.btn_refresh_free_image_models.clicked.connect(self._on_refresh_free_image_models_clicked)
        free_toolbar.addWidget(self.btn_refresh_free_image_models)
        free_l.addLayout(free_toolbar)

        self.lbl_free_image_status = CaptionLabel(
            "Каталог бесплатных и стартовых облачных генераторов изображений",
            free_w,
        )
        self.lbl_free_image_status.setStyleSheet("color: #94A3B8; font-size: 12px;")
        self.lbl_free_image_status.setWordWrap(True)
        free_l.addWidget(self.lbl_free_image_status)

        self.free_image_models_container = QWidget(free_w)
        self.free_image_models_list_layout = QVBoxLayout(self.free_image_models_container)
        self.free_image_models_list_layout.setContentsMargins(0, 0, 0, 0)
        self.free_image_models_list_layout.setSpacing(8)
        self.free_image_models_list_layout.addStretch(1)
        free_l.addWidget(self.free_image_models_container, 1)

        self.cloud_img_sub_stack.addWidget(free_w)
        self._render_free_image_models_list(self._free_image_models_catalog)
        self.cloud_img_sub_stack.updateGeometry()

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    def _update_active_cloud_image_model_label(self, display_name: str, model_id: str = ""):
        if not hasattr(self, "lbl_active_cloud_image_model"):
            return
        name = (display_name or model_id or "").strip()
        if name:
            suffix = f" ({model_id})" if model_id and model_id != name else ""
            self.lbl_active_cloud_image_model.setText(f"🖼️ Активная облачная модель изображений: {name}{suffix}")
        else:
            self.lbl_active_cloud_image_model.setText("🖼️ Активная облачная модель изображений: не выбрана")

    def _switch_cloud_image_subtab(self, index: int):
        if not hasattr(self, "cloud_img_sub_stack"):
            return
        self.cloud_img_sub_stack.setCurrentIndex(index)
        self.cloud_img_sub_stack.updateGeometry()
        key = "img_connection" if index == 0 else "img_free"
        if hasattr(self, "cloud_img_sub_nav"):
            self.cloud_img_sub_nav.setCurrentItem(key)
        if index == 1 and not getattr(self, "_free_img_tab_auto_fetched", False):
            self._free_img_tab_auto_fetched = True
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                self._on_refresh_free_image_models_clicked()

    def _update_cloud_image_key_buttons(self, preset: str, cfg: Optional[Dict[str, Any]] = None):
        from utils.config_manager import CLOUD_IMAGE_PROVIDER_METADATA, ConfigManager, get_cloud_key_for_preset
        pid = (preset or "").strip().lower()
        meta = CLOUD_IMAGE_PROVIDER_METADATA.get(pid, {})
        url = str(meta.get("key_url") or "").strip()
        self._current_cloud_image_key_url = url
        if hasattr(self, "btn_cloud_image_get_key"):
            self.btn_cloud_image_get_key.setVisible(bool(url))
            if url:
                self.btn_cloud_image_get_key.setToolTip(f"Открыть страницу получения API-ключа: {url}")
        if hasattr(self, "btn_cloud_image_copy_llm_key"):
            data = cfg if isinstance(cfg, dict) else ConfigManager.load_config()
            llm_cfg = data.get("cloud_api") if isinstance(data, dict) else {}
            has_llm_key = bool(pid in ("gemini", "openrouter", "huggingface", "openai") and get_cloud_key_for_preset(llm_cfg, pid))
            self.btn_cloud_image_copy_llm_key.setVisible(has_llm_key)

    def _on_cloud_image_open_key_page(self):
        self._open_external_url(getattr(self, "_current_cloud_image_key_url", ""))

    def _on_copy_cloud_llm_key_for_image(self):
        from utils.config_manager import CLOUD_IMAGE_PROVIDER_METADATA, ConfigManager, get_cloud_key_for_preset
        idx_p = self.combo_cloud_image_preset.currentIndex()
        pid = CLOUD_IMAGE_PROVIDER_PRESETS[idx_p][0] if 0 <= idx_p < len(CLOUD_IMAGE_PROVIDER_PRESETS) else "openrouter"
        cfg = ConfigManager.load_config()
        llm_key = get_cloud_key_for_preset(cfg.get("cloud_api"), pid)
        if not llm_key:
            show_toast(self, "Ключ не найден", "В разделе Cloud LLM нет сохранённого ключа для этого провайдера.", kind="warning")
            return
        self.edit_cloud_image_api_key.setText(llm_key)
        p_lbl = str(CLOUD_IMAGE_PROVIDER_METADATA.get(pid, {}).get("label") or pid)
        show_toast(self, "Ключ скопирован", f"Подставлен ключ {p_lbl} из Cloud LLM. Нажмите «Сохранить» или проверьте модели.", kind="info")

    def _get_cloud_image_model_tip(self, mid: str) -> str:
        """Возвращает подсказку по модели (из метаданных провайдера или встроенного списка Cloudflare)."""
        from utils.config_manager import CLOUDFLARE_VERIFIED_IMAGE_MODELS

        clean_mid = str(mid or "").strip()
        if not clean_mid:
            return ""
        cf_tips = {str(m["model_id"]): str(m.get("tier_note") or "").strip() for m in CLOUDFLARE_VERIFIED_IMAGE_MODELS}
        if clean_mid in cf_tips and cf_tips[clean_mid]:
            return cf_tips[clean_mid]
        return str((self._cloud_img_model_meta.get(clean_mid) or {}).get("tier_note") or "").strip()

    def _apply_cloud_image_model_items(self, items: List[str], selected_mid: str) -> None:
        """Заполняет комбобокс облачных image-моделей, синхронизируя currentIndex и подсказки."""
        clean_items: List[str] = []
        for raw_id in items:
            mid = str(raw_id or "").strip()
            if mid and mid not in clean_items:
                clean_items.append(mid)
        target_mid = str(selected_mid or "").strip()
        if target_mid and target_mid not in clean_items:
            clean_items.append(target_mid)

        self.combo_cloud_image_model.blockSignals(True)
        self.combo_cloud_image_model.clear()
        if clean_items:
            self.combo_cloud_image_model.addItems(clean_items)
            for idx, mid in enumerate(clean_items):
                tip = self._get_cloud_image_model_tip(mid)
                if tip:
                    self.combo_cloud_image_model.setItemData(idx, tip)
        if target_mid:
            idx_sel = self.combo_cloud_image_model.findText(target_mid)
            if idx_sel >= 0:
                self.combo_cloud_image_model.setCurrentIndex(idx_sel)
            else:
                self.combo_cloud_image_model.setCurrentIndex(-1)
                self.combo_cloud_image_model.setText(target_mid)
        elif clean_items:
            self.combo_cloud_image_model.setCurrentIndex(0)
        self.combo_cloud_image_model.setCursorPosition(0)
        self.combo_cloud_image_model.blockSignals(False)
        self._on_cloud_image_model_text_changed(self.combo_cloud_image_model.currentText())

    def _populate_cloud_image_model_combo_for_preset(self, preset: str, cloud_img_cfg: Dict[str, Any]):
        pid = (preset or "openrouter").strip().lower()
        active_preset = str(cloud_img_cfg.get("preset") or "openrouter").strip().lower()
        saved_mid = str(cloud_img_cfg.get("model_id") or "").strip() if pid == active_preset else ""
        seen: List[str] = []
        models_by_preset = cloud_img_cfg.get("models_by_preset") if isinstance(cloud_img_cfg.get("models_by_preset"), dict) else {}

        if pid == "cloudflare":
            legacy_cf_removed = {
                "@cf/bytedance/stable-diffusion-xl-lightning",
                "@cf/stabilityai/stable-diffusion-xl-base-1.0",
            }
            for cur in CURATED_FREE_CLOUD_IMAGE_MODELS:
                if cur.get("preset") == "cloudflare" and cur["model_id"] not in seen:
                    seen.append(cur["model_id"])
                    self._cloud_img_model_meta.setdefault(cur["model_id"], dict(cur))
            for entry in (models_by_preset.get(pid) or []):
                mid = str(entry.get("model_id") if isinstance(entry, dict) else entry or "").strip()
                if mid and mid not in legacy_cf_removed:
                    if isinstance(entry, dict):
                        self._cloud_img_model_meta.setdefault(mid, dict(entry))
                    if mid not in seen:
                        seen.append(mid)
            if saved_mid and saved_mid not in legacy_cf_removed and saved_mid not in seen:
                seen.append(saved_mid)
            selected_mid = (
                saved_mid
                if (saved_mid and saved_mid not in legacy_cf_removed)
                else (seen[0] if seen else "@cf/black-forest-labs/flux-1-schnell")
            )
        else:
            if saved_mid:
                seen.append(saved_mid)
            for entry in (models_by_preset.get(pid) or []):
                mid = str(entry.get("model_id") if isinstance(entry, dict) else entry or "").strip()
                if mid:
                    if isinstance(entry, dict):
                        self._cloud_img_model_meta[mid] = dict(entry)
                    if mid not in seen:
                        seen.append(mid)
            for cur in CURATED_FREE_CLOUD_IMAGE_MODELS:
                if cur.get("preset") == pid and cur["model_id"] not in seen:
                    seen.append(cur["model_id"])
                    self._cloud_img_model_meta.setdefault(cur["model_id"], dict(cur))
            selected_mid = saved_mid or (seen[0] if seen else "")

        self._apply_cloud_image_model_items(seen, selected_mid)

    def _on_cloud_image_model_text_changed(self, text: str):
        if not hasattr(self, "combo_cloud_image_model"):
            return
        self.combo_cloud_image_model.setToolTip(self._get_cloud_image_model_tip(text))

    def _on_toggle_cloud_image_url_spoiler(self, checked: bool):
        if hasattr(self, "card_cloud_image_url"):
            self.card_cloud_image_url.setVisible(bool(checked))
            if checked:
                _sync_wrapping_setting_card_height(self.card_cloud_image_url)
            group = self.card_cloud_image_url.parentWidget()
            if group is not None and hasattr(group, "cardLayout"):
                group.cardLayout.invalidate()
                group.adjustSize()
                group.updateGeometry()
        if hasattr(self, "cloud_img_sub_stack") and isinstance(self.cloud_img_sub_stack, _AutoHeightStackedWidget):
            self.cloud_img_sub_stack.sync_active_height()

    def _on_cloud_image_cf_account_changed(self, text: str):
        from utils.config_manager import CLOUD_IMAGE_PRESET_BASE_URLS, extract_cloudflare_account_id

        acc_id = extract_cloudflare_account_id(text)
        if acc_id:
            if str(text or "").strip() != acc_id:
                pos = self.edit_cloud_image_cf_account.cursorPosition()
                self.edit_cloud_image_cf_account.blockSignals(True)
                self.edit_cloud_image_cf_account.setText(acc_id)
                self.edit_cloud_image_cf_account.setCursorPosition(min(pos, len(acc_id)))
                self.edit_cloud_image_cf_account.blockSignals(False)
            if hasattr(self, "edit_cloud_image_url"):
                self.edit_cloud_image_url.setText(
                    f"https://api.cloudflare.com/client/v4/accounts/{acc_id}/ai/run"
                )
            if (
                not os.environ.get("PYTEST_CURRENT_TEST")
                and hasattr(self, "_resolve_effective_cloud_image_key")
                and self._resolve_effective_cloud_image_key()
            ):
                self._cloud_img_key_debounce_timer.start()
        elif not str(text or "").strip() and hasattr(self, "edit_cloud_image_url"):
            default_cf = CLOUD_IMAGE_PRESET_BASE_URLS.get(
                "cloudflare",
                "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run",
            )
            self.edit_cloud_image_url.setText(default_cf)

    def _update_cloud_image_provider_ui(
        self,
        preset: str,
        base_url: str = "",
        reset_spoiler: bool = False,
    ):
        from utils.config_manager import parse_cloudflare_ai_base_url

        pid = (preset or "").strip().lower()
        is_cf = pid == "cloudflare"
        is_custom = pid == "custom"

        if hasattr(self, "cf_image_guide_box"):
            self.cf_image_guide_box.setVisible(is_cf)
        if hasattr(self, "card_cloud_image_cf_account"):
            self.card_cloud_image_cf_account.setVisible(is_cf)
        if is_cf and hasattr(self, "edit_cloud_image_cf_account"):
            acc_id, _, _ = parse_cloudflare_ai_base_url(base_url)
            self.edit_cloud_image_cf_account.blockSignals(True)
            self.edit_cloud_image_cf_account.setText(acc_id or "")
            self.edit_cloud_image_cf_account.setCursorPosition(0)
            self.edit_cloud_image_cf_account.blockSignals(False)

        if hasattr(self, "card_cloud_image_api_key") and hasattr(self.card_cloud_image_api_key, "setTitle"):
            self.card_cloud_image_api_key.setTitle("Workers AI API Token" if is_cf else "API Key")

        if hasattr(self, "card_cloud_image_model") and hasattr(self.card_cloud_image_model, "setContent"):
            self.card_cloud_image_model.setContent(
                "По умолчанию: @cf/black-forest-labs/flux-1-schnell (самая экономная, только 1:1); "
                "для --ar выберите @cf/black-forest-labs/flux-2-klein-4b или @cf/leonardo/lucid-origin (больше расход Neurons)"
                if is_cf
                else "Доступные image-модели подтягиваются по ключу (или введите ID вручную)"
            )

        if hasattr(self, "chk_show_cloud_image_url") and hasattr(self, "card_cloud_image_url"):
            if is_custom:
                self.chk_show_cloud_image_url.setVisible(False)
                self.card_cloud_image_url.setVisible(True)
            else:
                self.chk_show_cloud_image_url.setVisible(True)
                if reset_spoiler:
                    self.chk_show_cloud_image_url.blockSignals(True)
                    self.chk_show_cloud_image_url.setChecked(False)
                    self.chk_show_cloud_image_url.blockSignals(False)
                self.card_cloud_image_url.setVisible(bool(self.chk_show_cloud_image_url.isChecked()))
        if hasattr(self, "cloud_img_sub_stack") and isinstance(self.cloud_img_sub_stack, _AutoHeightStackedWidget):
            self.cloud_img_sub_stack.sync_active_height()

    def _on_cloud_image_api_key_text_changed(self, text: str):
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        if len((text or "").strip()) >= 16 and self.edit_cloud_image_url.text().strip().startswith(("http://", "https://")):
            self._cloud_img_key_debounce_timer.start()
        else:
            self._cloud_img_key_debounce_timer.stop()

    def _resolve_effective_cloud_image_key(self) -> str:
        from utils.config_manager import dpapi_decrypt, sanitize_api_key_input
        entered = sanitize_api_key_input(self.edit_cloud_image_api_key.text())
        if entered:
            return entered
        return sanitize_api_key_input(dpapi_decrypt(getattr(self, "_cloud_img_saved_enc_key", "")))

    def _on_cloud_image_preset_changed(self, index: int):
        if not (0 <= index < len(CLOUD_IMAGE_PROVIDER_PRESETS)):
            return
        from utils.config_manager import ConfigManager, get_cloud_image_key_for_preset, parse_cloudflare_ai_base_url
        pid, label, default_url, _proto = CLOUD_IMAGE_PROVIDER_PRESETS[index]
        cfg = ConfigManager.load_config()
        cloud_img_cfg = dict(cfg.get("cloud_image_api") or {})
        if pid != "custom" and default_url:
            saved_url = str(cloud_img_cfg.get("base_url") or "").strip()
            if pid == "cloudflare" and parse_cloudflare_ai_base_url(saved_url)[0]:
                self.edit_cloud_image_url.setText(parse_cloudflare_ai_base_url(saved_url)[1])
            else:
                self.edit_cloud_image_url.setText(default_url)
        self._update_cloud_image_key_buttons(pid, cfg)

        keys_map = cloud_img_cfg.get("api_keys_by_preset") if isinstance(cloud_img_cfg.get("api_keys_by_preset"), dict) else {}
        plain_k = get_cloud_image_key_for_preset(cloud_img_cfg, pid)
        self._cloud_img_saved_enc_key = str(
            keys_map.get(pid) or (cloud_img_cfg.get("api_key") if pid == cloud_img_cfg.get("preset") else "") or ""
        ).strip()
        if not self.edit_cloud_image_api_key.text().strip():
            self.edit_cloud_image_api_key.setPlaceholderText(
                "Ключ сохранён" if plain_k else "Вставьте ключ..."
            )
            self.edit_cloud_image_api_key.setToolTip(
                f"Ключ {label} сохранён в DPAPI" if plain_k else f"Вставьте ключ {label}"
            )
        self._populate_cloud_image_model_combo_for_preset(pid, cloud_img_cfg)
        self._update_cloud_image_provider_ui(pid, self.edit_cloud_image_url.text(), reset_spoiler=True)
        if plain_k and not os.environ.get("PYTEST_CURRENT_TEST"):
            self._on_cloud_image_test_clicked(auto=True)

    def _on_cloud_image_test_clicked(self, auto: bool = False):
        if getattr(self, "_cloud_image_fetch_worker", None) and self._cloud_image_fetch_worker.isRunning():
            return
        base_url = self.edit_cloud_image_url.text().strip()
        api_key = self._resolve_effective_cloud_image_key()
        idx_p = self.combo_cloud_image_preset.currentIndex()
        preset_id = CLOUD_IMAGE_PROVIDER_PRESETS[idx_p][0] if 0 <= idx_p < len(CLOUD_IMAGE_PROVIDER_PRESETS) else ""
        if auto and (not api_key or not base_url.startswith(("http://", "https://"))):
            return
        self._cloud_img_test_silent = bool(auto)
        self.btn_cloud_image_test.setEnabled(False)
        self.lbl_cloud_image_status.setText("⏳ Проверка подключения и загрузка image-моделей...")
        self.lbl_cloud_image_status.setStyleSheet("color: #38BDF8; font-size: 12px;")

        worker = _CloudImageModelsFetchWorker(base_url=base_url, api_key=api_key, timeout=10.0, preset=preset_id)
        self._cloud_image_fetch_worker = worker
        worker.finished_sig.connect(self._on_cloud_image_fetch_finished)
        worker.start()

    def _on_cloud_image_fetch_finished(self, ok: bool, models: list, message: str):
        from utils.config_manager import CLOUD_IMAGE_PROVIDER_METADATA, ConfigManager
        self.btn_cloud_image_test.setEnabled(True)
        silent = bool(getattr(self, "_cloud_img_test_silent", False))
        self._cloud_img_test_silent = False

        worker = getattr(self, "_cloud_image_fetch_worker", None)
        worker_preset = ""
        resolved_cf_url = ""
        if worker is not None:
            worker_preset = str(getattr(worker, "_preset", "") or "").strip().lower()
            resolved_cf_url = str(getattr(worker, "resolved_base_url", "") or "").strip()
            fetched_meta = getattr(worker, "fetched_meta", None)
            if isinstance(fetched_meta, dict):
                self._cloud_img_model_meta.update(fetched_meta)
            try:
                worker.deleteLater()
            except Exception:
                pass
            self._cloud_image_fetch_worker = None

        if resolved_cf_url and hasattr(self, "edit_cloud_image_url"):
            self.edit_cloud_image_url.setText(resolved_cf_url)
            if hasattr(self, "edit_cloud_image_cf_account"):
                from utils.config_manager import extract_cloudflare_account_id
                cf_acc = extract_cloudflare_account_id(resolved_cf_url)
                if cf_acc:
                    self.edit_cloud_image_cf_account.blockSignals(True)
                    self.edit_cloud_image_cf_account.setText(cf_acc)
                    self.edit_cloud_image_cf_account.setCursorPosition(0)
                    self.edit_cloud_image_cf_account.blockSignals(False)

        if ok:
            self.lbl_cloud_image_status.setText(f"✅ {message}")
            self.lbl_cloud_image_status.setStyleSheet("color: #10B981; font-size: 12px;")
            if models:
                cur_text = self.combo_cloud_image_model.currentText().strip()
                self._apply_cloud_image_model_items(list(models), cur_text or str(models[0]))

                idx_p = self.combo_cloud_image_preset.currentIndex()
                preset_id = worker_preset or (
                    CLOUD_IMAGE_PROVIDER_PRESETS[idx_p][0] if 0 <= idx_p < len(CLOUD_IMAGE_PROVIDER_PRESETS) else "custom"
                )
                try:
                    cfg = ConfigManager.load_config()
                    cloud_img_cfg = dict(cfg.get("cloud_image_api") or {})
                    models_by_preset = dict(cloud_img_cfg.get("models_by_preset") or {})
                    models_by_preset[preset_id] = [
                        {
                            "model_id": mid,
                            "display_name": str(self._cloud_img_model_meta.get(mid, {}).get("display_name") or mid).strip(),
                            "preset": preset_id,
                            "protocol": str(CLOUD_IMAGE_PROVIDER_METADATA.get(preset_id, {}).get("protocol") or "openai_images"),
                            "base_url": self.edit_cloud_image_url.text().strip().rstrip("/"),
                        }
                        for mid in models[:150]
                    ]
                    cloud_img_cfg["models_by_preset"] = models_by_preset
                    cloud_img_cfg["cached_models"] = list(models[:200])
                    ConfigManager.update_setting("cloud_image_api", cloud_img_cfg)
                    self._sync_cloud_image_config_to_window(cloud_img_cfg)
                except Exception:
                    pass
            if not silent:
                show_toast(self, "Облачные модели изображений", message, kind="success")
        else:
            self.lbl_cloud_image_status.setText(f"⚠️ {message}")
            self.lbl_cloud_image_status.setStyleSheet("color: #F59E0B; font-size: 12px;")
            if not silent:
                show_toast(self, "Ошибка подключения", message, kind="error")

    def _sync_cloud_image_config_to_window(self, new_cloud_img_cfg: Dict[str, Any]):
        if self.window is not None:
            if hasattr(self.window, "app_config") and isinstance(self.window.app_config, dict):
                self.window.app_config["cloud_image_api"] = dict(new_cloud_img_cfg)
            if hasattr(self.window, "statusBar") and callable(self.window.statusBar):
                sb = self.window.statusBar()
                if sb and hasattr(sb, "refresh_forge_cloud_status"):
                    sb.refresh_forge_cloud_status(getattr(self.window, "app_config", None))

    def _on_cloud_image_enabled_toggled(self, checked: bool):
        from utils.config_manager import ConfigManager, dpapi_decrypt
        try:
            cfg = ConfigManager.load_config()
            cloud_img_cfg = dict(cfg.get("cloud_image_api") or {})
            cloud_img_cfg["enabled"] = bool(checked)
            ConfigManager.update_setting("cloud_image_api", cloud_img_cfg)
            self._sync_cloud_image_config_to_window(cloud_img_cfg)
            if checked:
                has_key = bool(self.edit_cloud_image_api_key.text().strip() or dpapi_decrypt(cloud_img_cfg.get("api_key", "")))
                has_url = bool(self.edit_cloud_image_url.text().strip())
                has_model = bool(self.combo_cloud_image_model.currentText().strip())
                if not (has_url and has_model and has_key):
                    show_toast(
                        self,
                        "Облачный Арт включён",
                        "Заполните Base URL, API Key, Model ID и нажмите «Сохранить».",
                        kind="warning",
                    )
                else:
                    show_toast(self, "Облачный Арт включён", "Генерация изображений направлена в облачный API вместо SD Forge.", kind="info")
            else:
                show_toast(self, "Локальный SD Forge", "Переключено обратно на локальный SD WebUI Forge.", kind="info")
        except Exception as exc:
            show_toast(self, "Ошибка", f"Не удалось обновить режим изображений: {exc}", kind="error")

    def _on_cloud_image_save_clicked(self):
        from utils.config_manager import (
            CLOUD_IMAGE_PROVIDER_METADATA,
            ConfigManager,
            dpapi_decrypt,
            make_cloud_model_ref,
            parse_cloudflare_ai_base_url,
            sanitize_api_key_input,
            set_cloud_image_key_for_preset,
            upsert_saved_cloud_model,
        )

        idx_p = self.combo_cloud_image_preset.currentIndex()
        preset_id = CLOUD_IMAGE_PROVIDER_PRESETS[idx_p][0] if 0 <= idx_p < len(CLOUD_IMAGE_PROVIDER_PRESETS) else "custom"
        p_meta = CLOUD_IMAGE_PROVIDER_METADATA.get(preset_id, {})
        protocol = str(p_meta.get("protocol") or "openai_images")
        base_url = self.edit_cloud_image_url.text().strip().rstrip("/")
        if preset_id == "cloudflare":
            acc_cand = (
                self.edit_cloud_image_cf_account.text().strip()
                if hasattr(self, "edit_cloud_image_cf_account")
                else ""
            )
            for cand in (acc_cand, base_url):
                _cf_id, cf_norm_url, _ = parse_cloudflare_ai_base_url(cand)
                if _cf_id and cf_norm_url:
                    base_url = cf_norm_url
                    self.edit_cloud_image_url.setText(base_url)
                    break
        model_id = self.combo_cloud_image_model.currentText().strip()
        raw_new_key = sanitize_api_key_input(self.edit_cloud_image_api_key.text())

        existing_cfg = ConfigManager.load_config()
        existing_img = dict(existing_cfg.get("cloud_image_api") or {})
        keys_map = dict(existing_img.get("api_keys_by_preset") or {})

        if raw_new_key:
            temp_cfg = {"preset": preset_id, "api_keys_by_preset": dict(keys_map)}
            try:
                stored_enc_key = set_cloud_image_key_for_preset(
                    temp_cfg, preset_id, raw_new_key, allow_plaintext_fallback=False
                )
            except Exception as exc:
                show_toast(self, "Ошибка шифрования", str(exc), kind="error")
                return
            keys_map = temp_cfg["api_keys_by_preset"]
            self._cloud_img_saved_enc_key = stored_enc_key
            self.edit_cloud_image_api_key.clear()
            p_lbl = str(p_meta.get("label") or preset_id)
            self.edit_cloud_image_api_key.setPlaceholderText("Ключ сохранён")
            self.edit_cloud_image_api_key.setToolTip(f"Ключ {p_lbl} сохранён в DPAPI")
        else:
            stored_enc_key = getattr(self, "_cloud_img_saved_enc_key", "") or str(keys_map.get(preset_id) or "")
            if stored_enc_key and preset_id not in keys_map:
                keys_map[preset_id] = stored_enc_key

        ar_idx = self.combo_cloud_image_ar.currentIndex()
        ar_val = CLOUD_IMAGE_ASPECT_RATIOS[ar_idx][1] if 0 <= ar_idx < len(CLOUD_IMAGE_ASPECT_RATIOS) else "auto"

        cached_models = [
            self.combo_cloud_image_model.itemText(i).strip()
            for i in range(self.combo_cloud_image_model.count())
            if self.combo_cloud_image_model.itemText(i).strip()
        ]
        if model_id and model_id not in cached_models:
            cached_models.insert(0, model_id)

        meta_entry = self._cloud_img_model_meta.get(model_id, {})
        resolved_disp = str(meta_entry.get("display_name") or model_id).strip() or model_id

        models_by_preset = dict(existing_img.get("models_by_preset") or {})
        if cached_models:
            models_by_preset[preset_id] = [
                {
                    "model_id": mid,
                    "display_name": str(self._cloud_img_model_meta.get(mid, {}).get("display_name") or mid).strip() or mid,
                    "preset": preset_id,
                    "protocol": protocol,
                    "base_url": base_url,
                }
                for mid in cached_models[:150]
            ]

        enabled = bool(self.switch_cloud_image_enabled.isChecked())
        new_cloud_img_cfg = {
            "enabled": enabled,
            "preset": preset_id,
            "protocol": protocol,
            "base_url": base_url,
            "api_key": stored_enc_key,
            "api_keys_by_preset": keys_map,
            "model_id": model_id,
            "model_display_name": resolved_disp,
            "default_aspect_ratio": ar_val,
            "cached_models": cached_models[:200],
            "models_by_preset": models_by_preset,
            "saved_models": list(existing_img.get("saved_models") or []),
        }
        if model_id:
            upsert_saved_cloud_model(
                new_cloud_img_cfg,
                {
                    "ref": make_cloud_model_ref(preset_id, model_id),
                    "model_id": model_id,
                    "display_name": resolved_disp,
                    "preset": preset_id,
                    "base_url": base_url,
                    "is_free": model_id.endswith(":free"),
                },
            )

        ConfigManager.update_setting("cloud_image_api", new_cloud_img_cfg)
        self._sync_cloud_image_config_to_window(new_cloud_img_cfg)
        self._update_active_cloud_image_model_label(resolved_disp, model_id)
        self._refresh_quick_image_key_row_statuses(new_cloud_img_cfg)

        plain_key = dpapi_decrypt(stored_enc_key)
        mismatch = _detect_cloud_key_provider_mismatch(base_url, plain_key) if plain_key else None
        if enabled and not (base_url and model_id and (plain_key or not p_meta.get("requires_key", True))):
            show_toast(
                self,
                "Сохранено с предупреждением",
                "Профиль сохранён, но для работы заполните Base URL, API Key и Model ID.",
                kind="warning",
            )
        elif mismatch:
            self.lbl_cloud_image_status.setText(f"⚠️ {mismatch}")
            self.lbl_cloud_image_status.setStyleSheet("color: #F59E0B; font-size: 12px;")
            show_toast(self, "Несоответствие ключа и провайдера", mismatch, kind="warning")
        else:
            self.lbl_cloud_image_status.setText("✅ Настройки облачных моделей изображений сохранены.")
            self.lbl_cloud_image_status.setStyleSheet("color: #10B981; font-size: 12px;")
            show_toast(self, "Облачная генерация изображений", "Настройки успешно сохранены.", kind="success")

    def _refresh_quick_image_key_row_statuses(self, cloud_img_cfg: Dict[str, Any]):
        from utils.config_manager import get_cloud_image_key_for_preset
        for q_pid, widgets in getattr(self, "_quick_image_key_rows", {}).items():
            has_k = bool(get_cloud_image_key_for_preset(cloud_img_cfg, q_pid))
            lbl = widgets.get("label_state")
            if lbl is not None:
                lbl.setText("✅ Ключ сохранён" if has_k else "Нужен ключ")
                lbl.setStyleSheet(
                    f"color: {'#10B981' if has_k else '#F59E0B'}; font-size: 11px; font-weight: 600;"
                )
            ed = widgets.get("edit")
            if ed is not None:
                ed.setPlaceholderText("Ключ сохранён (заменить...)" if has_k else "Вставьте ключ...")

    def _on_quick_free_image_key_apply(self, preset_id: str, key_edit: PasswordLineEdit):
        from utils.config_manager import (
            CLOUD_IMAGE_PROVIDER_METADATA,
            ConfigManager,
            sanitize_api_key_input,
            set_cloud_image_key_for_preset,
        )
        raw_key = sanitize_api_key_input(key_edit.text())
        if not raw_key:
            show_toast(self, "Пустой ключ", "Вставьте API-ключ выбранного сервиса.", kind="warning")
            return
        cfg = ConfigManager.load_config()
        cloud_img_cfg = dict(cfg.get("cloud_image_api") or {})
        try:
            enc = set_cloud_image_key_for_preset(cloud_img_cfg, preset_id, raw_key, allow_plaintext_fallback=False)
        except Exception as exc:
            show_toast(self, "Ошибка шифрования", str(exc), kind="error")
            return

        if str(cloud_img_cfg.get("preset") or "").strip().lower() == preset_id:
            cloud_img_cfg["api_key"] = enc
            self._cloud_img_saved_enc_key = enc
            p_lbl = str(CLOUD_IMAGE_PROVIDER_METADATA.get(preset_id, {}).get("label") or preset_id)
            self.edit_cloud_image_api_key.setPlaceholderText("Ключ сохранён")
            self.edit_cloud_image_api_key.setToolTip(f"Ключ {p_lbl} сохранён в DPAPI")

        ConfigManager.update_setting("cloud_image_api", cloud_img_cfg)
        self._sync_cloud_image_config_to_window(cloud_img_cfg)
        key_edit.clear()
        self._refresh_quick_image_key_row_statuses(cloud_img_cfg)
        self._render_free_image_models_list(self._free_image_models_catalog)
        p_label = str(CLOUD_IMAGE_PROVIDER_METADATA.get(preset_id, {}).get("label") or preset_id)
        show_toast(self, "Ключ сохранён", f"Image API-ключ для {p_label} зашифрован в DPAPI.", kind="success")
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            self._on_refresh_free_image_models_clicked()

    def _on_refresh_free_image_models_clicked(self):
        if getattr(self, "_free_image_models_worker", None) and self._free_image_models_worker.isRunning():
            return
        from utils.config_manager import CLOUD_IMAGE_PRESET_BASE_URLS, ConfigManager, get_cloud_image_key_for_preset
        idx_p = self.combo_cloud_image_preset.currentIndex()
        preset_id = CLOUD_IMAGE_PROVIDER_PRESETS[idx_p][0] if 0 <= idx_p < len(CLOUD_IMAGE_PROVIDER_PRESETS) else "openrouter"
        base_url = self.edit_cloud_image_url.text().strip()
        api_key = self._resolve_effective_cloud_image_key()

        cfg = ConfigManager.load_config()
        cloud_img_cfg = dict(cfg.get("cloud_image_api") or {})
        extra = []
        saved_ci_url = str(cloud_img_cfg.get("base_url") or "").strip()
        for pid in ("cloudflare", "gemini", "openrouter", "huggingface", "pollinations", "together"):
            pk = get_cloud_image_key_for_preset(cloud_img_cfg, pid)
            pu = (
                saved_ci_url
                if (pid == str(cloud_img_cfg.get("preset") or "").strip().lower() and saved_ci_url)
                else CLOUD_IMAGE_PRESET_BASE_URLS.get(pid, "")
            )
            if pk and pu:
                extra.append((pid, pu, pk))

        self.btn_refresh_free_image_models.setEnabled(False)
        self.lbl_free_image_status.setText("⏳ Загрузка каталога бесплатных и доступных image-моделей...")
        self.lbl_free_image_status.setStyleSheet("color: #38BDF8; font-size: 12px;")

        worker = FreeCloudImageModelsWorker(
            preset=preset_id,
            base_url=base_url,
            api_key=api_key,
            timeout=10.0,
            extra_providers=extra,
        )
        self._free_image_models_worker = worker
        worker.finished_sig.connect(self._on_free_image_models_fetched)
        worker.start()

    def _on_free_image_models_fetched(self, ok: bool, models: list, message: str):
        self.btn_refresh_free_image_models.setEnabled(True)
        if getattr(self, "_free_image_models_worker", None) is not None:
            try:
                self._free_image_models_worker.deleteLater()
            except Exception:
                pass
            self._free_image_models_worker = None
        if models:
            self._free_image_models_catalog = list(models)
            self._render_free_image_models_list(self._free_image_models_catalog)
        if ok:
            self.lbl_free_image_status.setText(f"✅ {message}")
            self.lbl_free_image_status.setStyleSheet("color: #10B981; font-size: 12px;")
        else:
            self.lbl_free_image_status.setText(f"⚠️ {message}")
            self.lbl_free_image_status.setStyleSheet("color: #F59E0B; font-size: 12px;")

    def _render_free_image_models_list(self, entries: list):
        from utils.config_manager import CLOUD_IMAGE_PROVIDER_METADATA, ConfigManager, get_cloud_image_key_for_preset

        cfg = ConfigManager.load_config()
        cloud_img_cfg = dict(cfg.get("cloud_image_api") or {})

        layout = self.free_image_models_list_layout
        while layout.count() > 0:
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._free_image_model_cards = []

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            model_id = str(entry.get("model_id") or "").strip()
            display_name = str(entry.get("display_name") or model_id).strip()
            preset = str(entry.get("preset") or "openrouter").strip().lower()
            provider_label = str(entry.get("provider_label") or preset or "API").strip()
            is_free_entry = bool(entry.get("is_free", True))
            key_url = str(
                entry.get("key_url")
                or CLOUD_IMAGE_PROVIDER_METADATA.get(preset, {}).get("key_url")
                or ""
            ).strip()
            requires_key = bool(entry.get("requires_key", True))
            has_prov_key = (not requires_key) or bool(get_cloud_image_key_for_preset(cloud_img_cfg, preset))

            card = QFrame(self.free_image_models_container)
            card.setProperty("class", "FreeModelCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 10, 14, 10)
            row.setSpacing(10)

            info_col = QVBoxLayout()
            info_col.setSpacing(4)

            lbl_name = BodyLabel(display_name, card)
            lbl_name.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 13px;")
            lbl_name.setWordWrap(True)
            lbl_name.setMinimumWidth(0)
            info_col.addWidget(lbl_name)

            title_row = QHBoxLayout()
            title_row.setSpacing(6)

            if is_free_entry:
                badge = CaptionLabel("FREE", card)
                badge.setStyleSheet(
                    "background-color: rgba(16, 185, 129, 0.18); color: #10B981; "
                    "border: 1px solid rgba(16, 185, 129, 0.45); border-radius: 4px; "
                    "padding: 1px 6px; font-weight: 700; font-size: 10px;"
                )
                title_row.addWidget(badge)
            elif preset == "gemini":
                billing_badge = CaptionLabel("БИЛЛИНГ / КВОТА", card)
                billing_badge.setStyleSheet(
                    "background-color: rgba(245, 158, 11, 0.16); color: #FBBF24; "
                    "border: 1px solid rgba(245, 158, 11, 0.40); border-radius: 4px; "
                    "padding: 1px 6px; font-weight: 700; font-size: 10px;"
                )
                title_row.addWidget(billing_badge)

            if entry.get("gated"):
                gated_badge = CaptionLabel("ЛИЦЕНЗИЯ HF", card)
                gated_badge.setStyleSheet(
                    "background-color: rgba(56, 189, 248, 0.14); color: #38BDF8; "
                    "border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 4px; "
                    "padding: 1px 6px; font-weight: 700; font-size: 10px;"
                )
                title_row.addWidget(gated_badge)

            key_badge = CaptionLabel("✅ Ключ готов" if has_prov_key else "🔑 Нужен ключ", card)
            key_badge.setStyleSheet(
                (
                    "background-color: rgba(16, 185, 129, 0.12); color: #34D399; "
                    "border: 1px solid rgba(16, 185, 129, 0.35); border-radius: 4px; padding: 1px 6px; font-size: 10px;"
                )
                if has_prov_key
                else (
                    "background-color: rgba(245, 158, 11, 0.14); color: #FBBF24; "
                    "border: 1px solid rgba(245, 158, 11, 0.35); border-radius: 4px; padding: 1px 6px; font-size: 10px;"
                )
            )
            title_row.addWidget(key_badge)
            title_row.addStretch(1)
            info_col.addLayout(title_row)

            tier_note = str(entry.get("tier_note") or "").strip()
            meta_txt = f"{provider_label} • {model_id}" + (f" • {tier_note}" if tier_note else "")
            lbl_meta = CaptionLabel(meta_txt, card)
            lbl_meta.setStyleSheet("color: #94A3B8; font-size: 11px;")
            lbl_meta.setWordWrap(True)
            lbl_meta.setMinimumWidth(0)
            info_col.addWidget(lbl_meta)
            row.addLayout(info_col, 1)

            btn_col = QVBoxLayout()
            btn_col.setSpacing(6)
            btn_col.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)

            btn_pick = PushButton("Выбрать и сделать активной", card)
            btn_pick.setFixedWidth(185)
            btn_pick.clicked.connect(lambda _=False, e=dict(entry): self._select_free_cloud_image_model(e))
            btn_col.addWidget(btn_pick)

            if key_url and not has_prov_key:
                btn_get = PushButton("Получить ключ ↗", card)
                btn_get.setFixedWidth(185)
                btn_get.clicked.connect(lambda _=False, u=key_url: self._open_external_url(u))
                btn_col.addWidget(btn_get)

            row.addLayout(btn_col)

            card._search_blob = f"{display_name} {model_id} {provider_label} {tier_note}".lower()
            card._has_prov_key = has_prov_key
            card._model_entry = dict(entry)
            self._free_image_model_cards.append(card)
            layout.addWidget(card)

        layout.addStretch(1)
        self._filter_free_image_models_list(
            self.edit_free_image_search.text() if hasattr(self, "edit_free_image_search") else ""
        )
        if hasattr(self, "cloud_img_sub_stack") and isinstance(self.cloud_img_sub_stack, _AutoHeightStackedWidget):
            self.cloud_img_sub_stack.sync_active_height()

    def _filter_free_image_models_list(self, query: str):
        q = (query or "").strip().lower()
        only_ready = bool(
            hasattr(self, "combo_free_image_filter")
            and self.combo_free_image_filter.currentData() == "ready"
        )
        for card in getattr(self, "_free_image_model_cards", []):
            blob = getattr(card, "_search_blob", "")
            has_k = getattr(card, "_has_prov_key", True)
            card.setVisible((not q or q in blob) and (not only_ready or has_k))

    def _select_free_cloud_image_model(self, entry: Dict[str, Any]):
        from utils.config_manager import (
            CLOUD_IMAGE_PRESET_BASE_URLS,
            CLOUD_IMAGE_PROVIDER_METADATA,
            ConfigManager,
            dpapi_encrypt,
            get_cloud_image_key_for_preset,
            make_cloud_model_ref,
            parse_cloudflare_ai_base_url,
            upsert_saved_cloud_model,
        )

        model_id = str(entry.get("model_id") or "").strip()
        if not model_id:
            return
        display_name = str(entry.get("display_name") or model_id).strip() or model_id
        preset = str(entry.get("preset") or "openrouter").strip().lower() or "openrouter"
        p_meta = CLOUD_IMAGE_PROVIDER_METADATA.get(preset, {})
        protocol = str(entry.get("protocol") or p_meta.get("protocol") or "openai_images")
        base_url = str(entry.get("base_url") or CLOUD_IMAGE_PRESET_BASE_URLS.get(preset) or "").strip().rstrip("/")

        cfg = ConfigManager.load_config()
        cloud_img_cfg = dict(cfg.get("cloud_image_api") or {})
        if preset == "cloudflare":
            for cand in (
                self.edit_cloud_image_url.text().strip() if hasattr(self, "edit_cloud_image_url") else "",
                str(cloud_img_cfg.get("base_url") or "").strip(),
            ):
                _cf_acc, _cf_run, _ = parse_cloudflare_ai_base_url(cand)
                if _cf_acc and _cf_run:
                    base_url = _cf_run
                    break
        preset_plain_key = get_cloud_image_key_for_preset(cloud_img_cfg, preset)
        keys_map = cloud_img_cfg.get("api_keys_by_preset") if isinstance(cloud_img_cfg.get("api_keys_by_preset"), dict) else {}
        preset_enc_key = str(keys_map.get(preset) or "").strip()
        if not preset_enc_key and preset_plain_key:
            preset_enc_key = dpapi_encrypt(preset_plain_key)

        preset_idx = next(
            (i for i, (pid, _, _, _) in enumerate(CLOUD_IMAGE_PROVIDER_PRESETS) if pid == preset),
            -1,
        )
        if preset_idx >= 0:
            self.combo_cloud_image_preset.blockSignals(True)
            self.combo_cloud_image_preset.setCurrentIndex(preset_idx)
            self.combo_cloud_image_preset.blockSignals(False)
        self._update_cloud_image_key_buttons(preset, cfg)
        if base_url:
            self.edit_cloud_image_url.setText(base_url)
        self._update_cloud_image_provider_ui(preset, self.edit_cloud_image_url.text(), reset_spoiler=True)

        self._cloud_img_saved_enc_key = preset_enc_key
        p_label = str(p_meta.get("label") or preset)
        self.edit_cloud_image_api_key.setPlaceholderText(
            "Ключ сохранён" if preset_plain_key else "Вставьте ключ..."
        )
        self.edit_cloud_image_api_key.setToolTip(
            f"Ключ {p_label} сохранён в DPAPI" if preset_plain_key else f"Вставьте ключ {p_label}"
        )

        self._cloud_img_model_meta[model_id] = {
            "display_name": display_name,
            "preset": preset,
            "protocol": protocol,
            "base_url": base_url,
        }
        existing_items = [
            self.combo_cloud_image_model.itemText(i).strip()
            for i in range(self.combo_cloud_image_model.count())
        ]
        self.combo_cloud_image_model.blockSignals(True)
        if model_id not in existing_items:
            self.combo_cloud_image_model.addItem(model_id)
        self.combo_cloud_image_model.setText(model_id)
        self.combo_cloud_image_model.setCursorPosition(0)
        self.combo_cloud_image_model.blockSignals(False)

        cloud_img_cfg["preset"] = preset
        cloud_img_cfg["protocol"] = protocol
        if base_url:
            cloud_img_cfg["base_url"] = base_url
        if preset_enc_key or keys_map:
            cloud_img_cfg["api_key"] = preset_enc_key
        cloud_img_cfg["model_id"] = model_id
        cloud_img_cfg["model_display_name"] = display_name

        cached = list(cloud_img_cfg.get("cached_models") or [])
        if model_id not in cached:
            cached.insert(0, model_id)
        cloud_img_cfg["cached_models"] = cached[:200]

        upsert_saved_cloud_model(
            cloud_img_cfg,
            {
                "ref": make_cloud_model_ref(preset, model_id),
                "model_id": model_id,
                "display_name": display_name,
                "preset": preset,
                "base_url": base_url or str(cloud_img_cfg.get("base_url") or ""),
                "is_free": bool(entry.get("is_free", True)),
            },
        )

        ConfigManager.update_setting("cloud_image_api", cloud_img_cfg)
        self._sync_cloud_image_config_to_window(cloud_img_cfg)
        self._update_active_cloud_image_model_label(display_name, model_id)
        self._refresh_quick_image_key_row_statuses(cloud_img_cfg)

        eff_key = self._resolve_effective_cloud_image_key()
        if entry.get("requires_key", True) and not eff_key:
            key_url = str(entry.get("key_url") or p_meta.get("key_url") or "").strip()
            hint = f" (ссылка: {key_url})" if key_url else ""
            show_toast(
                self,
                "Нужен API-ключ",
                f"Модель {display_name} выбрана. Вставьте ключ {p_label}{hint}.",
                kind="warning",
            )
            return

        show_toast(
            self,
            "Облачная модель выбрана",
            f"Выбрана модель генерации изображений: {display_name}",
            kind="success",
        )

    def _on_open_characters_gallery(self):
        """Закрывает окно настроек перед открытием галереи, предотвращая наслоение DWM-слоев."""
        self._requested_open_gallery = True
        was_visible = self.isVisible()
        self.accept()
        # Для unit-тестов без модального event loop передаем синхронный вызов
        if not was_visible and hasattr(self.window, "_open_characters_gallery_dialog"):
            self.window._open_characters_gallery_dialog()

    def _on_open_bug_report(self):
        """Закрывает окно настроек перед открытием диалога отчёта об ошибке, избегая вложенной модальности."""
        self._requested_open_bug_report = True
        was_visible = self.isVisible()
        self.accept()
        if not was_visible and hasattr(self.window, "open_bug_report_dialog"):
            self.window.open_bug_report_dialog(source="settings")

    def _on_exit_clicked(self):
        """Безопасно закрывает диалог настроек и главное окно."""
        self.close()
        if hasattr(self.window, "close"):
            self.window.close()

    def _on_web_search_settings_changed(self):
        header = getattr(self.window, "chat_header_bar", None)
        if header is not None and hasattr(header, "refresh_web_search_state"):
            try:
                header.refresh_web_search_state()
            except Exception:
                pass

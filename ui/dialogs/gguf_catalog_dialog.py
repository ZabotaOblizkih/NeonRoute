"""
ui/dialogs/gguf_catalog_dialog.py
=================================
Модальное окно каталога и загрузки GGUF-моделей для NeonRoute в стиле Windows 11 Fluent Design
(FramelessDialog, FluentTitleBar, Dynamic Adaptive Palette).
Автоматически анализирует конфигурацию ПК (GPU, VRAM, топологию дисплея, RAM и тип KV-кэша),
отображает модели, идеально подходящие под текущую конфигурацию, поддерживает произвольный
поиск по HuggingFace Hub с автовыбором лучшей квантовки и фоновую загрузку с докачкой (.part).
"""

import configparser
import logging
import math
import os
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PyQt6.QtCore import QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qframelesswindow import FramelessDialog
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    FluentTitleBar,
    IconWidget,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    SmoothScrollDelegate,
    SwitchButton,
)

import config
from services.layer_budgeter import LayerBudgeter
from services.llama_downloader import download_file
from services.server_config import ServerConfigResolver
from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog
from ui.common.palette_utils import extract_adaptive_palette
from ui.common.toast_helper import toast_error, toast_info, toast_success, toast_warning
from utils.config_manager import ConfigManager
from utils.system_monitor import SystemMonitor

logger = logging.getLogger("NeonRoute.GGUFCatalogDialog")


CURATED_GGUF_MODELS: List[Dict[str, Any]] = [
    {
        "id": "qwen2.5-3b-instruct",
        "title": "Qwen 2.5 3B Instruct",
        "family": "Qwen • 3B",
        "repo_id": "Qwen/Qwen2.5-3B-Instruct-GGUF",
        "filename": "qwen2.5-3b-instruct-q4_k_m.gguf",
        "sha256": "626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d",
        "size_mb": 2010.0,
        "modes": ["assistant", "rp"],
        "capabilities": ["tools"],
        "released_at": "2024-09",
        "priority_score": 45,
        "hardware_tags": ["nvidia", "amd", "intel", "cpu"],
        "badge": "Лёгкая универсальная",
        "desc": "Быстрая и компактная модель для мгновенных ответов Эларии, ноутбуков и видеокарт от 4 ГБ VRAM.",
    },
    {
        "id": "qwen2.5-coder-3b-instruct",
        "title": "Qwen 2.5 Coder 3B Instruct",
        "family": "Qwen • 3B Code",
        "repo_id": "Qwen/Qwen2.5-Coder-3B-Instruct-GGUF",
        "filename": "qwen2.5-coder-3b-instruct-q4_k_m.gguf",
        "sha256": "724fb256bec1ff062b2f65e4569e871ad2e95ab2a3989723d1769c54294730b7",
        "size_mb": 2010.0,
        "modes": ["engineer", "assistant"],
        "capabilities": ["tools"],
        "released_at": "2024-11",
        "priority_score": 50,
        "hardware_tags": ["nvidia", "amd", "intel", "cpu"],
        "badge": "Лёгкий Инженер",
        "desc": "Компактная специализированная кодовая модель для режима «Инженер» на видеокартах 4–6 ГБ VRAM.",
    },
    {
        "id": "qwen2.5-vl-3b-instruct",
        "title": "Qwen 2.5 VL 3B Instruct",
        "family": "Qwen • 3B Vision",
        "repo_id": "ggml-org/Qwen2.5-VL-3B-Instruct-GGUF",
        "filename": "Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf",
        "sha256": "d02fe9b69ad8cadbbd228e387667af66612c44bed29ffc8eb1e7caf9ac486c12",
        "size_mb": 1840.5,
        "mmproj_filename": "mmproj-Qwen2.5-VL-3B-Instruct-Q8_0.gguf",
        "mmproj_size_mb": 805.6,
        "mmproj_sha256": "980c9b2f78c04e6cff93d277ada09e768394f112d75db3b4e9dea8a69f9fb904",
        "modes": ["assistant"],
        "capabilities": ["vision", "tools"],
        "released_at": "2025-02",
        "priority_score": 70,
        "hardware_tags": ["nvidia", "amd", "intel", "cpu"],
        "badge": "Компактная Vision",
        "desc": "Компактная мультимодальная модель для анализа изображений, скриншотов и документов (с адаптером mmproj).",
    },
    {
        "id": "llama-3.2-3b-instruct",
        "title": "Llama 3.2 3B Instruct",
        "family": "Llama • 3B",
        "repo_id": "bartowski/Llama-3.2-3B-Instruct-GGUF",
        "filename": "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
        "sha256": "6c1a2b41161032677be168d354123594c0e6e67d2b9227c84f296ad037c728ff",
        "size_mb": 1930.0,
        "modes": ["assistant", "rp"],
        "capabilities": ["tools"],
        "released_at": "2024-09",
        "priority_score": 48,
        "hardware_tags": ["nvidia", "amd", "intel", "cpu"],
        "badge": "Лёгкая Llama",
        "desc": "Сбалансированная компактная модель от Meta для быстрых диалогов и ролевого чата на бюджетных ПК.",
    },
    {
        "id": "qwen2.5-coder-7b-instruct",
        "title": "Qwen 2.5 Coder 7B Instruct",
        "family": "Qwen • 7B Code",
        "repo_id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
        "filename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf",
        "sha256": "509287f78cb4d4cf6b3843734733b914b2c158e43e22a7f4bf5e963800894d3c",
        "size_mb": 4470.0,
        "modes": ["engineer", "assistant"],
        "capabilities": ["tools"],
        "released_at": "2024-11",
        "priority_score": 55,
        "hardware_tags": ["nvidia", "amd", "intel"],
        "badge": "Эталон для Инженера",
        "desc": "Оптимальная модель для генерации Python-кода, автотестов и работы в песочнице на 6–8 ГБ VRAM.",
    },
    {
        "id": "qwen2.5-vl-7b-instruct",
        "title": "Qwen 2.5 VL 7B Instruct",
        "family": "Qwen • 7B Vision",
        "repo_id": "bartowski/Qwen_Qwen2.5-VL-7B-Instruct-GGUF",
        "filename": "Qwen_Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf",
        "sha256": "3f4513330aa7f109922bd701d773575484ae2b4a4090d6511260a2a4f8e3d069",
        "size_mb": 4466.1,
        "mmproj_filename": "mmproj-Qwen_Qwen2.5-VL-7B-Instruct-f16.gguf",
        "mmproj_size_mb": 1291.4,
        "mmproj_sha256": "c24a7f5fcfc68286f0a217023b6738e73bea4f11787a43e8238d4bb1b8604cde",
        "modes": ["assistant"],
        "capabilities": ["vision", "tools"],
        "released_at": "2025-02",
        "priority_score": 78,
        "hardware_tags": ["nvidia", "amd", "intel"],
        "badge": "Vision для 8 ГБ",
        "desc": "Точная мультимодальная модель для разбора скриншотов, схем, OCR и фото (скачивается вместе с mmproj).",
    },
    {
        "id": "llama-3.1-8b-instruct",
        "title": "Llama 3.1 8B Instruct",
        "family": "Llama • 8B",
        "repo_id": "bartowski/Meta-Llama-3.1-8B-Instruct-GGUF",
        "filename": "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf",
        "sha256": "7b064f5842bf9532c91456deda288a1b672397a54fa729aa665952863033557c",
        "size_mb": 4690.0,
        "modes": ["assistant", "rp"],
        "capabilities": ["tools"],
        "released_at": "2024-07",
        "priority_score": 40,
        "hardware_tags": ["nvidia", "amd", "intel"],
        "badge": "Универсал (Ассистент)",
        "desc": "Надёжная базовая модель от Meta для режима Ассистента, анализа документов и повседневного общения.",
    },
    {
        "id": "l3-8b-stheno-v3.2",
        "title": "Llama 3 Stheno 8B v3.2",
        "family": "Llama • 8B RP",
        "repo_id": "bartowski/L3-8B-Stheno-v3.2-GGUF",
        "filename": "L3-8B-Stheno-v3.2-Q4_K_M.gguf",
        "sha256": "8e98c1953f9c04e060fd9640bbe866685c844363a2360f09099b79c6c9195fc4",
        "size_mb": 4690.0,
        "modes": ["rp", "assistant"],
        "capabilities": [],
        "released_at": "2024-06",
        "priority_score": 42,
        "hardware_tags": ["nvidia", "amd", "intel"],
        "badge": "Лучшая для Ролевого чата",
        "desc": "Специализированная ролевая модель для живого отыгрыша карточек персонажей и художественных сцен.",
    },
    {
        "id": "qwen3-8b",
        "title": "Qwen 3 8B (Thinking)",
        "family": "Qwen • 8B Reasoning",
        "repo_id": "Qwen/Qwen3-8B-GGUF",
        "filename": "Qwen3-8B-Q4_K_M.gguf",
        "sha256": "d98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785",
        "size_mb": 4800.0,
        "modes": ["engineer", "assistant"],
        "capabilities": ["thinking", "tools"],
        "released_at": "2025-04",
        "priority_score": 92,
        "hardware_tags": ["nvidia", "amd", "intel"],
        "badge": "Думающая (<think>)",
        "desc": "Гибридная модель с глубокими рассуждениями <think> для сложной архитектуры, логики и кода.",
    },
    {
        "id": "gemma-3-12b-it",
        "title": "Gemma 3 12B Instruct",
        "family": "Gemma • 12B Vision",
        "repo_id": "bartowski/google_gemma-3-12b-it-GGUF",
        "filename": "google_gemma-3-12b-it-Q4_K_M.gguf",
        "sha256": "fc57f67efa46d711c346e587cbef7d049e95f3df8db2eb2271153343ef0acc7b",
        "size_mb": 6960.0,
        "mmproj_filename": "mmproj-google_gemma-3-12b-it-f16.gguf",
        "mmproj_size_mb": 814.6,
        "mmproj_sha256": "30c02d056410848227001830866e0a269fcc28aaf8ca971bded494003de9f5a5",
        "modes": ["assistant", "rp", "engineer"],
        "capabilities": ["vision", "tools"],
        "released_at": "2025-03",
        "priority_score": 88,
        "hardware_tags": ["nvidia", "amd", "intel"],
        "badge": "Продвинутая 12B Vision",
        "desc": "Мощная мультимодальная модель для 12–16 ГБ VRAM (на 8 ГБ работает с частичной выгрузкой слоёв в ОЗУ; качается с mmproj).",
    },
]

TRUSTED_HF_AUTHORS: Tuple[str, ...] = ("bartowski", "unsloth", "ggml-org", "Qwen")

MODE_LABELS: Dict[str, str] = {
    "assistant": "Ассистент",
    "rp": "Ролевой чат",
    "engineer": "Инженер",
}

MODE_ICONS: Dict[str, Any] = {
    "assistant": FIF.CHAT,
    "rp": FIF.PEOPLE,
    "engineer": FIF.COMMAND_PROMPT,
}


def resolve_target_models_dir() -> Path:
    """
    Определяет актуальную папку для сохранения .gguf моделей:
    1) Секция [PATHS] -> models_dir в server_config.ini
    2) Секция [llama_server] -> models_dir в server_config.ini
    3) Стандартная папка config.LOCAL_MODELS_DIR (models/)
    """
    try:
        ini_cfg = ServerConfigResolver.load_ini()
        custom_dir = str(ini_cfg.get("models_dir") or "").strip()
        if custom_dir:
            p = Path(custom_dir)
            if not p.is_absolute():
                p = config.BASE_DIR / p
            p.mkdir(parents=True, exist_ok=True)
            return p.resolve()

        ini_path = config.SERVER_CONFIG_INI_PATH
        if ini_path.is_file():
            parser = configparser.ConfigParser(interpolation=None)
            parser.read(str(ini_path), encoding="utf-8-sig")
            if parser.has_section("llama_server") and "models_dir" in parser["llama_server"]:
                raw = parser["llama_server"].get("models_dir", "").strip().strip('"').strip("'")
                if raw:
                    p = Path(raw)
                    if not p.is_absolute():
                        p = config.BASE_DIR / p
                    p.mkdir(parents=True, exist_ok=True)
                    return p.resolve()
    except Exception as e:
        logger.debug(f"[GGUFCatalog] Fallback to LOCAL_MODELS_DIR: {e}")

    target = config.LOCAL_MODELS_DIR
    target.mkdir(parents=True, exist_ok=True)
    return target.resolve()


def get_system_config_snapshot() -> Dict[str, Any]:
    """Считывает актуальный профиль оборудования и настройки KV-кэша/контекста (Zero-Freeze, без subprocess)."""
    import psutil
    hw = LayerBudgeter.detect_hardware_kv_profile()
    is_pure_compute, os_reserve_mb = LayerBudgeter.detect_gpu_topology()

    vram_total_mb = int(hw.get("vram_total_mb") or 0)
    try:
        ram_total_mb = round(psutil.virtual_memory().total / (1024.0 * 1024.0), 1)
    except Exception:
        ram_total_mb = 16384.0
    vendor = str(hw.get("vendor") or "unknown").lower()
    gpu_name = str(hw.get("gpu_name") or "Unknown GPU")

    app_cfg = ConfigManager.load_config()
    kv_type = str(app_cfg.get("kv_cache_type", "q8_0")).lower()
    ini_cfg = ServerConfigResolver.load_ini()
    default_ctx = int(ini_cfg.get("default_context", 14336) or 14336)
    eff_ctx = min(max(4096, default_ctx), 8192)
    kv_mb = LayerBudgeter.estimate_kv_cache_mb(eff_ctx, cache_type=kv_type)

    if vram_total_mb <= 512:
        usable_vram_mb = 0.0
    else:
        eff_os = os_reserve_mb if vendor == "nvidia" else max(os_reserve_mb, 650)
        safety_mb = 170
        compute_mb = 170
        usable_vram_mb = max(0.0, float(vram_total_mb - eff_os - safety_mb - kv_mb - compute_mb))

    return {
        "gpu_name": gpu_name,
        "vendor": vendor,
        "vram_total_mb": vram_total_mb,
        "ram_total_mb": ram_total_mb,
        "is_pure_compute": is_pure_compute,
        "os_reserve_mb": os_reserve_mb,
        "kv_cache_type": kv_type,
        "kv_cache_mb": kv_mb,
        "usable_vram_mb": usable_vram_mb,
    }


def evaluate_model_for_hardware(
    size_mb: float,
    vram_total_mb: int,
    ram_total_mb: float,
    vendor: str = "nvidia",
    is_primary_display: bool = True,
    kv_cache_type: str = "q8_0",
) -> Tuple[int, float, str, str]:
    """
    Оценивает совместимость модели размера size_mb с конфигурацией пользователя.
    Возвращает кортеж (tier, sort_score, badge_text, detail_text):
      tier == 0: Идеально ложится под текущий конфиг (100% в VRAM, либо оптимальная лёгкая для CPU/iGPU)
      tier == 1: Пойдёт с частичной выгрузкой слоёв в системную ОЗУ (медленнее)
      tier == 2: Слишком тяжёлая для текущего ПК (недостаточно памяти)
    """
    kv_mb = LayerBudgeter.estimate_kv_cache_mb(8192, cache_type=kv_cache_type)
    if vram_total_mb <= 512:
        usable_vram = 0.0
    else:
        os_res = (600 if is_primary_display else 200) if vendor == "nvidia" else 650
        safety = 170
        compute = 150 if size_mb < 5000 else 220
        usable_vram = max(0.0, float(vram_total_mb - os_res - safety - kv_mb - compute))

    safe_ram_for_offload = max(0.0, (ram_total_mb * 0.60) - 1500.0)

    if usable_vram > 0 and size_mb <= usable_vram:
        utilization_gap = usable_vram - size_mb
        return (
            0,
            float(utilization_gap),
            "Идеально для вашей GPU",
            f"100% в VRAM (~{size_mb / 1024:.1f} ГБ из {usable_vram / 1024:.1f} ГБ доступных)",
        )
    elif vram_total_mb <= 512 and size_mb <= 2300 and size_mb <= safe_ram_for_offload:
        return (
            0,
            float(size_mb),
            "Оптимально для CPU / iGPU",
            f"Полностью помещается в ОЗУ (~{size_mb / 1024:.1f} ГБ)",
        )
    elif (size_mb - usable_vram) <= safe_ram_for_offload and size_mb <= (usable_vram + safe_ram_for_offload):
        ram_part_gb = max(0.0, size_mb - usable_vram) / 1024.0
        if vram_total_mb <= 512:
            return (
                1,
                float(size_mb),
                "Нагрузка на CPU (медленно)",
                f"Работа целиком в ОЗУ (~{size_mb / 1024:.1f} ГБ)",
            )
        return (
            1,
            float(size_mb - usable_vram),
            "Частично в ОЗУ (медленнее)",
            f"В системную ОЗУ выгрузится ~{ram_part_gb:.1f} ГБ весов",
        )
    else:
        return (
            2,
            float(size_mb),
            "Слишком тяжёлая для ПК",
            "Недостаточно VRAM и ОЗУ для безопасного запуска",
        )


def quant_preference_score(filename: str) -> int:
    """Приоритет выбора квантовки среди файлов, подходящих под бюджет памяти."""
    fn = filename.lower()
    prefs = [
        "q4_k_m",
        "q5_k_m",
        "q4_k_s",
        "q5_k_s",
        "iq4_xs",
        "q4_0",
        "q6_k",
        "q3_k_m",
        "q3_k_s",
        "q8_0",
        "q2_k",
    ]
    for idx, p in enumerate(prefs):
        if p in fn:
            return idx
    return 99


def is_thinking_model_name(name: str) -> bool:
    low = (name or "").lower()
    keywords = getattr(config, "THINKING_MODEL_KEYWORDS", ("r1", "qwq", "qwen3", "gemma-4", "gemma4", "think", "reasoning"))
    return any(k in low for k in keywords)


def is_vision_model_name(name: str) -> bool:
    low = (name or "").lower()
    keywords = (
        "vl", "vision", "llava", "pixtral", "minicpm", "internvl",
        "cogvlm", "moondream", "gemma-3", "gemma3", "gemma-4", "gemma4",
    )
    return any(k in low for k in keywords)


def is_tools_model_name(name: str) -> bool:
    low = (name or "").lower()
    keywords = (
        "qwen2.5", "qwen3", "llama-3.1", "llama-3.2", "llama-3.3",
        "llama3.1", "llama3.2", "llama3.3", "mistral", "gemma-3", "gemma3",
        "gemma-4", "gemma4", "deepseek", "hermes", "functionary", "toolace",
    )
    return any(k in low for k in keywords)


def is_mtp_model_name(name: str) -> bool:
    low = (name or "").lower()
    keywords = (
        "mtp", "nextn", "deepseek-v3", "deepseek-r1",
        "qwen3.5", "qwen3_5", "gemma-4", "gemma4",
    )
    return any(k in low for k in keywords)


def detect_model_capabilities(
    model_data: Dict[str, Any],
    models_dir: Optional[Path] = None,
) -> List[str]:
    """Определяет возможности модели (thinking, vision, tools, mtp) для отображения Fluent-плашек."""
    caps = set()
    explicit = model_data.get("capabilities")
    if isinstance(explicit, (list, tuple, set)):
        for c in explicit:
            if c in ("thinking", "vision", "tools", "mtp"):
                caps.add(c)

    title = str(model_data.get("title") or "")
    filename = str(model_data.get("filename") or "")
    repo_id = str(model_data.get("repo_id") or "")
    combined = f"{title} {filename} {repo_id}"

    if is_thinking_model_name(title) or is_thinking_model_name(filename):
        caps.add("thinking")
    if model_data.get("mmproj_filename") or is_vision_model_name(combined):
        caps.add("vision")
    if explicit is None and is_tools_model_name(combined):
        caps.add("tools")
    if model_data.get("has_mtp") or is_mtp_model_name(combined):
        caps.add("mtp")

    if models_dir is not None and filename:
        model_path = models_dir / Path(filename).name
        if model_path.is_file():
            try:
                if ServerConfigResolver.resolve_mmproj_for_model(model_path) is not None:
                    caps.add("vision")
            except Exception:
                pass
            try:
                if ServerConfigResolver.resolve_mtp_draft_for_model(model_path) is not None:
                    caps.add("mtp")
            except Exception:
                pass

    order = ("thinking", "vision", "tools", "mtp")
    return [c for c in order if c in caps]


def _is_mtp_sidecar_filename(rfilename: str) -> bool:
    """Распознаёт внешние MTP/draft/dflash адаптеры (не являются самостоятельной моделью)."""
    low = (rfilename or "").replace("\\", "/").lower()
    base = low.rsplit("/", 1)[-1]
    if "/mtp/" in f"/{low}" or base.startswith(("mtp-", "mtp_", "dflash-", "dflash_", "draft-", "draft_", "eagle-", "eagle_")):
        return True
    if any(tok in base for tok in ("-mtp.", "_mtp.", "-dflash.", "_dflash.", "-draft.", "_draft.")):
        return True
    return False


def _is_auxiliary_gguf_filename(rfilename: str) -> bool:
    """
    Отсекает служебные/вспомогательные GGUF-файлы (mmproj, MTP/dflash/draft, vision-энкодеры, LoRA),
    чтобы они не выдавались за самостоятельную основную модель.
    """
    low = (rfilename or "").replace("\\", "/").lower()
    base = low.rsplit("/", 1)[-1]
    if "-of-00" in low or "mmproj" in low or "imatrix" in base:
        return True
    if _is_mtp_sidecar_filename(low):
        return True
    if any(seg in f"/{low}" for seg in ("/vision/", "/lora/", "/adapters/", "/projector/")):
        return True
    if any(base.startswith(p) for p in ("lora-", "lora_", "adapter-", "adapter_", "projector-", "projector_", "clip-", "clip_")):
        return True
    return False


def _pick_best_mmproj(candidates: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Выбирает оптимальный mmproj-адаптер (приоритет: q8_0 -> f16 -> bf16 -> прочие, кроме f32 если есть компактнее)."""
    if not candidates:
        return None

    def _score(item: Dict[str, Any]) -> Tuple[int, float]:
        fn = str(item.get("filename") or "").lower()
        if "q8_0" in fn:
            prio = 0
        elif "f16" in fn and "bf16" not in fn:
            prio = 1
        elif "bf16" in fn:
            prio = 2
        elif "f32" in fn:
            prio = 4
        else:
            prio = 3
        return (prio, float(item.get("size_mb") or 0.0))

    return sorted(candidates, key=_score)[0]


def _effective_model_size_mb(item: Dict[str, Any]) -> float:
    base_mb = float(item.get("size_mb") or 0.0)
    mm_mb = float(item.get("mmproj_size_mb") or 0.0)
    return base_mb + mm_mb


def _model_recency_priority(item: Dict[str, Any]) -> float:
    """Возвращает приоритет новизны/поколения модели для сортировки внутри одного tier."""
    explicit = item.get("priority_score")
    if isinstance(explicit, (int, float)):
        return float(explicit)

    released = str(item.get("released_at") or "").strip()
    if len(released) >= 7:
        try:
            year = int(released[:4])
            month = int(released[5:7])
            return float((year - 2023) * 24 + month)
        except ValueError:
            pass

    low = f"{item.get('title', '')} {item.get('filename', '')} {item.get('repo_id', '')}".lower()
    if any(k in low for k in ("qwen3.5", "qwen3_5", "gemma-4", "gemma4")):
        return 100.0
    if any(k in low for k in ("qwen3", "gemma-3", "gemma3", "deepseek-r1", "deepseek-v3")):
        return 90.0
    if any(k in low for k in ("qwen2.5-vl", "qwen_qwen2.5-vl")):
        return 75.0
    if any(k in low for k in ("qwen2.5", "llama-3.3", "llama-3.2", "llama-3.1")):
        return 50.0
    return 30.0


def _compute_hf_fresh_score(
    last_modified: Any,
    downloads: int,
    likes: int,
    now_dt: Optional[datetime] = None,
) -> float:
    """Комбинирует свежесть репозитория и популярность (скачивания + лайки)."""
    ref = now_dt or datetime.now(timezone.utc)
    recency_bonus = 0.0
    dt_obj: Optional[datetime] = None
    if isinstance(last_modified, datetime):
        dt_obj = last_modified if last_modified.tzinfo else last_modified.replace(tzinfo=timezone.utc)
    elif isinstance(last_modified, str) and last_modified.strip():
        try:
            raw = last_modified.strip().replace("Z", "+00:00")
            dt_obj = datetime.fromisoformat(raw)
            if dt_obj.tzinfo is None:
                dt_obj = dt_obj.replace(tzinfo=timezone.utc)
        except Exception:
            dt_obj = None

    if dt_obj is not None:
        age_days = max(0.0, (ref - dt_obj).total_seconds() / 86400.0)
        recency_bonus = max(0.0, 100.0 - min(age_days, 365.0) * (100.0 / 365.0))

    dl_bonus = math.log10(max(0, int(downloads)) + 1) * 12.0
    like_bonus = math.log10(max(0, int(likes)) + 1) * 8.0
    return round(recency_bonus + dl_bonus + like_bonus, 2)


CAPABILITY_META: Dict[str, Dict[str, Any]] = {
    "thinking": {
        "icon": FIF.ROBOT,
        "label": "Think",
        "fg": "#C084FC",
        "bg": "rgba(168, 85, 247, 0.16)",
        "brd": "rgba(168, 85, 247, 0.38)",
        "tooltip": "Думающая модель (поддерживает рассуждения <think>)",
    },
    "vision": {
        "icon": FIF.VIEW,
        "label": "Vision",
        "fg": "#38BDF8",
        "bg": "rgba(56, 189, 248, 0.16)",
        "brd": "rgba(56, 189, 248, 0.38)",
        "tooltip": "Мультимодальная модель (поддержка изображений через mmproj)",
    },
    "tools": {
        "icon": FIF.DEVELOPER_TOOLS,
        "label": "Tools",
        "fg": "#34D399",
        "bg": "rgba(16, 185, 129, 0.16)",
        "brd": "rgba(16, 185, 129, 0.38)",
        "tooltip": "Поддержка вызова инструментов (function calling)",
    },
    "mtp": {
        "icon": FIF.SPEED_HIGH,
        "label": "MTP",
        "fg": "#FBBF24",
        "bg": "rgba(245, 158, 11, 0.16)",
        "brd": "rgba(245, 158, 11, 0.38)",
        "tooltip": "Поддержка Multi-Token Prediction (MTP) для ускорения генерации",
    },
}


class _GGUFDownloadWorker(QThread):
    """
    Долгоживущий фоновый поток скачивания .gguf модели (parent=None).
    Не уничтожается при закрытии модального окна каталога, позволяя загрузке
    завершиться в фоне и отображать актуальный прогресс при повторном открытии окна.
    """

    progress_signal = pyqtSignal(str, int, int, float)  # filename, downloaded_bytes, total_bytes, speed_mb_s
    finished_signal = pyqtSignal(bool, str, str, str)   # success, filename, dest_path_str, message

    def __init__(
        self,
        url: str,
        dest_path: Path,
        model_title: str,
        expected_sha256: str = "",
        repo_id: str = "",
        extra_downloads: Optional[List[Dict[str, Any]]] = None,
    ):
        super().__init__(parent=None)
        self.url = url
        self.dest_path = dest_path
        self.filename = dest_path.name
        self.model_title = model_title
        self.expected_sha256 = expected_sha256
        self.repo_id = repo_id
        self.extra_downloads: List[Dict[str, Any]] = list(extra_downloads or [])
        self._cancel_event = threading.Event()
        self._stop_requested = False
        self.stop_reason: str = ""
        self.last_downloaded: int = 0
        self.last_total: int = 0
        self.last_speed_mb: float = 0.0
        self.step_index: int = 1
        self.step_count: int = 1 + len(self.extra_downloads)
        self.active_label: str = ""

    def pause(self):
        self.stop_reason = "paused"
        self._stop_requested = False
        self._cancel_event.set()

    def stop_and_cleanup(self):
        self.stop_reason = "stopped"
        self._stop_requested = True
        self._cancel_event.set()

    def cancel(self):
        # Штатная отмена при закрытии приложения: сохраняет .part для докачки
        self.pause()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def _cleanup_part_cache(self):
        targets = [self.dest_path]
        for extra in self.extra_downloads:
            ep = extra.get("dest_path")
            if isinstance(ep, Path):
                targets.append(ep)
            elif ep:
                targets.append(Path(str(ep)))
        for t in targets:
            part_path = t.with_suffix(t.suffix + ".part")
            meta_path = part_path.with_name(part_path.name + ".meta.json")
            for p in (part_path, meta_path):
                try:
                    p.unlink(missing_ok=True)
                except Exception as e:
                    logger.debug(f"[GGUFCatalog] Не удалось удалить {p.name}: {e}")

    def run(self):
        tasks: List[Dict[str, Any]] = [
            {
                "url": self.url,
                "dest_path": self.dest_path,
                "expected_sha256": self.expected_sha256,
                "label": "",
            }
        ]
        for extra in self.extra_downloads:
            ep = extra.get("dest_path")
            if not ep or not extra.get("url"):
                continue
            tasks.append(
                {
                    "url": str(extra["url"]),
                    "dest_path": ep if isinstance(ep, Path) else Path(str(ep)),
                    "expected_sha256": str(extra.get("expected_sha256") or ""),
                    "label": str(extra.get("label") or "mmproj"),
                }
            )
        self.step_count = len(tasks)

        try:
            for idx, task in enumerate(tasks, start=1):
                if self._cancel_event.is_set():
                    raise InterruptedError("Загрузка отменена")
                self.step_index = idx
                self.active_label = task["label"]
                t_dest: Path = task["dest_path"]
                t_url: str = task["url"]
                t_sha: str = task["expected_sha256"]

                start_ts = time.monotonic()
                last_emit_ts = 0.0
                initial_bytes: Optional[int] = None

                def _on_prog(cur: int, tot: int, _start=start_ts):
                    nonlocal last_emit_ts, initial_bytes
                    now = time.monotonic()
                    if initial_bytes is None:
                        initial_bytes = cur
                    self.last_downloaded = cur
                    self.last_total = tot
                    if now - last_emit_ts >= 0.12 or (tot > 0 and cur >= tot):
                        elapsed = max(0.001, now - _start)
                        delta_bytes = max(0, cur - initial_bytes)
                        speed_mb = (delta_bytes / (1024.0 * 1024.0)) / elapsed
                        self.last_speed_mb = speed_mb
                        last_emit_ts = now
                        self.progress_signal.emit(self.filename, cur, tot, speed_mb)

                if t_dest.is_file() and t_dest.stat().st_size > 0 and idx == 1 and len(tasks) > 1:
                    logger.info(f"[GGUFCatalog] Основной файл уже скачан, пропуск шага 1/{len(tasks)}: {t_dest.name}")
                    continue

                logger.info(
                    f"[GGUFCatalog] Старт загрузки ({idx}/{len(tasks)}) «{self.model_title}» ({t_dest.name}) | "
                    f"expected_sha256={'да' if t_sha else 'нет'}"
                )
                download_file(
                    url=t_url,
                    dest_path=t_dest,
                    progress_callback=_on_prog,
                    timeout=60,
                    max_retries=5,
                    retry_delay=1.0,
                    cancel_event=self._cancel_event,
                    expected_sha256=t_sha or None,
                    verify_etag_sha256=True,
                    adaptive_multipart=True,
                    max_connections=6,
                    metadata={
                        "url": t_url,
                        "repo_id": self.repo_id,
                        "model_title": self.model_title,
                    },
                )
                logger.info(f"[GGUFCatalog] Загрузка завершена ({idx}/{len(tasks)}): {t_dest.name}")

            msg_extra = " (включая mmproj)" if len(tasks) > 1 else ""
            self.finished_signal.emit(
                True,
                self.filename,
                str(self.dest_path),
                f"Модель «{self.model_title}» ({self.filename}){msg_extra} успешно скачана в папку models!",
            )
        except InterruptedError as ie:
            if self._stop_requested:
                self._cleanup_part_cache()
                logger.info(f"[GGUFCatalog] Загрузка остановлена пользователем, кэш очищен: {self.filename}")
                self.finished_signal.emit(
                    False,
                    self.filename,
                    "",
                    "STOPPED:Загрузка остановлена, временный кэш (.part) удалён.",
                )
            else:
                self.stop_reason = "paused"
                logger.info(f"[GGUFCatalog] Загрузка приостановлена: {self.filename} ({ie})")
                self.finished_signal.emit(
                    False,
                    self.filename,
                    "",
                    "PAUSED:Загрузка приостановлена (прогресс .part сохранён).",
                )
        except Exception as e:
            logger.error(f"[GGUFCatalog] Ошибка загрузки {self.filename}: {e}", exc_info=True)
            self.finished_signal.emit(False, self.filename, "", f"Ошибка загрузки {self.filename}: {e}")


_ACTIVE_DOWNLOAD_WORKER: Optional[_GGUFDownloadWorker] = None
_ORPHANED_SEARCH_WORKERS: List["_HFSearchWorker"] = []
_GLOBAL_REFRESH_CALLBACKS: List[Callable[[], None]] = []


def get_active_download_worker() -> Optional[_GGUFDownloadWorker]:
    global _ACTIVE_DOWNLOAD_WORKER
    if _ACTIVE_DOWNLOAD_WORKER is not None and _ACTIVE_DOWNLOAD_WORKER.isRunning():
        return _ACTIVE_DOWNLOAD_WORKER
    return None


def _on_global_download_worker_finished(worker: _GGUFDownloadWorker):
    """Штатный сброс ссылки _ACTIVE_DOWNLOAD_WORKER только после полного завершения ОС-потока (QThread.finished)."""
    global _ACTIVE_DOWNLOAD_WORKER
    if _ACTIVE_DOWNLOAD_WORKER is worker:
        _ACTIVE_DOWNLOAD_WORKER = None
    try:
        worker.deleteLater()
    except Exception:
        pass


def _on_global_download_finished(success: bool, filename: str, dest_path_str: str, message: str):
    for cb in list(_GLOBAL_REFRESH_CALLBACKS):
        try:
            cb()
        except Exception:
            pass

    if "PYTEST_CURRENT_TEST" not in os.environ:
        app_win = QApplication.activeWindow()
        if app_win is not None and isinstance(app_win, QWidget):
            if success:
                toast_success(app_win, "Модель загружена", message)
            else:
                msg = message or ""
                if msg.startswith("STOPPED:"):
                    toast_info(app_win, "Загрузка остановлена", f"Скачивание {filename} прервано, кэш (.part) удалён.")
                elif msg.startswith("PAUSED:") or "отменена" in msg.lower():
                    toast_info(app_win, "Загрузка на паузе", f"Загрузка {filename} приостановлена (прогресс .part сохранён).")
                else:
                    toast_error(app_win, "Ошибка загрузки модели", msg)


class _HFSearchWorker(QThread):
    """Фоновый поток поиска GGUF-репозиториев и их квантовок через HuggingFace Hub API."""

    results_ready = pyqtSignal(str, list, str)

    def __init__(self, query: str, hw_snap: Dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.query = query.strip()
        self.hw_snap = hw_snap
        self._aborted = False

    def abort(self):
        self._aborted = True

    def run(self):
        if not self.query or self._aborted:
            return
        try:
            from huggingface_hub import HfApi

            api = HfApi()
            raw_models = list(
                api.list_models(
                    search=self.query,
                    filter="gguf",
                    sort="downloads",
                    limit=10,
                )
            )
            if self._aborted:
                return

            vram = int(self.hw_snap.get("vram_total_mb") or 0)
            ram = float(self.hw_snap.get("ram_total_mb") or 16384.0)
            vendor = str(self.hw_snap.get("vendor") or "nvidia")
            is_prim = not bool(self.hw_snap.get("is_pure_compute", False))
            kv_type = str(self.hw_snap.get("kv_cache_type") or "q8_0")

            items: List[Dict[str, Any]] = []
            for m in raw_models:
                if self._aborted:
                    return
                if getattr(m, "gated", False) or getattr(m, "private", False):
                    continue
                try:
                    info = api.model_info(m.id, files_metadata=True)
                except Exception:
                    continue

                variants: List[Dict[str, Any]] = []
                mmproj_candidates: List[Dict[str, Any]] = []
                has_mtp_sidecar = False
                for s in (info.siblings or []):
                    fn = getattr(s, "rfilename", "") or ""
                    fn_low = fn.lower()
                    if not fn_low.endswith(".gguf"):
                        continue
                    sz_bytes = int(getattr(s, "size", 0) or 0)
                    sz_mb = round(sz_bytes / (1024.0 * 1024.0), 1)
                    if sz_mb <= 15.0:
                        continue

                    lfs_info = getattr(s, "lfs", None)
                    sha256_val = ""
                    if isinstance(lfs_info, dict):
                        sha256_val = str(lfs_info.get("sha256") or "").strip()
                    elif lfs_info is not None:
                        sha256_val = str(getattr(lfs_info, "sha256", "") or "").strip()

                    if "mmproj" in fn_low:
                        mmproj_candidates.append(
                            {
                                "filename": fn,
                                "size_mb": sz_mb,
                                "sha256": sha256_val,
                            }
                        )
                        continue

                    if _is_mtp_sidecar_filename(fn):
                        has_mtp_sidecar = True
                        continue

                    if _is_auxiliary_gguf_filename(fn):
                        continue

                    tier, sort_score, badge, detail = evaluate_model_for_hardware(
                        sz_mb, vram, ram, vendor, is_prim, kv_type
                    )

                    variants.append(
                        {
                            "filename": fn,
                            "size_mb": sz_mb,
                            "tier": tier,
                            "sort_score": sort_score,
                            "q_pref": quant_preference_score(fn),
                            "badge": badge,
                            "detail": detail,
                            "sha256": sha256_val,
                        }
                    )

                if not variants:
                    continue

                variants.sort(key=lambda v: (v["tier"], v["q_pref"], v["sort_score"]))
                best = variants[0]

                repo_short = m.id.split("/")[-1]
                low_repo = m.id.lower()
                if any(k in low_repo for k in ("coder", "code", "starcoder", "deepseek-coder", "qwen3", "r1")):
                    modes = ["engineer", "assistant"]
                elif any(k in low_repo for k in ("rp", "stheno", "lumimaid", "magnum", "roleplay", "story", "mytho")):
                    modes = ["rp", "assistant"]
                else:
                    modes = ["assistant", "rp", "engineer"]

                best_mmproj = _pick_best_mmproj(mmproj_candidates) if is_vision_model_name(m.id) or is_vision_model_name(best["filename"]) else None
                eff_tier, eff_score, eff_badge, eff_detail = (best["tier"], best["sort_score"], best["badge"], best["detail"])
                if best_mmproj is not None:
                    eff_tier, eff_score, eff_badge, eff_detail = evaluate_model_for_hardware(
                        best["size_mb"] + best_mmproj["size_mb"], vram, ram, vendor, is_prim, kv_type
                    )

                downloads_cnt = int(getattr(m, "downloads", 0) or 0)
                item_obj: Dict[str, Any] = {
                    "id": m.id,
                    "title": repo_short,
                    "family": f"HF • {m.id.split('/')[0]} • {downloads_cnt:,} скач.".replace(",", " "),
                    "repo_id": m.id,
                    "filename": best["filename"],
                    "size_mb": best["size_mb"],
                    "sha256": best.get("sha256", ""),
                    "modes": modes,
                    "badge": "HuggingFace GGUF",
                    "desc": f"Репозиторий: {m.id} ({len(variants)} вар. квантования)",
                    "variants": variants,
                    "tier": eff_tier,
                    "sort_score": eff_score,
                    "hw_badge": eff_badge,
                    "hw_detail": eff_detail,
                }
                if best_mmproj is not None:
                    item_obj["mmproj_filename"] = best_mmproj["filename"]
                    item_obj["mmproj_size_mb"] = best_mmproj["size_mb"]
                    item_obj["mmproj_sha256"] = best_mmproj.get("sha256", "")
                if has_mtp_sidecar:
                    item_obj["has_mtp"] = True
                item_obj["capabilities"] = detect_model_capabilities(item_obj)
                items.append(item_obj)

            items.sort(key=lambda it: (it["tier"], it["sort_score"]))
            if not self._aborted:
                self.results_ready.emit(self.query, items, "")
        except Exception as e:
            if not self._aborted:
                self.results_ready.emit(self.query, [], str(e))


class _HFFreshWorker(QThread):
    """Фоновый поток загрузки свежих GGUF-релизов от доверенных авторов HuggingFace Hub."""

    results_ready = pyqtSignal(list, str)

    def __init__(
        self,
        hw_snap: Dict[str, Any],
        authors: Tuple[str, ...] = TRUSTED_HF_AUTHORS,
        per_author_limit: int = 5,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.hw_snap = hw_snap
        self.authors = tuple(authors)
        self.per_author_limit = max(1, int(per_author_limit))
        self._aborted = False

    def abort(self):
        self._aborted = True

    def run(self):
        if self._aborted:
            return
        try:
            from huggingface_hub import HfApi

            api = HfApi()
            vram = int(self.hw_snap.get("vram_total_mb") or 0)
            ram = float(self.hw_snap.get("ram_total_mb") or 16384.0)
            vendor = str(self.hw_snap.get("vendor") or "nvidia")
            is_prim = not bool(self.hw_snap.get("is_pure_compute", False))
            kv_type = str(self.hw_snap.get("kv_cache_type") or "q8_0")
            now_dt = datetime.now(timezone.utc)

            seen_ids = set()
            items: List[Dict[str, Any]] = []
            for author in self.authors:
                if self._aborted:
                    return
                try:
                    raw_models = list(
                        api.list_models(
                            author=author,
                            filter="gguf",
                            sort="lastModified",
                            limit=self.per_author_limit,
                        )
                    )
                except Exception as e:
                    logger.debug(f"[GGUFCatalog] Fresh HF list failed for {author}: {e}")
                    continue

                for m in raw_models:
                    if self._aborted:
                        return
                    m_id = str(getattr(m, "id", "") or "")
                    if not m_id or m_id in seen_ids:
                        continue
                    seen_ids.add(m_id)
                    if getattr(m, "gated", False) or getattr(m, "private", False):
                        continue
                    try:
                        info = api.model_info(m_id, files_metadata=True)
                    except Exception:
                        continue

                    variants: List[Dict[str, Any]] = []
                    mmproj_candidates: List[Dict[str, Any]] = []
                    has_mtp_sidecar = False
                    for s in (info.siblings or []):
                        fn = getattr(s, "rfilename", "") or ""
                        fn_low = fn.lower()
                        if not fn_low.endswith(".gguf"):
                            continue
                        sz_bytes = int(getattr(s, "size", 0) or 0)
                        sz_mb = round(sz_bytes / (1024.0 * 1024.0), 1)
                        if sz_mb <= 15.0:
                            continue

                        lfs_info = getattr(s, "lfs", None)
                        sha256_val = ""
                        if isinstance(lfs_info, dict):
                            sha256_val = str(lfs_info.get("sha256") or "").strip()
                        elif lfs_info is not None:
                            sha256_val = str(getattr(lfs_info, "sha256", "") or "").strip()

                        if "mmproj" in fn_low:
                            mmproj_candidates.append(
                                {"filename": fn, "size_mb": sz_mb, "sha256": sha256_val}
                            )
                            continue

                        if _is_mtp_sidecar_filename(fn):
                            has_mtp_sidecar = True
                            continue

                        if _is_auxiliary_gguf_filename(fn):
                            continue

                        tier, sort_score, badge, detail = evaluate_model_for_hardware(
                            sz_mb, vram, ram, vendor, is_prim, kv_type
                        )
                        variants.append(
                            {
                                "filename": fn,
                                "size_mb": sz_mb,
                                "tier": tier,
                                "sort_score": sort_score,
                                "q_pref": quant_preference_score(fn),
                                "badge": badge,
                                "detail": detail,
                                "sha256": sha256_val,
                            }
                        )

                    if not variants:
                        continue

                    variants.sort(key=lambda v: (v["tier"], v["q_pref"], v["sort_score"]))
                    best = variants[0]

                    low_repo = m_id.lower()
                    if any(k in low_repo for k in ("coder", "code", "starcoder", "deepseek-coder", "qwen3", "r1")):
                        modes = ["engineer", "assistant"]
                    elif any(k in low_repo for k in ("rp", "stheno", "lumimaid", "magnum", "roleplay", "story", "mytho")):
                        modes = ["rp", "assistant"]
                    else:
                        modes = ["assistant", "rp", "engineer"]

                    best_mmproj = (
                        _pick_best_mmproj(mmproj_candidates)
                        if (is_vision_model_name(m_id) or is_vision_model_name(best["filename"]))
                        else None
                    )
                    eff_tier, eff_score, eff_badge, eff_detail = (
                        best["tier"],
                        best["sort_score"],
                        best["badge"],
                        best["detail"],
                    )
                    if best_mmproj is not None:
                        eff_tier, eff_score, eff_badge, eff_detail = evaluate_model_for_hardware(
                            best["size_mb"] + best_mmproj["size_mb"], vram, ram, vendor, is_prim, kv_type
                        )

                    last_mod = getattr(info, "last_modified", None) or getattr(m, "last_modified", None)
                    downloads_cnt = int(getattr(m, "downloads", 0) or getattr(info, "downloads", 0) or 0)
                    likes_cnt = int(getattr(m, "likes", 0) or getattr(info, "likes", 0) or 0)
                    fresh_score = _compute_hf_fresh_score(last_mod, downloads_cnt, likes_cnt, now_dt=now_dt)

                    released_str = ""
                    if isinstance(last_mod, datetime):
                        released_str = last_mod.strftime("%Y-%m")
                    elif isinstance(last_mod, str) and len(last_mod) >= 7:
                        released_str = last_mod[:7]

                    repo_short = m_id.split("/")[-1]
                    fam_parts = [f"HF • {author}"]
                    if released_str:
                        fam_parts.append(released_str)
                    if downloads_cnt > 0:
                        fam_parts.append(f"{downloads_cnt:,} скач.".replace(",", " "))

                    item_obj: Dict[str, Any] = {
                        "id": m_id,
                        "title": repo_short,
                        "family": " • ".join(fam_parts),
                        "repo_id": m_id,
                        "filename": best["filename"],
                        "size_mb": best["size_mb"],
                        "sha256": best.get("sha256", ""),
                        "modes": modes,
                        "badge": "Свежий релиз HF",
                        "desc": f"Репозиторий: {m_id} ({len(variants)} вар. квантования)",
                        "variants": variants,
                        "tier": eff_tier,
                        "sort_score": eff_score,
                        "hw_badge": eff_badge,
                        "hw_detail": eff_detail,
                        "priority_score": fresh_score,
                        "released_at": released_str,
                        "hardware_tags": ["nvidia", "amd", "intel", "cpu"],
                    }
                    if best_mmproj is not None:
                        item_obj["mmproj_filename"] = best_mmproj["filename"]
                        item_obj["mmproj_size_mb"] = best_mmproj["size_mb"]
                        item_obj["mmproj_sha256"] = best_mmproj.get("sha256", "")
                    if has_mtp_sidecar:
                        item_obj["has_mtp"] = True
                    item_obj["capabilities"] = detect_model_capabilities(item_obj)
                    items.append(item_obj)

            items.sort(key=lambda it: (it["tier"], -float(it.get("priority_score", 0.0)), it["sort_score"]))
            if not self._aborted:
                self.results_ready.emit(items, "")
        except Exception as e:
            if not self._aborted:
                self.results_ready.emit([], str(e))


def _retire_search_worker(worker: Optional[QThread]):
    """
    Безопасная утилизация поискового потока HuggingFace без риска падения
    'QThread: Destroyed while thread is still running'.
    Поток отвязывается от сигналов UI, помещается в модульный список
    _ORPHANED_SEARCH_WORKERS и удаляется строго по нативному сигналу
    worker.finished с вызовом deleteLater().
    """
    if worker is None:
        return
    try:
        worker.results_ready.disconnect()
    except Exception:
        pass

    if worker.isRunning():
        worker.abort()
        _ORPHANED_SEARCH_WORKERS.append(worker)

        def _cleanup(w=worker):
            if w in _ORPHANED_SEARCH_WORKERS:
                try:
                    _ORPHANED_SEARCH_WORKERS.remove(w)
                except ValueError:
                    pass
            try:
                w.deleteLater()
            except Exception:
                pass

        worker.finished.connect(_cleanup)
        if not worker.isRunning() and worker in _ORPHANED_SEARCH_WORKERS:
            _cleanup()
    else:
        try:
            worker.deleteLater()
        except Exception:
            pass


class _ModelCatalogCard(QFrame):
    """Карточка отдельной GGUF-модели с индикатором совместимости, выбором квантовки и кнопкой загрузки."""

    download_requested = pyqtSignal(dict)
    pause_requested = pyqtSignal()
    cancel_requested = pyqtSignal()

    def __init__(
        self,
        model_data: Dict[str, Any],
        palette: Dict[str, str],
        installed_files: set,
        models_dir: Path,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.model_data = dict(model_data)
        self.palette = palette
        self.installed_files = installed_files
        self.models_dir = models_dir
        self.setProperty("class", "CatalogModelCard")

        self._variants: List[Dict[str, Any]] = list(self.model_data.get("variants") or [])
        self._init_ui()
        self._refresh_install_state()

    def minimumSizeHint(self) -> QSize:
        return QSize(460, 96)

    @staticmethod
    def _make_chip_widget(
        icon: Any,
        text: str,
        fg: str,
        bg: str,
        brd: str,
        tooltip: str,
        parent: QWidget,
    ) -> QFrame:
        chip = QFrame(parent)
        chip.setStyleSheet(
            f"QFrame {{ background-color: {bg}; border: 1px solid {brd}; border-radius: 4px; }}"
        )
        chip.setToolTip(tooltip)
        c_lay = QHBoxLayout(chip)
        c_lay.setContentsMargins(5, 1, 6, 1)
        c_lay.setSpacing(4)
        ic = IconWidget(icon, chip)
        ic.setFixedSize(12, 12)
        c_lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)
        lbl = CaptionLabel(text, chip)
        lbl.setStyleSheet(f"color: {fg}; font-size: 10.5px; font-weight: 600; border: none; background: transparent;")
        c_lay.addWidget(lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        return chip

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        self.lbl_title = QLabel(self.model_data["title"], self)
        self.lbl_title.setStyleSheet("font-size: 14px; font-weight: 700; color: #F8FAFC;")
        top_row.addWidget(self.lbl_title)

        lbl_fam = CaptionLabel(self.model_data.get("family", ""), self)
        lbl_fam.setStyleSheet(
            "color: #94A3B8; background-color: rgba(255,255,255,0.06); "
            "border-radius: 4px; padding: 2px 6px; font-size: 11px;"
        )
        top_row.addWidget(lbl_fam)

        caps = detect_model_capabilities(self.model_data, self.models_dir)
        self.capabilities = caps
        for cap_key in caps:
            meta = CAPABILITY_META.get(cap_key)
            if meta:
                top_row.addWidget(
                    self._make_chip_widget(
                        meta["icon"],
                        meta["label"],
                        meta["fg"],
                        meta["bg"],
                        meta["brd"],
                        meta["tooltip"],
                        self,
                    )
                )

        top_row.addStretch(1)

        self.hw_badge_frame = QFrame(self)
        hb_lay = QHBoxLayout(self.hw_badge_frame)
        hb_lay.setContentsMargins(8, 2, 8, 2)
        hb_lay.setSpacing(6)
        self.hw_badge_dot = QLabel(self.hw_badge_frame)
        self.hw_badge_dot.setFixedSize(8, 8)
        hb_lay.addWidget(self.hw_badge_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.lbl_hw_badge = CaptionLabel(self.model_data.get("hw_badge", ""), self.hw_badge_frame)
        hb_lay.addWidget(self.lbl_hw_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self._apply_hw_badge_style(int(self.model_data.get("tier", 0)))
        top_row.addWidget(self.hw_badge_frame, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        lay.addLayout(top_row)

        lbl_desc = CaptionLabel(self.model_data.get("desc", ""), self)
        lbl_desc.setWordWrap(True)
        lbl_desc.setStyleSheet("color: #CBD5E1; font-size: 11.5px;")
        lay.addWidget(lbl_desc)

        if len(self._variants) > 1:
            q_row = QHBoxLayout()
            q_row.setSpacing(8)
            q_lbl = CaptionLabel("Квантовка (.gguf):", self)
            q_lbl.setStyleSheet("color: #94A3B8; font-size: 11px;")
            q_row.addWidget(q_lbl)

            self.combo_quant = ComboBox(self)
            for v in self._variants:
                tier_tag = "VRAM" if v["tier"] == 0 else ("ОЗУ" if v["tier"] == 1 else "Тяж.")
                self.combo_quant.addItem(f"[{tier_tag}] {v['filename']} ({v['size_mb'] / 1024:.2f} ГБ)")
            self.combo_quant.currentIndexChanged.connect(self._on_quant_changed)
            q_row.addWidget(self.combo_quant, 1)
            lay.addLayout(q_row)
        else:
            self.combo_quant = None

        btm_row = QHBoxLayout()
        btm_row.setSpacing(10)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(3)

        modes_row = QHBoxLayout()
        modes_row.setSpacing(8)
        for m in self.model_data.get("modes", []):
            m_lbl_text = MODE_LABELS.get(m, m)
            m_icon = MODE_ICONS.get(m)
            m_wrap = QHBoxLayout()
            m_wrap.setSpacing(3)
            if m_icon is not None:
                m_ic = IconWidget(m_icon, self)
                m_ic.setFixedSize(12, 12)
                m_wrap.addWidget(m_ic, 0, Qt.AlignmentFlag.AlignVCenter)
            m_lbl = CaptionLabel(m_lbl_text, self)
            m_lbl.setStyleSheet("color: #7DD3FC; font-size: 10.5px; font-weight: 500;")
            m_wrap.addWidget(m_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            modes_row.addLayout(m_wrap)
        modes_row.addStretch(1)
        meta_col.addLayout(modes_row)

        self.lbl_meta = CaptionLabel("", self)
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.lbl_meta.setStyleSheet("color: #94A3B8; font-size: 11px; font-weight: 500;")
        self._update_meta_text()
        meta_col.addWidget(self.lbl_meta)
        btm_row.addLayout(meta_col, 1)

        self.btn_download = PrimaryPushButton(FIF.DOWNLOAD, "Скачать", self)
        self.btn_download.setFixedHeight(30)
        self.btn_download.setMinimumWidth(115)
        self.btn_download.clicked.connect(self._on_download_clicked)
        btm_row.addWidget(self.btn_download, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.btn_pause_dl = PushButton(FIF.PAUSE, "Пауза", self)
        self.btn_pause_dl.setFixedHeight(30)
        self.btn_pause_dl.setMinimumWidth(85)
        self.btn_pause_dl.hide()
        self.btn_pause_dl.clicked.connect(lambda: self.pause_requested.emit())
        btm_row.addWidget(self.btn_pause_dl, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.btn_cancel_dl = PushButton("Остановить", self)
        self.btn_cancel_dl.setFixedHeight(30)
        self.btn_cancel_dl.setMinimumWidth(95)
        self.btn_cancel_dl.hide()
        self.btn_cancel_dl.clicked.connect(lambda: self.cancel_requested.emit())
        btm_row.addWidget(self.btn_cancel_dl, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        lay.addLayout(btm_row)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                background-color: rgba(255, 255, 255, 0.08);
                border-radius: 3px;
                border: none;
            }
            QProgressBar::chunk {
                background-color: #00F0FF;
                border-radius: 3px;
            }
        """)
        self.progress_bar.hide()
        lay.addWidget(self.progress_bar)

    def _apply_hw_badge_style(self, tier: int):
        if tier == 0:
            fg, bg, brd = "#10B981", "rgba(16, 185, 129, 0.14)", "rgba(16, 185, 129, 0.40)"
        elif tier == 1:
            fg, bg, brd = "#F59E0B", "rgba(245, 158, 11, 0.14)", "rgba(245, 158, 11, 0.40)"
        else:
            fg, bg, brd = "#F87171", "rgba(248, 113, 113, 0.14)", "rgba(248, 113, 113, 0.40)"
        self.hw_badge_frame.setStyleSheet(
            f"QFrame {{ background-color: {bg}; border: 1px solid {brd}; border-radius: 5px; }}"
        )
        self.hw_badge_dot.setStyleSheet(
            f"QLabel {{ background-color: {fg}; border: none; border-radius: 4px; }}"
        )
        self.lbl_hw_badge.setStyleSheet(
            f"color: {fg}; border: none; background: transparent; font-weight: 600; font-size: 11px;"
        )

    def _update_meta_text(self):
        sz_gb = float(self.model_data.get("size_mb", 0.0)) / 1024.0
        mm_fn = str(self.model_data.get("mmproj_filename") or "").strip()
        mm_mb = float(self.model_data.get("mmproj_size_mb") or 0.0)
        detail = self.model_data.get("hw_detail", "")
        fn = self.model_data.get("filename", "")
        if mm_fn:
            mm_gb = mm_mb / 1024.0
            self.lbl_meta.setText(f"{sz_gb:.2f} ГБ + {mm_gb:.2f} ГБ mmproj ({fn})  •  {detail}")
        else:
            self.lbl_meta.setText(f"{sz_gb:.2f} ГБ ({fn})  •  {detail}")

    def _on_quant_changed(self, idx: int):
        if 0 <= idx < len(self._variants):
            v = self._variants[idx]
            self.model_data["filename"] = v["filename"]
            self.model_data["size_mb"] = v["size_mb"]
            self.model_data["tier"] = v["tier"]
            self.model_data["hw_badge"] = v["badge"]
            self.model_data["hw_detail"] = v["detail"]
            self.model_data["sha256"] = v.get("sha256", "")
            self.lbl_hw_badge.setText(v["badge"])
            self._apply_hw_badge_style(int(v["tier"]))
            self._update_meta_text()
            self._refresh_install_state()

    def _refresh_install_state(self):
        fn = self.model_data.get("filename", "")
        fn_low = fn.lower()
        stem_low = Path(fn).stem.lower()
        is_installed = (
            fn_low in self.installed_files
            or stem_low in self.installed_files
            or (self.models_dir / fn).is_file()
        )
        mm_fn = str(self.model_data.get("mmproj_filename") or "").strip()
        mm_installed = (not mm_fn) or (self.models_dir / Path(mm_fn).name).is_file()
        part_file = self.models_dir / f"{fn}.part"

        self.progress_bar.hide()
        self.btn_pause_dl.hide()
        self.btn_cancel_dl.hide()
        self.btn_download.show()

        if is_installed and mm_installed:
            self.btn_download.setEnabled(False)
            self.btn_download.setIcon(FIF.CHECKBOX)
            self.btn_download.setText("Установлена")
        elif is_installed and not mm_installed:
            mm_gb = float(self.model_data.get("mmproj_size_mb") or 0.0) / 1024.0
            self.btn_download.setEnabled(True)
            self.btn_download.setIcon(FIF.DOWNLOAD)
            self.btn_download.setText(f"Скачать mmproj ({mm_gb:.1f} ГБ)")
        elif part_file.is_file() and part_file.stat().st_size > 0:
            part_bytes = part_file.stat().st_size
            meta_file = part_file.with_name(part_file.name + ".meta.json")
            if meta_file.is_file():
                try:
                    import json as _json
                    meta_obj = _json.loads(meta_file.read_text(encoding="utf-8"))
                    if isinstance(meta_obj, dict) and isinstance(meta_obj.get("completed_chunks"), list):
                        c_sz = int(meta_obj.get("chunk_size") or 0)
                        tot_b = int(meta_obj.get("total_bytes") or part_bytes)
                        if c_sz > 0:
                            part_bytes = min(tot_b, len(meta_obj["completed_chunks"]) * c_sz)
                except Exception:
                    pass
            part_mb = part_bytes / (1024.0 * 1024.0)
            self.btn_download.setEnabled(True)
            self.btn_download.setIcon(FIF.DOWNLOAD)
            self.btn_download.setText(f"Докачать ({part_mb:.0f} МБ уже на диске)")
            self.btn_cancel_dl.show()
        else:
            self.btn_download.setEnabled(True)
            self.btn_download.setIcon(FIF.DOWNLOAD)
            sz_gb = _effective_model_size_mb(self.model_data) / 1024.0
            self.btn_download.setText(f"Скачать ({sz_gb:.1f} ГБ)")

    def set_downloading_state(
        self,
        downloaded_bytes: int,
        total_bytes: int,
        speed_mb_s: float,
        step_prefix: str = "",
    ):
        self.progress_bar.show()
        self.btn_pause_dl.show()
        self.btn_cancel_dl.show()
        self.btn_download.setEnabled(False)
        dl_mb = downloaded_bytes / (1024.0 * 1024.0)
        if total_bytes > 0:
            tot_mb = total_bytes / (1024.0 * 1024.0)
            pct = min(100, int((downloaded_bytes / total_bytes) * 100))
            self.progress_bar.setValue(pct)
            self.btn_download.setText(f"{step_prefix}{pct}% ({dl_mb:.0f}/{tot_mb:.0f} МБ • {speed_mb_s:.1f} МБ/с)")
        else:
            self.btn_download.setText(f"{step_prefix}{dl_mb:.0f} МБ ({speed_mb_s:.1f} МБ/с)")

    def _on_download_clicked(self):
        self.download_requested.emit(dict(self.model_data))


class _ConfirmStopDownloadDialog(IsolatedFramelessDialog):
    """Модальное окно подтверждения прерывания загрузки GGUF в стилистике NeonRoute."""

    def __init__(self, palette: Dict[str, str], filename: str, parent: Optional[QWidget] = None):
        super().__init__(parent=parent)
        self.setWindowTitle("Подтверждение — NeonRoute")
        self.setObjectName("ConfirmStopDownloadDialog")
        self.setFixedSize(440, 210)

        title_bar = FluentTitleBar(self)
        title_bar.minBtn.hide()
        title_bar.maxBtn.hide()
        title_bar.setDoubleClickEnabled(False)
        self.setTitleBar(title_bar)
        self.titleBar.raise_()

        self.setStyleSheet(f"""
            QDialog#ConfirmStopDownloadDialog {{
                background-color: {palette['bg']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QLabel#confirmTitle {{
                color: {palette['text_primary']};
                font-size: 15px;
                font-weight: 700;
            }}
            QLabel#confirmText {{
                color: {palette['text_secondary']};
                font-size: 12.5px;
            }}
            PushButton {{
                background-color: {palette['btn']};
                border: 1px solid {palette['btn_border']};
                border-radius: 6px;
                color: #F8FAFC;
                font-weight: 500;
                font-size: 12px;
                padding: 6px 14px;
            }}
            PushButton:hover {{
                background-color: {palette['btn_hover']};
                border-color: {palette['btn_hover']};
                color: {palette['btn_hover_text']};
                font-weight: 600;
            }}
            PushButton#btnDangerStop {{
                background-color: rgba(239, 68, 68, 0.22);
                border: 1px solid rgba(248, 113, 113, 0.65);
                color: #FCA5A5;
                font-weight: 600;
            }}
            PushButton#btnDangerStop:hover {{
                background-color: #EF4444;
                border-color: #EF4444;
                color: #FFFFFF;
            }}
        """)

        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(22, title_bar.height() + 12, 22, 18)
        root_lay.setSpacing(12)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        icon_w = IconWidget(FIF.DELETE, self)
        icon_w.setFixedSize(22, 22)
        hdr_row.addWidget(icon_w)

        lbl_title = QLabel("Вы точно хотите прервать скачивание?", self)
        lbl_title.setObjectName("confirmTitle")
        lbl_title.setWordWrap(True)
        hdr_row.addWidget(lbl_title, 1)
        root_lay.addLayout(hdr_row)

        lbl_body = QLabel(
            f"Недокачанный кэш модели ({filename}.part) будет полностью удалён с диска.\n"
            f"Если хотите продолжить позже — выберите «Пауза».",
            self,
        )
        lbl_body.setObjectName("confirmText")
        lbl_body.setWordWrap(True)
        root_lay.addWidget(lbl_body, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        self.btn_keep = PushButton("Продолжить скачивание", self)
        self.btn_keep.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_keep)

        self.btn_confirm = PushButton("Да, остановить", self)
        self.btn_confirm.setObjectName("btnDangerStop")
        self.btn_confirm.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_confirm)

        root_lay.addLayout(btn_row)


class GGUFCatalogDialog(FramelessDialog):
    """
    Окно каталога и загрузки GGUF-моделей с автоматическим отбором под конфигурацию ПК
    и произвольным поиском по HuggingFace Hub.
    """

    model_downloaded = pyqtSignal(str)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        on_models_changed: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent=parent if isinstance(parent, QWidget) else None)
        self._parent_ref = parent
        self._on_models_changed = on_models_changed
        if on_models_changed and on_models_changed not in _GLOBAL_REFRESH_CALLBACKS:
            _GLOBAL_REFRESH_CALLBACKS.append(on_models_changed)

        self.setWindowTitle("Каталог и загрузка моделей (GGUF) — NeonRoute")
        self.setObjectName("GGUFCatalogDialog")
        self.resize(780, 680)
        self.setMinimumSize(660, 560)
        self.setModal(True)

        title_bar = FluentTitleBar(self)
        self.setTitleBar(title_bar)
        self.titleBar.setFixedHeight(46)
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

        self._current_palette: Dict[str, str] = {}
        self.hw_snap = get_system_config_snapshot()
        self.models_dir = resolve_target_models_dir()
        self._current_mode_filter = "models"
        self._only_ideal_fit = True
        self._only_vision = False
        self._search_results: Optional[List[Dict[str, Any]]] = None
        self._fresh_results: Optional[List[Dict[str, Any]]] = None
        self._search_worker: Optional[_HFSearchWorker] = None
        self._fresh_worker: Optional[_HFFreshWorker] = None
        self._cards_by_filename: Dict[str, _ModelCatalogCard] = {}

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(450)
        self._search_debounce.timeout.connect(self._trigger_search)

        self._setup_ui()
        self.update_adaptive_palette()
        self._rebuild_cards()
        self._attach_to_active_download_if_running()

    def _resolve_pixmap(self) -> Optional[QPixmap]:
        parent_win = getattr(self, "_parent_ref", None) or self.parent()
        p = parent_win
        while p:
            if hasattr(p, "background_pixmap") and p.background_pixmap:
                return p.background_pixmap
            if hasattr(p, "window") and hasattr(p.window, "background_pixmap") and p.window.background_pixmap:
                return p.window.background_pixmap
            if hasattr(p, "_bg_render_cache") and p._bg_render_cache:
                return p._bg_render_cache
            p = getattr(p, "_parent_ref", None) or (p.parent() if hasattr(p, "parent") else None)
        return None

    def update_adaptive_palette(self):
        pixmap = self._resolve_pixmap()
        palette = extract_adaptive_palette(pixmap)
        self._current_palette = palette

        self.setStyleSheet(f"""
            GGUFCatalogDialog#GGUFCatalogDialog,
            GGUFCatalogDialog {{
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
            QWidget#GGUFCatalogBody {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            #GGUFCatalogBody QWidget {{
                background-color: transparent;
            }}
            QFrame#hwBannerCard, QFrame#activeDlBanner {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QFrame.CatalogModelCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            QFrame.CatalogModelCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            QLabel#catalogTitle {{
                color: {palette['group_title']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 15px;
                font-weight: 700;
            }}
            QLabel#catalogSub {{
                color: {palette['text_secondary']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 11px;
            }}
            LineEdit {{
                background-color: {palette['card']};
                color: {palette['text_primary']};
                border: 1px solid {palette['card_border']};
                border-radius: 6px;
                padding: 5px 12px;
                font-size: 12px;
                min-height: 28px;
            }}
            LineEdit:hover, LineEdit:focus {{
                border-color: {palette['accent']};
            }}
            ComboBox {{
                background-color: {palette['bg']};
                color: {palette['text_primary']};
                border: 1px solid {palette['card_border']};
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 11.5px;
                min-height: 24px;
            }}
            PushButton {{
                background-color: {palette['btn']};
                border: 1px solid {palette['btn_border']};
                border-radius: 6px;
                color: #F8FAFC;
                font-weight: 500;
                font-size: 12px;
                padding: 5px 14px;
                min-height: 20px;
            }}
            PushButton:hover {{
                background-color: {palette['btn_hover']};
                border-color: {palette['btn_hover']};
                color: {palette['btn_hover_text']};
                font-weight: 600;
            }}
            PushButton#visionFilterChip:checked {{
                background-color: rgba(56, 189, 248, 0.22);
                border: 1px solid rgba(56, 189, 248, 0.75);
                color: #7DD3FC;
                font-weight: 600;
            }}
            PrimaryPushButton {{
                background-color: {palette['accent']};
                border: 1px solid {palette['accent']};
                border-radius: 6px;
                color: #0A0D14;
                font-weight: 600;
                font-size: 12px;
                padding: 5px 16px;
                min-height: 20px;
            }}
            PrimaryPushButton:hover {{
                background-color: {palette['group_title']};
                border-color: {palette['group_title']};
            }}
            PrimaryPushButton:disabled {{
                background-color: rgba(16, 185, 129, 0.18);
                border: 1px solid rgba(16, 185, 129, 0.45);
                color: #10B981;
            }}
            QScrollArea {{
                border: none;
                background-color: transparent;
            }}
        """)

    def _setup_ui(self):
        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(0, self.titleBar.height(), 0, 0)
        root_lay.setSpacing(0)

        self.body_widget = QWidget(self)
        self.body_widget.setObjectName("GGUFCatalogBody")
        main_lay = QVBoxLayout(self.body_widget)
        main_lay.setContentsMargins(22, 12, 22, 18)
        main_lay.setSpacing(10)

        hdr_box = QVBoxLayout()
        hdr_box.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        hdr_icon = IconWidget(FIF.DOWNLOAD, self.body_widget)
        hdr_icon.setFixedSize(20, 20)
        title_row.addWidget(hdr_icon)

        lbl_title = QLabel("КАТАЛОГ И ЗАГРУЗКА МОДЕЛЕЙ (GGUF)", self.body_widget)
        lbl_title.setObjectName("catalogTitle")
        title_row.addWidget(lbl_title)
        title_row.addStretch()
        hdr_box.addLayout(title_row)

        lbl_sub = QLabel(
            "Сначала отображаются модели, которые идеально подходят под ваш текущий конфиг GPU и памяти",
            self.body_widget,
        )
        lbl_sub.setObjectName("catalogSub")
        hdr_box.addWidget(lbl_sub)
        main_lay.addLayout(hdr_box)

        self.hw_banner = QFrame(self.body_widget)
        self.hw_banner.setObjectName("hwBannerCard")
        hw_lay = QHBoxLayout(self.hw_banner)
        hw_lay.setContentsMargins(14, 8, 14, 8)
        hw_lay.setSpacing(10)

        gpu_name = self.hw_snap["gpu_name"]
        vram_mb = self.hw_snap["vram_total_mb"]
        usable_mb = self.hw_snap["usable_vram_mb"]
        ram_gb = self.hw_snap["ram_total_mb"] / 1024.0
        kv_type = self.hw_snap["kv_cache_type"].upper()

        hw_icon = IconWidget(FIF.APPLICATION, self.hw_banner)
        hw_icon.setFixedSize(16, 16)
        hw_lay.addWidget(hw_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        if vram_mb > 512:
            hw_txt = (
                f"<b>{gpu_name}</b> ({vram_mb} МБ VRAM)  •  "
                f"Доступно GPU: <b>~{usable_mb / 1024:.1f} ГБ</b>  •  "
                f"ОЗУ: {ram_gb:.1f} ГБ"
            )
        else:
            hw_txt = f"<b>CPU / iGPU режим</b>  •  ОЗУ: <b>{ram_gb:.1f} ГБ</b>  •  Подбор лёгких моделей до ~2.2 ГБ"

        self.lbl_hw_info = BodyLabel(hw_txt, self.hw_banner)
        self.lbl_hw_info.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_hw_info.setStyleSheet("color: #E2E8F0; font-size: 12px;")
        hw_lay.addWidget(self.lbl_hw_info)
        hw_lay.addStretch()

        folder_icon = IconWidget(FIF.FOLDER, self.hw_banner)
        folder_icon.setFixedSize(14, 14)
        hw_lay.addWidget(folder_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        lbl_folder = CaptionLabel(f"{self.models_dir.name}/", self.hw_banner)
        lbl_folder.setToolTip(f"Папка сохранения моделей: {self.models_dir}")
        lbl_folder.setStyleSheet("color: #38BDF8; font-weight: 600;")
        hw_lay.addWidget(lbl_folder)
        main_lay.addWidget(self.hw_banner)

        self.active_dl_banner = QFrame(self.body_widget)
        self.active_dl_banner.setObjectName("activeDlBanner")
        dl_lay = QHBoxLayout(self.active_dl_banner)
        dl_lay.setContentsMargins(14, 8, 14, 8)
        dl_lay.setSpacing(10)

        dl_icon = IconWidget(FIF.CLOUD_DOWNLOAD, self.active_dl_banner)
        dl_icon.setFixedSize(15, 15)
        dl_lay.addWidget(dl_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self.lbl_active_dl = CaptionLabel("", self.active_dl_banner)
        self.lbl_active_dl.setStyleSheet("color: #00F0FF; font-weight: 600; font-size: 11.5px;")
        dl_lay.addWidget(self.lbl_active_dl, 1)

        self.btn_banner_pause = PushButton(FIF.PAUSE, "Пауза", self.active_dl_banner)
        self.btn_banner_pause.setFixedHeight(26)
        self.btn_banner_pause.clicked.connect(self._pause_active_download)
        dl_lay.addWidget(self.btn_banner_pause)

        self.btn_banner_cancel = PushButton("Остановить", self.active_dl_banner)
        self.btn_banner_cancel.setFixedHeight(26)
        self.btn_banner_cancel.clicked.connect(self._cancel_active_download)
        dl_lay.addWidget(self.btn_banner_cancel)
        self.active_dl_banner.hide()
        main_lay.addWidget(self.active_dl_banner)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)

        self.search_input = LineEdit(self.body_widget)
        self.search_input.setPlaceholderText(
            "Поиск любой модели на HuggingFace (например: qwen 2.5, llama 3, deepseek, mistral)..."
        )
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_text_changed)
        self.search_input.returnPressed.connect(self._trigger_search)
        search_row.addWidget(self.search_input, 1)

        self.btn_search = PrimaryPushButton(FIF.SEARCH, "Найти", self.body_widget)
        self.btn_search.clicked.connect(self._trigger_search)
        search_row.addWidget(self.btn_search)

        self.btn_reset_search = PushButton("Рекомендуемые", self.body_widget)
        self.btn_reset_search.setToolTip("Вернуться к базовой витрине проверенных моделей под ваш ПК")
        self.btn_reset_search.clicked.connect(self._reset_to_curated)
        search_row.addWidget(self.btn_reset_search)

        main_lay.addLayout(search_row)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)

        self.seg_modes = SegmentedWidget(self.body_widget)
        self.seg_modes.addItem("models", "Модели")
        self.seg_modes.addItem("fresh", "Свежее")
        self.seg_modes.addItem("downloaded", "Скачанные")
        self.seg_modes.addItem("downloading", "Скачивание")
        self.seg_modes.setCurrentItem("models")
        self.seg_modes.currentItemChanged.connect(self._on_mode_filter_changed)
        filter_row.addWidget(self.seg_modes)

        filter_row.addStretch(1)

        self.btn_filter_vision = PushButton(FIF.VIEW, "Vision", self.body_widget)
        self.btn_filter_vision.setObjectName("visionFilterChip")
        self.btn_filter_vision.setCheckable(True)
        self.btn_filter_vision.setChecked(False)
        self.btn_filter_vision.setFixedHeight(28)
        self.btn_filter_vision.setToolTip("Показывать только мультимодальные модели с поддержкой зрения (Vision / mmproj)")
        self.btn_filter_vision.toggled.connect(self._on_vision_filter_toggled)
        filter_row.addWidget(self.btn_filter_vision)

        lbl_ideal = CaptionLabel("Оптимизированные:", self.body_widget)
        lbl_ideal.setStyleSheet("color: #CBD5E1; font-size: 11.5px;")
        lbl_ideal.setToolTip("Показывать только модели, на 100% помещающиеся в VRAM вашей видеокарты")
        filter_row.addWidget(lbl_ideal)

        self.sw_only_ideal = SwitchButton(self.body_widget)
        self.sw_only_ideal.setOnText("Да")
        self.sw_only_ideal.setOffText("Все")
        self.sw_only_ideal.setChecked(True)
        self.sw_only_ideal.setToolTip("Включено: только 100% VRAM (без выгрузки в системную ОЗУ)\nВыключено: все совместимые модели")
        self.sw_only_ideal.checkedChanged.connect(self._on_ideal_toggle_changed)
        filter_row.addWidget(self.sw_only_ideal)

        main_lay.addLayout(filter_row)

        self.lbl_section_status = CaptionLabel("", self.body_widget)
        self.lbl_section_status.setStyleSheet("color: #94A3B8; font-size: 11px;")
        main_lay.addWidget(self.lbl_section_status)

        self.scroll_area = QScrollArea(self.body_widget)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll_delegate = SmoothScrollDelegate(self.scroll_area)

        self.cards_container = QWidget(self.scroll_area)
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 2, 6, 2)
        self.cards_layout.setSpacing(8)
        self.cards_layout.addStretch()
        self.scroll_area.setWidget(self.cards_container)

        main_lay.addWidget(self.scroll_area, 1)

        footer_row = QHBoxLayout()
        footer_row.setSpacing(8)
        hint_icon = IconWidget(FIF.INFO, self.body_widget)
        hint_icon.setFixedSize(14, 14)
        footer_row.addWidget(hint_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        lbl_foot_hint = CaptionLabel(
            "При закрытии окна активная загрузка продолжится в фоне автоматически.",
            self.body_widget,
        )
        lbl_foot_hint.setStyleSheet("color: #64748B; font-size: 11px;")
        footer_row.addWidget(lbl_foot_hint)
        footer_row.addStretch()

        self.btn_close = PushButton("Готово", self.body_widget)
        self.btn_close.clicked.connect(self.accept)
        footer_row.addWidget(self.btn_close)

        main_lay.addLayout(footer_row)
        root_lay.addWidget(self.body_widget)

    def _get_installed_identifiers(self) -> set:
        installed = set()
        try:
            discovered = ServerConfigResolver.discover_gguf_models()
            for k, p in discovered.items():
                installed.add(k.lower())
                installed.add(p.name.lower())
                installed.add(p.stem.lower())
        except Exception:
            pass
        if self.models_dir.is_dir():
            for f in self.models_dir.glob("*.gguf"):
                if f.is_file():
                    installed.add(f.name.lower())
                    installed.add(f.stem.lower())
        return installed

    def _get_evaluated_curated_models(self) -> List[Dict[str, Any]]:
        vram = int(self.hw_snap.get("vram_total_mb") or 0)
        ram = float(self.hw_snap.get("ram_total_mb") or 16384.0)
        vendor = str(self.hw_snap.get("vendor") or "nvidia")
        is_prim = not bool(self.hw_snap.get("is_pure_compute", False))
        kv_type = str(self.hw_snap.get("kv_cache_type") or "q8_0")

        evaluated: List[Dict[str, Any]] = []
        for m in CURATED_GGUF_MODELS:
            item = dict(m)
            tier, sort_score, badge, detail = evaluate_model_for_hardware(
                _effective_model_size_mb(item), vram, ram, vendor, is_prim, kv_type
            )
            item["tier"] = tier
            item["sort_score"] = sort_score
            item["hw_badge"] = badge
            item["hw_detail"] = detail
            evaluated.append(item)

        evaluated.sort(key=lambda x: (x["tier"], -_model_recency_priority(x), x["sort_score"]))
        return evaluated

    def _clear_cards_layout(self):
        self._cards_by_filename.clear()
        while self.cards_layout.count() > 0:
            item = self.cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _is_model_installed(self, item: Dict[str, Any], installed: set) -> bool:
        fn = str(item.get("filename") or "")
        if not fn:
            return False
        fn_low = fn.lower()
        stem_low = Path(fn).stem.lower()
        return (
            fn_low in installed
            or stem_low in installed
            or (self.models_dir / fn).is_file()
        )

    def _get_downloaded_models_items(self) -> List[Dict[str, Any]]:
        """Возвращает список скачанных GGUF-моделей, синхронизированный с ServerConfigResolver.discover_gguf_models()."""
        vram = int(self.hw_snap.get("vram_total_mb") or 0)
        ram = float(self.hw_snap.get("ram_total_mb") or 16384.0)
        vendor = str(self.hw_snap.get("vendor") or "nvidia")
        is_prim = not bool(self.hw_snap.get("is_pure_compute", False))
        kv_type = str(self.hw_snap.get("kv_cache_type") or "q8_0")

        curated_by_name: Dict[str, Dict[str, Any]] = {}
        for m in CURATED_GGUF_MODELS:
            curated_by_name[m["filename"].lower()] = m
            curated_by_name[Path(m["filename"]).stem.lower()] = m

        paths_by_resolved: Dict[str, Tuple[str, Path]] = {}
        try:
            discovered = ServerConfigResolver.discover_gguf_models()
            for key, path_obj in discovered.items():
                p = Path(path_obj)
                if p.is_file():
                    paths_by_resolved[str(p.resolve()).lower()] = (key, p)
        except Exception:
            pass

        if self.models_dir.is_dir():
            for f in sorted(self.models_dir.glob("*.gguf"), key=lambda p: p.name.lower()):
                if f.is_file():
                    rkey = str(f.resolve()).lower()
                    if rkey not in paths_by_resolved:
                        paths_by_resolved[rkey] = (f.stem, f)

        items: List[Dict[str, Any]] = []
        for _rkey, (disp_key, p) in sorted(paths_by_resolved.items(), key=lambda kv: kv[1][1].name.lower()):
            fn = p.name
            fn_low = fn.lower()
            stem_low = p.stem.lower()
            try:
                sz_mb = round(p.stat().st_size / (1024.0 * 1024.0), 1)
            except Exception:
                sz_mb = 0.0

            tier, sort_score, badge, detail = evaluate_model_for_hardware(
                sz_mb, vram, ram, vendor, is_prim, kv_type
            )
            curated = curated_by_name.get(fn_low) or curated_by_name.get(stem_low)
            if curated:
                item = dict(curated)
                item["size_mb"] = sz_mb or curated.get("size_mb", 0.0)
                item["family"] = f"{curated.get('family', 'HF')} • {p.parent.name}/"
            else:
                item = {
                    "id": disp_key,
                    "title": p.stem,
                    "family": f"HF / Локальная • {p.parent.name}/",
                    "repo_id": "",
                    "filename": fn,
                    "size_mb": sz_mb,
                    "modes": ["assistant", "rp", "engineer"],
                    "badge": "Скачанная GGUF",
                    "desc": f"Модель синхронизирована с «Выбор моделей и режимов» ({disp_key}).",
                }
            item["tier"] = tier
            item["sort_score"] = sort_score
            item["hw_badge"] = badge
            item["hw_detail"] = detail
            items.append(item)

        return items

    def _get_downloading_models_items(self) -> List[Dict[str, Any]]:
        """Возвращает активные и приостановленные (.part) загрузки GGUF."""
        vram = int(self.hw_snap.get("vram_total_mb") or 0)
        ram = float(self.hw_snap.get("ram_total_mb") or 16384.0)
        vendor = str(self.hw_snap.get("vendor") or "nvidia")
        is_prim = not bool(self.hw_snap.get("is_pure_compute", False))
        kv_type = str(self.hw_snap.get("kv_cache_type") or "q8_0")

        known_by_fn: Dict[str, Dict[str, Any]] = {}
        for m in CURATED_GGUF_MODELS:
            known_by_fn[m["filename"].lower()] = m
        for m in (self._search_results or []):
            for v in (m.get("variants") or []):
                v_fn = str(v.get("filename") or "").lower()
                if v_fn:
                    merged = dict(m)
                    merged.update({
                        "filename": v["filename"],
                        "size_mb": v.get("size_mb", m.get("size_mb", 0.0)),
                        "sha256": v.get("sha256", m.get("sha256", "")),
                    })
                    known_by_fn[v_fn] = merged
            m_fn = str(m.get("filename") or "").lower()
            if m_fn and m_fn not in known_by_fn:
                known_by_fn[m_fn] = m

        by_fn_low: Dict[str, Dict[str, Any]] = {}
        active = get_active_download_worker()
        if active is not None:
            fn = active.filename
            fn_low = fn.lower()
            known = known_by_fn.get(fn_low)
            sz_mb = round((active.last_total or 0) / (1024.0 * 1024.0), 1) if active.last_total > 0 else float((known or {}).get("size_mb", 0.0))
            tier, sort_score, badge, detail = evaluate_model_for_hardware(
                sz_mb or 1.0, vram, ram, vendor, is_prim, kv_type
            )
            item = dict(known) if known else {
                "id": fn,
                "title": active.model_title or Path(fn).stem,
                "family": "Активная загрузка",
                "repo_id": "",
                "filename": fn,
                "size_mb": sz_mb,
                "sha256": active.expected_sha256,
                "modes": ["assistant", "rp", "engineer"],
                "badge": "Загружается",
                "desc": f"Файл: {fn}",
            }
            item["tier"] = tier
            item["sort_score"] = sort_score
            item["hw_badge"] = badge
            item["hw_detail"] = detail
            by_fn_low[fn_low] = item

        if self.models_dir.is_dir():
            for part_p in sorted(self.models_dir.glob("*.gguf.part"), key=lambda p: p.name.lower()):
                if not part_p.is_file():
                    continue
                fn = part_p.name[:-5]  # strip ".part"
                fn_low = fn.lower()
                if fn_low in by_fn_low:
                    continue
                known = known_by_fn.get(fn_low)
                meta_info: Dict[str, Any] = {}
                meta_file = part_p.with_name(part_p.name + ".meta.json")
                if meta_file.is_file():
                    try:
                        import json as _json
                        loaded_meta = _json.loads(meta_file.read_text(encoding="utf-8"))
                        if isinstance(loaded_meta, dict):
                            meta_info = loaded_meta
                    except Exception:
                        pass

                sz_mb = float((known or {}).get("size_mb", 0.0))
                if sz_mb <= 0.0:
                    total_meta = int(meta_info.get("total_bytes") or 0)
                    if total_meta > 0:
                        sz_mb = round(total_meta / (1024.0 * 1024.0), 1)
                    else:
                        try:
                            sz_mb = round(part_p.stat().st_size / (1024.0 * 1024.0), 1)
                        except Exception:
                            sz_mb = 0.0
                tier, sort_score, badge, detail = evaluate_model_for_hardware(
                    sz_mb or 1.0, vram, ram, vendor, is_prim, kv_type
                )
                if known:
                    item = dict(known)
                else:
                    restored_repo = str(meta_info.get("repo_id") or "").strip()
                    restored_url = str(meta_info.get("url") or "").strip()
                    restored_title = str(meta_info.get("model_title") or Path(fn).stem).strip()
                    restored_sha = str(meta_info.get("sha256") or "").strip()
                    item = {
                        "id": restored_repo or fn,
                        "title": restored_title,
                        "family": f"HF • {restored_repo.split('/')[0]}" if "/" in restored_repo else "Недокачанная (.part)",
                        "repo_id": restored_repo,
                        "url": restored_url,
                        "filename": fn,
                        "size_mb": sz_mb,
                        "sha256": restored_sha,
                        "modes": ["assistant", "rp", "engineer"],
                        "badge": "На паузе",
                        "desc": f"Репозиторий: {restored_repo}" if restored_repo else f"Незавершённая загрузка в папке {self.models_dir.name}/.",
                    }
                item["tier"] = tier
                item["sort_score"] = sort_score
                item["hw_badge"] = badge
                item["hw_detail"] = detail
                by_fn_low[fn_low] = item

        return list(by_fn_low.values())

    def _rebuild_cards(self):
        self._clear_cards_layout()
        installed = self._get_installed_identifiers()
        tab = "models" if self._current_mode_filter == "all" else (self._current_mode_filter or "models")

        if tab == "downloaded":
            source_list = self._get_downloaded_models_items()
            q_txt = self.search_input.text().strip().lower()
            if q_txt:
                filtered = [
                    it for it in source_list
                    if q_txt in str(it.get("title", "")).lower() or q_txt in str(it.get("filename", "")).lower()
                ]
            else:
                filtered = source_list
            if self._only_vision:
                filtered = [it for it in filtered if "vision" in detect_model_capabilities(it, self.models_dir)]
            self.lbl_section_status.setText(
                f"Скачанные модели (синхронизировано с «Выбор моделей и режимов»): {len(filtered)} шт."
            )
            empty_msg = "Скачанных GGUF-моделей пока нет. Перейдите во вкладку «Модели», чтобы загрузить подходящую модель."
        elif tab == "fresh":
            if self._fresh_results is None and self._fresh_worker is None:
                self._load_fresh_models()
            if self._fresh_worker is not None:
                self.lbl_section_status.setText(
                    "Загрузка свежих GGUF-релизов с HuggingFace (bartowski, unsloth, ggml-org, Qwen)..."
                )
                filtered = []
                empty_msg = "Получение свежих релизов и проверка совместимости с вашим ПК..."
            else:
                source_list = list(self._fresh_results or [])
                q_txt = self.search_input.text().strip().lower()
                filtered = []
                for item in source_list:
                    if q_txt and q_txt not in str(item.get("title", "")).lower() and q_txt not in str(item.get("repo_id", "")).lower():
                        continue
                    if self._only_ideal_fit and int(item.get("tier", 0)) > 0:
                        continue
                    if self._only_vision and "vision" not in detect_model_capabilities(item, self.models_dir):
                        continue
                    filtered.append(item)

                relaxed_notice = ""
                if not filtered and source_list and self._only_ideal_fit:
                    filtered = [
                        it for it in source_list
                        if int(it.get("tier", 0)) <= 1
                        and (not q_txt or q_txt in str(it.get("title", "")).lower() or q_txt in str(it.get("repo_id", "")).lower())
                        and (not self._only_vision or "vision" in detect_model_capabilities(it, self.models_dir))
                    ]
                    if filtered:
                        relaxed_notice = " (показаны модели с частичной выгрузкой в ОЗУ)"

                vision_suffix = " • Vision" if self._only_vision else ""
                self.lbl_section_status.setText(
                    f"Свежие релизы HuggingFace{vision_suffix}: подходящих моделей — {len(filtered)}{relaxed_notice}"
                )
                empty_msg = (
                    "Свежих подходящих моделей по текущим фильтрам не найдено. "
                    "Попробуйте отключить «Оптимизированные» или «Vision»."
                )
        elif tab == "downloading":
            filtered = self._get_downloading_models_items()
            if self._only_vision:
                filtered = [it for it in filtered if "vision" in detect_model_capabilities(it, self.models_dir)]
            self.lbl_section_status.setText(
                f"Активные и недокачанные загрузки: {len(filtered)} шт."
            )
            empty_msg = "Нет активных или приостановленных загрузок."
        else:
            source_list = (
                self._search_results
                if self._search_results is not None
                else self._get_evaluated_curated_models()
            )
            is_search = self._search_results is not None

            filtered = []
            for item in source_list:
                if not is_search and self._is_model_installed(item, installed):
                    continue
                if self._only_ideal_fit and int(item.get("tier", 0)) > 0:
                    continue
                if self._only_vision and "vision" not in detect_model_capabilities(item, self.models_dir):
                    continue
                filtered.append(item)

            relaxed_notice = ""
            if not filtered and source_list and self._only_ideal_fit:
                filtered = [
                    it for it in source_list
                    if (is_search or not self._is_model_installed(it, installed))
                    and int(it.get("tier", 0)) <= 1
                    and (not self._only_vision or "vision" in detect_model_capabilities(it, self.models_dir))
                ]
                if filtered:
                    relaxed_notice = " (показаны модели с частичной выгрузкой в ОЗУ)"

            vision_suffix = " • Vision" if self._only_vision else ""
            if is_search:
                q_txt = self.search_input.text().strip()
                self.lbl_section_status.setText(
                    f"Результаты поиска по запросу «{q_txt}»{vision_suffix}: подходящих моделей — {len(filtered)}{relaxed_notice}"
                )
            else:
                self.lbl_section_status.setText(
                    f"Подобрано для вашей системы (Модели{vision_suffix}): {len(filtered)} мод.{relaxed_notice}"
                )
            empty_msg = (
                "Все подходящие модели из витрины уже скачаны (см. вкладку «Скачанные») "
                "или отфильтрованы переключателем «Оптимизированные»."
                if not is_search
                else "По выбранному фильтру подходящих моделей не найдено. Попробуйте отключить фильтр «Оптимизированные» или изменить запрос."
            )

        if not filtered:
            empty_lbl = BodyLabel(empty_msg, self.cards_container)
            empty_lbl.setWordWrap(True)
            empty_lbl.setStyleSheet("color: #94A3B8; padding: 24px;")
            self.cards_layout.addWidget(empty_lbl)
        else:
            for item in filtered:
                card = _ModelCatalogCard(
                    model_data=item,
                    palette=self._current_palette,
                    installed_files=installed,
                    models_dir=self.models_dir,
                    parent=self.cards_container,
                )
                card.download_requested.connect(self._start_model_download)
                card.pause_requested.connect(self._pause_active_download)
                card.cancel_requested.connect(
                    lambda c=card: self._stop_download_with_confirm(c.model_data.get("filename", ""))
                )
                self._cards_by_filename[item["filename"]] = card
                self.cards_layout.addWidget(card)

        self.cards_layout.addStretch()
        self._sync_active_download_to_cards()

    def _on_mode_filter_changed(self, route_key: str):
        self._current_mode_filter = "models" if (not route_key or route_key == "all") else route_key
        if self._current_mode_filter == "fresh" and self._fresh_results is None and self._fresh_worker is None:
            self._load_fresh_models()
        self._rebuild_cards()

    def _load_fresh_models(self):
        if self._fresh_worker is not None:
            _retire_search_worker(self._fresh_worker)
            self._fresh_worker = None
        self._fresh_worker = _HFFreshWorker(hw_snap=self.hw_snap, parent=None)
        self._fresh_worker.results_ready.connect(self._on_fresh_results_ready)
        self._fresh_worker.start()

    def _on_fresh_results_ready(self, items: list, err_msg: str):
        self._fresh_worker = None
        if err_msg:
            self._fresh_results = []
            toast_warning(self, "Свежие модели HuggingFace", f"Не удалось загрузить свежие релизы: {err_msg}")
        else:
            self._fresh_results = list(items)
        if self._current_mode_filter == "fresh":
            self._rebuild_cards()

    def _on_ideal_toggle_changed(self, checked: bool):
        self._only_ideal_fit = bool(checked)
        self._rebuild_cards()

    def _on_vision_filter_toggled(self, checked: bool):
        self._only_vision = bool(checked)
        self._rebuild_cards()

    def _on_search_text_changed(self, text: str):
        if not text.strip():
            self._search_debounce.stop()
            if self._search_results is not None:
                self._search_results = None
                self._rebuild_cards()
            return
        self._search_debounce.start()

    def _reset_to_curated(self):
        self._search_debounce.stop()
        if self._search_worker is not None:
            _retire_search_worker(self._search_worker)
            self._search_worker = None
        if self._fresh_worker is not None:
            _retire_search_worker(self._fresh_worker)
            self._fresh_worker = None
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        self._search_results = None
        self._rebuild_cards()

    def _trigger_search(self):
        self._search_debounce.stop()
        query = self.search_input.text().strip()
        if not query:
            self._reset_to_curated()
            return

        if self._search_worker is not None:
            _retire_search_worker(self._search_worker)
            self._search_worker = None
        if self._fresh_worker is not None:
            _retire_search_worker(self._fresh_worker)
            self._fresh_worker = None

        self.btn_search.setEnabled(False)
        self.btn_search.setText("Поиск...")
        self.lbl_section_status.setText(f"Поиск GGUF-моделей «{query}» на HuggingFace и проверка размеров под ваш ПК...")

        self._search_worker = _HFSearchWorker(query=query, hw_snap=self.hw_snap, parent=None)
        self._search_worker.results_ready.connect(self._on_search_results_ready)
        self._search_worker.start()

    def _on_search_results_ready(self, query: str, items: list, err_msg: str):
        self.btn_search.setEnabled(True)
        self.btn_search.setText("Найти")
        if err_msg:
            toast_warning(self, "Поиск HuggingFace", f"Не удалось выполнить поиск: {err_msg}")
            return
        self._search_results = list(items)
        self._rebuild_cards()

    def _start_model_download(self, model_data: Dict[str, Any]):
        global _ACTIVE_DOWNLOAD_WORKER
        active = get_active_download_worker()
        if active is not None:
            toast_warning(
                self,
                "Загрузка уже идёт",
                f"Сейчас уже скачивается «{active.model_title}». Дождитесь завершения или нажмите «Остановить».",
            )
            return

        repo_id = str(model_data.get("repo_id") or "").strip()
        filename = str(model_data.get("filename") or "").strip()
        direct_url = str(model_data.get("url") or "").strip()
        if not filename or (not repo_id and not direct_url):
            toast_warning(
                self,
                "Источник модели не найден",
                "Не удалось определить репозиторий для докачки. Найдите модель через поиск, чтобы продолжить загрузку.",
            )
            return

        size_mb = float(model_data.get("size_mb", 0.0))
        mmproj_fn = str(model_data.get("mmproj_filename") or "").strip()
        mmproj_size_mb = float(model_data.get("mmproj_size_mb") or 0.0)
        mmproj_sha = str(model_data.get("mmproj_sha256") or "").strip()
        title = model_data.get("title", filename)

        dest_path = self.models_dir / Path(filename).name
        part_path = dest_path.with_suffix(dest_path.suffix + ".part")
        already_bytes = part_path.stat().st_size if part_path.is_file() else 0
        if dest_path.is_file():
            already_bytes = int(size_mb * 1024 * 1024)
        total_req_mb = size_mb
        extra_downloads: List[Dict[str, Any]] = []
        if mmproj_fn and repo_id:
            mm_dest = self.models_dir / Path(mmproj_fn).name
            if not mm_dest.is_file():
                total_req_mb += mmproj_size_mb
                mm_part = mm_dest.with_suffix(mm_dest.suffix + ".part")
                if mm_part.is_file():
                    already_bytes += mm_part.stat().st_size
                extra_downloads.append(
                    {
                        "url": f"https://huggingface.co/{repo_id}/resolve/main/{mmproj_fn}",
                        "dest_path": mm_dest,
                        "expected_sha256": mmproj_sha,
                        "label": "mmproj",
                    }
                )
        needed_bytes = max(0, int(total_req_mb * 1024 * 1024) - already_bytes) + (300 * 1024 * 1024)

        try:
            usage = shutil.disk_usage(str(self.models_dir))
            if usage.free < needed_bytes:
                free_gb = usage.free / (1024 ** 3)
                req_gb = needed_bytes / (1024 ** 3)
                toast_error(
                    self,
                    "Недостаточно места на диске",
                    f"Свободно {free_gb:.1f} ГБ, а для безопасной загрузки требуется ~{req_gb:.1f} ГБ.",
                )
                return
        except Exception as e:
            logger.debug(f"[GGUFCatalog] disk_usage check skipped: {e}")

        url = f"https://huggingface.co/{repo_id}/resolve/main/{filename}" if repo_id else direct_url
        expected_sha256 = str(model_data.get("sha256") or "")
        worker = _GGUFDownloadWorker(
            url=url,
            dest_path=dest_path,
            model_title=title,
            expected_sha256=expected_sha256,
            repo_id=repo_id,
            extra_downloads=extra_downloads,
        )
        worker.finished_signal.connect(_on_global_download_finished)
        worker.finished.connect(lambda w=worker: _on_global_download_worker_finished(w))
        _ACTIVE_DOWNLOAD_WORKER = worker

        self._connect_worker_signals(worker)
        worker.start()
        self._sync_active_download_to_cards()

    def _connect_worker_signals(self, worker: _GGUFDownloadWorker):
        try:
            worker.progress_signal.disconnect(self._on_worker_progress)
        except Exception:
            pass
        try:
            worker.finished_signal.disconnect(self._on_worker_finished_ui)
        except Exception:
            pass
        worker.progress_signal.connect(self._on_worker_progress)
        worker.finished_signal.connect(self._on_worker_finished_ui)

    def _disconnect_worker_signals(self, worker: Optional[_GGUFDownloadWorker]):
        if worker is None:
            return
        try:
            worker.progress_signal.disconnect(self._on_worker_progress)
        except Exception:
            pass
        try:
            worker.finished_signal.disconnect(self._on_worker_finished_ui)
        except Exception:
            pass

    def _attach_to_active_download_if_running(self):
        active = get_active_download_worker()
        if active is not None:
            self._connect_worker_signals(active)
            self._sync_active_download_to_cards()

    def _sync_active_download_to_cards(self):
        active = get_active_download_worker()
        if active is None:
            self.active_dl_banner.hide()
            return

        self.active_dl_banner.show()
        self._on_worker_progress(
            active.filename,
            active.last_downloaded,
            active.last_total,
            active.last_speed_mb,
        )

    def _on_worker_progress(self, filename: str, cur: int, tot: int, speed_mb: float):
        active = get_active_download_worker()
        step_prefix = ""
        if active is not None and active.step_count > 1:
            lbl = f" {active.active_label}" if active.active_label else ""
            step_prefix = f"[{active.step_index}/{active.step_count}{lbl}] "
        dl_mb = cur / (1024.0 * 1024.0)
        if tot > 0:
            tot_mb = tot / (1024.0 * 1024.0)
            pct = min(100, int((cur / tot) * 100))
            self.lbl_active_dl.setText(
                f"{step_prefix}Скачивание {filename}: {pct}% ({dl_mb:.0f} / {tot_mb:.0f} МБ • {speed_mb:.1f} МБ/с)"
            )
        else:
            self.lbl_active_dl.setText(f"{step_prefix}Скачивание {filename}: {dl_mb:.0f} МБ ({speed_mb:.1f} МБ/с)")

        card = self._cards_by_filename.get(filename)
        if card is not None:
            card.set_downloading_state(cur, tot, speed_mb, step_prefix=step_prefix)

    def _on_worker_finished_ui(self, success: bool, filename: str, dest_path_str: str, message: str):
        self.active_dl_banner.hide()
        self._rebuild_cards()
        if success and dest_path_str:
            self.model_downloaded.emit(dest_path_str)

    def _pause_active_download(self):
        active = get_active_download_worker()
        if active is not None:
            active.pause()

    def _cleanup_cached_part(self, filename: str):
        if not filename:
            return
        part_path = self.models_dir / f"{filename}.part"
        meta_path = part_path.with_name(part_path.name + ".meta.json")
        for p in (part_path, meta_path):
            try:
                p.unlink(missing_ok=True)
            except Exception as e:
                logger.debug(f"[GGUFCatalog] Не удалось удалить {p.name}: {e}")

    def _stop_download_with_confirm(self, filename: Optional[str] = None):
        active = get_active_download_worker()
        target_name = filename or (active.filename if active is not None else "")
        if not target_name:
            return

        dlg = _ConfirmStopDownloadDialog(self._current_palette, target_name, parent=self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return

        active_now = get_active_download_worker()
        if active_now is not None and (not filename or active_now.filename == target_name):
            active_now.stop_and_cleanup()
        else:
            self._cleanup_cached_part(target_name)
            self._rebuild_cards()

    def _cancel_active_download(self):
        self._stop_download_with_confirm(None)

    def _cleanup_on_close(self):
        if self._search_worker is not None:
            _retire_search_worker(self._search_worker)
            self._search_worker = None
        if self._fresh_worker is not None:
            _retire_search_worker(self._fresh_worker)
            self._fresh_worker = None

        if self._on_models_changed and self._on_models_changed in _GLOBAL_REFRESH_CALLBACKS:
            try:
                _GLOBAL_REFRESH_CALLBACKS.remove(self._on_models_changed)
            except ValueError:
                pass

        active = get_active_download_worker()
        if active is not None:
            self._disconnect_worker_signals(active)
            if "PYTEST_CURRENT_TEST" not in os.environ:
                parent_win = getattr(self, "_parent_ref", None) or self.parent() or QApplication.activeWindow()
                if parent_win is not None and isinstance(parent_win, QWidget):
                    toast_info(
                        parent_win,
                        "Загрузка продолжается в фоне",
                        f"Модель «{active.model_title}» продолжает скачиваться. Откройте каталог снова для просмотра прогресса.",
                    )

    def reject(self):
        self._cleanup_on_close()
        super().reject()

    def accept(self):
        self._cleanup_on_close()
        super().accept()

    def closeEvent(self, event):
        self._cleanup_on_close()
        super().closeEvent(event)

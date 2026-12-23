"""services/art_director/vram_policy.py

Чистый математический модуль для динамического расчета бюджета VRAM,
адаптивной политики памяти SD WebUI Forge (FAST_KEEP_VRAM / SMART_SWAP / STAGE_OFFLOAD),
безопасного порога Hires.fix и защиты системной RAM от переполнения --pin-shared-memory.
Изолирован от Qt, ForgeClient, SystemMonitor и Director (Pure Logic).
"""

import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple, Optional, Dict, Any, List
from unittest.mock import NonCallableMock

logger = logging.getLogger(__name__)
_forge_setup_logger = logging.getLogger("NeonRoute.ForgeSetup")
_vram_policy_logger = logging.getLogger("NeonRoute.VRAMPolicy")

_HARDWARE_BUDGET_CACHE_TTL_SEC = 5.0
_hardware_budget_cache: Optional[Tuple[float, float, int]] = None  # (monotonic_ts, total_vram_gb, os_reserve_mb)

# Базовые константы весов (для Hires.fix gate сохраняем консервативные ориентиры)
WEIGHTS_SD15_MB = 2100
WEIGHTS_SDXL_FP8_MB = 3950
WEIGHTS_SDXL_FP16_MB = 6758

# Калиброванные активные веса в фазе сэмплинга Forge (CLIP выгружен после кодирования)
ACTIVE_WEIGHTS_SD15_MB = 2100
ACTIVE_WEIGHTS_SDXL_FP8_MB = 3950
ACTIVE_WEIGHTS_SDXL_FP16_MB = 6350

DEFAULT_FORGE_RESERVE_MB = 450
DEFAULT_SAFETY_MARGIN_MB = 150
DEFAULT_OS_RESERVE_MB = 700
ADETAILER_RESERVE_MB = 650

# Базовые константы стоимости холста и этапа Hires (MB)
BASE_CANVAS_FIXED_SD15_MB = 420
BASE_CANVAS_PER_MPIX_SD15_MB = 350
BASE_CANVAS_FIXED_SDXL_MB = 520
BASE_CANVAS_PER_MPIX_SDXL_MB = 380

HIRES_PER_MPIX_SD15_MB = 520
HIRES_PER_MPIX_SDXL_MB = 700
VAE_TILING_FACTOR = 0.65

# Устаревшие эвристические константы (сохранены как алиасы для обратной совместимости импортов)
K_ARCH_SD15 = 170_000
K_ARCH_SDXL = 95_000

LORA_ADAPTER_WEIGHT_MB = 120
VAE_FP32_OVERHEAD_MB = 260


def _clamp_int(value: float, low: int, high: int) -> int:
    return max(low, min(high, int(round(value))))


def resolve_checkpoint_file_size_mb(
    checkpoint_name: Optional[str],
    search_dirs: Optional[List[Path]] = None,
) -> Optional[float]:
    """Возвращает размер файла чекпоинта в МБ (0 мс stat на диске) или None."""
    if not checkpoint_name:
        return None
    try:
        raw_path = Path(str(checkpoint_name).strip())
        if raw_path.is_file():
            return raw_path.stat().st_size / (1024.0 * 1024.0)

        candidates: List[Path] = []
        if search_dirs:
            candidates.extend(search_dirs)
        else:
            try:
                from config import FORGE_ROOT_DIR, get_forge_models_dir
                candidates.append(get_forge_models_dir())
                candidates.extend([
                    FORGE_ROOT_DIR / "webui_forge_cu121_torch231" / "webui" / "models" / "Stable-diffusion",
                    FORGE_ROOT_DIR / "webui" / "models" / "Stable-diffusion",
                    FORGE_ROOT_DIR / "models" / "Stable-diffusion",
                ])
            except Exception:
                pass

        fname = raw_path.name
        for base_dir in candidates:
            if not base_dir:
                continue
            try:
                cand = Path(base_dir) / fname
                if cand.is_file():
                    return cand.stat().st_size / (1024.0 * 1024.0)
            except Exception:
                continue
    except Exception:
        return None
    return None


def estimate_active_model_weights_mb(
    architecture: str = "sd15",
    is_fp8: bool = True,
    checkpoint_size_mb: Optional[float] = None,
) -> int:
    """Оценивает рабочий вес модели в фазе сэмплинга Forge (CLIP уже выгружен после encode)."""
    arch = str(architecture or "sd15").strip().lower()
    is_xl = "xl" in arch or any(m in arch for m in ("pony", "dmd", "insta", "mop"))

    if is_xl:
        if is_fp8:
            if checkpoint_size_mb is not None and checkpoint_size_mb > 0:
                if checkpoint_size_mb <= 4600:
                    # Уже квантованный FP8-чекпоинт на диске
                    return _clamp_int(checkpoint_size_mb + 250, 3800, 4300)
                # FP16-чекпоинт, сжимаемый Forge в fp8e4 на лету
                return _clamp_int(checkpoint_size_mb * 0.60, 3800, 4300)
            return ACTIVE_WEIGHTS_SDXL_FP8_MB
        if checkpoint_size_mb is not None and checkpoint_size_mb > 0:
            return _clamp_int(checkpoint_size_mb * 0.96, 6200, 6500)
        return ACTIVE_WEIGHTS_SDXL_FP16_MB

    if checkpoint_size_mb is not None and checkpoint_size_mb > 0:
        if checkpoint_size_mb <= 3200:
            return _clamp_int(checkpoint_size_mb, 1950, 2450)
        # Unpruned чекпоинт с EMA: в инференс идёт только рабочий UNet/VAE
        return _clamp_int(checkpoint_size_mb * 0.55, 2100, 2600)
    return ACTIVE_WEIGHTS_SD15_MB


def calculate_max_hires_canvas_area(
    architecture: str = "sd15",
    is_fp8: bool = False,
    total_vram_gb: float = 8.0,
    os_reserve_mb: int = DEFAULT_OS_RESERVE_MB,
    enable_adetailer: bool = False,
    active_lora_count: int = 0,
    checkpoint_size_mb: Optional[float] = None,
    enable_hand_adetailer: bool = False,
    vae_tiling: bool = True,
    width: int = 0,
    height: int = 0,
    hr_upscaler: str = "Latent",
    ad_inpaint_size: int = 512,
) -> int:
    """Вычисляет максимальную допустимую площадь кадра (в пикселях) для Hires.fix
    через обратную формулу пикового потребления VRAM, согласованную с resolve_forge_offload_policy.
    """
    arch = str(architecture).strip().lower()
    is_xl = "xl" in arch or any(m in arch for m in ("pony", "dmd", "insta", "mop"))

    total_vram_mb = int(round(float(total_vram_gb) * 1024.0))
    usable_vram_mb = max(0, total_vram_mb - int(os_reserve_mb) - DEFAULT_FORGE_RESERVE_MB)

    if is_xl and not is_fp8 and (checkpoint_size_mb is None or checkpoint_size_mb <= 0):
        base_weights_mb = WEIGHTS_SDXL_FP16_MB
    else:
        base_weights_mb = estimate_active_model_weights_mb(
            architecture=arch,
            is_fp8=is_fp8,
            checkpoint_size_mb=checkpoint_size_mb,
        )
    lora_mb = max(0, int(active_lora_count)) * LORA_ADAPTER_WEIGHT_MB
    total_weights_mb = base_weights_mb + lora_mb + VAE_FP32_OVERHEAD_MB

    clean_w = int(width) if (width and width > 0) else (1024 if is_xl else 512)
    clean_h = int(height) if (height and height > 0) else (1024 if is_xl else 768)
    base_mpix = (clean_w * clean_h) / 1_000_000.0

    if is_xl:
        base_canvas_mb = int(BASE_CANVAS_FIXED_SDXL_MB + base_mpix * BASE_CANVAS_PER_MPIX_SDXL_MB)
    else:
        base_canvas_mb = int(BASE_CANVAS_FIXED_SD15_MB + base_mpix * BASE_CANVAS_PER_MPIX_SD15_MB)

    upscaler_mb = 0 if "latent" in str(hr_upscaler or "Latent").lower() else 220

    if enable_adetailer:
        inpaint_sz = max(512, int(ad_inpaint_size or 512))
        yolo_mb = 80 + (80 if enable_hand_adetailer else 0)
        if is_xl:
            inpaint_buf_mb = 1550 if inpaint_sz >= 768 else 1250
        else:
            inpaint_buf_mb = 650 if inpaint_sz >= 768 else 450
        hands_extra_mb = 150 if enable_hand_adetailer else 0
        ad_stage_mb = yolo_mb + inpaint_buf_mb + hands_extra_mb
    else:
        ad_stage_mb = 0

    avail_mb = usable_vram_mb - DEFAULT_SAFETY_MARGIN_MB - total_weights_mb
    avail_gb = avail_mb / 1024.0

    # Защита от OOM / медленного STAGE_OFFLOAD для SDXL FP16:
    # На картах <= 8.5 ГБ VRAM SDXL FP16 (~6.5 ГБ) не имеет достаточного запаса под Hires;
    # на картах > 8.5 ГБ требуется минимум 4.5 ГБ динамической памяти
    if is_xl and not is_fp8:
        if total_vram_gb <= 8.5 or avail_gb < 4.5:
            return 0

    if is_xl and is_fp8 and vae_tiling:
        # Для SDXL FP8 с VAE Tiling допускаем контролируемый порог SMART_SWAP:
        # +300 МБ к базовому safe budget + компенсация оверхеда VAE для контролируемого свопа слоев в RAM
        target_budget_mb = usable_vram_mb - DEFAULT_SAFETY_MARGIN_MB + 300 + VAE_FP32_OVERHEAD_MB
    else:
        target_budget_mb = usable_vram_mb - DEFAULT_SAFETY_MARGIN_MB

    free_for_hr_mb = target_budget_mb - (total_weights_mb + base_canvas_mb + upscaler_mb)
    if free_for_hr_mb <= 0:
        return 0

    cost_per_mpix = (HIRES_PER_MPIX_SDXL_MB if is_xl else HIRES_PER_MPIX_SD15_MB) * (VAE_TILING_FACTOR if vae_tiling else 1.0)
    area = int((free_for_hr_mb / cost_per_mpix) * 1_000_000)

    if is_xl:
        if total_vram_gb <= 8.5:
            area = min(area, 2_400_000)
    else:
        area = min(area, 2_400_000)

    return max(0, area)


def is_hires_safe(
    width: int,
    height: int,
    architecture: str = "sd15",
    is_fp8: bool = False,
    total_vram_gb: float = 8.0,
    os_reserve_mb: int = DEFAULT_OS_RESERVE_MB,
    enable_adetailer: bool = False,
    active_lora_count: int = 0,
    hr_scale: float = 1.0,
    checkpoint_size_mb: Optional[float] = None,
    enable_hand_adetailer: bool = False,
    vae_tiling: bool = True,
    hr_upscaler: str = "Latent",
    ad_inpaint_size: int = 512,
) -> bool:
    """Определяет, безопасна ли генерация заданного разрешения с Hires.fix."""
    if width <= 0 or height <= 0:
        return False

    max_allowed_area = calculate_max_hires_canvas_area(
        architecture=architecture,
        is_fp8=is_fp8,
        total_vram_gb=total_vram_gb,
        os_reserve_mb=os_reserve_mb,
        enable_adetailer=enable_adetailer,
        active_lora_count=active_lora_count,
        checkpoint_size_mb=checkpoint_size_mb,
        enable_hand_adetailer=enable_hand_adetailer,
        vae_tiling=vae_tiling,
        width=width,
        height=height,
        hr_upscaler=hr_upscaler,
        ad_inpaint_size=ad_inpaint_size,
    )

    if max_allowed_area <= 0:
        return False

    scale = max(1.0, float(hr_scale or 1.0))
    target_w = width * scale
    target_h = height * scale
    base_area = target_w * target_h
    ratio = max(width / height, height / width)

    # Защита от экстремальных соотношений (Aspect Ratio Penalty)
    if ratio > 1.8:
        penalty_factor = 1.0 + (ratio - 1.8) * 0.1
        effective_area = base_area * penalty_factor
    else:
        effective_area = float(base_area)

    return effective_area <= max_allowed_area


def resolve_safe_hires_scale(
    width: int,
    height: int,
    requested_hr_scale: float = 1.5,
    architecture: str = "sd15",
    is_fp8: bool = True,
    enable_adetailer: bool = False,
    enable_hand_adetailer: bool = False,
    active_lora_count: int = 0,
    hr_upscaler: str = "Latent",
    vae_tiling: bool = True,
    checkpoint_size_mb: Optional[float] = None,
    system_monitor: Optional[Any] = None,
    ad_inpaint_size: int = 512,
    free_vram_mb: Optional[int] = None,
    forge_holds_vram: bool = False,
) -> Dict[str, Any]:
    """Адаптивно подбирает безопасный масштаб Hires.fix под реальный бюджет VRAM без перехода в STAGE_OFFLOAD."""
    req_scale = float(requested_hr_scale or 1.0)
    if req_scale <= 1.0:
        return {
            "allowed": False,
            "effective_scale": 1.0,
            "requested_scale": req_scale,
            "hr_width": width,
            "hr_height": height,
            "max_area": 0,
            "policy": None,
            "reason": "отключено в профиле (scale <= 1.0)",
        }

    total_vram_gb, os_reserve_mb = resolve_hardware_vram_budget(system_monitor)
    max_area = calculate_max_hires_canvas_area(
        architecture=architecture,
        is_fp8=is_fp8,
        total_vram_gb=total_vram_gb,
        os_reserve_mb=os_reserve_mb,
        enable_adetailer=enable_adetailer,
        active_lora_count=active_lora_count,
        checkpoint_size_mb=checkpoint_size_mb,
        enable_hand_adetailer=enable_hand_adetailer,
        vae_tiling=vae_tiling,
        width=width,
        height=height,
        hr_upscaler=hr_upscaler,
        ad_inpaint_size=ad_inpaint_size,
    )

    if max_area <= 0:
        return {
            "allowed": False,
            "effective_scale": 1.0,
            "requested_scale": req_scale,
            "hr_width": width,
            "hr_height": height,
            "max_area": 0,
            "policy": None,
            "reason": "недостаточно VRAM (SDXL FP16 на <=8GB или дефицит памяти)",
        }

    ratio = max(width / height, height / width) if (height > 0 and width > 0) else 1.0
    penalty_factor = (1.0 + (ratio - 1.8) * 0.1) if ratio > 1.8 else 1.0

    arch_low = str(architecture or "sd15").strip().lower()
    is_xl = "xl" in arch_low or any(m in arch_low for m in ("pony", "dmd", "insta", "mop"))
    if not is_xl:
        auto_scale_cap = 1.50
    elif is_fp8:
        auto_scale_cap = 1.35
    else:
        auto_scale_cap = req_scale

    # Формируем сетку кандидатов:
    # 1) при запасе VRAM — шаг 0.05 от архитектурного потолка вниз к requested_hr_scale (только FAST_KEEP_VRAM)
    # 2) затем от requested_hr_scale вниз до 1.15 (FAST_KEEP_VRAM или SMART_SWAP)
    upscale_candidates = []
    if auto_scale_cap > req_scale + 1e-4:
        curr_up = round(auto_scale_cap, 2)
        while curr_up > req_scale + 1e-4:
            upscale_candidates.append(round(curr_up, 2))
            curr_up = round(curr_up - 0.05, 2)

    candidates = []
    curr = round(req_scale, 2)
    while curr >= 1.149:
        candidates.append(round(curr, 2))
        curr = round(curr - 0.05, 2)
    if req_scale > 1.15 and 1.15 not in candidates:
        candidates.append(1.15)

    ordered_candidates = [(s, True) for s in upscale_candidates] + [(s, False) for s in candidates]

    base_area = width * height
    for s, is_upscale in ordered_candidates:
        cand_w = max(64, int(round((width * s) / 64.0)) * 64)
        cand_h = max(64, int(round((height * s) / 64.0)) * 64)
        cand_area = cand_w * cand_h

        # 1. Должен быть реальный прирост разрешения
        if cand_area <= base_area:
            continue

        # 2. Эффективная площадь с учетом штрафа за соотношение сторон не должна превышать потолок
        if (cand_area * penalty_factor) > max_area:
            continue

        # 3. Проверка через resolve_forge_offload_policy: не уходит ли в STAGE_OFFLOAD
        pol = resolve_forge_offload_policy(
            width=width,
            height=height,
            architecture=architecture,
            is_fp8=is_fp8,
            enable_adetailer=enable_adetailer,
            enable_hand_adetailer=enable_hand_adetailer,
            active_lora_count=active_lora_count,
            system_monitor=system_monitor,
            free_vram_mb=free_vram_mb,
            enable_hr=True,
            hr_scale=s,
            hr_upscaler=hr_upscaler,
            ad_inpaint_size=ad_inpaint_size,
            vae_tiling=vae_tiling,
            checkpoint_size_mb=checkpoint_size_mb,
            forge_holds_vram=forge_holds_vram,
        )

        can_run = bool(pol.get("can_run", False))
        force_dis = bool(pol.get("force_disable_hr", False))
        mode = pol.get("mode", "")

        allowed_modes = ("FAST_KEEP_VRAM",) if is_upscale else ("FAST_KEEP_VRAM", "SMART_SWAP")
        if can_run and not force_dis and mode in allowed_modes:
            eff_s = round(s, 2)
            if abs(eff_s - req_scale) < 1e-4:
                reason = "в пределах бюджета VRAM"
            elif is_upscale:
                reason = f"повышено под запас VRAM ({req_scale:.2f}x -> {eff_s:.2f}x, {mode})"
            else:
                reason = f"подогнано под бюджет VRAM ({req_scale:.2f}x -> {eff_s:.2f}x, {mode})"
            return {
                "allowed": True,
                "requested_scale": req_scale,
                "effective_scale": eff_s,
                "hr_width": cand_w,
                "hr_height": cand_h,
                "max_area": max_area,
                "policy": pol,
                "reason": reason,
            }

    return {
        "allowed": False,
        "effective_scale": 1.0,
        "requested_scale": req_scale,
        "hr_width": width,
        "hr_height": height,
        "max_area": max_area,
        "policy": None,
        "reason": "превышен потолок площади / переход в STAGE_OFFLOAD",
    }


def resolve_hires_second_pass_steps(
    base_steps: int,
    denoising_strength: float = 0.35,
    configured_steps: Optional[int] = None,
) -> int:
    """Динамический расчёт числа шагов второго прохода Hires.fix.

    Учитывает число базовых шагов генерации и силу денойза (denoising_strength),
    сохраняя приоритет явного значения из конфигурации профиля модели.
    """
    if configured_steps is not None:
        try:
            val = int(configured_steps)
            if val > 0:
                return val
        except (ValueError, TypeError):
            pass

    clean_base = max(1, int(base_steps or 25))
    if clean_base <= 10:
        return max(4, min(10, clean_base))

    clean_denoise = max(0.15, float(denoising_strength or 0.35))
    base_hr = min(20, max(12, int(round(clean_base * 0.60))))
    min_for_denoise = math.ceil(3.0 / clean_denoise)
    return min(22, max(base_hr, min_for_denoise))


def resolve_hardware_vram_budget(system_monitor=None, use_cache: bool = True) -> Tuple[float, int]:
    """Безопасный адаптер к метрикам оборудования (SSOT).

    Возвращает (total_vram_gb, os_reserve_mb).
    Кэширует результат на 5.0 с для исключения многократных вызовов LayerBudgeter
    при подготовке одного кадра (автоматически обходит кэш при моках в тестах).
    """
    global _hardware_budget_cache

    total_vram_gb = 8.0
    os_reserve_mb = DEFAULT_OS_RESERVE_MB

    is_mocked = isinstance(system_monitor, NonCallableMock) or (
        "pynvml" in sys.modules and isinstance(sys.modules["pynvml"], NonCallableMock)
    )
    try:
        from services.layer_budgeter import LayerBudgeter
        if isinstance(getattr(LayerBudgeter, "detect_gpu_topology", None), NonCallableMock):
            is_mocked = True
    except Exception:
        LayerBudgeter = None  # type: ignore

    now = time.monotonic()
    if (
        use_cache
        and not is_mocked
        and _hardware_budget_cache is not None
        and (now - _hardware_budget_cache[0]) < _HARDWARE_BUDGET_CACHE_TTL_SEC
    ):
        return _hardware_budget_cache[1], _hardware_budget_cache[2]

    # 1. Считывание топологии дисплея из LayerBudgeter
    try:
        if LayerBudgeter is not None:
            _, detected_reserve = LayerBudgeter.detect_gpu_topology()
            os_reserve_mb = int(detected_reserve)
    except Exception as e:
        logger.debug(f"[VRAMPolicy] Fallback топологии дисплея: {e}")

    # 2. Опрос физического объема VRAM через SystemMonitor / NVML
    try:
        if system_monitor and hasattr(system_monitor, "_last_emitted_stats") and system_monitor._last_emitted_stats:
            mb = system_monitor._last_emitted_stats.get("vram_total_mb", 8192)
            total_vram_gb = round(mb / 1024.0, 1)
        elif system_monitor and hasattr(system_monitor, "nvml_initialized") and system_monitor.nvml_initialized:
            import pynvml
            info = pynvml.nvmlDeviceGetMemoryInfo(system_monitor.gpu_handle)
            total_vram_gb = round(info.total / (1024.0 ** 3), 1)
        elif system_monitor is None:
            try:
                import pynvml
                pynvml.nvmlInit()
                handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                total_vram_gb = round(info.total / (1024.0 ** 3), 1)
            except Exception as nvml_err:
                logger.debug(f"[VRAMPolicy] NVML недоступен, пробуем реестр Windows: {nvml_err}")
                from utils.system_monitor import _detect_windows_gpu_via_registry
                reg_info = _detect_windows_gpu_via_registry()
                reg_mb = int(reg_info.get("vram_total_mb", 0) or 0)
                reg_vendor = str(reg_info.get("vendor", "") or "").strip().lower()
                if reg_mb > 0:
                    total_vram_gb = round(reg_mb / 1024.0, 1)
                elif reg_vendor != "nvidia":
                    # Intel iGPU / CPU-only (VRAM <= 512 МБ): не подставляем 8.0 ГБ по умолчанию
                    total_vram_gb = 0.0
    except Exception as e:
        logger.debug(f"[VRAMPolicy] Fallback объема VRAM: {e}")

    if use_cache and not is_mocked:
        _hardware_budget_cache = (now, total_vram_gb, os_reserve_mb)

    return total_vram_gb, os_reserve_mb


def _parse_compute_cap(cap: Any) -> Tuple[int, int]:
    """Парсит compute capability из кортежа (8, 9), float 8.9 или строки '8.9' / '12.0'."""
    if isinstance(cap, (tuple, list)) and len(cap) >= 2:
        try:
            return int(cap[0]), int(cap[1])
        except (ValueError, TypeError):
            return (0, 0)
    if isinstance(cap, (int, float)):
        major = int(cap)
        minor = int(round((cap - major) * 10))
        return major, minor
    if isinstance(cap, str):
        parts = cap.strip().split(".")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]), int(parts[1])
        elif len(parts) == 1 and parts[0].isdigit():
            return int(parts[0]), 0
    return (0, 0)


def should_enable_pin_shared_memory(
    llm_active: bool = False,
    sdxl_fp8_enabled: Optional[bool] = None,
    total_ram_gb: Optional[float] = None,
    avail_ram_mb: Optional[float] = None,
    vendor: Optional[str] = None,
) -> Tuple[bool, str]:
    """Определяет безопасность флага --pin-shared-memory по объему системной RAM и вендору GPU.

    Page-Locked (pinned) память не выгружается в файл подкачки Windows. На системах
    с <= 16 ГБ RAM при активной/выгруженной в RAM LLM и тяжелых 6.5 ГБ чекпоинтах
    включение --pin-shared-memory может спровоцировать Host RAM OOM.
    На AMD/DirectML бэкенде pinned memory часто приводит к ошибкам аллокации и отключается.
    """
    if vendor is not None and str(vendor).strip().lower() != "nvidia":
        v_label = str(vendor).strip().lower() or "unknown"
        return False, f"Non-NVIDIA backend ({v_label}): pin-shared-memory отключен для стабильности"

    if total_ram_gb is None or avail_ram_mb is None:
        try:
            import psutil
            vm = psutil.virtual_memory()
            if total_ram_gb is None:
                total_ram_gb = vm.total / (1024.0 ** 3)
            if avail_ram_mb is None:
                avail_ram_mb = vm.available / (1024.0 ** 2)
        except Exception:
            return True, "psutil unavailable -> default pin-shared-memory enabled"

    if sdxl_fp8_enabled is None:
        try:
            from utils.config_manager import ConfigManager
            sdxl_fp8_enabled = bool(ConfigManager.load_config().get("forge_sdxl_fp8_enabled", True))
        except Exception:
            sdxl_fp8_enabled = True

    total_gb = float(total_ram_gb)
    avail_mb = float(avail_ram_mb)

    if total_gb > 16.5:
        if avail_mb < 4096:
            return False, f"RAM {total_gb:.1f}GB, свободно только {int(avail_mb)}MB (<4096MB)"
        return True, f"RAM {total_gb:.1f}GB (>16GB), свободно {int(avail_mb)}MB"

    # Профиль <= 16.5 ГБ системной ОЗУ
    if llm_active:
        return (
            False,
            f"RAM {total_gb:.1f}GB <= 16GB с активной LLM: pin-shared-memory отключен во избежание Host RAM OOM",
        )

    if not sdxl_fp8_enabled and avail_mb < 9000:
        return (
            False,
            f"RAM {total_gb:.1f}GB <= 16GB, SDXL FP8 выключен (риск 6.5ГБ STAGE_OFFLOAD pin) и свободно {int(avail_mb)}MB",
        )

    min_avail_mb = 9000
    if avail_mb < min_avail_mb:
        return (
            False,
            f"RAM {total_gb:.1f}GB <= 16GB, свободно {int(avail_mb)}MB < {min_avail_mb}MB",
        )

    return True, f"RAM {total_gb:.1f}GB <= 16GB, достаточно свободной ОЗУ ({int(avail_mb)}MB)"


def _get_forge_capabilities_path(capabilities_path: Optional[Path | str] = None) -> Path:
    if capabilities_path:
        return Path(capabilities_path)
    try:
        import config
        data_dir = getattr(config, "DATA_DIR", None)
        if data_dir:
            return Path(data_dir) / "forge_capabilities.json"
    except Exception:
        pass
    return Path("data") / "forge_capabilities.json"


def _resolve_effective_forge_root(
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
) -> Optional[Path]:
    cand: Optional[Path] = None
    if forge_root:
        cand = Path(forge_root)
    elif launcher_path:
        cand = Path(launcher_path).parent
    else:
        try:
            import config
            cfg_root = getattr(config, "FORGE_ROOT_DIR", None)
            if cfg_root:
                cand = Path(cfg_root)
        except Exception:
            pass
    if not cand:
        return None
    try:
        return cand.resolve()
    except Exception:
        return Path(os.path.abspath(str(cand)))


def _find_forge_cmd_args_path(forge_root: Path) -> Optional[Path]:
    for cand in (
        forge_root / "modules" / "cmd_args.py",
        forge_root / "webui" / "modules" / "cmd_args.py",
        forge_root / "webui_forge_cu121_torch231" / "webui" / "modules" / "cmd_args.py",
    ):
        try:
            if cand.is_file():
                return cand
        except OSError:
            pass
    return None


def compute_forge_build_fingerprint(
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
) -> Tuple[str, Optional[Path]]:
    """Computes a build fingerprint from normalized forge_root and cmd_args.py (mtime_ns, size)."""
    root = _resolve_effective_forge_root(forge_root=forge_root, launcher_path=launcher_path)
    if root is None:
        return ("unknown|cmd_args:missing", None)
    norm_root = str(root).lower() if sys.platform == "win32" else str(root)
    cmd_args_path = _find_forge_cmd_args_path(root)
    if cmd_args_path is None:
        return (f"{norm_root}|cmd_args:missing", None)
    try:
        st = cmd_args_path.stat()
        return (f"{norm_root}|cmd_args:{st.st_mtime_ns}:{st.st_size}", cmd_args_path)
    except OSError:
        return (f"{norm_root}|cmd_args:missing", None)


def _load_forge_capabilities(cap_path: Path) -> Dict[str, Any]:
    if not cap_path.is_file():
        return {}
    try:
        data = json.loads(cap_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_forge_capabilities(cap_path: Path, data: Dict[str, Any]) -> None:
    try:
        from utils.file_utils import atomic_write_json
        atomic_write_json(cap_path, data)
    except Exception:
        cap_path.parent.mkdir(parents=True, exist_ok=True)
        cap_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# Защита read-modify-write одного файла capabilities от гонок между записями
# "--nowebui" (fingerprint-ключи), "cuda_test" и любых будущих записей.
_CAPABILITIES_LOCK = threading.Lock()

CUDA_TEST_STATUS_KEY = "cuda_test"
CUDA_TEST_STATUS_VERIFIED = "verified"
CUDA_TEST_STATUS_UNVERIFIED = "unverified"
CUDA_TEST_STATUS_UNVERIFIED_NO_DRIVER = "unverified_no_driver"
CUDA_TEST_STATUS_INVALID = "invalid"


def get_forge_nowebui_status(
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
    capabilities_path: Optional[Path | str] = None,
) -> Optional[str]:
    fp, _ = compute_forge_build_fingerprint(forge_root=forge_root, launcher_path=launcher_path)
    cache = _load_forge_capabilities(_get_forge_capabilities_path(capabilities_path))
    entry = cache.get(fp)
    if isinstance(entry, dict):
        return entry.get("status")
    return None


def set_forge_nowebui_status(
    status: str,
    reason: str = "",
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
    capabilities_path: Optional[Path | str] = None,
) -> None:
    fp, _ = compute_forge_build_fingerprint(forge_root=forge_root, launcher_path=launcher_path)
    cap_path = _get_forge_capabilities_path(capabilities_path)
    with _CAPABILITIES_LOCK:
        cache = _load_forge_capabilities(cap_path)
        cache[fp] = {
            "status": status,
            "reason": reason,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        _save_forge_capabilities(cap_path, cache)


def _detect_gpu_driver_version() -> str:
    """Лёгкое определение версии драйвера NVIDIA без тяжёлых подпроцессов.

    1. ``pynvml.nvmlSystemGetDriverVersion()`` (если драйвер и NVML доступны).
    2. Fallback: ``nvidia-smi --query-gpu=driver_version --format=csv,noheader``
       с таймаутом <= 1.0 с и CREATE_NO_WINDOW.
    3. При ошибке/отсутствии возвращает ``""`` (консервативно: без драйвера
       флаг --skip-torch-cuda-test не включается).
    """
    try:
        import pynvml
        try:
            pynvml.nvmlInit()
            raw = pynvml.nvmlSystemGetDriverVersion()
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="ignore")
            ver = str(raw or "").strip()
            if ver:
                return ver
        except Exception:
            pass
    except Exception:
        pass

    try:
        import shutil
        exe = shutil.which("nvidia-smi")
        if exe:
            kwargs: Dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 1.0,
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [exe, "--query-gpu=driver_version", "--format=csv,noheader"],
                **kwargs,
            )
            if proc.returncode == 0:
                lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
                if lines:
                    return lines[0]
    except Exception:
        pass
    return ""


_DIST_INFO_VERSION_RE = re.compile(r"^\s*version\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


def _find_forge_site_packages(python_exe: Path) -> Optional[Path]:
    """Возвращает каталог site-packages для интерпретатора Forge (без запуска Python)."""
    try:
        py_dir = python_exe.parent
    except Exception:
        return None
    for cand in (
        py_dir / "Lib" / "site-packages",
        py_dir / "lib" / "site-packages",
        py_dir.parent / "lib" / "site-packages",
        py_dir.parent / "Lib" / "site-packages",
    ):
        try:
            if cand.is_dir():
                return cand
        except OSError:
            continue
    return None


def _collect_torch_environ_signature(
    python_exe: Optional[Path],
    forge_root: Optional[Path],
) -> Tuple[Optional[str], str]:
    """Лёгкий (stat-only) отпечаток окружения PyTorch Forge.

    Возвращает (signature, incomplete_reason). signature == None означает, что
    окружение не определено (нет python.exe или torch не найден) — разбор
    помечен как неполный и флаг --skip-torch-cuda-test не включается.
    """
    if python_exe is None:
        return None, "forge python not found"
    site_packages = _find_forge_site_packages(python_exe)
    if site_packages is None:
        return None, "site-packages not found"

    parts: List[str] = []
    incomplete: List[str] = []

    # 1. Пакет torch: stat torch/__init__.py + torch-*.dist-info/METADATA (mtime_ns/size)
    try:
        torch_init = site_packages / "torch" / "__init__.py"
        if torch_init.is_file():
            st = torch_init.stat()
            parts.append(f"torch_init:{st.st_mtime_ns}:{st.st_size}")
        else:
            incomplete.append("torch package missing")
    except OSError as e:
        incomplete.append(f"torch_init stat error: {e}")

    # 2. Версия torch из dist-info/METADATA (защита от pip install без смены mtime файлов)
    torch_ver = ""
    try:
        dist_infos = sorted(
            d for d in site_packages.iterdir()
            if d.is_dir() and d.name.lower().startswith("torch-") and d.name.lower().endswith(".dist-info")
        )
        for d in dist_infos:
            st = d.stat()
            parts.append(f"dist:{d.name}:{st.st_mtime_ns}:{st.st_size}")
            meta = d / "METADATA"
            try:
                if meta.is_file():
                    st_meta = meta.stat()
                    parts.append(f"meta:{d.name}:{st_meta.st_mtime_ns}:{st_meta.st_size}")
                    txt = meta.read_text(encoding="utf-8", errors="ignore")
                    m = _DIST_INFO_VERSION_RE.search(txt)
                    if m:
                        torch_ver = m.group(1).strip()
            except OSError:
                pass
        if not dist_infos:
            incomplete.append("torch dist-info missing")
    except OSError as e:
        incomplete.append(f"torch dist-info scan error: {e}")

    if torch_ver:
        parts.append(f"torch_version:{torch_ver}")

    # 3. torchvision — частая причина несовместимости ядер
    try:
        tv_dist = sorted(
            d for d in site_packages.iterdir()
            if d.is_dir() and d.name.lower().startswith("torchvision-") and d.name.lower().endswith(".dist-info")
        )
        for d in tv_dist:
            st = d.stat()
            parts.append(f"tv:{d.name}:{st.st_mtime_ns}:{st.st_size}")
    except OSError:
        pass

    if incomplete:
        # Неполный разбор: возвращаем как есть, но с причиной (signature None)
        return None, "; ".join(incomplete)

    norm_site = str(site_packages.resolve()).lower() if sys.platform == "win32" else str(site_packages.resolve())
    norm_py = str(python_exe.resolve()).lower() if sys.platform == "win32" else str(python_exe.resolve())
    sig = f"py:{norm_py}|sp:{norm_site}|" + "|".join(parts)
    return sig, ""


def get_forge_cuda_test_status(capabilities_path: Optional[Path | str] = None) -> Optional[Dict[str, Any]]:
    """Возвращает запись ``cuda_test`` из data/forge_capabilities.json (или None)."""
    cap_path = _get_forge_capabilities_path(capabilities_path)
    with _CAPABILITIES_LOCK:
        cache = _load_forge_capabilities(cap_path)
    entry = cache.get(CUDA_TEST_STATUS_KEY)
    return entry if isinstance(entry, dict) else None


def set_forge_cuda_test_status(
    status: str,
    reason: str = "",
    fingerprint: str = "",
    driver: str = "",
    environ_complete: bool = True,
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
    capabilities_path: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Пишет запись ``cuda_test`` в data/forge_capabilities.json.

    Консервативная защита: если ``driver == ""`` (NVML и nvidia-smi недоступны),
    статус ``verified`` не сохраняется — подменяется на ``unverified_no_driver``,
    чтобы при неизвестном драйвере флаг --skip-torch-cuda-test не включался.
    """
    cap_path = _get_forge_capabilities_path(capabilities_path)
    entry: Dict[str, Any] = {
        "status": status,
        "reason": reason,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "fingerprint": fingerprint,
        "driver": driver,
        "environ_complete": bool(environ_complete),
    }
    if status == CUDA_TEST_STATUS_VERIFIED and (not driver or not environ_complete):
        entry["status"] = CUDA_TEST_STATUS_UNVERIFIED_NO_DRIVER if not driver else CUDA_TEST_STATUS_UNVERIFIED
        entry["reason"] = (
            f"{reason + '; ' if reason else ''}"
            f"downgraded from verified: driver={driver or '<unknown>'}, environ_complete={environ_complete}"
        )
    with _CAPABILITIES_LOCK:
        cache = _load_forge_capabilities(cap_path)
        cache[CUDA_TEST_STATUS_KEY] = entry
        _save_forge_capabilities(cap_path, cache)
    return entry


def compute_forge_cuda_env_fingerprint(
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Лёгкий отпечаток (драйвер + окружение torch + сборка Forge) без тяжёлых подпроцессов.

    Возвращает (fingerprint, breakdown). breakdown содержит ключи:
    ``driver``, ``environ_side``, ``build_side``, ``environ_complete``,
    ``python``, ``torch_version``, ``incomplete_reason``.
    При пустом драйвере или неполном environ_side отпечаток всё равно строится,
    но ``environ_complete=False`` / ``driver=""`` не позволят включить флаг.
    """
    driver = _detect_gpu_driver_version()
    build_side, _cmd_args_path = compute_forge_build_fingerprint(
        forge_root=forge_root, launcher_path=launcher_path
    )

    root = _resolve_effective_forge_root(forge_root=forge_root, launcher_path=launcher_path)
    python_exe: Optional[Path] = None
    try:
        from core.forge_locator import find_forge_python
        python_exe = find_forge_python(forge_root=forge_root, launcher_path=launcher_path)
    except Exception:
        python_exe = None

    environ_side, incomplete_reason = _collect_torch_environ_signature(python_exe, root)
    environ_complete = environ_side is not None

    if environ_side is None:
        norm_root = (
            str(root).lower() if (root is not None and sys.platform == "win32")
            else str(root or "unknown")
        )
        environ_side = f"incomplete:{norm_root}|{incomplete_reason}"

    fp = f"driver:{driver or '<unknown>'}|env:{environ_side}|build:{build_side}"
    torch_ver_match = re.search(r"torch_version:([^|]+)", environ_side)
    breakdown: Dict[str, Any] = {
        "driver": driver,
        "environ_side": environ_side,
        "build_side": build_side,
        "environ_complete": environ_complete,
        "incomplete_reason": incomplete_reason,
        "python": str(python_exe) if python_exe is not None else "",
        "torch_version": torch_ver_match.group(1) if torch_ver_match else "",
    }
    return fp, breakdown


def resolve_forge_cuda_test_decision(
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
    capabilities_path: Optional[Path | str] = None,
) -> Tuple[bool, str, str, Dict[str, Any]]:
    """Решение по флагу --skip-torch-cuda-test.

    Возвращает (should_skip, reason, fingerprint, breakdown).
    Флаг включается ТОЛЬКО если:
      * запись ``cuda_test`` имеет status == "verified";
      * driver непустой;
      * environ_side полный (environ_complete == True);
      * entry["fingerprint"] == текущий отпечаток.
    """
    fp, breakdown = compute_forge_cuda_env_fingerprint(
        forge_root=forge_root, launcher_path=launcher_path
    )
    entry = get_forge_cuda_test_status(capabilities_path=capabilities_path)

    if not breakdown.get("driver"):
        return False, "драйвер GPU не определён (NVML/nvidia-smi недоступны)", fp, breakdown
    if not breakdown.get("environ_complete"):
        return False, f"неполный отпечаток окружения ({breakdown.get('incomplete_reason', '')})", fp, breakdown
    if not isinstance(entry, dict):
        return False, "нет записи cuda_test (пробный запуск с реальной CUDA-проверкой)", fp, breakdown

    status = entry.get("status")
    if status != CUDA_TEST_STATUS_VERIFIED:
        return False, f"cuda_test.status={status}", fp, breakdown
    if not str(entry.get("driver") or "").strip():
        return False, "в записи cuda_test отсутствует driver", fp, breakdown
    if not entry.get("environ_complete", False):
        return False, "запись cuda_test помечена как неполная", fp, breakdown
    if entry.get("fingerprint") != fp:
        return False, "отпечаток (драйвер/torch/сборка Forge) изменился", fp, breakdown

    return True, "cuda_test verified для текущего отпечатка", fp, breakdown


def check_forge_nowebui_support(
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
    capabilities_path: Optional[Path | str] = None,
) -> bool:
    """
    Level 1 static pre-flight for --nowebui support bound to Forge build fingerprint.
    """
    root = _resolve_effective_forge_root(forge_root=forge_root, launcher_path=launcher_path)
    if root is None:
        return False

    fp, cmd_args_path = compute_forge_build_fingerprint(forge_root=root, launcher_path=launcher_path)
    cap_path = _get_forge_capabilities_path(capabilities_path)
    cache = _load_forge_capabilities(cap_path)
    entry = cache.get(fp)

    if isinstance(entry, dict):
        status = entry.get("status")
        if status == "unsupported":
            return False
        if status in ("verified", "unverified"):
            return True

    if cmd_args_path is None or not cmd_args_path.is_file():
        set_forge_nowebui_status(
            "unsupported",
            reason="modules/cmd_args.py not found",
            forge_root=root,
            launcher_path=launcher_path,
            capabilities_path=cap_path,
        )
        _forge_setup_logger.warning(
            "Флаг --nowebui не обнаружен в скриптах Forge; запуск продолжится в стандартном режиме с WebUI."
        )
        return False

    try:
        content = cmd_args_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        content = ""

    if "--nowebui" not in content:
        set_forge_nowebui_status(
            "unsupported",
            reason="--nowebui not found in modules/cmd_args.py",
            forge_root=root,
            launcher_path=launcher_path,
            capabilities_path=cap_path,
        )
        _forge_setup_logger.warning(
            "Флаг --nowebui не обнаружен в скриптах Forge; запуск продолжится в стандартном режиме с WebUI."
        )
        return False

    set_forge_nowebui_status(
        "unverified",
        reason="found in modules/cmd_args.py",
        forge_root=root,
        launcher_path=launcher_path,
        capabilities_path=cap_path,
    )
    _forge_setup_logger.info(
        "Проверка поддержки --nowebui для окружения Forge: найдено в modules/cmd_args.py (кэшировано)."
    )
    return True


def check_forge_adetailer_support(
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
) -> Tuple[bool, str]:
    """
    Проверяет, поддерживает ли целевая сборка Forge флаг --ad-no-huggingface
    (наличие расширения adetailer в extensions / extensions-builtin или объявления в cmd_args.py).
    Если на диске нет реального дерева Forge (например, изолированный unit-тест без пути),
    возвращает (True, "unverified: no forge tree on disk") для обратной совместимости.
    """
    root = _resolve_effective_forge_root(forge_root=forge_root, launcher_path=launcher_path)
    if root is None:
        return True, "unverified: forge_root not set"
    try:
        from core.forge_locator import has_forge_adetailer_extension
        is_real_tree, supported, reason = has_forge_adetailer_extension(
            forge_root=root,
            launcher_path=launcher_path,
        )
        if not is_real_tree:
            return True, reason
        return supported, reason
    except Exception as e:
        return True, f"unverified: {e}"


def resolve_forge_startup_flags(
    llm_active: bool = False,
    extra_args: Optional[List[str]] = None,
    system_monitor: Optional[Any] = None,
    total_ram_gb: Optional[float] = None,
    avail_ram_mb: Optional[float] = None,
    ad_no_huggingface: Optional[bool] = None,
    skip_install: Optional[bool] = None,
    skip_torch_cuda_test: Optional[bool] = None,
    forge_python: Optional[Path | str] = None,
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
    allow_nowebui: Optional[bool] = None,
    capabilities_path: Optional[Path | str] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """Формирует стартовые CLI-флаги Forge без принудительного --always-offload-from-vram на 8 ГБ.

    Управление режимами FAST_KEEP_VRAM / SMART_SWAP / STAGE_OFFLOAD происходит динамически
    перед каждым запросом через /sdapi/v1/free-vram.
    """
    total_vram_gb, _ = resolve_hardware_vram_budget(system_monitor)

    hw_vendor = ""
    hw_cap: Tuple[int, int] = (0, 0)
    try:
        from services.layer_budgeter import LayerBudgeter
        hw_profile = LayerBudgeter.detect_hardware_kv_profile()
        hw_vendor = str(hw_profile.get("vendor", "") or "").strip().lower()
        hw_cap = _parse_compute_cap(hw_profile.get("compute_cap"))
    except Exception as e:
        logger.debug(f"[VRAMPolicy] Ошибка детекции профиля GPU: {e}")

    forge_path_hint = f"{forge_root or ''} {launcher_path or ''}".lower()
    is_amd_directml = (
        hw_vendor == "amd"
        or "amdgpu" in forge_path_hint
        or "directml" in forge_path_hint
    )
    if is_amd_directml:
        effective_vendor = "amd"
    else:
        effective_vendor = hw_vendor

    is_nvidia_cuda = (effective_vendor == "nvidia") and (not is_amd_directml)

    flags: List[str] = [
        "--api",
        "--port", "7860",
        "--listen",
    ]
    # Белый список: CUDA-флаги включаем только при подтверждённом NVIDIA CUDA бэкенде
    if is_nvidia_cuda:
        flags.extend([
            "--cuda-malloc",
            "--opt-sdp-attention",
        ])
    flags.extend([
        "--no-download-sd-model",
        "--no-hashing",
        "--disable-nan-check",
    ])

    # Автономный режим запуска (--skip-install): предотвращает зависание pip на pypi.org
    missing_pkgs: List[str] = []
    skip_install_reason: str = ""
    skip_install_val: bool = False

    if skip_install is True:
        skip_install_val = True
        skip_install_reason = "Принудительно включен через аргумент"
        if "--skip-install" not in flags:
            flags.append("--skip-install")
    elif skip_install is False:
        skip_install_val = False
        skip_install_reason = "Принудительно выключен через аргумент"
    else:
        try:
            from core.forge_locator import check_forge_environment_ready
            ready, reason, missing = check_forge_environment_ready(
                python_exe=forge_python,
                forge_root=forge_root,
                launcher_path=launcher_path,
            )
            if ready:
                skip_install_val = True
                skip_install_reason = f"Автономный режим: {reason}"
                if "--skip-install" not in flags:
                    flags.append("--skip-install")
            else:
                skip_install_val = False
                skip_install_reason = f"Окружение не готово ({reason})"
                missing_pkgs = missing
        except Exception as e:
            skip_install_val = False
            skip_install_reason = f"Ошибка проверки готовности окружения: {e}"

    # --skip-torch-cuda-test: только по verified-записи cuda_test для текущего отпечатка
    # (драйвер + окружение torch + сборка Forge). При отсутствии/устаревании/неполноте
    # отпечатка флаг не ставится — Forge выполняет реальную CUDA-проверку при старте.
    cuda_test_fingerprint: str = ""
    cuda_test_breakdown: Dict[str, Any] = {}
    skip_cuda_val: bool = False
    skip_cuda_reason: str = ""
    if skip_torch_cuda_test is True:
        skip_cuda_val = True
        skip_cuda_reason = "Принудительно включен через аргумент"
        cuda_test_fingerprint, cuda_test_breakdown = compute_forge_cuda_env_fingerprint(
            forge_root=forge_root, launcher_path=launcher_path
        )
    elif skip_torch_cuda_test is False:
        skip_cuda_val = False
        skip_cuda_reason = "Принудительно выключен через аргумент"
        cuda_test_fingerprint, cuda_test_breakdown = compute_forge_cuda_env_fingerprint(
            forge_root=forge_root, launcher_path=launcher_path
        )
    else:
        try:
            skip_cuda_val, skip_cuda_reason, cuda_test_fingerprint, cuda_test_breakdown = (
                resolve_forge_cuda_test_decision(
                    forge_root=forge_root,
                    launcher_path=launcher_path,
                    capabilities_path=capabilities_path,
                )
            )
        except Exception as e:
            skip_cuda_val = False
            skip_cuda_reason = f"Ошибка определения отпечатка CUDA: {e}"

    if skip_cuda_val and "--skip-torch-cuda-test" not in flags:
        flags.append("--skip-torch-cuda-test")

    if ad_no_huggingface is None:
        try:
            from utils.config_manager import ConfigManager, DEFAULT_CONFIG
            default_ad = bool(DEFAULT_CONFIG.get("forge_ad_no_huggingface", True))
            ad_no_huggingface = bool(ConfigManager.load_config().get("forge_ad_no_huggingface", default_ad))
        except Exception:
            ad_no_huggingface = True

    ad_no_hf_supported = True
    ad_no_hf_reason = "disabled by setting"
    if ad_no_huggingface:
        ad_no_hf_supported, ad_no_hf_reason = check_forge_adetailer_support(
            forge_root=forge_root,
            launcher_path=launcher_path,
        )
        if ad_no_hf_supported:
            flags.append("--ad-no-huggingface")
        else:
            _vram_policy_logger.info(
                f"Флаг --ad-no-huggingface пропущен ({ad_no_hf_reason}), чтобы launch.py не завершился с кодом 2."
            )
    ad_no_hf_effective = bool(ad_no_huggingface and ad_no_hf_supported)

    vae_precision = "fp32"
    if effective_vendor == "nvidia" and hw_cap >= (8, 0):
        flags.append("--vae-in-bf16")
        vae_precision = "bf16"
    else:
        flags.extend(["--no-half-vae", "--vae-in-fp32"])

    pin_ok, pin_reason = should_enable_pin_shared_memory(
        llm_active=llm_active,
        total_ram_gb=total_ram_gb,
        avail_ram_mb=avail_ram_mb,
        vendor=effective_vendor,
    )
    if pin_ok:
        flags.append("--pin-shared-memory")

    # Только для ультра-малых GPU (< 6 ГБ) ставим стартовый оффлоад по умолчанию
    force_startup_offload = total_vram_gb < 6.0
    if force_startup_offload:
        flags.append("--always-offload-from-vram")

    if extra_args:
        seen = set(flags)
        for arg in extra_args:
            if arg and arg not in seen:
                seen.add(arg)
                flags.append(arg)

    nowebui_added = False
    if allow_nowebui is not False and "--nowebui" not in flags:
        prev_status = (
            None
            if allow_nowebui is True
            else get_forge_nowebui_status(
                forge_root=forge_root,
                launcher_path=launcher_path,
                capabilities_path=capabilities_path,
            )
        )
        nowebui_ok = (
            True
            if allow_nowebui is True
            else check_forge_nowebui_support(
                forge_root=forge_root,
                launcher_path=launcher_path,
                capabilities_path=capabilities_path,
            )
        )
        if nowebui_ok:
            flags.append("--nowebui")
            nowebui_added = True
            if prev_status == "verified":
                _vram_policy_logger.debug("Флаг --nowebui добавлен для headless API-режима (кэш: verified).")
            else:
                _vram_policy_logger.info(
                    "Флаг --nowebui добавлен для headless API-режима (без инициализации Gradio UI)."
                )

    # Финальная упорядоченная дедупликация всего списка аргументов запуска
    deduped_flags: List[str] = []
    seen_flags: set[str] = set()
    for arg in flags:
        if arg and arg not in seen_flags:
            seen_flags.add(arg)
            deduped_flags.append(arg)
    flags = deduped_flags

    # Флаг мог прийти из extra_args пользователя/настроек — действует единое решение
    # (skip_torch_cuda_test=False или невалидный кэш обязаны снимать флаг).
    if not skip_cuda_val and "--skip-torch-cuda-test" in flags:
        flags = [f for f in flags if f != "--skip-torch-cuda-test"]
        skip_cuda_reason = f"{skip_cuda_reason}; снят из extra_args"
    if skip_cuda_val and "--skip-torch-cuda-test" not in flags:
        flags.append("--skip-torch-cuda-test")

    meta = {
        "total_vram_gb": total_vram_gb,
        "gpu_vendor": effective_vendor or "unknown",
        "amd_directml": is_amd_directml,
        "pin_shared_memory": pin_ok,
        "pin_reason": pin_reason,
        "startup_always_offload": force_startup_offload,
        "vae_precision": vae_precision,
        "ad_no_huggingface": ad_no_hf_effective,
        "ad_no_huggingface_setting": bool(ad_no_huggingface),
        "ad_no_huggingface_reason": ad_no_hf_reason,
        "skip_install": skip_install_val,
        "skip_install_reason": skip_install_reason,
        "missing_packages": missing_pkgs,
        "nowebui": nowebui_added or ("--nowebui" in flags),
        "skip_torch_cuda_test": skip_cuda_val,
        "skip_torch_cuda_test_reason": skip_cuda_reason,
        "cuda_test_fingerprint": cuda_test_fingerprint,
        "cuda_test_driver": cuda_test_breakdown.get("driver", ""),
        "cuda_test_environ_complete": bool(cuda_test_breakdown.get("environ_complete", False)),
    }
    return flags, meta


def build_forge_cuda_test_summary(
    startup_meta: Optional[Dict[str, Any]] = None,
    *,
    capabilities_path: Optional[Path | str] = None,
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Собирает единую структурированную сводку решения по --skip-torch-cuda-test."""
    cached: Optional[Dict[str, Any]] = None
    try:
        cached = get_forge_cuda_test_status(capabilities_path=capabilities_path)
    except Exception:
        cached = None

    cached_status = str(cached.get("status", "") or "none") if isinstance(cached, dict) else "none"
    cached_reason = str(cached.get("reason", "") or "") if isinstance(cached, dict) else ""

    if startup_meta is not None:
        skip_val = bool(startup_meta.get("skip_torch_cuda_test", False))
        reason = str(startup_meta.get("skip_torch_cuda_test_reason", "") or "")
        fp = str(startup_meta.get("cuda_test_fingerprint", "") or "")
        driver = str(startup_meta.get("cuda_test_driver", "") or "")
        environ_complete = bool(startup_meta.get("cuda_test_environ_complete", False))
    else:
        try:
            skip_val, reason, fp, breakdown = resolve_forge_cuda_test_decision(
                forge_root=forge_root,
                launcher_path=launcher_path,
                capabilities_path=capabilities_path,
            )
            driver = str((breakdown or {}).get("driver", "") or "")
            environ_complete = bool((breakdown or {}).get("environ_complete", False))
        except Exception as e:
            skip_val = False
            reason = f"Ошибка определения решения cuda_test: {e}"
            fp = ""
            driver = ""
            environ_complete = False

    if isinstance(cached, dict):
        if not driver:
            driver = str(cached.get("driver", "") or "")
        if not fp:
            fp = str(cached.get("fingerprint", "") or "")

    return {
        "skip_torch_cuda_test": skip_val,
        "skip_torch_cuda_test_reason": reason,
        "driver": driver,
        "environ_complete": environ_complete,
        "cuda_test_fingerprint": fp,
        "status": cached_status,
        "cached_reason": cached_reason,
    }


def format_forge_cuda_test_summary(cuda_summary: Dict[str, Any]) -> str:
    """Единый текстовый формат решения и причины для --skip-torch-cuda-test."""
    skip_val = bool(cuda_summary.get("skip_torch_cuda_test", False))
    reason = str(cuda_summary.get("skip_torch_cuda_test_reason", "") or "unknown")
    status = str(cuda_summary.get("status", "") or "none")
    driver = str(cuda_summary.get("driver", "") or "unknown")
    env_complete = bool(cuda_summary.get("environ_complete", False))
    fp = str(cuda_summary.get("cuda_test_fingerprint", "") or "none")
    cached_reason = str(cuda_summary.get("cached_reason", "") or "")
    parts = [
        f"skip_torch_cuda_test={skip_val}",
        f"reason={reason}",
        f"status={status}",
        f"driver={driver}",
        f"environ_complete={env_complete}",
        f"fingerprint={fp}",
    ]
    if cached_reason and cached_reason != reason:
        parts.append(f"cached_reason={cached_reason}")
    return ", ".join(parts)


def format_forge_startup_flags_summary(
    startup_meta: Dict[str, Any],
    startup_flags: Optional[List[str]] = None,
    *,
    cuda_summary: Optional[Dict[str, Any]] = None,
    capabilities_path: Optional[Path | str] = None,
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
) -> str:
    """Единая строка-сводка стартовых флагов Forge и причин их выбора для логов и отчётов."""
    vram_gb = float(startup_meta.get("total_vram_gb", 0.0) or 0.0)
    ad_no_hf_val = startup_meta.get("ad_no_huggingface", True)
    skip_inst_val = startup_meta.get("skip_install", False)
    skip_inst_reason = str(startup_meta.get("skip_install_reason", "") or "")
    pin_shared = startup_meta.get("pin_shared_memory", False)
    pin_reason = str(startup_meta.get("pin_reason", "") or "")
    startup_offload = startup_meta.get("startup_always_offload", False)
    eff_cuda_summary = (
        cuda_summary
        if cuda_summary is not None
        else build_forge_cuda_test_summary(
            startup_meta,
            capabilities_path=capabilities_path,
            forge_root=forge_root,
            launcher_path=launcher_path,
        )
    )
    cuda_text = format_forge_cuda_test_summary(eff_cuda_summary)
    parts = [
        f"VRAM={vram_gb:.1f}GB",
        *(["backend=amd_directml"] if startup_meta.get("amd_directml") else []),
        f"ad_no_huggingface={ad_no_hf_val}",
        f"skip_install={skip_inst_val} ({skip_inst_reason})",
        f"cuda_test=[{cuda_text}]",
        f"pin_shared_memory={pin_shared} ({pin_reason})",
        f"startup_offload={startup_offload}",
    ]
    if startup_flags is not None:
        parts.append(f"flags={' '.join(startup_flags) if startup_flags else '<none>'}")
    return " | ".join(parts)


def collect_forge_startup_diagnostics(
    startup_meta: Optional[Dict[str, Any]] = None,
    startup_flags: Optional[List[str]] = None,
    *,
    extra_args: Optional[List[str]] = None,
    capabilities_path: Optional[Path | str] = None,
    forge_root: Optional[Path | str] = None,
    launcher_path: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Собирает единую диагностическую сводку флагов запуска Forge для логов и баг-репортов."""
    eff_flags: Optional[List[str]] = list(startup_flags) if startup_flags is not None else None
    eff_meta: Dict[str, Any] = dict(startup_meta) if startup_meta is not None else {}
    if startup_meta is None:
        if extra_args is None:
            try:
                from config import FORGE_EXTRA_ARGS
                extra_args = list(FORGE_EXTRA_ARGS) if FORGE_EXTRA_ARGS else None
            except Exception:
                extra_args = None
        eff_flags, eff_meta = resolve_forge_startup_flags(
            extra_args=extra_args,
            forge_root=forge_root,
            launcher_path=launcher_path,
            capabilities_path=capabilities_path,
        )

    cuda_summary = build_forge_cuda_test_summary(
        eff_meta,
        capabilities_path=capabilities_path,
        forge_root=forge_root,
        launcher_path=launcher_path,
    )
    cuda_line = format_forge_cuda_test_summary(cuda_summary)
    summary_line = format_forge_startup_flags_summary(
        eff_meta,
        startup_flags=eff_flags,
        cuda_summary=cuda_summary,
        capabilities_path=capabilities_path,
        forge_root=forge_root,
        launcher_path=launcher_path,
    )
    return {
        "flags": eff_flags if eff_flags is not None else [],
        "cuda_test": cuda_summary,
        "cuda_line": cuda_line,
        "summary_line": summary_line,
        "skip_install": bool(eff_meta.get("skip_install", False)),
        "skip_install_reason": str(eff_meta.get("skip_install_reason", "") or ""),
        "nowebui": bool(eff_meta.get("nowebui", False)),
        "ad_no_huggingface": bool(eff_meta.get("ad_no_huggingface", False)),
    }


def resolve_forge_offload_policy(
    width: int = 896,
    height: int = 1152,
    architecture: str = "sd15",
    is_fp8: bool = True,
    enable_adetailer: bool = True,
    active_lora_count: int = 0,
    system_monitor: Optional[Any] = None,
    free_vram_mb: Optional[int] = None,
    enable_hr: bool = False,
    hr_scale: float = 1.0,
    hr_upscaler: str = "Latent",
    enable_hand_adetailer: bool = False,
    ad_inpaint_size: int = 512,
    vae_tiling: bool = False,
    checkpoint_size_mb: Optional[float] = None,
    forge_holds_vram: bool = False,
    total_ram_mb: Optional[float] = None,
    available_ram_mb: Optional[float] = None,
) -> Dict[str, Any]:
    """Вычисляет оптимальный режим памяти Forge по реальному пику этапа, бюджету VRAM и системной RAM.

    Режимы:
    - FAST_KEEP_VRAM (always_offload=False): все этапы помещаются в VRAM без выгрузок.
    - SMART_SWAP (always_offload=False, увеличенный inference_memory_mb): пограничный бюджет
      для SDXL FP8 с Hires+AD или чистой SDXL FP16 — частичный своп слоёв в RAM.
    - STAGE_OFFLOAD (always_offload=True): тяжелый пайплайн (SDXL FP16 + Hires/AD, либо
      ограниченная свободная VRAM) — поэтапная выгрузка моделей для исключения OOM и
      торможения по PCIe на каждом шаге сэмплинга.
    """
    total_vram_gb, os_reserve_mb = resolve_hardware_vram_budget(system_monitor)
    total_vram_mb = int(round(float(total_vram_gb) * 1024.0))
    usable_vram_mb = max(0, total_vram_mb - int(os_reserve_mb) - DEFAULT_FORGE_RESERVE_MB)

    # Опрос системной RAM для Host RAM Starvation Guard
    if total_ram_mb is None or available_ram_mb is None:
        try:
            import psutil
            vm = psutil.virtual_memory()
            vm_total = getattr(vm, "total", None)
            vm_avail = getattr(vm, "available", None)
            if total_ram_mb is None and isinstance(vm_total, (int, float)) and vm_total > 0:
                total_ram_mb = vm_total / (1024.0 * 1024.0)
            if available_ram_mb is None and isinstance(vm_avail, (int, float)) and vm_avail >= 0:
                available_ram_mb = vm_avail / (1024.0 * 1024.0)
        except Exception:
            pass
    eff_total_ram_mb = float(total_ram_mb) if isinstance(total_ram_mb, (int, float)) else 16384.0
    eff_avail_ram_mb = float(available_ram_mb) if isinstance(available_ram_mb, (int, float)) else 8192.0

    if free_vram_mb is None and not forge_holds_vram and system_monitor is not None:
        has_real_telemetry = bool(
            getattr(system_monitor, "nvml_initialized", False)
            or getattr(system_monitor, "_last_emitted_stats", None)
        )
        if has_real_telemetry:
            try:
                free_vram_mb = system_monitor.get_free_vram_mb()
            except Exception:
                free_vram_mb = None

    arch = str(architecture or "sd15").strip().lower()
    is_xl = "xl" in arch or any(m in arch for m in ("pony", "dmd", "insta", "mop"))

    # Host RAM Starvation Guard: критический дефицит ОЗУ при малом VRAM на тяжёлом SDXL
    host_ram_starved = bool(eff_total_ram_mb <= 6144 or eff_avail_ram_mb <= 2500)
    ram_vram_emergency = bool(host_ram_starved and total_vram_mb <= 6144 and is_xl)
    force_fp8_storage = bool(ram_vram_emergency and not is_fp8)
    disable_secondary_adetailer = bool(ram_vram_emergency)
    force_disable_hr = bool(ram_vram_emergency)

    eff_is_fp8 = bool(is_fp8 or force_fp8_storage)
    eff_hand_ad = bool(enable_hand_adetailer and not disable_secondary_adetailer)
    eff_scale = max(1.0, float(hr_scale or 1.0)) if (enable_hr and not force_disable_hr) else 1.0
    hr_active = bool(enable_hr and not force_disable_hr and eff_scale > 1.0)

    base_weights_mb = estimate_active_model_weights_mb(
        architecture=arch,
        is_fp8=eff_is_fp8,
        checkpoint_size_mb=checkpoint_size_mb,
    )
    lora_mb = max(0, int(active_lora_count)) * LORA_ADAPTER_WEIGHT_MB
    vae_overhead = VAE_FP32_OVERHEAD_MB if hr_active else 0
    total_weights_mb = base_weights_mb + lora_mb + vae_overhead

    # 1. Буфер базового холста (активации UNet + декодирование VAE)
    clean_w = max(64, int(width or (1024 if is_xl else 512)))
    clean_h = max(64, int(height or (1024 if is_xl else 768)))
    base_mpix = (clean_w * clean_h) / 1_000_000.0

    if is_xl:
        base_canvas_mb = int(BASE_CANVAS_FIXED_SDXL_MB + base_mpix * BASE_CANVAS_PER_MPIX_SDXL_MB)
    else:
        base_canvas_mb = int(BASE_CANVAS_FIXED_SD15_MB + base_mpix * BASE_CANVAS_PER_MPIX_SD15_MB)

    # 2. Этап Hires.fix
    if hr_active:
        hr_w = int(round(clean_w * eff_scale))
        hr_h = int(round(clean_h * eff_scale))
    else:
        hr_w, hr_h = clean_w, clean_h

    # Авто-тайлинг VAE вычисляется ДО расчета hr_stage_mb и est_peak_mb,
    # чтобы при hr_vae_tile_needed применялся реальный tiling_factor (0.65)
    hr_vae_tile_needed = (
        (is_xl and max(hr_w, hr_h) >= 1024)
        or (not is_xl and (hr_w * hr_h) > 1_300_000)
    ) if hr_active else False

    enable_vae_tiling = bool(
        vae_tiling
        or hr_vae_tile_needed
        or total_vram_mb <= 6144
    )

    if hr_active:
        hr_mpix = (hr_w * hr_h) / 1_000_000.0
        upscaler_mb = 0 if "latent" in str(hr_upscaler or "Latent").lower() else 220
        tiling_factor = VAE_TILING_FACTOR if enable_vae_tiling else 1.0
        per_mpix = HIRES_PER_MPIX_SDXL_MB if is_xl else HIRES_PER_MPIX_SD15_MB
        hr_stage_mb = base_canvas_mb + upscaler_mb + int(hr_mpix * per_mpix * tiling_factor)
    else:
        hr_stage_mb = base_canvas_mb

    # 3. Этап ADetailer (YOLO детекторы + буфер инпейнта)
    if enable_adetailer:
        inpaint_sz = max(512, int(ad_inpaint_size or 512))
        yolo_mb = 80 + (80 if eff_hand_ad else 0)
        if is_xl:
            inpaint_buf_mb = 1550 if inpaint_sz >= 768 else 1250
        else:
            inpaint_buf_mb = 650 if inpaint_sz >= 768 else 450
        ad_stage_mb = yolo_mb + inpaint_buf_mb
    else:
        ad_stage_mb = 0

    stage_overhead_mb = max(hr_stage_mb, ad_stage_mb)
    est_peak_mb = total_weights_mb + stage_overhead_mb

    # Защита от заниженного free_vram_mb, если модель Forge уже в VRAM
    if not forge_holds_vram and free_vram_mb is not None and free_vram_mb > 0:
        effective_usable_mb = min(usable_vram_mb, int(free_vram_mb))
    else:
        effective_usable_mb = usable_vram_mb

    safe_budget_mb = max(0, effective_usable_mb - DEFAULT_SAFETY_MARGIN_MB)
    stage_offload_required_mb = (
        int(total_weights_mb * 0.55) + DEFAULT_FORGE_RESERVE_MB + DEFAULT_SAFETY_MARGIN_MB
    )

    # Классификация режима
    is_heavy_xl_fp16 = bool(is_xl and not eff_is_fp8 and (hr_active or enable_adetailer))
    vram_too_tight_for_weights = effective_usable_mb < (total_weights_mb + 512)

    if vram_too_tight_for_weights:
        mode = "STAGE_OFFLOAD"
        always_offload = True
        inference_memory_mb = 1024
        can_run = effective_usable_mb >= stage_offload_required_mb
    elif est_peak_mb <= safe_budget_mb:
        mode = "FAST_KEEP_VRAM"
        always_offload = False
        # Для SDXL на крупных холстах (>= 1024x1024) или с Hires.fix при активном ADetailer
        # включаем tiled VAE и снижаем inference_memory_mb до 512 МБ, чтобы Forge не выкидывал
        # UNet/CLIP из VRAM на пике декодирования VAE перед шагом ADetailer (Reuse 1 loaded models).
        # Стандартный 896x1152 (1,032,192 px < 1024x1024) на 8 ГБ в FAST_KEEP_VRAM декодируется без тайлинга быстрее.
        if is_xl and enable_adetailer and ((clean_w * clean_h >= 1024 * 1024) or hr_active):
            enable_vae_tiling = True
            inference_memory_mb = 512
        else:
            inference_memory_mb = 768 if (is_xl or hr_active or enable_adetailer) else 640
        can_run = True
    elif is_heavy_xl_fp16 or est_peak_mb > (effective_usable_mb + 1200):
        # Для SDXL FP16 с HR/AD не раздуваем inference_memory при always_offload=False
        # (иначе базовые шаги тормозят от PCIe-свопа), а сразу включаем STAGE_OFFLOAD
        mode = "STAGE_OFFLOAD"
        always_offload = True
        inference_memory_mb = 1280 if (is_xl and hr_active) else 1024
        can_run = effective_usable_mb >= stage_offload_required_mb
    else:
        mode = "SMART_SWAP"
        always_offload = False
        inference_memory_mb = 1536 if (is_xl and (hr_active or enable_adetailer)) else 1152
        can_run = True

    # Безусловное включение VAE Tiling при STAGE_OFFLOAD, малом VRAM (<= 6 ГБ) или крупном Hires
    if (
        mode == "STAGE_OFFLOAD"
        or always_offload
        or vram_too_tight_for_weights
        or total_vram_mb <= 6144
        or hr_vae_tile_needed
    ):
        enable_vae_tiling = True

    ad_label = (
        "Face+Hands" if (enable_adetailer and eff_hand_ad)
        else ("Face" if enable_adetailer else "OFF")
    )

    return {
        "mode": mode,
        "can_run": can_run,
        "always_offload": always_offload,
        "inference_memory_mb": inference_memory_mb,
        "enable_vae_tiling": enable_vae_tiling,
        "host_ram_starved": host_ram_starved,
        "force_fp8_storage": force_fp8_storage,
        "disable_secondary_adetailer": disable_secondary_adetailer,
        "force_disable_hr": force_disable_hr,
        "effective_vram_mb": effective_usable_mb,
        "usable_vram_mb": usable_vram_mb,
        "safe_budget_mb": safe_budget_mb,
        "est_peak_mb": est_peak_mb,
        "model_mb": total_weights_mb,
        "canvas_w": hr_w if hr_active else clean_w,
        "canvas_h": hr_h if hr_active else clean_h,
        "enable_hr": hr_active,
        "ad_label": ad_label,
        "full_keep_required_mb": est_peak_mb,
        "stage_offload_required_mb": stage_offload_required_mb,
    }


def format_vram_planner_log(policy: Dict[str, Any]) -> str:
    """Форматирует единую строку телеметрии [VRAM-Planner] для логов ArtDirector и ForgeClient."""
    mode = policy.get("mode", "DEFAULT")
    est_peak = int(policy.get("est_peak_mb", 0))
    usable = int(policy.get("effective_vram_mb", policy.get("usable_vram_mb", 0)))
    model_mb = int(policy.get("model_mb", 0))
    cw = int(policy.get("canvas_w", 0))
    ch = int(policy.get("canvas_h", 0))
    hr_on = bool(policy.get("enable_hr", False))
    ad_label = policy.get("ad_label", "OFF")
    always_off = bool(policy.get("always_offload", False))
    inf_mem = int(policy.get("inference_memory_mb", 1024))
    vae_tile = bool(policy.get("enable_vae_tiling", False))
    tile_str = ", VAETile=True" if vae_tile else ""

    return (
        f"[VRAM-Planner] Mode={mode} | Est.Peak={est_peak}MB / Usable={usable}MB "
        f"(Model={model_mb}MB, Canvas={cw}x{ch}, HR={hr_on}, AD={ad_label}{tile_str}) "
        f"-> always_offload={always_off}, inf_mem={inf_mem}MB."
    )

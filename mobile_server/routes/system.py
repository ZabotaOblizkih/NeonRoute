"""
System routes for status checks, telemetry, and mode management.
"""

import asyncio
import logging
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException

from mobile_server.schemas import (
    SystemStatusResponse,
    ServiceStatus,
    HardwareTelemetry,
    SetModeRequest,
    SetModeResponse,
    LLMModelsResponse,
    SetLLMModelRequest,
    SetLLMModelResponse,
)
from mobile_server.dependencies import (
    get_health_checker,
    get_system_monitor,
    get_mode_coordinator,
    get_vram_arbiter,
    get_lm_studio_client,
    get_task_queue_worker,
    HealthChecker,
    SystemMonitor,
    HeadlessModeCoordinator,
)
from services.lm_studio import LMStudioClient
from services.mode_coordinator import AppMode
from services.task_queue import InferenceTask, PRIORITY_NORMAL, TaskQueueWorker
from services.vram_arbiter import VRAMArbiter
from utils.config_manager import ConfigManager

logger = logging.getLogger("NeonRoute.MobileServer.System")
router = APIRouter()


@router.get("/health")
async def system_health():
    """Быстрый L7-хэндшейк проверки жизнеспособности сервиса."""
    return {"status": "ok", "service": "NeonRoute Mobile Gateway"}


@router.get("/status", response_model=SystemStatusResponse)
async def get_system_status(
    health_checker: HealthChecker = Depends(get_health_checker),
    system_monitor: SystemMonitor = Depends(get_system_monitor),
    coordinator: HeadlessModeCoordinator = Depends(get_mode_coordinator),
) -> SystemStatusResponse:
    """
    Returns the real-time health status of local services (LM Studio, Forge, TTS)
    and hardware telemetry (VRAM, RAM, GPU info).
    """
    health = await asyncio.to_thread(health_checker.get_health_snapshot)
    stats = await asyncio.to_thread(system_monitor.get_hardware_snapshot)

    ram_used_mb = float(stats.get("ram_used_mb") or float(stats.get("ram_used_gb", 0.0)) * 1024)
    ram_total_mb = float(stats.get("ram_total_mb") or float(stats.get("ram_total_gb", 16.0)) * 1024)
    ram_percent = float(stats.get("ram_percent", 0.0))

    tts_online = False
    tts_label = "Silero TTS v5 + GigaAM (CPU)"
    try:
        from mobile_server.routes.voice import get_mobile_tts_service, get_mobile_asr_engine
        tts_ok, _ = await asyncio.to_thread(get_mobile_tts_service().check_health)
        asr_ok, _ = await asyncio.to_thread(get_mobile_asr_engine().check_health)
        tts_online = bool(tts_ok or asr_ok)
    except Exception:
        tts_online = False

    services = [
        ServiceStatus(port=1234, is_online=bool(health.get("lm_ok")), name="LM Studio (LLM)"),
        ServiceStatus(port=7860, is_online=bool(health.get("forge_ok")), name="SD Forge"),
        ServiceStatus(port=0, is_online=tts_online, name=tts_label),
    ]

    telemetry = HardwareTelemetry(
        gpu_name=str(stats.get("gpu_name") or "NVIDIA GPU"),
        vram_used_mb=float(stats.get("vram_used_mb", 0.0)),
        vram_total_mb=float(stats.get("vram_total_mb", 8192.0)),
        vram_percent=float(stats.get("vram_percent", 0.0)),
        ram_used_mb=round(ram_used_mb, 1),
        ram_total_mb=round(ram_total_mb, 1),
        ram_percent=ram_percent,
    )

    return SystemStatusResponse(
        services=services,
        telemetry=telemetry,
        active_mode=coordinator.current_mode.value,
    )


@router.post("/mode", response_model=SetModeResponse)
async def set_active_mode(
    req: SetModeRequest,
    coordinator: HeadlessModeCoordinator = Depends(get_mode_coordinator),
) -> SetModeResponse:
    """
    Switches active operating mode (assistant, roleplay, engineer)
    via ModeCoordinator without GUI side effects.
    """
    mode_str = req.mode.strip().lower()
    valid_modes = {"assistant": AppMode.ASSISTANT, "roleplay": AppMode.ROLEPLAY, "engineer": AppMode.ENGINEER}

    if mode_str not in valid_modes:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid mode '{req.mode}'. Allowed modes: {list(valid_modes.keys())}",
        )

    target_mode = valid_modes[mode_str]
    await asyncio.to_thread(coordinator.transition_to, target_mode)
    logger.info(f"[MobileSystem] Mode switched -> {coordinator.current_mode.value}")

    return SetModeResponse(
        success=True,
        active_mode=coordinator.current_mode.value,
        message=f"Active mode switched to {coordinator.current_mode.value}",
    )


@router.post("/unload-vram")
async def unload_vram(
    arbiter: VRAMArbiter = Depends(get_vram_arbiter),
):
    """
    Purges GPU memory by unloading LM Studio active models and Forge checkpoints via VRAMArbiter.
    """
    details = await asyncio.to_thread(arbiter.release_all)
    return {
        "success": True,
        "message": "Память VRAM успешно очищена",
        "details": details,
    }


_MODE_MODEL_KEY = {
    "assistant": "assistant_model_name",
    "roleplay": "rp_model_name",
    "engineer": "engineer_model_name",
}


def _resolve_mode_str(mode: Optional[str], coordinator: HeadlessModeCoordinator) -> str:
    raw = (mode or coordinator.current_mode.value or "assistant").strip().lower()
    if raw == "engineering":
        return "engineer"
    return raw if raw in _MODE_MODEL_KEY else "assistant"


@router.get("/llm-models", response_model=LLMModelsResponse)
async def get_llm_models(
    mode: Optional[str] = None,
    lm_client: LMStudioClient = Depends(get_lm_studio_client),
    coordinator: HeadlessModeCoordinator = Depends(get_mode_coordinator),
) -> LLMModelsResponse:
    """
    Returns available LLM models from LMStudioClient and the active model from ConfigManager.
    """
    eff_mode = _resolve_mode_str(mode, coordinator)

    def _fetch():
        cfg = ConfigManager.load_config() or {}
        raw_models = lm_client.get_models() or []
        loaded_id = getattr(lm_client, "_last_loaded_model_id", None)
        loaded_str = str(loaded_id).strip() if isinstance(loaded_id, str) and loaded_id.strip() else None

        mode_key = _MODE_MODEL_KEY[eff_mode]
        active_cfg = str(cfg.get(mode_key) or cfg.get("active_model") or "").strip() or loaded_str

        models: List[str] = []
        for cand in [*raw_models, active_cfg, loaded_str]:
            if isinstance(cand, str) and cand.strip() and cand.strip() not in models:
                models.append(cand.strip())
        return models, active_cfg, loaded_str

    models, active_cfg, loaded_str = await asyncio.to_thread(_fetch)
    return LLMModelsResponse(
        models=models,
        active_model=active_cfg,
        loaded_model=loaded_str,
        mode=eff_mode,
    )


@router.post("/llm-model", response_model=SetLLMModelResponse)
async def set_llm_model(
    req: SetLLMModelRequest,
    lm_client: LMStudioClient = Depends(get_lm_studio_client),
    task_queue: TaskQueueWorker = Depends(get_task_queue_worker),
    coordinator: HeadlessModeCoordinator = Depends(get_mode_coordinator),
) -> SetLLMModelResponse:
    """
    Persists active LLM model in ConfigManager and optionally enqueues model load via TaskQueueWorker.
    """
    model_id = (req.model_id or "").strip()
    if not model_id:
        raise HTTPException(status_code=400, detail="model_id must not be empty")

    eff_mode = _resolve_mode_str(req.mode, coordinator)
    if req.load_now and getattr(task_queue, "current_task", None) is not None:
        raise HTTPException(
            status_code=409,
            detail="Очередь инференса занята; дождитесь завершения текущей задачи.",
        )

    def _persist_and_maybe_load():
        mode_key = _MODE_MODEL_KEY[eff_mode]
        ConfigManager.update_setting(mode_key, model_id)
        ConfigManager.update_setting("active_model", model_id)
        if req.load_now:
            task_queue.enqueue(
                InferenceTask(
                    name=f"LoadLLM_{model_id}",
                    task_type="llm",
                    func=lm_client.ensure_model_loaded,
                    kwargs={
                        "preferred_model": model_id,
                        "is_engineer": (eff_mode == "engineer"),
                        "is_roleplay": (eff_mode == "roleplay"),
                    },
                    priority=PRIORITY_NORMAL,
                    metadata={"source": "mobile", "mode": eff_mode},
                )
            )

    await asyncio.to_thread(_persist_and_maybe_load)
    logger.info(f"[MobileSystem] LLM model set -> {model_id!r} (mode={eff_mode}, load_now={req.load_now})")
    return SetLLMModelResponse(
        success=True,
        active_model=model_id,
        mode=eff_mode,
        message=f"Активная LLM-модель установлена: {model_id}",
    )

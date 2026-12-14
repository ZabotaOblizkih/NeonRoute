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
    CloudApiSyncPayload,
    CloudImageApiSyncPayload,
    CloudSyncResponse,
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
from utils.config_manager import (
    CLOUD_IMAGE_PROVIDER_METADATA,
    CLOUD_PROVIDER_METADATA,
    ConfigManager,
    extract_cloudflare_account_id,
    get_cloud_image_key_for_preset,
    get_cloud_key_for_preset,
    make_cloud_model_ref,
)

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


def _build_compact_memory_summary(max_facts: int = 30) -> str:
    """Формирует компактную выжимку знаний о пользователе из MemoryDB (досье + до 30 фактов)."""
    from services.memory_db import memory_db

    summary_text = ""
    try:
        summary_text = (memory_db.get_editable_knowledge_summary() or "").strip()
    except Exception as exc:
        logger.debug(f"[MobileSystem] Failed to read editable knowledge summary: {exc}")

    facts: List[dict] = []
    try:
        facts = memory_db.get_all_facts() or []
    except Exception as exc:
        logger.debug(f"[MobileSystem] Failed to read user facts: {exc}")

    recent_facts = [
        str(f.get("fact") or "").strip()
        for f in facts[-max_facts:]
        if isinstance(f, dict) and str(f.get("fact") or "").strip()
    ]
    if not recent_facts:
        return summary_text

    existing_low = summary_text.lower()
    extra_lines = [f"- {ft}" for ft in recent_facts if ft.lower() not in existing_low]
    if not extra_lines:
        return summary_text
    if summary_text:
        return f"{summary_text}\n\nАктуальные факты:\n" + "\n".join(extra_lines)
    return "Актуальные факты о пользователе:\n" + "\n".join(extra_lines)


@router.get("/cloud-sync", response_model=CloudSyncResponse)
async def get_cloud_sync() -> CloudSyncResponse:
    """
    Возвращает расшифрованную облачную конфигурацию (LLM + Image API) и выжимку памяти
    из MemoryDB для синхронизации мобильного клиента.
    """
    def _build_sync() -> CloudSyncResponse:
        cfg = ConfigManager.load_config() or {}
        raw_cloud = cfg.get("cloud_api") if isinstance(cfg.get("cloud_api"), dict) else {}
        cloud_preset = str(raw_cloud.get("preset") or "openrouter").strip().lower() or "openrouter"
        cloud_presets_to_check = set(CLOUD_PROVIDER_METADATA.keys()) | set(
            (raw_cloud.get("api_keys_by_preset") or {}).keys()
            if isinstance(raw_cloud.get("api_keys_by_preset"), dict)
            else ()
        ) | {cloud_preset}
        decrypted_llm_keys: dict = {}
        for pid in sorted(p for p in cloud_presets_to_check if p):
            k = get_cloud_key_for_preset(raw_cloud, pid)
            if k:
                decrypted_llm_keys[pid] = k

        cloud_mid = str(raw_cloud.get("model_id") or "").strip()
        cloud_active = str(raw_cloud.get("active_model") or "").strip()
        if not cloud_active and cloud_mid:
            cloud_active = make_cloud_model_ref(cloud_preset, cloud_mid)

        try:
            ctx_len = max(4096, int(raw_cloud.get("context_length") or 65536))
        except (ValueError, TypeError):
            ctx_len = 65536

        cloud_api_payload = CloudApiSyncPayload(
            enabled=bool(raw_cloud.get("enabled", False)),
            preset=cloud_preset,
            base_url=str(raw_cloud.get("base_url") or CLOUD_PROVIDER_METADATA.get(cloud_preset, {}).get("base_url") or "").strip(),
            model_id=cloud_mid,
            active_model=cloud_active,
            model_display_name=str(raw_cloud.get("model_display_name") or "").strip(),
            api_keys_by_preset=decrypted_llm_keys,
            saved_models=list(raw_cloud.get("saved_models") or []),
            context_length=ctx_len,
        )

        raw_img = cfg.get("cloud_image_api") if isinstance(cfg.get("cloud_image_api"), dict) else {}
        img_preset = str(raw_img.get("preset") or "cloudflare").strip().lower() or "cloudflare"
        img_meta = CLOUD_IMAGE_PROVIDER_METADATA.get(img_preset, {})
        img_protocol = str(raw_img.get("protocol") or img_meta.get("protocol") or "cloudflare_workers_ai").strip().lower()
        img_base_url = str(raw_img.get("base_url") or img_meta.get("base_url") or "").strip()
        img_presets_to_check = set(CLOUD_IMAGE_PROVIDER_METADATA.keys()) | set(
            (raw_img.get("api_keys_by_preset") or {}).keys()
            if isinstance(raw_img.get("api_keys_by_preset"), dict)
            else ()
        ) | {img_preset}
        decrypted_img_keys: dict = {}
        for pid in sorted(p for p in img_presets_to_check if p):
            k = get_cloud_image_key_for_preset(raw_img, pid)
            if k:
                decrypted_img_keys[pid] = k

        cf_account_id = extract_cloudflare_account_id(img_base_url) or ""
        cloud_image_payload = CloudImageApiSyncPayload(
            enabled=bool(raw_img.get("enabled", False)),
            preset=img_preset,
            protocol=img_protocol,
            base_url=img_base_url,
            account_id=cf_account_id,
            api_keys_by_preset=decrypted_img_keys,
            model_id=str(raw_img.get("model_id") or "@cf/black-forest-labs/flux-1-schnell").strip(),
            model_display_name=str(raw_img.get("model_display_name") or "").strip(),
            default_aspect_ratio=str(raw_img.get("default_aspect_ratio") or "auto").strip().lower() or "auto",
            saved_models=list(raw_img.get("saved_models") or []),
        )

        memory_summary = _build_compact_memory_summary(max_facts=30)
        return CloudSyncResponse(
            cloud_api=cloud_api_payload,
            cloud_image_api=cloud_image_payload,
            memory_summary=memory_summary,
        )

    return await asyncio.to_thread(_build_sync)

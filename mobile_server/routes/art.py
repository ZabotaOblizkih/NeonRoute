"""
Full-featured Forge Stable Diffusion and Art Director routes for NeonRoute Mobile.
Enforces 8 GB VRAM mutual exclusion via TaskQueueWorker and VRAMArbiter.
"""

import re
import asyncio
import logging
import uuid
from pathlib import Path
from datetime import datetime
from typing import List, Optional, Dict, Any

from fastapi import APIRouter, Depends

from config import OUTPUTS_DIR
from services.art_director_config import load_art_director_models
from services.art_director.director import ArtDirector
from services.art_director.contracts import VisualIntent, TargetSubject
from services.art_director.prompting import extract_negations_from_prompt
from services.forge_client import ForgeClient
from services.lm_studio import LMStudioClient
from services.mode_coordinator import AppMode
from services.model_router import normalize_model_choice
from services.regex_filter import TextRegexFilter
from services.roleplay_flow_controller import (
    collect_scene_background_context,
    run_scene_art_pipeline,
    run_scene_background_pipeline,
)
from services.rp_cast_manager import RPCastManager
from services.session_manager import SessionManager
from services.task_queue import InferenceTask, PRIORITY_NORMAL, TaskQueueWorker
from services.tavern_parser import CharacterCard
from services.vram_arbiter import VRAMArbiter
from services.voice_session_coordinator import VoiceSessionCoordinator

from mobile_server.schemas import (
    ArtModelItem,
    ArtModelsResponse,
    SelectArtModelRequest,
    GenerateArtRequest,
    GenerateArtResponse,
    ArtProgressResponse,
    ArtTaskStatusResponse,
    GenerationParamsPayload,
    DirectArtCommandRequest,
    ArtGalleryItem,
    ArtGalleryResponse,
    SceneBackgroundResponse,
)
from mobile_server.dependencies import (
    get_forge_client,
    get_art_director,
    get_lm_studio_client,
    get_task_queue_worker,
    get_vram_arbiter,
)
from mobile_server.services.art_service import (
    attach_art_to_session_message,
    build_media_image_url,
    enqueue_forge_generation_async,
    get_art_task,
    get_session_forge_model,
    register_art_task,
    save_art_message_to_session,
    set_session_forge_model,
    update_art_task,
)
from mobile_server.services.chat_service import publish_session_event

logger = logging.getLogger("NeonRoute.MobileServer.Art")
router = APIRouter()


@router.get("/models", response_model=ArtModelsResponse)
async def get_forge_models(
    session_id: Optional[str] = None,
) -> ArtModelsResponse:
    """
    Returns list of registered Forge models including 'auto' Art Director option
    and style triggers from art_director_models.json.
    """
    raw_models = await asyncio.to_thread(load_art_director_models)
    active_id = await asyncio.to_thread(get_session_forge_model, session_id)

    items: List[ArtModelItem] = [
        ArtModelItem(
            id="auto",
            name="✨ Арт-директор (Авто)",
            is_default=True,
            triggers=["авто", "арт-директор", "нейро-стиль"],
            description="Нейросеть сама подбирает чекпоинт, стиль и геометрию под сцену",
            checkpoint="auto",
            is_active=(active_id == "auto"),
        )
    ]

    for m in raw_models:
        mid = str(m.get("id") or m.get("name") or "")
        if not mid or mid == "auto":
            continue

        triggers_list = m.get("triggers") or m.get("styles") or []
        if isinstance(triggers_list, str):
            triggers_list = [t.strip() for t in triggers_list.split(",") if t.strip()]

        items.append(
            ArtModelItem(
                id=mid,
                name=m.get("name") or mid,
                is_default=bool(m.get("is_default", False)),
                triggers=triggers_list,
                description=m.get("description") or m.get("routing_description") or "",
                checkpoint=m.get("checkpoint"),
                is_active=(mid == active_id),
            )
        )

    return ArtModelsResponse(
        models=items,
        active_model_id=active_id,
        active_model=active_id,
    )


@router.post("/active-model")
async def set_active_forge_model(req: SelectArtModelRequest):
    """
    Persists the selected Forge model for a session or globally.
    """
    model_id = await asyncio.to_thread(set_session_forge_model, req.model_id, req.session_id)
    return {
        "success": True,
        "active_model_id": model_id,
        "active_model": model_id,
    }


@router.post("/generate", response_model=GenerateArtResponse)
async def generate_scene_art(
    req: GenerateArtRequest,
    forge: ForgeClient = Depends(get_forge_client),
    art_director: ArtDirector = Depends(get_art_director),
    lm_client: LMStudioClient = Depends(get_lm_studio_client),
    task_queue: TaskQueueWorker = Depends(get_task_queue_worker),
    _arbiter: VRAMArbiter = Depends(get_vram_arbiter),
) -> GenerateArtResponse:
    """
    Unified ArtDirector generation pipeline running sequentially via TaskQueueWorker & VRAMArbiter.
    Delegates scene-art orchestration to SSOT run_scene_art_pipeline().
    """
    is_ready = await asyncio.to_thread(forge.is_server_ready, timeout=0.8)
    if not is_ready:
        return GenerateArtResponse(
            success=False,
            error="SD Forge offline (порт 7860 недоступен). Убедитесь, что Forge запущен.",
        )

    session_data = await asyncio.to_thread(SessionManager.load_session, req.session_id) or {}
    mode = AppMode.from_session(session_data).value
    char_data = session_data.get("character_data")
    character_card = CharacterCard.from_dict(char_data) if char_data else None
    active_char_name = getattr(character_card, "name", None) if character_card else None

    chosen_model = req.model_id or get_session_forge_model(req.session_id, session_data)
    pref_style = normalize_model_choice(chosen_model)

    explicit_raw = req.prompt or req.prompt_override or req.text or ""
    extracted_tag, _ = TextRegexFilter.extract_image_prompt(
        explicit_raw,
        strip_thoughts=True,
        allow_markdown_fallback=True,
    )
    raw_text = extracted_tag if extracted_tag else explicit_raw

    intent: Optional[VisualIntent] = None
    scene_text = raw_text

    target_msg: Optional[Dict[str, Any]] = None
    if req.message_id:
        for m in reversed(session_data.get("messages", [])):
            if isinstance(m, dict) and m.get("id") == req.message_id:
                target_msg = m
                break

    if target_msg is not None:
        vi_dict = target_msg.get("visual_intent")
        if isinstance(vi_dict, dict) and vi_dict.get("prompt"):
            intent = VisualIntent.from_dict(vi_dict)
        elif target_msg.get("image_prompt") and not raw_text.strip():
            raw_text = str(target_msg["image_prompt"])
            extracted_tag = raw_text
        elif target_msg.get("content") and not scene_text.strip():
            scene_text = str(target_msg["content"])

    if mode == "roleplay":
        if intent is None and not raw_text.strip():
            for m in reversed(session_data.get("messages", [])):
                if m.get("role") == "assistant":
                    vi_dict = m.get("visual_intent")
                    if isinstance(vi_dict, dict) and vi_dict.get("prompt"):
                        intent = VisualIntent.from_dict(vi_dict)
                        break
                    if m.get("image_prompt"):
                        raw_text = str(m["image_prompt"])
                        extracted_tag = raw_text
                        break
                    if m.get("content"):
                        scene_text = str(m["content"])
                        break

        # Build direct VisualIntent only if an explicit English/tag prompt was provided (no Cyrillic scene text)
        if intent is None and raw_text.strip() and (extracted_tag or not re.search(r"[а-яА-ЯёЁ]", raw_text)):
            pos_clean, neg_extracted = extract_negations_from_prompt(raw_text)
            user_neg_parts = [p.strip() for p in (req.negative_prompt,) if p and p.strip()]
            if neg_extracted:
                user_neg_parts.extend(neg_extracted)
            intent = VisualIntent(
                prompt=pos_clean,
                target_subject=TargetSubject.COMPANION if character_card else TargetSubject.SCENE_OBJECT,
                raw_user_query=raw_text,
                user_neg=", ".join(user_neg_parts),
                aspect_ratio=req.aspect_ratio or "portrait",
                session_id=req.session_id,
                mode=mode,
                suggested_model=pref_style,
                character_card=character_card,
            )
    else:
        if not raw_text.strip():
            for m in reversed(session_data.get("messages", [])):
                if m.get("role") == "assistant" and m.get("content"):
                    c = re.sub(r"<[^>]+>", "", m["content"]).strip()
                    raw_text = " ".join(c.split()[:45])
                    break
            if not raw_text.strip():
                raw_text = "beautiful cyberpunk portrait, highly detailed, dramatic lighting"

        pos_clean, neg_extracted = extract_negations_from_prompt(raw_text)
        user_neg_parts = [p.strip() for p in (req.negative_prompt,) if p and p.strip()]
        if neg_extracted:
            user_neg_parts.extend(neg_extracted)
        intent = VisualIntent(
            prompt=pos_clean,
            target_subject=TargetSubject.SCENE_OBJECT,
            raw_user_query=raw_text,
            user_neg=", ".join(user_neg_parts),
            aspect_ratio=req.aspect_ratio or "portrait",
            session_id=req.session_id,
            mode=mode,
            suggested_model=pref_style,
            character_card=character_card,
        )

    loop = asyncio.get_running_loop()
    fut: Optional[asyncio.Future] = None if req.async_mode else loop.create_future()
    task_id = (req.request_id or "").strip() or str(uuid.uuid4())
    register_art_task(task_id, req.session_id, req.request_id)

    def _resolve_fut_result(val: Any) -> None:
        if fut is not None and not fut.done() and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(fut.set_result, val)
            except RuntimeError:
                pass

    def _resolve_fut_exc(exc: Exception) -> None:
        if fut is not None and not fut.done() and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(fut.set_exception, exc)
            except RuntimeError:
                pass

    def _run_unified_scene_art():
        update_art_task(task_id, status="running")
        try:
            res = run_scene_art_pipeline(
                forge_client=forge,
                art_director=art_director,
                session_id=req.session_id,
                mode=mode,
                visual_intent=intent,
                scene_text=scene_text,
                preferred_style=pref_style,
                lm_client=lm_client,
                character_card=character_card,
                character_name=active_char_name,
                override_params=req.override_params,
                output_dir=SessionManager.get_session_images_dir(req.session_id),
                unload_after=True,
                prompt_label=getattr(intent, "prompt", None) or scene_text,
            )
            if not isinstance(res, dict) or res.get("error") or not res.get("image_path"):
                err_msg = (res.get("error") if isinstance(res, dict) else None) or "Не удалось сформировать изображение сцены"
                update_art_task(task_id, status="failed", error=err_msg)
                publish_session_event(
                    req.session_id,
                    "art_failed",
                    {
                        "session_id": req.session_id,
                        "task_id": task_id,
                        "request_id": req.request_id,
                        "error": err_msg,
                    },
                )
                _resolve_fut_result({"error": err_msg})
                return

            image_path = res["image_path"]
            forge_kwargs = res["forge_kwargs"]
            plan = res["plan"]
            gen_params = GenerationParamsPayload.from_plan(
                plan, forge_kwargs, image_path, fallback_model=chosen_model
            )
            gen_params_dict = gen_params.model_dump()
            if req.message_id:
                image_url = attach_art_to_session_message(
                    session_id=req.session_id,
                    image_path=Path(image_path),
                    target_msg_id=req.message_id,
                    gen_params_dict=gen_params_dict,
                    last_meta=res.get("last_meta"),
                    fallback_label="Сгенерирована сцена",
                )
            else:
                image_url = save_art_message_to_session(
                    req.session_id,
                    image_path,
                    "Сгенерирована сцена",
                    gen_params_dict,
                    f"[Сгенерирована сцена: {gen_params.prompt[:80]}]",
                )
            update_art_task(
                task_id,
                status="completed",
                image_url=image_url,
                image_path=str(image_path),
                generation_params=gen_params_dict,
            )
            publish_session_event(
                req.session_id,
                "art_completed",
                {
                    "session_id": req.session_id,
                    "message_id": req.message_id,
                    "task_id": task_id,
                    "request_id": req.request_id,
                    "image_url": image_url,
                    "image_path": str(image_path),
                    "generation_params": gen_params_dict,
                },
            )
            _resolve_fut_result({
                "image_url": image_url,
                "image_path": str(image_path),
                "generation_params": gen_params,
            })
        except Exception as exc:
            err_msg = str(exc)
            update_art_task(task_id, status="failed", error=err_msg)
            publish_session_event(
                req.session_id,
                "art_failed",
                {
                    "session_id": req.session_id,
                    "task_id": task_id,
                    "request_id": req.request_id,
                    "error": err_msg,
                },
            )
            _resolve_fut_exc(exc)

    is_rp_scene = mode == "roleplay" and intent is None
    task_queue.enqueue(
        InferenceTask(
            name=f"{'SceneArt' if is_rp_scene else 'ArtGen'}_{req.session_id}",
            task_type="scene_art" if is_rp_scene else "image",
            func=_run_unified_scene_art,
            abort_fn=getattr(forge, "interrupt", None),
            priority=PRIORITY_NORMAL,
            metadata={
                "session_id": req.session_id,
                "is_scene_art": is_rp_scene,
                "task_id": task_id,
                "request_id": req.request_id,
            },
        )
    )

    logger.info(
        f"[MobileArt] /generate session={req.session_id} mode={mode} "
        f"model={chosen_model or 'auto'} ar={req.aspect_ratio or 'portrait'} "
        f"rp_ephemeral={is_rp_scene} async_mode={req.async_mode} task_id={task_id}"
    )

    if req.async_mode:
        return GenerateArtResponse(
            success=True,
            task_id=task_id,
            request_id=req.request_id,
            status="queued",
        )

    try:
        assert fut is not None
        gen_res = await fut
    except Exception as exc:
        logger.error(f"[ArtRoute] Generation failed: {exc}", exc_info=True)
        return GenerateArtResponse(
            success=False,
            error=f"Ошибка генерации изображения: {exc}",
            task_id=task_id,
            request_id=req.request_id,
            status="failed",
        )

    if gen_res.get("error") or not gen_res.get("image_path"):
        return GenerateArtResponse(
            success=False,
            error=gen_res.get("error") or "Не удалось сформировать изображение сцены",
            task_id=task_id,
            request_id=req.request_id,
            status="failed",
        )

    return GenerateArtResponse(
        success=True,
        image_url=gen_res["image_url"],
        image_path=gen_res["image_path"],
        generation_params=gen_res["generation_params"],
        task_id=task_id,
        request_id=req.request_id,
        status="completed",
    )


@router.get("/status/{task_id}", response_model=ArtTaskStatusResponse)
async def get_art_task_status(task_id: str) -> ArtTaskStatusResponse:
    """Returns status and result for an async /api/art/generate task_id."""
    rec = get_art_task(task_id)
    if rec is None:
        return ArtTaskStatusResponse(task_id=task_id, status="unknown")
    return ArtTaskStatusResponse(**rec)


@router.post("/direct-command", response_model=GenerateArtResponse)
async def direct_art_command(
    req: DirectArtCommandRequest,
    forge: ForgeClient = Depends(get_forge_client),
    art_director: ArtDirector = Depends(get_art_director),
    task_queue: TaskQueueWorker = Depends(get_task_queue_worker),
) -> GenerateArtResponse:
    """
    Executes manual CLI command (!art / !арт / !img) via ArtDirector.build_direct_plan
    and TaskQueueWorker bypassing LLM inference.
    """
    cmd = req.command.strip()
    plan = await asyncio.to_thread(art_director.build_direct_plan, raw_prompt=cmd)
    try:
        logger.info(f"[MobileArt] /direct-command session={req.session_id} cmd={cmd[:60]!r}")
        gen_res = await enqueue_forge_generation_async(
            task_queue=task_queue,
            forge=forge,
            art_director=art_director,
            task_name=f"DirectArt_{req.session_id}",
            task_type="image",
            session_id=req.session_id,
            plan=plan,
            prompt_label=cmd,
        )
        img_path = gen_res["image_path"]
        forge_kwargs = gen_res["forge_kwargs"]
    except Exception as exc:
        return GenerateArtResponse(success=False, error=str(exc))

    gen_params = GenerationParamsPayload.from_plan(
        plan,
        forge_kwargs,
        img_path,
        fallback_model="Direct",
        fallback_prompt=plan.positive_prompt,
        fallback_neg=plan.negative_prompt,
    )
    image_url = await asyncio.to_thread(
        save_art_message_to_session,
        req.session_id,
        img_path,
        f"Прямой рендер: {cmd}",
        gen_params.model_dump(),
    )

    return GenerateArtResponse(
        success=True,
        image_url=image_url,
        image_path=str(img_path),
        generation_params=gen_params,
    )


@router.get("/progress", response_model=ArtProgressResponse)
async def get_art_progress(
    forge: ForgeClient = Depends(get_forge_client),
    task_queue: TaskQueueWorker = Depends(get_task_queue_worker),
) -> ArtProgressResponse:
    """
    Returns real-time generation telemetry from SD Forge /sdapi/v1/progress.
    """
    cur_task = task_queue.current_task
    cur_meta = (getattr(cur_task, "metadata", None) or {}) if cur_task is not None else {}
    is_gallery_prep = bool(cur_task is not None and cur_meta.get("is_gallery_art_pass"))
    is_cur_art = cur_task is not None and (
        cur_task.task_type in ("image", "scene_art", "scene_background") or is_gallery_prep
    )
    is_pending_art = bool(
        hasattr(task_queue, "has_pending_tasks")
        and task_queue.has_pending_tasks(("image", "scene_art", "scene_background"))
    )
    is_active = bool(is_cur_art or is_pending_art)

    snapshot = await asyncio.to_thread(forge.get_progress, 1.0)
    prog = float(snapshot["progress"])
    step = int(snapshot["step"])
    total = int(snapshot["total_steps"])
    eta = float(snapshot["eta_relative"])
    stage_name = snapshot["stage_name"]

    is_gen = bool(is_active or prog > 0.0 or step > 0)
    if is_gallery_prep and step == 0 and prog == 0.0:
        stage_name = "🧠 Подготовка тегов для Арт-директора..."
    elif is_pending_art and not is_cur_art and step == 0 and prog == 0.0:
        stage_name = "⏳ Ожидание очереди генерации в Forge..."
    elif is_cur_art and prog >= 0.99 and step == 0:
        stage_name = "✨ Постобработка (Hires / ADetailer / Сохранение)..."
    elif is_gen and not stage_name:
        stage_name = f"Рендеринг (Шаг {step} из {total})" if total > 0 else "Инициализация VRAM / Выгрузка LLM..."
    elif stage_name and total > 0 and stage_name == "🎨 Создание общего плана":
        stage_name = f"Рендеринг (Шаг {step} из {total})"

    return ArtProgressResponse(
        is_generating=is_gen,
        progress=round(prog, 3),
        step=step,
        total_steps=total,
        eta_relative=round(eta, 1),
        stage_name=stage_name,
    )


@router.post("/interrupt")
async def interrupt_art_generation(
    session_id: Optional[str] = None,
    forge: ForgeClient = Depends(get_forge_client),
    task_queue: TaskQueueWorker = Depends(get_task_queue_worker),
):
    """
    Immediately interrupts Forge txt2img inference and aborts TaskQueueWorker task.
    """
    from mobile_server.services.chat_service import publish_session_event

    def _interrupt():
        cur_task = getattr(task_queue, "current_task", None)
        meta = getattr(cur_task, "metadata", None) if cur_task is not None else None
        target_sid = session_id or (meta.get("session_id") if isinstance(meta, dict) else None)
        try:
            forge.interrupt()
        except Exception as e:
            logger.debug(f"[ArtRoute] Forge interrupt error: {e}")
        try:
            task_queue.abort_current()
        except Exception as e:
            logger.debug(f"[ArtRoute] TaskQueue abort error: {e}")
        if target_sid:
            publish_session_event(target_sid, "art_interrupted", {"session_id": target_sid})

    logger.info(f"[MobileArt] /interrupt session={session_id or 'active'}")
    await asyncio.to_thread(_interrupt)
    return {"success": True, "interrupted": True}


@router.post("/scene-background", response_model=SceneBackgroundResponse)
async def generate_scene_background(
    req: GenerateArtRequest,
    forge: ForgeClient = Depends(get_forge_client),
    art_director: ArtDirector = Depends(get_art_director),
    lm_client: LMStudioClient = Depends(get_lm_studio_client),
    task_queue: TaskQueueWorker = Depends(get_task_queue_worker),
) -> SceneBackgroundResponse:
    """
    Generates pure environment scenery without humans via the unified desktop SSOT
    (collect_scene_background_context + run_scene_background_pipeline).
    Saves background in history/cast_{session_id}.json and session via SessionManager.
    """
    is_ready = await asyncio.to_thread(forge.is_server_ready, timeout=0.8)
    if not is_ready:
        return SceneBackgroundResponse(
            success=False,
            error="SD Forge offline (порт 7860 недоступен). Убедитесь, что Forge запущен.",
        )

    session_data = await asyncio.to_thread(SessionManager.load_session, req.session_id) or {}
    chosen_model = req.model_id or get_session_forge_model(req.session_id, session_data)
    scene_context, fallback_seed = await asyncio.to_thread(
        collect_scene_background_context,
        req.session_id,
        session_data.get("character_data"),
        req.prompt or "",
    )
    sess_images_dir = SessionManager.get_session_images_dir(req.session_id)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    def _run_bg():
        try:
            res = run_scene_background_pipeline(
                forge_client=forge,
                art_director=art_director,
                lm_client=lm_client,
                session_id=req.session_id,
                preferred_style=chosen_model,
                context_text=scene_context,
                raw_fallback=fallback_seed,
                output_dir=sess_images_dir,
                unload_after=True,
            )
            loop.call_soon_threadsafe(fut.set_result, res)
        except Exception as exc:
            loop.call_soon_threadsafe(fut.set_exception, exc)

    try:
        logger.info(
            f"[MobileArt] /scene-background session={req.session_id} "
            f"model={chosen_model!r} prompt={(req.prompt or '')[:60]!r}"
        )
        task_queue.enqueue(
            InferenceTask(
                name=f"SceneBg_{req.session_id}",
                task_type="scene_background",
                func=_run_bg,
                abort_fn=getattr(forge, "interrupt", None),
                priority=PRIORITY_NORMAL,
                metadata={"is_scene_background": True, "session_id": req.session_id},
            )
        )
        gen_res = await fut
        bg_path = gen_res["image_path"]
        location = (req.prompt or "").strip() or gen_res.get("location_prompt") or fallback_seed
    except Exception as exc:
        return SceneBackgroundResponse(success=False, error=str(exc))

    bg_url = build_media_image_url(bg_path)

    def _save_bg():
        try:
            cast_data = RPCastManager.load_cast(req.session_id)
            cast_data.setdefault("environment", {})["location_dna"] = location
            cast_data["location_dna"] = location
            cast_data["scene_background_url"] = bg_url
            RPCastManager.save_cast(req.session_id, cast_data)
        except Exception as e_cast:
            logger.debug(f"[ArtRoute] Cast update error: {e_cast}")

        with VoiceSessionCoordinator.get_instance().session_guard(req.session_id):
            s_data = SessionManager.load_session(req.session_id)
            if isinstance(s_data, dict):
                s_data["background_image"] = str(bg_path.resolve())
                s_data["scene_background_url"] = bg_url
                SessionManager.save_session(s_data)

    await asyncio.to_thread(_save_bg)
    publish_session_event(
        req.session_id,
        "scene_background_updated",
        {
            "session_id": req.session_id,
            "image_url": bg_url,
            "image_path": str(bg_path),
            "location": location,
        },
    )

    return SceneBackgroundResponse(
        success=True,
        image_url=bg_url,
        image_path=str(bg_path),
        location=location,
    )


@router.get("/gallery", response_model=ArtGalleryResponse)
async def get_art_gallery(
    session_id: Optional[str] = None,
) -> ArtGalleryResponse:
    """
    Returns list of generated artworks with paths, dates, and URLs.
    """
    def _scan_images() -> List[ArtGalleryItem]:
        items: List[ArtGalleryItem] = []
        found_paths = set()

        def _collect(base_dir: Path, patterns: tuple[str, ...]):
            if base_dir.exists():
                for pat in patterns:
                    for p in base_dir.glob(pat):
                        if p.is_file():
                            found_paths.add(p)

        if session_id:
            sess_dir = OUTPUTS_DIR / "sessions" / session_id
            _collect(sess_dir, ("*.png", "*.jpg", "*.webp", "images/*.png", "images/*.jpg", "images/*.webp"))

        _collect(OUTPUTS_DIR / "sessions", ("*/*.png", "*/*.jpg", "*/*.webp", "*/images/*.png", "*/images/*.jpg", "*/images/*.webp"))
        _collect(OUTPUTS_DIR, ("*.png", "*.jpg", "*.webp"))

        sorted_files = sorted(found_paths, key=lambda f: f.stat().st_mtime, reverse=True)
        for p in sorted_files[:100]:
            mtime_dt = datetime.fromtimestamp(p.stat().st_mtime)
            if p.parent.name == "images" and p.parent.parent.parent.name == "sessions":
                s_id = p.parent.parent.name
            elif p.parent.parent.name == "sessions":
                s_id = p.parent.name
            else:
                s_id = None

            items.append(
                ArtGalleryItem(
                    id=p.stem,
                    filename=p.name,
                    url=build_media_image_url(p),
                    path=str(p),
                    session_id=s_id,
                    timestamp=mtime_dt.isoformat(),
                )
            )
        return items

    gallery_items = await asyncio.to_thread(_scan_images)
    return ArtGalleryResponse(items=gallery_items, total=len(gallery_items))

"""
Chat inference routes: streaming LLM generation via Server-Sent Events (SSE).
"""

import json
import logging
import uuid
import asyncio
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict
from fastapi import APIRouter, Depends, HTTPException
from sse_starlette.sse import EventSourceResponse

from services.art_director.director import ArtDirector
from services.forge_client import ForgeClient
from services.mode_coordinator import AppMode
from services.session_manager import SessionManager
from services.lm_studio import LMStudioClient
from services.task_queue import TaskQueueWorker
from services.voice_session_coordinator import VoiceSessionCoordinator

from mobile_server.config import settings
from mobile_server.schemas import ChatAbortRequest, RegenerateRequest, SendMessageRequest
from mobile_server.dependencies import (
    get_art_director,
    get_forge_client,
    get_session_manager,
    get_lm_studio_client,
    get_task_queue_worker,
)
from mobile_server.services.chat_service import publish_session_event, stream_chat_sse

logger = logging.getLogger("NeonRoute.MobileServer.Chat")
router = APIRouter()


async def _replay_or_wait_request_sse(
    coordinator: VoiceSessionCoordinator,
    request_id: str,
    session_id: str,
    client_source: str,
):
    rec = coordinator.get_request(request_id)
    if rec is None:
        return
    if rec.status == "in_flight":
        yield {"event": "status", "data": json.dumps({"status": "in_flight", "request_id": rec.request_id})}
        deadline = asyncio.get_running_loop().time() + float(getattr(settings, "TIMEOUT", 180.0))
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.15)
            rec = coordinator.get_request(request_id)
            if rec is None or rec.status != "in_flight":
                break
    if rec is None:
        yield {"event": "error", "data": "Request record expired"}
        return
    if rec.status == "failed":
        yield {"event": "error", "data": rec.error or "Generation failed"}
        return
    if rec.status == "completed":
        if rec.text:
            yield {"event": "token", "data": rec.text}
        yield {"event": "done", "data": rec.text or ""}
        if rec.audio_url and client_source == "mobile":
            yield {
                "event": "tts_ready",
                "data": json.dumps({
                    "session_id": session_id,
                    "message_id": rec.message_id,
                    "request_id": rec.request_id,
                    "audio_url": rec.audio_url,
                }),
            }


@router.post("/stream")
async def chat_stream(
    req: SendMessageRequest,
    _manager: SessionManager = Depends(get_session_manager),
    lm_client: LMStudioClient = Depends(get_lm_studio_client),
    task_queue: TaskQueueWorker = Depends(get_task_queue_worker),
    forge_client: ForgeClient = Depends(get_forge_client),
    art_director: ArtDirector = Depends(get_art_director),
):
    """
    Streams LLM completion via SSE for mobile clients.
    Executes inside TaskQueueWorker under VRAMArbiter 8 GB VRAM mutual exclusion.
    """
    coordinator = VoiceSessionCoordinator.get_instance()
    await asyncio.to_thread(
        coordinator.switch_source,
        req.session_id,
        req.client_source,
        voice_mode=req.voice_mode,
    )

    is_dup, existing_rec = coordinator.register_request(req.request_id, req.session_id, req.client_source)
    if is_dup and existing_rec is not None:
        return EventSourceResponse(
            _replay_or_wait_request_sse(
                coordinator,
                existing_rec.request_id,
                req.session_id,
                req.client_source,
            )
        )

    def _load_and_append_user():
        with coordinator.session_guard(req.session_id):
            sess = SessionManager.load_session(req.session_id)
            if not sess:
                return None, None
            has_explicit = bool(isinstance(sess, dict) and (sess.get("mode") or sess.get("type") == "engineering"))
            t_mode = AppMode.from_session(sess) if has_explicit else AppMode.from_session(sess, req.mode)
            u_msg = {
                "id": str(uuid.uuid4()),
                "role": "user",
                "content": req.text,
                "timestamp": datetime.now().isoformat(),
            }
            if req.request_id:
                u_msg["request_id"] = req.request_id
            sess.setdefault("messages", []).append(u_msg)
            sess.setdefault("chat_history", []).append({"role": "user", "content": req.text})

            if not sess.get("is_custom_titled") and sess.get("title") in ("Новый диалог", "Диалог", "", None):
                char_name = (sess.get("character_data") or {}).get("name", "")
                sess["title"] = SessionManager.generate_smart_title(
                    req.text,
                    mode=t_mode.value,
                    character_name=char_name,
                )
            SessionManager.save_session(sess)
            return sess, t_mode

    session, target_mode = await asyncio.to_thread(_load_and_append_user)
    if not session:
        coordinator.mark_request_failed(req.request_id, "Session not found")
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        from services.vram_arbiter import VRAMArbiter
        VRAMArbiter.get_instance().notify_user_activity(reason="mobile_chat")
    except Exception:
        pass

    if target_mode == AppMode.ASSISTANT:
        from services.memory_db import handle_memory_command
        is_memory_cmd, reply_text = await asyncio.to_thread(handle_memory_command, req.text)
        if is_memory_cmd:
            def _save_mem_reply():
                with coordinator.session_guard(req.session_id):
                    fresh = SessionManager.load_session(req.session_id) or session
                    asst_msg = {
                        "id": str(uuid.uuid4()),
                        "role": "assistant",
                        "content": reply_text or "",
                        "timestamp": datetime.now().isoformat(),
                    }
                    if req.request_id:
                        asst_msg["request_id"] = req.request_id
                    fresh.setdefault("messages", []).append(asst_msg)
                    fresh.setdefault("chat_history", []).append({"role": "assistant", "content": reply_text or ""})
                    SessionManager.save_session(fresh, False)
                    coordinator.mark_request_completed(req.request_id, message_id=asst_msg["id"], text=reply_text or "")

            await asyncio.to_thread(_save_mem_reply)
            logger.info(f"[MobileChat] /stream memory command intercepted session={req.session_id}")

            async def _memory_cmd_sse():
                yield {"event": "token", "data": reply_text or ""}
                yield {"event": "done", "data": reply_text or ""}

            return EventSourceResponse(_memory_cmd_sse())

        try:
            from services.memory_extractor import update_user_style_metrics
            await asyncio.to_thread(update_user_style_metrics, req.text, "assistant")
        except Exception:
            pass

    logger.info(
        f"[MobileChat] /stream session={req.session_id} mode={req.mode or 'auto'} "
        f"source={req.client_source} voice={req.voice_mode} len={len(req.text or '')}"
    )

    return EventSourceResponse(
        stream_chat_sse(
            session_id=req.session_id,
            session=session,
            user_text=req.text,
            lm_client=lm_client,
            task_queue=task_queue,
            mode_override=req.mode,
            sampling_overrides=req.sampling_overrides,
            log_prefix="ChatStream",
            forge_client=forge_client,
            art_director=art_director,
            client_source=req.client_source,
            request_id=req.request_id,
            voice_mode=req.voice_mode,
        )
    )


@router.post("/abort")
async def chat_abort(
    req: Optional[ChatAbortRequest] = None,
    task_queue: TaskQueueWorker = Depends(get_task_queue_worker),
):
    """
    Explicitly aborts active LLM generation task in TaskQueueWorker without relying on socket drop.
    """
    payload = req or ChatAbortRequest()

    def _abort_sync():
        cur_task = getattr(task_queue, "current_task", None)
        meta = getattr(cur_task, "metadata", None) if cur_task is not None else None
        meta_dict = meta if isinstance(meta, dict) else {}
        cur_sid = meta_dict.get("session_id")
        cur_rid = meta_dict.get("request_id")

        if cur_task is not None and getattr(cur_task, "task_type", None) == "llm":
            if payload.session_id and cur_sid and cur_sid != payload.session_id:
                return False, payload.session_id
            if payload.request_id and cur_rid and cur_rid != payload.request_id:
                return False, payload.session_id or cur_sid

        aborted = bool(task_queue.abort_current_if_type(("llm",), reason="mobile_chat_abort"))
        target_sid = payload.session_id or cur_sid
        if aborted and target_sid:
            publish_session_event(
                target_sid,
                "chat_aborted",
                {"session_id": target_sid, "request_id": payload.request_id or cur_rid},
            )
        return aborted, target_sid

    aborted, target_sid = await asyncio.to_thread(_abort_sync)
    logger.info(f"[MobileChat] /abort session={target_sid or 'active'} aborted={aborted}")
    return {
        "success": True,
        "aborted": aborted,
        "session_id": target_sid,
        "request_id": payload.request_id,
    }


@router.post("/regenerate")
async def chat_regenerate(
    req: RegenerateRequest,
    _manager: SessionManager = Depends(get_session_manager),
    lm_client: LMStudioClient = Depends(get_lm_studio_client),
    task_queue: TaskQueueWorker = Depends(get_task_queue_worker),
    forge_client: ForgeClient = Depends(get_forge_client),
    art_director: ArtDirector = Depends(get_art_director),
):
    """
    Deletes the last assistant message from the session and re-runs generation via SSE.
    """
    coordinator = VoiceSessionCoordinator.get_instance()
    await asyncio.to_thread(
        coordinator.switch_source,
        req.session_id,
        req.client_source,
        voice_mode=req.voice_mode,
    )
    is_dup, existing_rec = coordinator.register_request(req.request_id, req.session_id, req.client_source)
    if is_dup and existing_rec is not None:
        return EventSourceResponse(
            _replay_or_wait_request_sse(
                coordinator,
                existing_rec.request_id,
                req.session_id,
                req.client_source,
            )
        )

    def _prepare_session():
        with coordinator.session_guard(req.session_id):
            session = SessionManager.load_session(req.session_id)
            if not session:
                return None

            msgs = session.get("messages", [])
            hist = session.get("chat_history", [])
            if msgs and msgs[-1].get("role") == "assistant":
                msgs.pop()
            if hist and hist[-1].get("role") == "assistant":
                hist.pop()

            session["messages"] = msgs
            session["chat_history"] = hist
            SessionManager.save_session(session)
            return session

    session = await asyncio.to_thread(_prepare_session)
    if not session:
        coordinator.mark_request_failed(req.request_id, "Session not found")
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        from services.vram_arbiter import VRAMArbiter
        VRAMArbiter.get_instance().notify_user_activity(reason="mobile_chat")
    except Exception:
        pass

    if not session.get("messages"):
        coordinator.mark_request_failed(req.request_id, "Cannot regenerate an empty dialog")
        raise HTTPException(status_code=400, detail="Cannot regenerate an empty dialog")

    last_user_text = ""
    for m in reversed(session.get("chat_history", [])):
        if m.get("role") == "user":
            last_user_text = m.get("content", "")
            break

    logger.info(
        f"[MobileChat] /regenerate session={req.session_id} mode={req.mode or 'auto'} "
        f"source={req.client_source} voice={req.voice_mode}"
    )

    return EventSourceResponse(
        stream_chat_sse(
            session_id=req.session_id,
            session=session,
            user_text=last_user_text,
            lm_client=lm_client,
            task_queue=task_queue,
            mode_override=req.mode,
            log_prefix="ChatRegenerate",
            forge_client=forge_client,
            art_director=art_director,
            client_source=req.client_source,
            request_id=req.request_id,
            voice_mode=req.voice_mode,
        )
    )

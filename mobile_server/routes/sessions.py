"""
Session management routes: CRUD operations over chat sessions via SessionManager.
"""

import base64
import json
import logging
import re
import uuid
import asyncio
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sse_starlette.sse import EventSourceResponse

from config import HISTORY_DIR, OUTPUTS_DIR
from services.mode_coordinator import AppMode
from services.rpg_parser import RPGContentParser
from services.session_manager import SessionManager, get_default_sampling_params
from services.tavern_parser import CharacterCard, TavernParser
from services.voice_session_coordinator import VoiceSessionCoordinator
from mobile_server.schemas import (
    SessionSummary,
    SessionDetailResponse,
    CreateSessionRequest,
    UpdateSessionRequest,
    SessionMutationResponse,
    SyncSessionRequest,
    SyncSessionResponse,
)
from mobile_server.dependencies import get_session_manager
from mobile_server.services.art_service import build_media_image_url
from mobile_server.services.chat_service import subscribe_session_events

logger = logging.getLogger("NeonRoute.MobileServer.Sessions")
router = APIRouter()


def _get_sessions_sync() -> List[SessionSummary]:
    """Reads session metadata via SessionManager (SQLite WAL + mtime cache)."""
    raw_sessions = SessionManager.list_sessions(include_message_count=True)
    summaries: List[SessionSummary] = []

    for s in raw_sessions:
        sid = s.get("id")
        if not sid:
            continue

        summaries.append(
            SessionSummary(
                id=str(sid),
                title=s.get("title") or "Диалог",
                mode=AppMode.from_session(s).value,
                updated_at=s.get("updated_at") or s.get("created_at"),
                message_count=int(s.get("message_count") or 0),
            )
        )

    summaries.sort(key=lambda item: item.updated_at or "", reverse=True)
    return summaries


def _normalize_messages(raw_messages: List[Dict[str, Any]], is_roleplay: bool = False) -> List[Dict[str, Any]]:
    """Normalizes message objects and cleans system artifacts."""
    normalized: List[Dict[str, Any]] = []

    for m in raw_messages:
        if not isinstance(m, dict):
            continue

        raw_role = m.get("role")
        role = str(raw_role).strip() if isinstance(raw_role, str) and raw_role.strip() else (
            "user" if m.get("is_user") else "assistant"
        )
        raw_content = m.get("content") if m.get("content") is not None else m.get("text", "")

        if isinstance(raw_content, list):
            text_parts = [
                str(p.get("text", ""))
                for p in raw_content
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            content_str = " ".join(t.strip() for t in text_parts if t.strip())
        else:
            content_str = str(raw_content or "")

        image_path = m.get("image_path")
        image_url = m.get("image_url")
        if not image_url and image_path:
            image_url = build_media_image_url(Path(str(image_path)))
        gen_params = m.get("generation_params")

        raw_thought = m.get("thought")
        thought_text = (
            raw_thought.get("content", "")
            if isinstance(raw_thought, dict)
            else (raw_thought if isinstance(raw_thought, str) else "")
        )

        if (
            role == "assistant"
            and not content_str.strip()
            and not str(thought_text or "").strip()
            and not image_url
            and not gen_params
        ):
            continue

        normalized_msg: Dict[str, Any] = {
            "id": m.get("id") or str(uuid.uuid4()),
            "role": role,
            "content": content_str,
        }
        if thought_text and str(thought_text).strip():
            normalized_msg["thought"] = str(thought_text)
        if m.get("timestamp"):
            normalized_msg["timestamp"] = m["timestamp"]
        if m.get("request_id"):
            normalized_msg["request_id"] = m["request_id"]
        if m.get("audio_url"):
            normalized_msg["audio_url"] = m["audio_url"]
        if m.get("tts_cache_key"):
            normalized_msg["tts_cache_key"] = m["tts_cache_key"]
        if image_url:
            normalized_msg["image_url"] = image_url
        if image_path:
            normalized_msg["image_path"] = str(image_path)
        if gen_params:
            normalized_msg["generation_params"] = gen_params

        if is_roleplay and role != "user" and content_str:
            rpg_parsed = RPGContentParser.parse_for_mobile(content_str)
            if rpg_parsed:
                normalized_msg["clean_content"] = rpg_parsed["clean_content"]
                if rpg_parsed["choices"]:
                    normalized_msg["choices"] = rpg_parsed["choices"]
                if rpg_parsed["stats"]:
                    normalized_msg["stats"] = rpg_parsed["stats"]
                if rpg_parsed["meters"]:
                    normalized_msg["meters"] = rpg_parsed["meters"]
                if rpg_parsed["inline_blocks"]:
                    normalized_msg["inline_blocks"] = rpg_parsed["inline_blocks"]

        normalized.append(normalized_msg)

    return normalized


@router.get("", response_model=List[SessionSummary])
async def list_sessions(
    _manager: SessionManager = Depends(get_session_manager),
) -> List[SessionSummary]:
    """
    Returns list of all chat sessions sorted by last modified timestamp.
    """
    return await asyncio.to_thread(_get_sessions_sync)


@router.get("/{session_id}", response_model=SessionDetailResponse)
async def get_session_detail(
    session_id: str,
    _manager: SessionManager = Depends(get_session_manager),
) -> SessionDetailResponse:
    """
    Returns details of a specific session including normalized message history.
    """
    data = await asyncio.to_thread(SessionManager.load_session, session_id)
    if not data:
        raise HTTPException(status_code=404, detail="Session not found")

    effective_mode = AppMode.from_session(data).value
    raw_msgs = data.get("messages") or data.get("chat_history") or []
    normalized_msgs = _normalize_messages(raw_msgs, is_roleplay=(effective_mode == "roleplay"))
    sampling = data.get("sampling_params") or get_default_sampling_params(effective_mode)
    scene_bg_url = data.get("scene_background_url")
    if not scene_bg_url and data.get("background_image"):
        scene_bg_url = build_media_image_url(Path(str(data["background_image"])))

    return SessionDetailResponse(
        id=str(data.get("id", session_id)),
        title=str(data.get("title", "Диалог")),
        mode=effective_mode,
        messages=normalized_msgs,
        sampling_params=sampling,
        character_data=data.get("character_data"),
        scene_background_url=scene_bg_url,
    )


@router.post("", response_model=SessionMutationResponse)
async def create_session(
    req: CreateSessionRequest,
    _manager: SessionManager = Depends(get_session_manager),
) -> SessionMutationResponse:
    """
    Creates a new session and persists it atomically via SessionManager.
    """
    def _create_and_save():
        card_obj: Optional[CharacterCard] = None
        if req.character_id:
            card_path = SessionManager.resolve_character_card_path(identifier=req.character_id)
            if card_path:
                try:
                    card_obj = TavernParser.parse_file(card_path)
                except Exception:
                    card_obj = None

        is_engineer = req.mode.strip().lower() in ("engineer", "engineering")
        mode_val = "assistant" if is_engineer else req.mode
        chosen_title = req.title or (card_obj.name if card_obj else None)

        new_sess = SessionManager.create_session(
            mode=mode_val,
            character_card=card_obj,
            title=chosen_title,
            append_greeting=True,
        )
        if is_engineer:
            new_sess["type"] = "engineering"
            new_sess["mode"] = "assistant"

        saved_path = SessionManager.save_session(new_sess)
        if not saved_path:
            raise IOError("Failed to write session via SessionManager")
        return new_sess["id"]

    try:
        new_id = await asyncio.to_thread(_create_and_save)
        logger.info(f"[MobileSessions] Created session={new_id} mode={req.mode} title={req.title!r}")
        return SessionMutationResponse(
            success=True,
            session_id=new_id,
            message="Session created successfully",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create session: {e}")


@router.patch("/{session_id}", response_model=SessionMutationResponse)
async def update_session(
    session_id: str,
    req: UpdateSessionRequest,
    _manager: SessionManager = Depends(get_session_manager),
) -> SessionMutationResponse:
    """
    Updates session title and/or sampling_params atomically under session_guard.
    """
    def _update_sync():
        with VoiceSessionCoordinator.get_instance().session_guard(session_id):
            data = SessionManager.load_session(session_id)
            if not data:
                return False
            if req.title is not None:
                clean_title = req.title.strip()
                if clean_title:
                    data["title"] = clean_title
                    data["is_custom_titled"] = True
            if req.sampling_params is not None:
                merged = dict(data.get("sampling_params") or {})
                merged.update(req.sampling_params)
                data["sampling_params"] = merged
                data["is_custom_sampling"] = True
            SessionManager.save_session(data)
            return True

    found = await asyncio.to_thread(_update_sync)
    if not found:
        raise HTTPException(status_code=404, detail="Session not found")

    logger.info(f"[MobileSessions] Updated session={session_id}")
    return SessionMutationResponse(
        success=True,
        session_id=session_id,
        message="Session updated successfully",
    )


@router.delete("/{session_id}", response_model=SessionMutationResponse)
async def delete_session(
    session_id: str,
    _manager: SessionManager = Depends(get_session_manager),
) -> SessionMutationResponse:
    """
    Safely deletes a session file, SQLite records, and associated caches.
    """
    file_path = HISTORY_DIR / f"chat_{session_id}.json"

    def _check_exists():
        return file_path.exists() or session_id in SessionManager._sessions_cache

    exists = await asyncio.to_thread(_check_exists)
    if not exists:
        raise HTTPException(status_code=404, detail="Session not found")

    def _delete_sync():
        SessionManager.delete_session(session_id)
        if (
            SessionManager._current_session
            and str(SessionManager._current_session.get("id")) == session_id
        ):
            SessionManager._current_session = None

    await asyncio.to_thread(_delete_sync)
    logger.info(f"[MobileSessions] Deleted session={session_id}")

    return SessionMutationResponse(
        success=True,
        session_id=session_id,
        message="Session deleted successfully",
    )


@router.get("/{session_id}/cast")
async def get_session_cast(session_id: str):
    """
    Returns read-only campaign status and generation model memory/scene state
    (location, quest, inventory, stats, companion, world_state, visual_dna,
    current_outfit, location_dna, player_state, mutations, entities)
    from history/cast_{session_id}.json and session character metadata.
    """
    cast_file = HISTORY_DIR / f"cast_{session_id}.json"

    def _read_cast():
        sess = SessionManager.load_session(session_id) or {}
        char_data = sess.get("character_data") if isinstance(sess.get("character_data"), dict) else {}
        sess_persona_id = sess.get("user_persona_id")
        is_rp = AppMode.from_session(sess) == AppMode.ROLEPLAY if sess else True

        data: Dict[str, Any] = {}
        read_error = False
        if cast_file.exists():
            try:
                with open(cast_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                read_error = True

        if read_error:
            return {
                "session_id": session_id,
                "location": "Ошибка чтения файла каста",
                "quest": "",
                "inventory": [],
                "stats": {},
                "companion": "",
                "relationship_state": "",
                "world_state": [],
                "visual_dna": "",
                "current_outfit": "",
                "location_dna": "",
                "scene_ambience": "",
                "is_enclosed": False,
                "player_state": {},
                "companion_state": {},
                "mutations": [],
                "entities": [],
            }

        env = data.get("environment") if isinstance(data.get("environment"), dict) else {}
        comp_state = data.get("companion_state") if isinstance(data.get("companion_state"), dict) else {}
        raw_p_state = data.get("player_state") if isinstance(data.get("player_state"), dict) else {}

        visual_dna = str(comp_state.get("visual_dna") or char_data.get("visual_dna") or "").strip()
        current_outfit = str(comp_state.get("current_outfit") or "").strip()
        location_dna = str(env.get("location_dna") or char_data.get("scenery_dna") or "").strip()
        scene_ambience = str(env.get("scene_ambience") or "").strip()
        is_enclosed = bool(env.get("is_enclosed", False))

        comp_muts = [str(m).strip() for m in (comp_state.get("mutations") or []) if str(m).strip()]
        player_muts = [str(m).strip() for m in (raw_p_state.get("mutations") or []) if str(m).strip()]
        combined_mutations: List[str] = []
        for m in comp_muts + player_muts:
            if m not in combined_mutations:
                combined_mutations.append(m)

        active_persona = {}
        try:
            active_persona = SessionManager.get_active_user_persona(
                is_roleplay=is_rp,
                session_persona_id=sess_persona_id,
            ) or {}
        except Exception:
            active_persona = {}

        player_state_out = {
            "vital_status": str(raw_p_state.get("vital_status") or "alive"),
            "mutations": player_muts,
            "name": str(active_persona.get("name") or ("Игрок" if is_rp else "Пользователь")),
            "gender": str(active_persona.get("gender") or ""),
            "visual_dna": str(active_persona.get("visual_dna") or ""),
            "outfit": str(active_persona.get("outfit") or ""),
        }

        companion_state_out = {
            "vital_status": str(comp_state.get("vital_status") or "alive"),
            "visual_dna": visual_dna,
            "current_outfit": current_outfit,
            "mutations": comp_muts,
        }

        entities_out: List[Dict[str, Any]] = []
        raw_entities = data.get("entities") if isinstance(data.get("entities"), dict) else {}
        for eid, ent in raw_entities.items():
            if not isinstance(ent, dict):
                continue
            ec_state = ent.get("companion_state") if isinstance(ent.get("companion_state"), dict) else {}
            e_muts = [str(m).strip() for m in (ec_state.get("mutations") or ent.get("mutations") or []) if str(m).strip()]
            entities_out.append({
                "id": str(eid),
                "name": str(ent.get("canonical_name") or eid),
                "role": str(ent.get("role") or "npc"),
                "vital_status": str(ent.get("vital_status") or "alive"),
                "presence": str(ent.get("presence") or "physical"),
                "visual_dna": str(ec_state.get("visual_dna") or ent.get("visual_dna") or "").strip(),
                "current_outfit": str(ec_state.get("current_outfit") or "").strip(),
                "mutations": e_muts,
                "facts": [str(ft).strip() for ft in (ent.get("facts") or []) if str(ft).strip()],
            })

        default_loc = "Неизвестная локация" if not cast_file.exists() else "Локация не указана"
        default_quest = "Исследование мира" if not cast_file.exists() else "Свободное действие"
        default_rel = "Нейтральное" if not cast_file.exists() else "Знакомство"

        return {
            "session_id": session_id,
            "location": data.get("current_location") or default_loc,
            "quest": data.get("active_quest") or default_quest,
            "inventory": data.get("inventory") or [],
            "stats": data.get("stats") or {},
            "companion": data.get("focus_companion") or char_data.get("name") or "",
            "relationship_state": data.get("relationship_state") or default_rel,
            "world_state": data.get("world_state") or [],
            "visual_dna": visual_dna,
            "current_outfit": current_outfit,
            "location_dna": location_dna,
            "scene_ambience": scene_ambience,
            "is_enclosed": is_enclosed,
            "player_state": player_state_out,
            "companion_state": companion_state_out,
            "mutations": combined_mutations,
            "entities": entities_out,
        }

    return await asyncio.to_thread(_read_cast)


@router.delete("/{session_id}/messages/last")
async def delete_last_message(session_id: str):
    """
    Removes the last message from the session (useful for retries/undo).
    """
    def _remove():
        with VoiceSessionCoordinator.get_instance().session_guard(session_id):
            data = SessionManager.load_session(session_id)
            if not data:
                raise HTTPException(status_code=404, detail="Session not found")

            msgs = data.get("messages", [])
            hist = data.get("chat_history", [])
            removed = msgs.pop() if msgs else None
            if hist:
                hist.pop()

            data["messages"] = msgs
            data["chat_history"] = hist
            SessionManager.save_session(data)
            return removed

    removed = await asyncio.to_thread(_remove)
    return {"success": True, "removed": removed}


@router.get("/{session_id}/events")
async def session_events_stream(
    session_id: str,
    request: Request,
    last_event_id: Optional[int] = Query(default=None),
):
    """Real-time SSE push stream for background task notifications with Last-Event-ID replay."""
    resolved_last_id = last_event_id
    if resolved_last_id is None:
        raw_hdr = request.headers.get("last-event-id")
        if raw_hdr:
            try:
                resolved_last_id = int(raw_hdr.strip())
            except ValueError:
                resolved_last_id = None
    return EventSourceResponse(
        subscribe_session_events(session_id, last_event_id=resolved_last_id),
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _parse_iso_ts_epoch(raw_ts: Optional[str], fallback: float) -> float:
    val = str(raw_ts or "").strip()
    if not val:
        return fallback
    try:
        clean = val[:-1] + "+00:00" if val.endswith("Z") else val
        dt = datetime.fromisoformat(clean)
        return dt.timestamp()
    except Exception:
        return fallback


def _save_synced_image_base64(
    session_id: str,
    msg_id: str,
    raw_b64: str,
    filename_hint: Optional[str] = None,
) -> Optional[Path]:
    data_str = str(raw_b64 or "").strip()
    if not data_str:
        return None
    ext_from_mime = ".png"
    if data_str.startswith("data:") and ";base64," in data_str:
        header, data_str = data_str.split(";base64,", 1)
        low_hdr = header.lower()
        if "jpeg" in low_hdr or "jpg" in low_hdr:
            ext_from_mime = ".jpg"
        elif "webp" in low_hdr:
            ext_from_mime = ".webp"
    try:
        raw_bytes = base64.b64decode(data_str.strip(), validate=False)
    except Exception:
        return None
    if not raw_bytes or len(raw_bytes) < 16:
        return None

    clean_hint = Path(str(filename_hint or "").strip()).name
    clean_hint = re.sub(r"[^a-zA-Z0-9._-]", "_", clean_hint) if clean_hint else ""
    allowed_exts = {".png", ".jpg", ".jpeg", ".webp"}
    if clean_hint and Path(clean_hint).suffix.lower() in allowed_exts:
        target_name = clean_hint
    else:
        short_id = re.sub(r"[^a-zA-Z0-9_-]", "", msg_id)[:12] or uuid.uuid4().hex[:8]
        target_name = f"offline_{short_id}{ext_from_mime}"

    images_dir = SessionManager.get_session_images_dir(session_id)
    images_dir.mkdir(parents=True, exist_ok=True)
    target_path = images_dir / target_name
    if target_path.exists():
        stem = target_path.stem
        suf = target_path.suffix
        target_path = images_dir / f"{stem}_{uuid.uuid4().hex[:6]}{suf}"
    with open(target_path, "wb") as f:
        f.write(raw_bytes)
    return target_path


@router.post("/{session_id}/sync", response_model=SyncSessionResponse)
async def sync_offline_session(
    session_id: str,
    req: SyncSessionRequest,
    _manager: SessionManager = Depends(get_session_manager),
) -> SyncSessionResponse:
    """
    Двустороннее слияние оффлайн-сессии и сообщений с мобильного клиента под session_guard:
    - создаёт сессию с сохранённым session_id, если её ещё нет на ПК;
    - дедуплицирует сообщения по id и (request_id, role);
    - объединяет в хронологическом порядке с сохранением пар user -> assistant;
    - сохраняет оффлайн-картинки из image_base64 в outputs/sessions/{session_id}/images/;
    - пересобирает chat_history и запускает MemoryExtractor для новых пользовательских реплик.
    """
    clean_sid = (session_id or "").strip()
    if not clean_sid or "/" in clean_sid or "\\" in clean_sid or ".." in clean_sid:
        raise HTTPException(status_code=400, detail="Invalid session_id")

    def _merge_and_save() -> Tuple[int, int, List[Dict[str, Any]], AppMode, List[List[Dict[str, Any]]]]:
        with VoiceSessionCoordinator.get_instance().session_guard(clean_sid):
            sess = SessionManager.load_session(clean_sid)
            is_new_session = sess is None
            if sess is None:
                card_obj: Optional[CharacterCard] = None
                if req.character_id:
                    card_path = SessionManager.resolve_character_card_path(identifier=req.character_id)
                    if card_path:
                        try:
                            card_obj = TavernParser.parse_file(card_path)
                        except Exception:
                            card_obj = None
                raw_mode = (req.mode or "assistant").strip().lower()
                is_engineer = raw_mode in ("engineer", "engineering")
                mode_val = "assistant" if is_engineer else (raw_mode if raw_mode in ("assistant", "roleplay") else "assistant")
                sess = SessionManager.create_session(
                    mode=mode_val,
                    character_card=card_obj,
                    title=req.title,
                    model_id=req.model_id or "",
                    append_greeting=False,
                )
                sess["id"] = clean_sid
                if is_engineer:
                    sess["type"] = "engineering"
                    sess["mode"] = "assistant"
            else:
                req_title = (req.title or "").strip()
                if (
                    req_title
                    and not sess.get("is_custom_titled")
                    and sess.get("title") in ("Новый диалог", "Диалог", "", None)
                    and req_title not in ("Новый диалог", "Диалог")
                ):
                    sess["title"] = req_title

            eff_mode = AppMode.from_session(sess)
            existing_msgs = list(sess.get("messages") or [])
            seen_ids = {
                str(m.get("id")).strip()
                for m in existing_msgs
                if isinstance(m, dict) and m.get("id")
            }
            seen_req_roles = {
                (str(m.get("request_id")).strip(), str(m.get("role") or "assistant").strip())
                for m in existing_msgs
                if isinstance(m, dict) and m.get("request_id")
            }

            server_ts_by_id: Dict[str, float] = {}
            server_ts_by_req_role: Dict[Tuple[str, str], float] = {}
            server_timeline: List[Tuple[float, int, int, Dict[str, Any]]] = []
            prev_srv_ts = 0.0
            for idx, m in enumerate(existing_msgs):
                if not isinstance(m, dict):
                    continue
                msg_copy = dict(m)
                if not msg_copy.get("id"):
                    msg_copy["id"] = str(uuid.uuid4())
                ts_val = _parse_iso_ts_epoch(msg_copy.get("timestamp"), prev_srv_ts + 0.001)
                if ts_val < prev_srv_ts:
                    ts_val = prev_srv_ts
                prev_srv_ts = ts_val
                srv_id = str(msg_copy["id"]).strip()
                server_ts_by_id[srv_id] = ts_val
                srv_rid = str(msg_copy.get("request_id") or "").strip()
                if srv_rid:
                    srv_role = str(msg_copy.get("role") or "assistant").strip().lower()
                    server_ts_by_req_role[(srv_rid, srv_role)] = ts_val
                server_timeline.append((ts_val, 0, idx, msg_copy))

            incoming_timeline: List[Tuple[float, int, int, Dict[str, Any]]] = []
            added_msgs: List[Dict[str, Any]] = []
            prev_inc_ts = 0.0
            for idx, item in enumerate(req.messages):
                mid = (item.id or "").strip() or str(uuid.uuid4())
                role = (item.role or "user").strip().lower()
                if role not in ("user", "assistant", "system"):
                    role = "user"
                rid = (item.request_id or "").strip()
                if mid in seen_ids or (rid and (rid, role) in seen_req_roles):
                    matched_ts = server_ts_by_id.get(mid, 0.0)
                    if not matched_ts and rid:
                        matched_ts = server_ts_by_req_role.get((rid, role), 0.0)
                    if matched_ts > prev_inc_ts:
                        prev_inc_ts = matched_ts
                    continue
                seen_ids.add(mid)
                if rid:
                    seen_req_roles.add((rid, role))

                msg_dict: Dict[str, Any] = {
                    "id": mid,
                    "role": role,
                    "content": item.content or "",
                    "timestamp": (item.timestamp or "").strip() or datetime.now().isoformat(),
                }
                if rid:
                    msg_dict["request_id"] = rid
                if item.thought and item.thought.strip():
                    msg_dict["thought"] = item.thought
                if item.generation_params:
                    msg_dict["generation_params"] = dict(item.generation_params)

                if item.image_base64:
                    saved_img = _save_synced_image_base64(
                        clean_sid, mid, item.image_base64, item.image_filename
                    )
                    if saved_img is not None:
                        msg_dict["image_path"] = str(saved_img)
                        msg_dict["image_url"] = build_media_image_url(saved_img)

                ts_val = _parse_iso_ts_epoch(item.timestamp, prev_inc_ts + 0.001)
                # Гарантируем монотонность внутри пары user -> assistant даже при сбое/округлении часов
                if ts_val < prev_inc_ts:
                    ts_val = prev_inc_ts
                prev_inc_ts = ts_val

                incoming_timeline.append((ts_val, 1, idx, msg_dict))
                added_msgs.append(msg_dict)

            if added_msgs or is_new_session:
                combined = server_timeline + incoming_timeline
                combined.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
                merged_messages = [entry[3] for entry in combined]

                if (
                    not sess.get("is_custom_titled")
                    and sess.get("title") in ("Новый диалог", "Диалог", "", None)
                ):
                    first_user = next(
                        (
                            m.get("content", "")
                            for m in merged_messages
                            if m.get("role") == "user" and str(m.get("content") or "").strip()
                        ),
                        "",
                    )
                    if first_user:
                        char_name = (sess.get("character_data") or {}).get("name", "")
                        sess["title"] = SessionManager.generate_smart_title(
                            first_user,
                            mode=eff_mode.value,
                            character_name=char_name,
                        )

                sess["messages"] = merged_messages
                sess["chat_history"] = [
                    {
                        "role": str(m.get("role") or "user"),
                        "content": str(m.get("content") or ""),
                    }
                    for m in merged_messages
                    if m.get("role") in ("user", "assistant")
                ]
                SessionManager.save_session(sess)
            else:
                merged_messages = [entry[3] for entry in server_timeline]

            new_turns: List[List[Dict[str, Any]]] = []
            if eff_mode == AppMode.ASSISTANT and added_msgs:
                i = 0
                while i < len(added_msgs):
                    cur = added_msgs[i]
                    if cur.get("role") == "user":
                        if i + 1 < len(added_msgs) and added_msgs[i + 1].get("role") == "assistant":
                            new_turns.append([cur, added_msgs[i + 1]])
                            i += 2
                            continue
                        new_turns.append([cur])
                    i += 1

            normalized = _normalize_messages(
                merged_messages, is_roleplay=(eff_mode == AppMode.ROLEPLAY)
            )
            return len(merged_messages), len(added_msgs), normalized, eff_mode, new_turns

    try:
        merged_count, added_count, normalized, eff_mode, new_turns = await asyncio.to_thread(_merge_and_save)
    except Exception as exc:
        logger.error(f"[MobileSessions] /sync failed for session={clean_sid}: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to sync session: {exc}")

    if eff_mode == AppMode.ASSISTANT and new_turns:
        try:
            from services.memory_extractor import MemoryExtractor
            from mobile_server.dependencies import get_lm_studio_client
            lm_client = get_lm_studio_client()
            MemoryExtractor.extract_facts_batch_async(new_turns, lm_client=lm_client)
        except Exception as exc:
            logger.warning(f"[MobileSessions] Ошибка запуска MemoryExtractor после /sync: {exc}")

    logger.info(
        f"[MobileSessions] Synced session={clean_sid}: added={added_count}, total={merged_count}"
    )
    return SyncSessionResponse(
        success=True,
        session_id=clean_sid,
        merged_count=merged_count,
        added_count=added_count,
        message=f"Синхронизировано сообщений: +{added_count} (всего {merged_count})",
        messages=normalized,
    )

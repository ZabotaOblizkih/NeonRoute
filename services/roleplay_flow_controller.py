"""
Roleplay Flow & Turn Generation Controller (Mixin) for NeonRoute MainWindow.
Handles dialogue dispatch, 50-message sliding window (24K context), RPCast scene integration,
sensual visual triggers, Ambiguity Gate, and reactive scene visual intent callbacks.
"""

import re
import logging
from pathlib import Path
from typing import Optional, List, Dict, Any

from services.session_manager import SessionManager
from services.roleplay_state_manager import RoleplayStateManager
from services.rp_cast_manager import RPCastManager
from services.rp_cast_extractor import RPCastExtractor
from services.regex_filter import TextRegexFilter
from services.task_queue import InferenceTask
from services.assistant_flow import prepare_roleplay_inline_art_intent
from services.art_director import VisualIntent, TargetSubject
from services.thought_stream_parser import ThoughtStreamParser
from services.thought_styles import resolve_thought_style
from ui.components.chat_bubble import ChatMessageWidget

logger = logging.getLogger("NeonRoute.RoleplayFlow")

RE_IMAGE_TAG = re.compile(r'\[IMAGE[\s_-]PROMPT:\s*([\s\S]*?)\]', re.IGNORECASE)



def assemble_roleplay_messages(
    user_prompt: str = "",
    session_id: Optional[str] = None,
    session: Optional[Dict[str, Any]] = None,
    character_card: Optional[Any] = None,
    history: Optional[List[Dict[str, Any]]] = None,
    history_limit: int = 65,
    vision_content: Optional[List[Dict[str, Any]]] = None,
    art_guidance: Optional[str] = None,
    controller: Optional[Any] = None,
    model_name: Optional[str] = None,
    max_context_tokens: Optional[int] = None,
    response_reserve_tokens: Optional[int] = None,
    configured_limit: Optional[int] = None,
    trim_threshold: Optional[int] = None,
    context_source: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Единый SSOT-сборщик контекста для Ролевого режима (RP):
    - резолвит персону, карту персонажа и метаданные сессии;
    - выполняет RPCastManager.scan_and_tick() и извлекает факты мира;
    - собирает историю через SessionManager.get_lm_studio_messages();
    - применяет макросы к custom_system_prompt и инжектирует Depth-1 якорь.
    """
    from services.session_manager import SessionManager
    from services.rp_cast_manager import RPCastManager
    from services.roleplay_prompt_builder import RoleplayPromptBuilder

    curr_sess = session if isinstance(session, dict) else (getattr(controller, "current_session", None) if controller else None)
    if curr_sess is None and session_id:
        curr_sess = SessionManager.load_session(session_id)

    curr_sess_id = session_id or (curr_sess.get("id") if isinstance(curr_sess, dict) else None)
    sess_persona_id = curr_sess.get("user_persona_id") if isinstance(curr_sess, dict) else None
    active_p = SessionManager.get_active_user_persona(is_roleplay=True, session_persona_id=sess_persona_id)
    effective_user_name = active_p.get("name") or "Игрок"

    active_char = character_card or (getattr(controller, "active_character", None) if controller else None)
    c_name = getattr(active_char, "name", "Спутница") if active_char else "Спутница"
    is_env = getattr(active_char, "is_environment", False) if active_char else False

    active_cast_block, recalled_lore_block, meta_context_block = "", "", ""
    effective_world_facts = None
    if curr_sess or curr_sess_id:
        scan_blocks = RPCastManager.scan_and_tick(
            curr_sess_id,
            user_prompt or "",
            user_name=effective_user_name,
            companion_name=c_name,
            is_environment=is_env,
        )
        active_cast_block = scan_blocks.get("active_cast", "")
        recalled_lore_block = scan_blocks.get("recalled_lore", "")
        meta_context_block = scan_blocks.get("meta_context", "")
        effective_world_facts = RPCastManager.get_world_state(curr_sess_id)
        if not is_env and curr_sess_id:
            cast_meta = RPCastManager.load_cast(curr_sess_id, user_name=effective_user_name, companion_name=c_name)
            c_name = cast_meta.get("focus_companion", c_name)

    is_dm = bool(curr_sess.get("is_dm_mode", False)) if isinstance(curr_sess, dict) else False
    custom_sys_prompt = curr_sess.get("custom_system_prompt") if isinstance(curr_sess, dict) else None

    eff_history = history
    if eff_history is None and isinstance(curr_sess, dict):
        eff_history = curr_sess.get("chat_history")
    if eff_history is None:
        eff_history = getattr(controller, "chat_history", []) if controller else []

    assembled_messages = SessionManager.get_lm_studio_messages(
        history=eff_history,
        mode="roleplay",
        is_roleplay=True,
        character_card=active_char,
        is_excel=False,
        is_word=False,
        vision_content=vision_content,
        history_limit=history_limit,
        model=model_name,
        max_context_tokens=max_context_tokens,
        response_reserve_tokens=response_reserve_tokens,
        configured_limit=configured_limit,
        trim_threshold=trim_threshold,
        context_source=context_source,
        user_name=effective_user_name,
        session_id=curr_sess_id,
        session_persona_id=sess_persona_id,
        is_engineer=False,
        world_facts=effective_world_facts,
        art_guidance=art_guidance,
        active_cast_block=active_cast_block,
        recalled_lore_block=recalled_lore_block,
        meta_context_block=meta_context_block,
        is_dm_mode=is_dm,
        custom_system_prompt=custom_sys_prompt,
    )

    if custom_sys_prompt and assembled_messages and assembled_messages[0].get("role") == "system":
        assembled_messages[0]["content"] = RoleplayPromptBuilder.process_macros(
            custom_sys_prompt, user_name=effective_user_name, char_name=c_name
        )

    if active_char and assembled_messages:
        custom_anchor = curr_sess.get("custom_depth_anchor") if isinstance(curr_sess, dict) else None
        depth_anchor = RoleplayPromptBuilder.build_depth_anchor(
            active_char,
            user_name=effective_user_name,
            user_query=user_prompt or "",
            custom_anchor=custom_anchor,
        )
        logger.info(f"[RPFlow.DepthAnchor] ⚓ Активный Depth-1 якорь (кастомный={bool(custom_anchor)}):\n{depth_anchor.strip()}")
        if depth_anchor and depth_anchor.strip():
            for idx in reversed(range(len(assembled_messages))):
                if assembled_messages[idx].get("role") == "user":
                    anchor_msg = {"role": "system", "content": depth_anchor.strip()}
                    assembled_messages.insert(idx, anchor_msg)
                    break

    return assembled_messages


def build_roleplay_sampling_params(
    model_name: Optional[str] = None,
    session: Optional[Dict[str, Any]] = None,
    request_overrides: Optional[Dict[str, Any]] = None,
    app_config: Optional[Dict[str, Any]] = None,
    context_limit: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Единый SSOT-резолвер параметров сэмплинга и контекста для Ролевого режима (RP).
    """
    from config import MASTER_MAX_RESPONSE_TOKENS
    from services.session_manager import get_mode_profile, get_effective_sampling_params
    from services.assistant_flow import resolve_effective_thinking

    mode_profile = get_mode_profile("roleplay", model_name=model_name) or {}
    profile_sampling = mode_profile.get("sampling", {})
    sampling = (session.get("sampling_params") or {}) if isinstance(session, dict) else {}
    is_custom = bool(session.get("is_custom_sampling", False)) if isinstance(session, dict) else False

    from services.telemetry import resolve_context_limit
    if context_limit is not None:
        target_ctx_len = int(getattr(context_limit, "limit_tokens", context_limit) or 0)
    else:
        target_ctx_len = 0
    if target_ctx_len <= 0:
        target_ctx_len = resolve_context_limit(
            mode="roleplay",
            model_name=model_name,
            session=session,
            app_config=app_config,
        ).limit_tokens

    eff_sampling = get_effective_sampling_params(
        mode="roleplay",
        model_name=model_name or "",
        session=session,
        request_overrides=request_overrides if isinstance(request_overrides, dict) else None,
        app_config=app_config if isinstance(app_config, dict) else None,
    )
    temp = float(eff_sampling.get("temperature", 1.10))
    min_p = float(eff_sampling.get("min_p", 0.05))
    rep_pen = float(eff_sampling.get("repeat_penalty", 1.02))
    top_p_val = eff_sampling.get("top_p", 0.95)
    top_p = float(top_p_val) if top_p_val is not None else 0.95
    dry_mult = float(eff_sampling.get("dry_multiplier", 0.80))
    xtc_prob = float(eff_sampling.get("xtc_probability", 0.30))
    xtc_thresh = float(eff_sampling.get("xtc_threshold", 0.10))

    default_max_tok = int(profile_sampling.get("max_tokens", 4096))
    raw_user_max = eff_sampling.get("max_tokens", default_max_tok)
    try:
        target_max_tokens = max(128, min(int(raw_user_max or default_max_tok), MASTER_MAX_RESPONSE_TOKENS))
    except (ValueError, TypeError):
        target_max_tokens = min(default_max_tok, MASTER_MAX_RESPONSE_TOKENS)

    explicit_thinking = (
        request_overrides.get("enable_thinking")
        if isinstance(request_overrides, dict)
        else None
    )
    if explicit_thinking is None:
        from utils.config_manager import resolve_session_thinking_override
        explicit_thinking = resolve_session_thinking_override(session, model_name or "")
    enable_thinking = resolve_effective_thinking(
        mode="roleplay",
        model_name=model_name,
        active_skill=None,
        explicit_override=explicit_thinking,
    )
    if (
        enable_thinking
        and not is_custom
        and not (isinstance(request_overrides, dict) and "xtc_probability" in request_overrides)
    ):
        xtc_prob = 0.0

    return {
        "temperature": temp,
        "stop": None,
        "is_roleplay": True,
        "is_engineer": False,
        "enable_thinking": enable_thinking,
        "context_length": target_ctx_len,
        "configured_limit": target_ctx_len,
        "trim_threshold": int(
            getattr(context_limit, "trim_threshold_tokens", 0)
            or int(target_ctx_len * 0.9)
        ),
        "response_reserve_tokens": target_max_tokens,
        "context_source": str(getattr(context_limit, "source", "") or ""),
        "max_tokens": target_max_tokens,
        "min_p": min_p,
        "top_p": top_p,
        "repetition_penalty": rep_pen,
        "repeat_penalty": rep_pen,
        "dry_multiplier": dry_mult,
        "dry_base": float(eff_sampling.get("dry_base", 1.75)),
        "dry_allowed_length": int(eff_sampling.get("dry_allowed_length", 2)),
        "dry_penalty_last_n": int(eff_sampling.get("dry_penalty_last_n", 0)),
        "xtc_probability": xtc_prob,
        "xtc_threshold": xtc_thresh,
    }


def finalize_roleplay_turn_output(
    raw_text: str,
    session_id: Optional[str] = None,
    user_query: str = "",
    selected_forge_checkpoint: Optional[str] = None,
    character_card: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Единая SSOT-постобработка ответа модели в Ролевом режиме (RP):
    - закрывает незакрытые теги <stats>/<meters>/<choices>;
    - применяет RoleplayStateManager.process_model_turn и TextRegexFilter;
    - извлекает inline [IMAGE_PROMPT: ...] и строит VisualIntent;
    - сбрасывает pending_event_nudge в RPCastManager.
    """
    final_reply = raw_text or ""
    for tag in ("stats", "meters", "choices"):
        open_tag = f"<{tag}>"
        close_tag = f"</{tag}>"
        if open_tag in final_reply and close_tag not in final_reply:
            if "```" in final_reply and final_reply.count("```") % 2 != 0:
                final_reply += "\n```"
            final_reply += f"\n{close_tag}"

    extracted_image_prompt, clean_text = TextRegexFilter.extract_image_prompt(
        final_reply,
        strip_thoughts=True,
    )
    if extracted_image_prompt is not None:
        final_reply = clean_text

    text = RoleplayStateManager.process_model_turn(session_id, final_reply)
    text = TextRegexFilter.process_output(text)
    text = re.sub(r'(?:\n|\s)*🔔\s*Напоминаю:[^\n]*', '', text).strip()
    text = re.sub(r'(?:\s*--model\s+[a-zA-Z0-9_\-]+)+\s*$', '', text).strip()

    if extracted_image_prompt is not None and not text:
        text = "*Внимательно смотрит на вас, визуализируя образ...*"

    if session_id:
        try:
            cast_data = RPCastManager.load_cast(session_id)
            if cast_data.get("pending_event_nudge"):
                nudge_val = cast_data["pending_event_nudge"]
                cast_data["pending_event_nudge"] = None
                RPCastManager.save_cast(session_id, cast_data)
                logger.info(f"[RPFlow] Сброшен pending_event_nudge ('{nudge_val}') для сессии {session_id}")
        except Exception as _e_nudge:
            logger.debug(f"[RPFlow] Ошибка сброса pending_event_nudge: {_e_nudge}")

    v_intent = None
    pref_style = None
    if extracted_image_prompt:
        v_intent, pref_style = prepare_roleplay_inline_art_intent(
            extracted_image_prompt=extracted_image_prompt,
            user_query=user_query or "",
            selected_forge_checkpoint=selected_forge_checkpoint,
            session_id=session_id,
            character_card=character_card,
        )

    return {
        "text": text,
        "extracted_image_prompt": extracted_image_prompt,
        "visual_intent": v_intent,
        "preferred_style": pref_style,
    }


def run_roleplay_inference_deferred(
    prompt: Optional[str] = None,
    user_prompt: Optional[str] = None,
    session_id: Optional[str] = None,
    messages: Optional[List[Dict[str, Any]]] = None,
    lm_client: Optional[Any] = None,
    controller: Optional[Any] = None,
    character_card: Optional[Any] = None,
    telemetry_context: Optional[Any] = None,
    **kwargs
) -> Any:
    """
    Фоновый исполнитель задачи Ролевого режима с отложенной сборкой контекста.
    - Если messages уже передан: прямой вызов lm_client.chat_completion (Legacy / тесты).
    - Если messages is None: сборка через assemble_roleplay_messages() и вызов lm_client.chat_completion().
    """
    client = lm_client or (getattr(controller, "lm_client", None) if controller else None)
    if client is None:
        raise ValueError("[DeferredRAG] Отсутствует lm_client для выполнения ролевой задачи.")

    if messages is not None:
        call_kwargs = dict(kwargs)
        call_kwargs["messages"] = messages
        if telemetry_context is not None:
            call_kwargs["telemetry_context"] = telemetry_context
        for k in [
            "controller", "user_prompt", "prompt", "session_id", "history_limit",
            "effective_user_name", "include_memory", "vision_content", "art_guidance",
            "character_card", "lm_client", "history", "session"
        ]:
            call_kwargs.pop(k, None)
        return client.chat_completion(**call_kwargs)

    actual_prompt = user_prompt or prompt or ""
    assembled_messages = assemble_roleplay_messages(
        user_prompt=actual_prompt,
        session_id=session_id,
        session=kwargs.get("session"),
        character_card=character_card,
        history=kwargs.get("history"),
        history_limit=kwargs.get("history_limit", 65),
        vision_content=kwargs.get("vision_content"),
        art_guidance=kwargs.get("art_guidance"),
        controller=controller,
        model_name=kwargs.get("model") or kwargs.get("model_name"),
        max_context_tokens=(
            kwargs.get("max_context_tokens")
            or kwargs.get("configured_limit")
            or kwargs.get("context_length")
        ),
        response_reserve_tokens=kwargs.get("response_reserve_tokens") or kwargs.get("max_tokens"),
        configured_limit=kwargs.get("configured_limit") or kwargs.get("context_length"),
        trim_threshold=kwargs.get("trim_threshold"),
        context_source=kwargs.get("context_source"),
    )

    call_kwargs = dict(kwargs)
    call_kwargs["messages"] = assembled_messages
    call_kwargs["is_roleplay"] = True
    call_kwargs["is_engineer"] = False
    if telemetry_context is not None:
        call_kwargs["telemetry_context"] = telemetry_context
    for k in [
        "controller", "user_prompt", "prompt", "session_id", "history_limit",
        "effective_user_name", "include_memory", "vision_content", "art_guidance",
        "character_card", "lm_client", "history", "session"
    ]:
        call_kwargs.pop(k, None)

    return client.chat_completion(**call_kwargs)

def generate_ephemeral_rp_art_prompt(
    sess_id: Optional[str],
    last_assistant_message: str,
    lm_client: Optional[Any],
    character_card: Optional[Any] = None,
    target_model_id: Optional[str] = None,
    active_model: Optional[str] = None,
) -> Any:
    """
    Единый SSOT-генератор эфемерного английского промпта для SD-сцены РП-режима
    через кинематографические архетипы, cast_data и Structured JSON Output.
    """
    from services.rp_cast_manager import RPCastManager
    from services.roleplay_prompt_builder import RoleplayPromptBuilder

    char_name = getattr(character_card, "name", None) or "Спутница"
    cast_data = RPCastManager.load_cast(sess_id, companion_name=char_name) if sess_id else {}

    # 1. Считывание кино-архетипа
    scene_type = str(cast_data.get("scene_type") or "dialogue").lower().strip()
    if scene_type not in ("intimate", "action", "dialogue", "exploration"):
        scene_type = "dialogue"

    # 2. Локация и атмосфера
    env = cast_data.get("environment", {}) if isinstance(cast_data, dict) else {}
    cur_loc = cast_data.get("current_location") or env.get("location_dna", "")
    scene_ambience = env.get("scene_ambience", "")
    if scene_ambience:
        cur_loc = f"{cur_loc} ({scene_ambience})".strip() if cur_loc else scene_ambience

    # 3. Внешность персонажей
    comp_state = cast_data.get("companion_state", {}) if isinstance(cast_data, dict) else {}
    comp_dna = comp_state.get("visual_dna")
    if not comp_dna and character_card is not None:
        comp_dna = getattr(character_card, "visual_dna", "")

    visual_summary = f"{char_name}: {comp_dna}" if comp_dna else ""
    clean_visual_summary = re.sub(r'<lora:[^>]+>', '', visual_summary or '').strip(' ,')

    # Очищаем контекст реплики от технической разметки (<stats>, <thought>, [STATUS])
    raw_ctx = last_assistant_message or ""
    clean_ctx = re.sub(r'<stats>.*?</stats>', '', raw_ctx, flags=re.DOTALL | re.IGNORECASE)
    clean_ctx = re.sub(r'<thought>.*?</thought>', '', clean_ctx, flags=re.DOTALL | re.IGNORECASE)
    clean_ctx = re.sub(rf'\[(?:СЦЕНА|SCENE|СТАТУС|STATUS|ШРАМ|SCAR|КВЕСТ|QUEST|{TextRegexFilter.IMAGE_TAG_LABEL_PATTERN})[^\]]*\]', '', clean_ctx, flags=re.IGNORECASE)
    clean_ctx = re.sub(r'</?(?:stats|thought|meters|choices|check|terminal|sms|phone)>', '', clean_ctx, flags=re.IGNORECASE).strip()

    # 4. Формирование контекста под мизансцену
    from services.assistant_prompt_builder import (
        AssistantPromptBuilder,
        resolve_prompt_dialect,
        resolve_model_architecture,
    )
    ckpt_for_resolver = None if (not target_model_id or str(target_model_id).lower().strip() == "realistic") else target_model_id
    resolved_prof = AssistantPromptBuilder.resolve_gallery_target_profile(
        effective_query=clean_ctx,
        selected_forge_checkpoint=ckpt_for_resolver,
        check_config_fallback=True,
    )
    resolved_profile_id = None
    if isinstance(resolved_prof, dict):
        target_profile = resolved_prof
        style_desc = target_profile.get("routing_description", "") if target_profile else ""
        resolved_profile_id = target_profile.get("id") or None
        target_model_id = resolved_profile_id or target_model_id
        arch = target_profile.get("architecture") or resolve_model_architecture(target_model_id, target_profile)
    elif isinstance(resolved_prof, (tuple, list)) and len(resolved_prof) >= 3:
        resolved_profile_id = resolved_prof[0] or None
        target_model_id = resolved_profile_id or target_model_id
        arch = resolved_prof[1] or resolve_model_architecture(target_model_id)
        style_desc = resolved_prof[2] or ""
    else:
        arch = resolve_model_architecture(target_model_id)
        style_desc = ""

    prompt_task_header = (
        "Generate a concise descriptive visual prompt (2-3 sentences) for this RP scene:"
        if resolve_prompt_dialect(arch, style_desc) == "phrases"
        else "Generate concise, comma-separated Danbooru tags for this RP scene:"
    )

    if scene_type == "intimate":
        gear_status = "ЗАБЛОКИРОВАНО (nude, экипировка скрыта)"
        payload_lines = [
            prompt_task_header,
            f"- Location: {cur_loc or 'Private quarters'}",
            "- State: strictly alone in private intimate sanctuary (characters undressed, bare skin)",
            f"- Subject: {clean_visual_summary or char_name}",
            f"- Scene context: {clean_ctx or 'Intimate moment'}",
        ]
    else:
        inv_items = cast_data.get("inventory", []) if isinstance(cast_data, dict) else []
        inventory_str = ", ".join(str(i) for i in inv_items) if isinstance(inv_items, list) else str(inv_items)
        comp_outfit = comp_state.get("current_outfit", "") or "Стандартная каноничная одежда"

        gear_status = f"АКТИВНО ({inventory_str})" if inventory_str else "В ножнах/убрано"
        payload_lines = [
            prompt_task_header,
            f"- Location: {cur_loc or 'Unspecified'}",
            f"- Outfit: {comp_outfit}",
            f"- Subject: {clean_visual_summary or char_name}",
            f"- Scene context: {clean_ctx or 'Dialogue scene'}",
        ]
        if inventory_str and scene_type in ("action", "exploration"):
            payload_lines.insert(2, f"- Equipment: {inventory_str}")

    if resolve_prompt_dialect(arch, style_desc) == "phrases":
        payload_lines.append(
            "CRITICAL: Write ONLY the descriptive prompt inside JSON `scene_prompt`. "
            "Do NOT write conversational filler or prose outside JSON."
        )
    else:
        payload_lines.append(
            "CRITICAL: Write ONLY comma-separated tags inside JSON `scene_prompt`. "
            "Do NOT write prose or paragraphs."
        )

    logger.info(
        f"[ArtDirector.Cinema] 🎥 Мизансцена: '{scene_type.upper()}' -> "
        f"Применена кино-директива: '{scene_type}'. Снаряжение: {gear_status}"
    )

    from services.forge_models import detect_style_from_checkpoint
    clean_target_style = detect_style_from_checkpoint(target_model_id) if target_model_id else "realistic"
    system_prompt = RoleplayPromptBuilder.get_cinematic_scene_directive(
        scene_type,
        clean_target_style,
        architecture=arch,
        model_hint=style_desc,
    )

    user_payload = "\n".join(payload_lines)
    temp_messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_payload},
    ]

    from utils.config_manager import ConfigManager, get_mode_model_from_config
    _mode_rp_model = get_mode_model_from_config(ConfigManager.load_config(), "roleplay")
    eff_model = _mode_rp_model or (getattr(lm_client, "_last_loaded_model_id", None) if lm_client else None) or active_model
    active_ctx = (getattr(lm_client, "_current_loaded_ctx", 24576) if lm_client else 24576) or 24576

    logger.info(
        f"\n[RoleplayFlow.CinemaPrompt] >>> ВХОД ДЛЯ LLM ({eff_model}):\n"
        f"[SYSTEM DIRECTIVE]:\n{system_prompt}\n"
        f"[USER CONTEXT]:\n{user_payload}"
    )

    from services.assistant_flow import resolve_effective_thinking, parse_structured_art_response
    from services.assistant_prompt_builder import ART_DIRECTOR_RP_SCENE_JSON_SCHEMA

    eff_thinking = resolve_effective_thinking(
        mode="roleplay",
        model_name=eff_model,
        active_skill="gallery",
        explicit_override=False,
    )

    try:
        raw_response = lm_client.chat_completion(
            messages=temp_messages,
            model=eff_model,
            context_length=active_ctx,
            temperature=0.3,
            max_tokens=350,
            stream=False,
            emit_signal=False,
            is_roleplay=False,
            enable_thinking=eff_thinking,
            cache_prompt=False,
            id_slot=None,
            response_format=ART_DIRECTOR_RP_SCENE_JSON_SCHEMA,
        )
        raw_text = raw_response if isinstance(raw_response, str) else str(raw_response or "")
    except Exception as e:
        logger.error(f"[RoleplayFlow] Ошибка генерации эфемерного арт-промпта РП: {e}")
        raw_text = ""

    raw_preview = (raw_text.strip()[:140] + "...") if len(raw_text.strip()) > 140 else raw_text.strip()
    logger.info(f"[RoleplayFlow.CinemaPrompt] Выход LLM получен ({len(raw_text)} симв.): {raw_preview}")
    logger.debug(f"[RoleplayFlow.CinemaPrompt] <<< СЫРОЙ ВЫХОД LLM:\n{raw_text}\n")

    raw_text_clean = TextRegexFilter.strip_thought_blocks(raw_text, mask_code=True).strip()
    parsed_json = parse_structured_art_response(raw_text_clean)
    if parsed_json is not None:
        sp = str(parsed_json.get("scene_prompt") or "").strip()
        sp = re.sub(r',?\s*\[IMAGE_PROMPT:[^\]]*(?:\]|$)', '', sp, flags=re.IGNORECASE).strip(' ,')
        fp = parsed_json.get("face_prompt")
        hp = parsed_json.get("hands_prompt")
        ar = parsed_json.get("aspect_ratio") or "portrait"
        has_concrete_profile = bool(
            resolved_profile_id
            and str(resolved_profile_id).lower().strip() not in ("realistic", "auto", "default", "none")
        )
        sug_model = (
            resolved_profile_id
            if has_concrete_profile
            else (parsed_json.get("suggested_model") or clean_target_style)
        )
        v_intent = VisualIntent(
            prompt=sp,
            face_prompt=fp,
            hands_prompt=hp,
            aspect_ratio=ar,
            scene_type=scene_type,
            suggested_model=sug_model,
            target_subject=TargetSubject.COMPANION,
            session_id=sess_id,
            mode="roleplay",
        )
        logger.info(f"[RoleplayFlow.CinemaPrompt] Сформирован VisualIntent: prompt='{sp[:60]}', ar='{ar}'")
        return v_intent

    extracted_prompt, _ = TextRegexFilter.extract_image_prompt(
        raw_text_clean,
        strip_thoughts=False,
        allow_markdown_fallback=True,
    )
    if extracted_prompt is not None:
        prompt_content = extracted_prompt
    else:
        line_matches = list(re.finditer(rf'(?:^|\n)[\s*#_-]*{TextRegexFilter.IMAGE_TAG_LABEL_PATTERN}:\s*([^\n\r]+)', raw_text_clean, re.IGNORECASE))
        prompt_content = line_matches[-1].group(1).strip() if line_matches else raw_text_clean

    prompt_content = re.split(r'\[(?:Description|Narrative|Scene)\]|(?:\n\s*\n)', prompt_content, flags=re.IGNORECASE)[0]
    prompt_content = re.sub(rf'^[\s\[]*{TextRegexFilter.IMAGE_TAG_LABEL_PATTERN}:\s*', '', prompt_content, flags=re.IGNORECASE)

    clean_prompt = re.sub(r'--model\s+[^-\n\r]+', '', prompt_content, flags=re.IGNORECASE).strip(' ,[]')
    logger.info(f"[RoleplayFlow.CinemaPrompt] ИТОГОВЫЙ ПРОМПТ ДЛЯ АРТ-ДИРЕКТОРА: '{clean_prompt}'")
    return clean_prompt


def run_scene_art_pipeline(
    forge_client: Any,
    art_director: Any,
    session_id: Optional[str],
    mode: str = "assistant",
    visual_intent: Optional[Any] = None,
    scene_text: str = "",
    preferred_style: Optional[str] = None,
    lm_client: Optional[Any] = None,
    character_card: Optional[Any] = None,
    character_name: Optional[str] = None,
    override_params: Optional[Dict[str, Any]] = None,
    output_dir: Optional[Any] = None,
    unload_after: bool = False,
    prompt_label: Optional[str] = None,
    on_visual_intent_resolved: Optional[Any] = None,
    ephemeral_prompt_fn: Optional[Any] = None,
    on_image_saved: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Единый SSOT-оркестратор генерации арта сцены (для Desktop и Mobile Server):
    1. В режиме roleplay при отсутствии готового VisualIntent вызывает эфемерный Арт-директор.
    2. Применяет Fail-Fast Guard до выгрузки LLM из VRAM.
    3. Запускает run_forge_art_generation().
    """
    from services.assistant_flow import run_forge_art_generation

    v_payload = visual_intent
    raw_prompt = scene_text or ""
    lm_for_plan = lm_client

    norm_mode = (mode or "assistant").strip().lower()
    if norm_mode in ("roleplay", "rp") and not v_payload:
        prompt_gen = ephemeral_prompt_fn or generate_ephemeral_rp_art_prompt
        if ephemeral_prompt_fn is not None:
            rp_res = prompt_gen(
                sess_id=session_id,
                last_assistant_message=raw_prompt,
                target_model_id=preferred_style or "realistic",
            )
        else:
            rp_res = prompt_gen(
                sess_id=session_id,
                last_assistant_message=raw_prompt,
                lm_client=lm_client,
                character_card=character_card,
                target_model_id=preferred_style or "realistic",
            )
        lm_for_plan = None
        if isinstance(rp_res, VisualIntent):
            v_payload = rp_res
            raw_prompt = rp_res.prompt
            if callable(on_visual_intent_resolved):
                on_visual_intent_resolved(rp_res)
        else:
            raw_prompt = str(rp_res or "")

    # Fail-Fast Guard: не выгружать LLM из VRAM при пустом результате
    if not v_payload and not (raw_prompt or "").strip():
        logger.warning("[SceneArt] Генерация отменена: не удалось сформировать визуальный промпт сцены (пустой результат LLM).")
        return {
            "image_path": None,
            "plan": None,
            "checkpoint": None,
            "error": "Не удалось сформировать описание сцены",
        }

    eff_char_name = None if (norm_mode in ("roleplay", "rp") and not v_payload) else character_name
    return run_forge_art_generation(
        forge_client=forge_client,
        art_director=art_director,
        session_id=session_id,
        mode=mode,
        visual_intent=v_payload,
        raw_prompt=raw_prompt,
        preferred_style=preferred_style,
        lm_client=lm_for_plan,
        character=None,
        character_name=eff_char_name,
        override_params=override_params,
        output_dir=output_dir,
        unload_after=unload_after,
        prompt_label=prompt_label or getattr(v_payload, "prompt", None) or raw_prompt,
        on_image_saved=on_image_saved,
    )


def collect_scene_background_context(
    session_id: Optional[str],
    character_data: Optional[Any] = None,
    explicit_prompt: str = "",
) -> tuple[str, str]:
    """
    Collects scene environment context and fallback SD prompt from RPCastManager
    and character card/session metadata (SSOT for both desktop and mobile_server).
    """
    loc_dna = ""
    current_loc = ""
    if session_id:
        cast_data = RPCastManager.load_cast(session_id)
        loc_dna = str((cast_data.get("environment") or {}).get("location_dna") or "").strip()
        current_loc = str(cast_data.get("current_location") or "").strip()

    scene_desc = ""
    if isinstance(character_data, dict):
        scene_desc = str(
            character_data.get("scenario")
            or character_data.get("description")
            or character_data.get("name")
            or ""
        ).strip()
    elif character_data is not None:
        scene_desc = str(
            getattr(character_data, "scenario", "")
            or getattr(character_data, "description", "")
            or getattr(character_data, "name", "")
            or ""
        ).strip()

    clean_explicit = (explicit_prompt or "").strip()
    context_parts: List[str] = []
    if clean_explicit:
        context_parts.append(f"Explicit location request: {clean_explicit}")
    if current_loc:
        context_parts.append(f"Current location: {current_loc}")
    if loc_dna:
        context_parts.append(f"Location visual details: {loc_dna}")
    if scene_desc:
        context_parts.append(f"Scenario description: {scene_desc[:600]}")
    scene_context = "\n".join(context_parts)

    if clean_explicit:
        fallback_seed = f"scenery, empty environment, {clean_explicit}, masterpiece, detailed background, no humans"
    elif loc_dna:
        fallback_seed = f"scenery, empty environment, {loc_dna}, masterpiece, detailed background, no humans"
    elif scene_desc:
        fallback_seed = f"scenery, empty environment, {scene_desc[:260]}, atmospheric lighting, no humans"
    else:
        fallback_seed = "scenery, empty environment, atmospheric lighting, detailed background, no humans"

    return scene_context, fallback_seed


def build_scene_background_prompt_with_llm(
    lm_client: Optional[Any],
    scene_context: str,
    fallback_prompt: str,
) -> str:
    """Uses LLM (Invariant #5: enable_thinking=False, id_slot=None) to compose an English environment-only prompt without people."""
    clean_context = (scene_context or "").strip()
    if not lm_client or not clean_context:
        return fallback_prompt

    messages = [
        {
            "role": "system",
            "content": (
                "You are an expert Stable Diffusion environment prompt writer. "
                "Based on the provided roleplay scene context, write a concise comma-separated list of English "
                "Stable Diffusion tags describing ONLY the physical environment, setting, architecture, objects, "
                "weather, and atmospheric lighting of this scene. "
                "STRICT RULES: Output ONLY English comma-separated tags. "
                "NEVER mention any people, characters, humans, faces, hands, bodies, silhouettes, crowds, or clothing. "
                "Do NOT write sentences, explanations, or quotes."
            ),
        },
        {
            "role": "user",
            "content": f"Scene context:\n{clean_context[:1200]}",
        },
    ]

    try:
        raw = lm_client.chat_completion(
            messages=messages,
            temperature=0.2,
            max_tokens=120,
            stream=False,
            emit_signal=False,
            enable_thinking=False,
            cache_prompt=False,
            id_slot=None,
        )
        cleaned = TextRegexFilter.strip_thought_blocks(str(raw or "")).strip()
        cleaned = re.sub(r'^(?:Tags|Prompt|Positive Prompt|Environment)[:\s]*', '', cleaned, flags=re.I)
        cleaned = cleaned.replace("`", "").replace('"', "").strip(" ,")
        if re.search(r'[\u0400-\u04ff]', cleaned):
            cleaned = re.sub(r'[^a-zA-Z0-9_, -]', '', cleaned).strip(" ,")
        if cleaned and len(cleaned) >= 6:
            return cleaned
    except Exception as e:
        logger.warning(f"[RoleplayFlow] LLM scene background prompt generation failed, using fallback: {e}")

    return fallback_prompt


def run_scene_background_pipeline(
    forge_client: Any,
    art_director: Any,
    lm_client: Optional[Any] = None,
    session_id: Optional[str] = None,
    preferred_style: Optional[str] = None,
    context_text: str = "",
    raw_fallback: str = "",
    output_dir: Optional[Path] = None,
    unload_after: bool = True,
) -> Dict[str, Any]:
    """
    Unified SSOT pipeline for generating roleplay scene backgrounds without humans.
    Shared by desktop RoleplayControllerMixin and mobile_server.
    """
    from services.model_router import normalize_model_choice
    from services.vram_arbiter import VRAMArbiter

    arbiter = VRAMArbiter.get_instance()
    if hasattr(arbiter, "cancel_llm_reload"):
        try:
            arbiter.cancel_llm_reload()
        except Exception:
            pass

    english_loc_prompt = build_scene_background_prompt_with_llm(lm_client, context_text, raw_fallback)
    available_models = forge_client.get_models() if forge_client is not None else []
    norm_style = normalize_model_choice(preferred_style) if preferred_style else None

    plan = art_director.build_scene_background_plan(
        location_prompt=english_loc_prompt,
        preferred_style=norm_style,
        available_models=available_models,
        session_id=session_id,
        lm_client=lm_client,
        use_visual_intent=False,
    )

    arbiter.release_llm_for_diffusion()

    kwargs = plan.to_forge_kwargs(output_dir=output_dir, session_id=session_id)
    if english_loc_prompt and "cloud_prompt" not in kwargs:
        kwargs["cloud_prompt"] = english_loc_prompt
    img_path = forge_client.text_to_image(**kwargs)

    if unload_after:
        try:
            arbiter.release_diffusion_for_llm()
        except Exception:
            pass
        if hasattr(arbiter, "schedule_llm_reload"):
            try:
                arbiter.schedule_llm_reload(delay=1.2)
            except Exception:
                pass

    return {
        "image_path": img_path,
        "plan": plan,
        "checkpoint": getattr(plan, "target_checkpoint", None),
        "is_scene_background": True,
        "location_prompt": english_loc_prompt,
    }


class RoleplayFlowControllerMixin:
    """Изолированный контроллер диалогового цикла и режиссуры ролевого режима (RP)."""

    @staticmethod
    def _should_trigger_roleplay_art(user_query: str) -> bool:
        """Deprecated: obsolete auto-art dialogue trigger."""
        return False

    @staticmethod
    def _get_roleplay_art_directive(
        target_model_id: str = "realistic", 
        target_model_desc: str = "", 
        companion_name: str = "",
        is_environment: bool = False,
        has_minor: bool = False
    ) -> str:
        """Deprecated: dialogue messages must not contain image prompt directives."""
        return ""

    def _run_roleplay_inference_deferred(self, *args, **kwargs):
        """Прокси к run_roleplay_inference_deferred с передачей self в качестве controller."""
        kwargs.setdefault("controller", self)
        if "lm_client" not in kwargs and hasattr(self, "lm_client"):
            kwargs["lm_client"] = self.lm_client
        return run_roleplay_inference_deferred(*args, **kwargs)

    def _enqueue_roleplay_llm_task(
        self,
        vision_content: Optional[List[Dict[str, Any]]] = None,
        art_guidance: Optional[str] = None
    ):
        """Формирует метаданные ролевой задачи и передаёт задачу в TaskQueue с отложенной сборкой (Deferred RAG)."""
        from utils.config_manager import ConfigManager, resolve_session_model

        _cfg_m = getattr(self, "app_config", None)
        _live_cfg = ConfigManager.load_config() or (_cfg_m if isinstance(_cfg_m, dict) else {})
        _curr_sess_obj = getattr(self, "current_session", None)
        _char_d = (_curr_sess_obj.get("character_data") or {}) if isinstance(_curr_sess_obj, dict) else {}
        _char_model = (
            _char_d.get("character_model") if isinstance(_char_d, dict)
            else getattr(_char_d, "character_model", None)
        )
        _fallback_model = (
            (self.lm_combo.currentText().strip() if hasattr(self, "lm_combo") and self.lm_combo else "")
            or _char_model
            or (_curr_sess_obj.get("model_id") if isinstance(_curr_sess_obj, dict) else "")
            or getattr(self, "active_lms_model", "")
            or (getattr(self.lm_client, "_last_loaded_model_id", None) if getattr(self, "lm_client", None) else None)
            or ""
        )
        model_name = resolve_session_model(
            _curr_sess_obj,
            mode="roleplay",
            cfg=_live_cfg,
            fallback_model=_fallback_model,
        )
        if model_name.startswith("default"):
            model_name = None

        _req = getattr(self, "_current_user_request", "")
        if not _req and hasattr(self, "chat_history") and self.chat_history:
            for _h in reversed(self.chat_history):
                if _h.get("role") == "user":
                    c = _h.get("content", "")
                    if isinstance(c, list):
                        _req = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text").strip()
                    else:
                        _req = str(c or "").strip()
                    break

        curr_sess_id = self.current_session.get("id") if self.current_session else None

        # Параметры сэмплинга ролевого режима (единый SSOT)
        _app_cfg = getattr(self, "app_config", None) if isinstance(getattr(self, "app_config", None), dict) else None
        from services.telemetry import resolve_context_limit
        _context_limit = resolve_context_limit(
            mode="roleplay",
            model_name=model_name,
            session=self.current_session,
            app_config=_app_cfg,
        )
        rp_params = build_roleplay_sampling_params(
            model_name=model_name,
            session=self.current_session,
            app_config=_app_cfg,
            context_limit=_context_limit,
        )
        from services.token_budget_manager import TokenBudgetManager
        free_vram = None
        if hasattr(self, "system_monitor") and self.system_monitor:
            try:
                free_vram = self.system_monitor.get_free_vram_mb()
            except Exception:
                free_vram = None
        roleplay_prompt_tokens = TokenBudgetManager.estimate_messages_tokens(getattr(self, "chat_history", []) or [])
        if _req and (not getattr(self, "chat_history", None) or self.chat_history[-1].get("content") != _req):
            roleplay_prompt_tokens += TokenBudgetManager.estimate_text_tokens(_req) + 5
        decision = TokenBudgetManager.calculate_context_budget(
            current_prompt_tokens=roleplay_prompt_tokens,
            mode="roleplay",
            free_vram_mb=free_vram,
            target_context_window=_context_limit.limit_tokens,
            model_name=model_name,
            configured_limit=_context_limit.limit_tokens,
            trim_threshold=int(rp_params.get("trim_threshold") or int(_context_limit.limit_tokens * 0.9)),
            response_reserve_tokens=int(rp_params.get("max_tokens") or 0),
            source=_context_limit.source,
        )

        llm_kwargs = {
            "user_prompt": _req,
            "prompt": _req,
            "session_id": curr_sess_id,
            "messages": None,
            "model": model_name,
            **rp_params,
            "history_limit": decision.history_limit,
            "stream": True,
            "vision_content": vision_content,
            "art_guidance": art_guidance,
            "character_card": getattr(self, "active_character", None),
            "controller": self,
            "lm_client": self.lm_client,
        }

        from utils.config_manager import is_cloud_model_ref
        task = InferenceTask(
            name="LLM Ответ",
            task_type="llm",
            func=self._run_roleplay_inference_deferred,
            kwargs=llm_kwargs,
            abort_fn=self.lm_client.abort,
            metadata={
                "is_roleplay": True,
                "has_vision": bool(vision_content),
                "model": model_name,
                "is_cloud_llm": is_cloud_model_ref(model_name),
                "session_id": curr_sess_id,
                "mode": "roleplay",
            }
        )

        logger.info(f"[RoleplayFlow] Задача инференса поставлена в очередь (Deferred RAG) [ID: {task.id}]")
        if hasattr(self, "_attach_telemetry_context"):
            self._attach_telemetry_context(
                task,
                curr_sess_id,
                context_limit_source=_context_limit.source,
            )
        self._active_tasks[task.id] = task
        # Инициализация потокового парсера мыслей <think>...</think>
        self._thought_stream_parser = ThoughtStreamParser()
        active_card = getattr(self, "active_character", getattr(self, "active_card", None))
        if hasattr(self, "_turn_bubble") and self._turn_bubble and hasattr(self._turn_bubble, "apply_thought_style"):
            self._turn_bubble.apply_thought_style(resolve_thought_style(active_card))
        self.is_busy = True
        if hasattr(self, "_stream_flush_timer") and self._stream_flush_timer and not self._stream_flush_timer.isActive():
            self._stream_flush_timer.start()
        self.task_queue.enqueue(task)

    def _handle_roleplay_llm_response(self, text: str):
        """Обрабатывает сгенерированный ответ ролевой модели, статус и извлечение сцены."""
        active_card = getattr(self, "active_character", getattr(self, "active_card", None))
        thought_style = resolve_thought_style(active_card)

        # 1. Финализация потокового парсера мыслей <think>...</think>
        thought_data = None
        if getattr(self, "_thought_stream_parser", None) is not None:
            rem_events = self._thought_stream_parser.finalize()
            if hasattr(self, "_turn_bubble") and self._turn_bubble:
                for ev_type, ev_data in rem_events:
                    if ev_type == "thought_chunk" and hasattr(self._turn_bubble, "append_thought_chunk"):
                        self._turn_bubble.append_thought_chunk(ev_data)
                    elif ev_type == "end_think" and hasattr(self._turn_bubble, "finalize_thought"):
                        self._turn_bubble.finalize_thought(
                            self._thought_stream_parser.duration,
                            self._thought_stream_parser.token_count
                        )
            thought_data = self._thought_stream_parser.get_thought_data()
            self._thought_stream_parser = None

        # Fallback спасения мыслей из текста (если ответ пришел не через стрим или теги остались в text)
        if thought_data is None and text:
            re_thought_body = r"<(think|analyze|thought|reasoning)>([\s\S]*?)(?:</\1>|$)"
            re_implicit_close = r"^([\s\S]*?)</(think|analyze|thought|reasoning)>"
            matches = list(re.finditer(re_thought_body, text, flags=re.IGNORECASE))
            if matches:
                th_parts = [m.group(2).strip() for m in matches if m.group(2).strip()]
                th_body = "\n\n".join(th_parts)
                if th_body:
                    thought_data = {
                        "content": th_body,
                        "duration": 0.0,
                        "token_count": max(1, len(th_body) // 4)
                    }
            else:
                imp_match = re.search(re_implicit_close, text, flags=re.IGNORECASE)
                if imp_match:
                    th_body = imp_match.group(1).strip()
                    if th_body:
                        thought_data = {
                            "content": th_body,
                            "duration": 0.0,
                            "token_count": max(1, len(th_body) // 4)
                        }

        # Применяем стиль мыслей и передаем thought_data текущему баблу, если он уже существует
        curr_bubble = getattr(self, "_turn_bubble", None)
        if curr_bubble is not None:
            if hasattr(curr_bubble, "apply_thought_style"):
                curr_bubble.apply_thought_style(thought_style)
            if thought_data and hasattr(curr_bubble, "set_thought_data"):
                curr_bubble.set_thought_data(
                    thought_data.get("content", ""),
                    thought_data.get("duration", 0.0),
                    thought_data.get("token_count", 0)
                )

        sess_id = self.current_session.get("id") if getattr(self, "current_session", None) else None
        fin = finalize_roleplay_turn_output(
            raw_text=text,
            session_id=sess_id,
            user_query=getattr(self, "_current_user_request", ""),
            selected_forge_checkpoint=getattr(self, "selected_forge_checkpoint", None),
            character_card=active_card,
        )
        text = fin["text"]
        extracted_image_prompt = fin["extracted_image_prompt"]

        sender_name = self.active_character.name if (hasattr(self, "active_character") and self.active_character) else "Персонаж"
        avatar = self.active_character.avatar_path if (hasattr(self, "active_character") and self.active_character) else None

        msg_widget = getattr(self, "_turn_bubble", None)
        if msg_widget is not None:
            try:
                msg_widget.set_text(text)
            except (RuntimeError, AttributeError):
                msg_widget = None

        if msg_widget is None:
            try:
                msg_widget = self._append_message(sender_name, text, is_user=False, avatar_path=avatar)
                self._turn_bubble = msg_widget
            except Exception as e:
                logger.warning(f"[RPFlow] Ошибка отображения бабла: {e}")
                return

        if thought_data and msg_widget is not None:
            if hasattr(msg_widget, "apply_thought_style"):
                msg_widget.apply_thought_style(thought_style)
            if hasattr(msg_widget, "set_thought_data"):
                msg_widget.set_thought_data(
                    thought_data.get("content", ""),
                    thought_data.get("duration", 0.0),
                    thought_data.get("token_count", 0)
                )

        self._sync_turn(role="assistant", content=text, replace_last=True, mode="roleplay", thought=thought_data)
        if hasattr(self, "_check_mode_lock"):
            self._check_mode_lock()

        # Обработка визуального кадра сцены
        if extracted_image_prompt:
            v_intent = fin["visual_intent"]
            pref_style = fin["preferred_style"]

            if v_intent is not None:
                raw_prompt = v_intent.prompt
                active_c_name = getattr(self.active_character, "name", None)
                msg_widget.visual_intent = v_intent
                msg_widget.art_source = "inline_tag"
                if hasattr(msg_widget, "set_scene_art_state"):
                    msg_widget.set_scene_art_state(is_ready=True, cue_text=raw_prompt)
                auto_art = getattr(self, "app_config", {}).get("auto_generate_art", False)

                from services.service_state import service_is_online
                if auto_art and service_is_online(self, "forge", "pill_forge"):
                    self._on_scene_art_requested(
                        visual_intent=v_intent,
                        widget=msg_widget,
                        preferred_style=pref_style,
                        character_name=active_c_name
                    )
                else:
                    def _trigger_art(v=v_intent, w=msg_widget, s=pref_style, c=active_c_name):
                        self._on_scene_art_requested(
                            visual_intent=v, widget=w, preferred_style=s, character_name=c
                        )
                    msg_widget.add_art_proposal_chip(raw_prompt, _trigger_art)

            else:
                if hasattr(msg_widget, "set_scene_art_state"):
                    msg_widget.set_scene_art_state(is_ready=False)
        else:
            if hasattr(msg_widget, "set_scene_art_state"):
                msg_widget.set_scene_art_state(is_ready=False)

        self._turn_bubble = None
        # Анализ сцены и извлечение памяти запускаются на каждом ходе независимо от арта
        self._trigger_roleplay_memory_extraction()
        self._current_user_request = ""

    def _trigger_roleplay_memory_extraction(self):
        """Асинхронно извлекает NPC, локации и факты сцены через RPCastExtractor."""
        if getattr(self, "_is_initializing", False) or getattr(self, "_is_switching_session", False):
            return
        if not getattr(self, "chat_history", None) or len(self.chat_history) < 2:
            return

        sess_id = self.current_session.get("id") if getattr(self, "current_session", None) else None
        if not sess_id:
            return

        messages = self.current_session.get("messages", []) if self.current_session else []
        if len(messages) < 2:
            return

        sess_persona_id = self.current_session.get("user_persona_id")
        active_p = SessionManager.get_active_user_persona(is_roleplay=True, session_persona_id=sess_persona_id)
        u_name = active_p.get("name") or "Игрок"
        c_name = getattr(self.active_character, "name", "Спутница") if hasattr(self, "active_character") and self.active_character else "Спутница"
        is_env = getattr(self.active_character, "is_environment", False) if hasattr(self, "active_character") and self.active_character else False

        RPCastExtractor.extract_cast_async(
            messages,
            session_id=sess_id,
            lm_client=self.lm_client,
            context=self,
            user_name=u_name,
            companion_name=c_name,
            is_environment=is_env
        )

    def _on_scene_visual_intent_ready(self, session_id: str, visual_intent: Any):
        """Реактивный колбэк при готовности визуального кадра сцены из RPCastExtractor."""
        if not visual_intent:
            return

        v_intent = VisualIntent.from_dict(visual_intent) if isinstance(visual_intent, dict) else visual_intent
        if not v_intent or not getattr(v_intent, "prompt", None):
            return

        cur_id = self.current_session.get("id") if getattr(self, "current_session", None) else None
        if cur_id != session_id:
            return

        target_msg_id = v_intent.get("message_id") if isinstance(v_intent, dict) else getattr(v_intent, "message_id", None)
        target_widget = None
        if hasattr(self, "chat_layout") and self.chat_layout:
            for i in reversed(range(self.chat_layout.count())):
                item = self.chat_layout.itemAt(i)
                w = item.widget() if item else None
                if w and isinstance(w, ChatMessageWidget) and not getattr(w, "is_user", True):
                    if target_msg_id:
                        if getattr(w, "message_id", None) == target_msg_id:
                            target_widget = w
                            break
                    else:
                        target_widget = w
                        break

        if not target_widget:
            return

        if getattr(target_widget, "art_source", None) == "inline_tag":
            logger.debug("[RPFlow] Пропуск кадра от экстрактора: в сообщении уже активен арт из тега [IMAGE_PROMPT].")
            return

        target_widget.visual_intent = v_intent
        target_widget.art_source = "extractor"

        # Активация кнопки арт-сцены: кадр готов к рендеру
        if hasattr(target_widget, "set_scene_art_state"):
            target_widget.set_scene_art_state(is_ready=True, cue_text=v_intent.prompt)
        elif hasattr(target_widget, "set_scene_art_busy"):
            target_widget.set_scene_art_busy(False)

        # Синхронизация с историей сообщений на диске
        if self.current_session and "messages" in self.current_session:
            for m in reversed(self.current_session["messages"]):
                if not m.get("is_user") and m.get("role") != "user":
                    m["visual_intent"] = v_intent.to_dict() if hasattr(v_intent, "to_dict") else visual_intent
                    break
            SessionManager.save_session(self.current_session, trigger_memory=False)

        if hasattr(self, "_pending_scene_art_request") and self._pending_scene_art_request:
            pending = self._pending_scene_art_request
            self._pending_scene_art_request = None
            self._on_scene_art_requested(
                visual_intent=v_intent,
                widget=pending.get("widget") or target_widget,
                preferred_style=pending.get("preferred_style"),
                character_name=pending.get("character_name")
            )
            return

        auto_art = getattr(self, "app_config", {}).get("auto_generate_art", False)
        from services.service_state import service_is_online
        if auto_art and service_is_online(self, "forge", "pill_forge"):
            self._on_scene_art_requested(visual_intent=v_intent, widget=target_widget)
        else:
            if hasattr(target_widget, "add_art_proposal_chip"):
                def _trigger_scene_art(v=v_intent, w=target_widget):
                    self._on_scene_art_requested(visual_intent=v, widget=w)
                target_widget.add_art_proposal_chip(v_intent.prompt, _trigger_scene_art)


    def _on_scene_visual_prompt_extracted(self, visual_prompt: str, session_id: str):
        if not visual_prompt:
            return
        v_intent = VisualIntent(
            prompt=visual_prompt.strip(),
            target_subject=TargetSubject.COMPANION,
            user_neg="",
            suggested_model=None,
            seed=-1,
            session_id=session_id,
            mode="roleplay"
        )
        self._on_scene_visual_intent_ready(session_id, v_intent)

    def _generate_ephemeral_rp_art_prompt(self, sess_id: Optional[str], last_assistant_message: str, target_model_id: Optional[str] = None) -> Any:
        """Прокси к SSOT-функции generate_ephemeral_rp_art_prompt."""
        active_char = self.active_character if (hasattr(self, "active_character") and self.active_character) else None
        return generate_ephemeral_rp_art_prompt(
            sess_id=sess_id,
            last_assistant_message=last_assistant_message,
            lm_client=getattr(self, "lm_client", None),
            character_card=active_char,
            target_model_id=target_model_id,
            active_model=getattr(self, "active_lms_model", None),
        )

"""
Background Idle User Dossier Consolidator for NeonRoute.
Synthesizes active atomic facts from MemoryDB into a compact user_dossier
strictly during user idle when GPUOwner.LLM (or configured Cloud API model) is active and no tasks are pending.
Supports instant preemptive cancellation via task.is_aborted without touching global lm_client state.
"""

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from services.memory_db import (
    DOSSIER_SECTION_LABELS,
    LEGACY_DOSSIER_KEY_MAP,
    MemoryDB,
    extract_canonical_dossier_sections,
    memory_db as global_memory_db,
)
from services.task_queue import InferenceTask, get_task_queue
from services.vram_arbiter import GPUOwner, VRAMArbiter

logger = logging.getLogger("NeonRoute.MemoryConsolidator")

CONSOLIDATION_SYSTEM_PROMPT = (
    "Ты — аналитический модуль консолидации профиля пользователя. "
    "На основе списка активных фактов о пользователе сформируй предельно краткое, ёмкое структурированное досье "
    "в JSON-формате с четырьмя полями: profile_context, goals_plans, interests_preferences, manual_summary. "
    "Категории: "
    "1) profile_context («Профиль и среда»): профессия, график работы/дня, город/быт, ОС/устройства/инструменты — строго если явно упоминались; "
    "2) goals_plans («Дела и планы»): текущие задачи, проекты, поездки, цели; "
    "3) interests_preferences («Интересы и предпочтения»): вкусы, хобби, игры, книги, эстетика, привычки, табу; "
    "4) manual_summary («Дополнительно»): личные заметки, особенности и ручные заметки пользователя. "
    "Пиши на русском языке, телеграфным стилем, без воды и вводных слов (максимум 1–2 коротких предложения, до 240 символов на поле). "
    "Если по какой-либо из 4 категорий в фактах нет прямых сведений — оставь поле пустым (\"\"). "
    "Не переноси игры, хобби или бытовые привычки в \"Профиль и среда\"."
)

CONSOLIDATION_JSON_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "user_dossier_consolidation",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "profile_context": {"type": "string"},
                "goals_plans": {"type": "string"},
                "interests_preferences": {"type": "string"},
                "manual_summary": {"type": "string"},
            },
            "required": ["profile_context", "goals_plans", "interests_preferences", "manual_summary"],
            "additionalProperties": False,
        },
    },
}

_PENDING_BLOCKING_TASK_TYPES = (
    "llm",
    "image",
    "scene_art",
    "scene_background",
    "tts",
    "file",
    "translation",
    "memory",
)


class MemoryConsolidator:
    """Синглтон фоновой консолидации портрета пользователя в простое."""

    IDLE_CONSOLIDATION_DELAY_SEC: float = 90.0
    _instance: Optional["MemoryConsolidator"] = None

    def __init__(self, db: Optional[MemoryDB] = None):
        self._db = db

    @classmethod
    def get_instance(cls) -> "MemoryConsolidator":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _get_db(self) -> MemoryDB:
        return self._db or global_memory_db

    @staticmethod
    def _resolve_cloud_consolidation_target() -> Tuple[bool, Optional[str], Optional[str]]:
        """
        Определяет, должна ли фоновая консолидация идти через облачный API.
        Возвращает (is_cloud, error_reason_if_blocked, explicit_cloud_model_ref).
        """
        try:
            from utils.config_manager import (
                ConfigManager,
                get_active_cloud_config,
                is_cloud_api_enabled,
                is_cloud_model_ref,
                resolve_cloud_config_for_ref,
            )
            cfg = ConfigManager.load_config()
            if is_cloud_api_enabled(cfg):
                if get_active_cloud_config(cfg) is None:
                    return True, "cloud_config_incomplete", None
                return True, None, None

            from services.vram_arbiter import resolve_active_llm_target
            resolved_model, _, _, _ = resolve_active_llm_target(mode="assistant")
            if is_cloud_model_ref(resolved_model):
                if resolve_cloud_config_for_ref(resolved_model, cfg) is None:
                    return True, "cloud_config_incomplete", None
                return True, None, resolved_model
        except Exception:
            pass
        return False, None, None

    def can_run_consolidation(
        self,
        ignore_idle_timer: bool = False,
        current_task: Optional[InferenceTask] = None,
    ) -> Tuple[bool, str]:
        """
        Проверяет все инварианты безопасности перед запуском фоновой консолидации:
        - dirty-флаг в SQLite
        - для локальной модели: GPUOwner.LLM (не выгружает Forge) и модель загружена в VRAM
        - для облачной модели (cloud_api.enabled или cloud::... в режиме Ассистент): валидная облачная конфигурация (без требования GPUOwner.LLM)
        - очередь задач пуста
        - прошло >= IDLE_CONSOLIDATION_DELAY_SEC (90 с) с последней активности (если ignore_idle_timer=False)
        """
        db = self._get_db()
        if not db.is_dossier_dirty():
            return False, "dossier_not_dirty"

        is_cloud, cloud_err, _ = self._resolve_cloud_consolidation_target()
        if cloud_err:
            return False, cloud_err

        arbiter = VRAMArbiter.get_instance()
        lm_client = getattr(arbiter, "lm_client", None)
        if lm_client is None:
            return False, "lm_client_missing"

        if not is_cloud:
            if arbiter.current_owner != GPUOwner.LLM:
                return False, f"gpu_owner_is_{arbiter.current_owner.value}"

            if getattr(lm_client, "_is_model_unloaded", False) is True:
                return False, "llm_unloaded"

            model_id = getattr(lm_client, "_last_loaded_model_id", None)
            if not model_id:
                return False, "no_active_model_id"
            try:
                if not lm_client.is_model_loaded(model_id):
                    return False, "model_not_loaded"
            except Exception:
                return False, "model_check_failed"

        tq = get_task_queue()
        if tq is None or not getattr(tq, "_running", True):
            return False, "task_queue_unavailable"
        active_task = getattr(tq, "current_task", None)
        if active_task is not None:
            is_self_task = current_task is not None and (
                active_task is current_task
                or getattr(active_task, "task_type", None) == "memory_consolidation"
            )
            if not is_self_task:
                return False, "task_queue_busy"
        if tq.has_pending_tasks(_PENDING_BLOCKING_TASK_TYPES):
            return False, "pending_tasks_present"

        if not ignore_idle_timer:
            idle_elapsed = time.monotonic() - arbiter.last_user_activity_ts
            if idle_elapsed < self.IDLE_CONSOLIDATION_DELAY_SEC:
                return False, f"idle_too_short_{idle_elapsed:.1f}s"

        return True, "ok"

    @staticmethod
    def _parse_dossier_json(raw_resp: str) -> Dict[str, str]:
        clean = re.sub(r"<think>[\s\S]*?</think>", "", str(raw_resp or ""), flags=re.IGNORECASE)
        clean = re.sub(r"</think>", "", clean, flags=re.IGNORECASE)
        clean = re.sub(r"<think>[\s\S]*$", "", clean, flags=re.IGNORECASE).strip()

        parsed: Any = None
        try:
            parsed = json.loads(clean)
        except json.JSONDecodeError:
            s_idx = clean.find("{")
            e_idx = clean.rfind("}")
            if s_idx != -1 and e_idx > s_idx:
                try:
                    parsed = json.loads(clean[s_idx : e_idx + 1])
                except Exception:
                    parsed = None

        if not isinstance(parsed, dict):
            return {}

        out: Dict[str, str] = {}
        for key, _ in DOSSIER_SECTION_LABELS:
            val = parsed.get(key)
            if isinstance(val, str):
                out[key] = val.strip()
        for legacy_key, canonical_key in LEGACY_DOSSIER_KEY_MAP.items():
            if not out.get(canonical_key) and isinstance(parsed.get(legacy_key), str):
                out[canonical_key] = parsed[legacy_key].strip()
        return out

    def run_consolidation_task(self, task: InferenceTask) -> None:
        """Выполняет фоновую консолидацию досье в потоке TaskQueueWorker с TOCTOU-защитой."""
        t0 = time.monotonic()
        ok, skip_reason = self.can_run_consolidation(ignore_idle_timer=True, current_task=task)
        if task.is_aborted.is_set():
            return
        if not ok:
            logger.info(f"[MemoryConsolidator] Пропуск задачи на старте: {skip_reason}")
            tq = get_task_queue()
            if tq is not None and getattr(tq, "_running", True) and self._get_db().is_dossier_dirty():
                VRAMArbiter.get_instance().schedule_idle_consolidation()
            return

        db = self._get_db()
        facts = db.get_active_facts_for_consolidation(limit=30)
        if not facts:
            db.clear_dossier_dirty()
            return

        arbiter = VRAMArbiter.get_instance()
        lm_client = getattr(arbiter, "lm_client", None)
        if lm_client is None:
            return

        logger.info(f"[MemoryConsolidator] Старт фоновой консолидации портрета | активных_фактов={len(facts)}")

        facts_block = "\n".join(
            f"- [{f.get('category', 'general')}] {f.get('fact', '')}" for f in facts if f.get("fact")
        )
        existing_summary = db.get_editable_knowledge_summary()
        user_payload = f"Активные факты о пользователе:\n{facts_block}"
        if existing_summary:
            user_payload = (
                f"Текущее сохранённое досье (возьми за основу и аккуратно актуализируй, "
                f"не теряя важные ручные детали):\n{existing_summary}\n\n{user_payload}"
            )
        req_messages = [
            {"role": "system", "content": CONSOLIDATION_SYSTEM_PROMPT},
            {"role": "user", "content": user_payload},
        ]

        _, _, cloud_model_ref = self._resolve_cloud_consolidation_target()
        call_kwargs: Dict[str, Any] = {
            "messages": req_messages,
            "temperature": 0.2,
            "max_tokens": 1500,
            "stream": True,
            "emit_signal": False,
            "enable_thinking": False,
            "id_slot": None,
            "purpose": "memory_dossier_consolidation",
            "abort_event": task.is_aborted,
            "abort_reason": lambda: task.abort_reason,
            "response_format": CONSOLIDATION_JSON_SCHEMA,
        }
        if cloud_model_ref:
            call_kwargs["model"] = cloud_model_ref

        raw_resp = ""
        try:
            raw_resp = lm_client.chat_completion(**call_kwargs)
        except InterruptedError:
            elapsed = time.monotonic() - t0
            logger.info(
                f"[MemoryConsolidator] Задача прервана | причина: {task.abort_reason or 'user_activity'} | "
                f"потрачено: {elapsed:.2f}s | прогресс сброшен до следующего простоя"
            )
            return
        except Exception as _e_schema:
            logger.debug(f"[MemoryConsolidator] Structured outputs fallback: {_e_schema}")
            if task.is_aborted.is_set():
                return
            fallback_kwargs = dict(call_kwargs)
            fallback_kwargs.pop("response_format", None)
            try:
                raw_resp = lm_client.chat_completion(**fallback_kwargs)
            except InterruptedError:
                elapsed = time.monotonic() - t0
                logger.info(
                    f"[MemoryConsolidator] Задача прервана | причина: {task.abort_reason or 'user_activity'} | "
                    f"потрачено: {elapsed:.2f}s | прогресс сброшен до следующего простоя"
                )
                return
            except Exception as _e_raw:
                logger.warning(
                    f"[MemoryConsolidator] Ошибка фоновой консолидации (dossier_dirty сохранён): {_e_raw}"
                )
                return

        if task.is_aborted.is_set():
            elapsed = time.monotonic() - t0
            logger.info(
                f"[MemoryConsolidator] Задача прервана | причина: {task.abort_reason or 'user_activity'} | "
                f"потрачено: {elapsed:.2f}s | прогресс сброшен до следующего простоя"
            )
            return

        parsed_sections = self._parse_dossier_json(raw_resp)
        if not parsed_sections:
            logger.warning("[MemoryConsolidator] Не удалось распарсить JSON досье; dossier_dirty сохранён.")
            return

        existing_entries = db.get_dossier_entries()
        existing_sections = extract_canonical_dossier_sections(existing_entries)
        for key, _ in DOSSIER_SECTION_LABELS:
            limit = 400 if key == "manual_summary" else 240
            new_text = str(parsed_sections.get(key) or "").strip()
            if new_text:
                db.upsert_dossier_entry(key, {"text": new_text[:limit]})
            else:
                # Non-Destructive Merge: сохраняем прежнее непустое значение (включая legacy)
                prev_text = existing_sections.get(key, "")
                if prev_text:
                    db.upsert_dossier_entry(key, {"text": prev_text[:limit]})

        db.delete_dossier_keys(tuple(LEGACY_DOSSIER_KEY_MAP.keys()))
        db.clear_dossier_dirty()
        elapsed = time.monotonic() - t0
        logger.info(f"[MemoryConsolidator] Портрет обновлён за {elapsed:.2f}s")

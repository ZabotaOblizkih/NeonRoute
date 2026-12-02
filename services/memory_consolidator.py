"""
Background Idle User Dossier Consolidator for NeonRoute.
Synthesizes active atomic facts from MemoryDB into a compact user_dossier
strictly during user idle when GPUOwner.LLM is active and no tasks are pending.
Supports instant preemptive cancellation via task.is_aborted without touching global lm_client state.
"""

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from services.memory_db import MemoryDB, memory_db as global_memory_db
from services.task_queue import InferenceTask, get_task_queue
from services.vram_arbiter import GPUOwner, VRAMArbiter

logger = logging.getLogger("NeonRoute.MemoryConsolidator")

CONSOLIDATION_SYSTEM_PROMPT = (
    "Ты — аналитический модуль консолидации профиля пользователя. "
    "На основе списка активных фактов о пользователе сформируй предельно краткое, ёмкое структурированное досье "
    "в JSON-формате с тремя полями: stack_hardware, projects_goals, preferences_taboos. "
    "Пиши на русском языке, телеграфным стилем, без воды и вводных слов. "
    "Каждое поле — максимум 1–2 коротких предложения (до 240 символов). "
    "Если по какой-то категории фактов нет, верни пустую строку \"\"."
)

CONSOLIDATION_JSON_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "user_dossier_consolidation",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "stack_hardware": {"type": "string"},
                "projects_goals": {"type": "string"},
                "preferences_taboos": {"type": "string"},
            },
            "required": ["stack_hardware", "projects_goals", "preferences_taboos"],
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

    def can_run_consolidation(self, ignore_idle_timer: bool = False) -> Tuple[bool, str]:
        """
        Проверяет все инварианты безопасности перед запуском фоновой консолидации:
        - dirty-флаг в SQLite
        - GPUOwner.LLM (не выгружает Forge)
        - активная LLM уже загружена в VRAM
        - очередь задач пуста
        - прошло >= IDLE_CONSOLIDATION_DELAY_SEC с последней активности (если ignore_idle_timer=False)
        """
        db = self._get_db()
        if not db.is_dossier_dirty():
            return False, "dossier_not_dirty"

        arbiter = VRAMArbiter.get_instance()
        if arbiter.current_owner != GPUOwner.LLM:
            return False, f"gpu_owner_is_{arbiter.current_owner.value}"

        lm_client = getattr(arbiter, "lm_client", None)
        if lm_client is None:
            return False, "lm_client_missing"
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
        if tq.current_task is not None:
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
        for key in ("stack_hardware", "projects_goals", "preferences_taboos"):
            val = parsed.get(key)
            if isinstance(val, str):
                out[key] = val.strip()
        return out

    def run_consolidation_task(self, task: InferenceTask) -> None:
        """Выполняет фоновую консолидацию досье в потоке TaskQueueWorker с TOCTOU-защитой."""
        t0 = time.monotonic()
        ok, skip_reason = self.can_run_consolidation(ignore_idle_timer=True)
        if not ok or task.is_aborted.is_set():
            logger.debug(f"[MemoryConsolidator] Пропуск задачи на старте: {skip_reason}")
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

        try:
            raw_resp = lm_client.chat_completion(
                messages=req_messages,
                temperature=0.2,
                max_tokens=350,
                stream=True,
                emit_signal=False,
                enable_thinking=False,
                id_slot=None,
                purpose="memory_dossier_consolidation",
                abort_event=task.is_aborted,
                abort_reason=lambda: task.abort_reason,
                response_format=CONSOLIDATION_JSON_SCHEMA,
            )
        except InterruptedError:
            elapsed = time.monotonic() - t0
            logger.info(
                f"[MemoryConsolidator] Задача прервана | причина: {task.abort_reason or 'user_activity'} | "
                f"потрачено: {elapsed:.2f}s | прогресс сброшен до следующего простоя"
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
        for key in ("stack_hardware", "projects_goals", "preferences_taboos"):
            new_text = str(parsed_sections.get(key) or "").strip()
            if new_text:
                db.upsert_dossier_entry(key, {"text": new_text[:240]})
            else:
                # Non-Destructive Merge: сохраняем прежнее непустое значение
                prev_raw = (existing_entries.get(key) or {}).get("value")
                prev_text = ""
                if isinstance(prev_raw, dict):
                    prev_text = str(prev_raw.get("text") or "").strip()
                elif isinstance(prev_raw, str):
                    prev_text = prev_raw.strip()
                if prev_text:
                    db.upsert_dossier_entry(key, {"text": prev_text[:240]})

        db.clear_dossier_dirty()
        elapsed = time.monotonic() - t0
        logger.info(f"[MemoryConsolidator] Портрет обновлён за {elapsed:.2f}s")

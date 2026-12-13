import logging
import os
import threading
import time
from enum import Enum
from typing import Optional, Any, Dict, Tuple

logger = logging.getLogger("NeonRoute.VRAMArbiter")


def resolve_active_llm_target(
    session_id: Optional[str] = None,
    mode: Optional[str] = None,
    fallback_model: Optional[str] = None,
) -> Tuple[str, int, bool, bool]:
    """Определяет целевую LLM-модель и длину контекста без привязки к GUI-окну."""
    try:
        from utils.config_manager import ConfigManager
        app_config = ConfigManager.load_config() or {}
    except Exception:
        app_config = {}

    session_data: Optional[Dict[str, Any]] = None
    if session_id:
        try:
            from services.session_manager import SessionManager
            session_data = SessionManager.load_session(session_id)
        except Exception:
            session_data = None

    eff_mode = str(mode or (session_data.get("mode") if isinstance(session_data, dict) else "") or "assistant").strip().lower()
    is_rp = eff_mode == "roleplay"
    is_eng = (not is_rp) and (
        eff_mode in ("engineer", "engineering")
        or (isinstance(session_data, dict) and str(session_data.get("type", "")).lower() == "engineering")
    )

    from utils.config_manager import get_active_cloud_config, is_cloud_api_enabled
    if is_cloud_api_enabled(app_config):
        cloud_cfg = get_active_cloud_config(app_config) or {}
        raw_cloud = app_config.get("cloud_api") if isinstance(app_config, dict) else {}
        cloud_model_id = str(cloud_cfg.get("model_id") or (raw_cloud or {}).get("model_id") or "").strip()
        try:
            cloud_ctx = max(4096, int(cloud_cfg.get("context_length") or (raw_cloud or {}).get("context_length") or 65536))
        except (ValueError, TypeError):
            cloud_ctx = 65536
        target_ref = f"cloud::{cloud_model_id}" if cloud_model_id else "cloud::"
        return target_ref, cloud_ctx, is_eng, is_rp

    if is_eng:
        target_model = app_config.get("engineer_model_name") or app_config.get("engineer_model")
        ctx_len = int(app_config.get("context_length_engineer", 28672) or 28672)
    elif is_rp:
        char_data = (session_data.get("character_data") or {}) if isinstance(session_data, dict) else {}
        target_model = (
            char_data.get("character_model")
            or app_config.get("rp_model_name")
            or (session_data.get("model_id") if isinstance(session_data, dict) else None)
            or app_config.get("active_model")
        )
        ctx_len = int(app_config.get("context_length_roleplay", 24576) or 24576)
    else:
        target_model = (
            app_config.get("assistant_model_name")
            or (session_data.get("model_id") if isinstance(session_data, dict) else None)
            or app_config.get("active_model")
        )
        ctx_len = int(app_config.get("context_length_assistant", 14336) or 14336)

    target_model = str(target_model or "").strip()
    if (not target_model or target_model.startswith("default")) and fallback_model:
        target_model = str(fallback_model).strip()

    if target_model:
        try:
            from services.layer_budgeter import LayerBudgeter
            ctx_len = int(LayerBudgeter.get_effective_model_context(target_model) or ctx_len)
        except Exception:
            pass

    return target_model, ctx_len, is_eng, is_rp


class GPUOwner(str, Enum):
    NONE = "none"
    LLM = "llm"
    DIFFUSION = "diffusion"


class VRAMArbiter:
    """
    Централизованный арбитр видеопамяти для систем с 8 ГБ VRAM (RTX 5050 / RTX 4060).
    Исключает конфликты за память между языковыми моделями (Qwen 7B) и диффузией (SD WebUI Forge).
    Гарантирует детерминированное освобождение ресурсов перед началом инференса.
    """
    _instance: Optional["VRAMArbiter"] = None

    def __init__(self, lm_client: Optional[Any] = None, forge_client: Optional[Any] = None):
        self.lm_client = lm_client
        self.forge_client = forge_client
        self._current_owner: GPUOwner = GPUOwner.NONE
        self._last_diffusion_release_ts: float = 0.0
        self._lock = threading.RLock()
        self._reload_timer: Optional[threading.Timer] = None
        self._reload_generation: int = 0
        self._last_user_activity_ts: float = time.monotonic()
        self._idle_timer: Optional[threading.Timer] = None
        self._idle_generation: int = 0

    @property
    def current_owner(self) -> GPUOwner:
        return self._current_owner

    @property
    def last_user_activity_ts(self) -> float:
        return self._last_user_activity_ts

    @classmethod
    def get_instance(cls) -> "VRAMArbiter":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def set_clients(self, lm_client: Any, forge_client: Any):
        """Регистрирует клиентов инференса в арбитре."""
        self.lm_client = lm_client
        self.forge_client = forge_client

    def prepare_for_task(self, task_type: str, metadata: Optional[dict] = None) -> None:
        """
        Синхронно вызывается внутри рабочего потока TaskQueueWorker перед выполнением задачи.
        Гарантирует, что GPU подготовлен под целевой тип инференса.
        """
        with self._lock:
            meta = metadata or {}

            # ── 1. ЗАДАЧИ ЯЗЫКОВОЙ МОДЕЛИ (LLM, Текстовый диалог, Перевод, Инженер) ──
            if task_type in ("llm", "translation", "file") or meta.get("is_ephemeral_doc"):
                from utils.config_manager import is_cloud_api_enabled, is_cloud_model_ref
                is_target_cloud = bool(
                    meta.get("is_cloud_llm")
                    or is_cloud_api_enabled()
                    or is_cloud_model_ref(meta.get("model"))
                )
                if not is_target_cloud and not meta.get("model"):
                    try:
                        resolved_m, _, _, _ = resolve_active_llm_target(
                            session_id=meta.get("session_id"),
                            mode=meta.get("mode"),
                        )
                        is_target_cloud = is_cloud_model_ref(resolved_m)
                    except Exception:
                        pass
                if is_target_cloud:
                    logger.debug(
                        f"[VRAMArbiter] Пропуск выгрузки Forge и смены GPUOwner для '{task_type}': активен облачный API."
                    )
                    return

                if self._current_owner != GPUOwner.LLM:
                    old_owner = self._current_owner
                    t0 = time.monotonic()
                    self._release_forge_vram(
                        wait_stabilization=True,
                        was_diffusion=(old_owner == GPUOwner.DIFFUSION),
                    )
                    self._current_owner = GPUOwner.LLM
                    dt_ms = (time.monotonic() - t0) * 1000
                    from services.layer_budgeter import LayerBudgeter
                    used_vram = LayerBudgeter.get_current_used_vram_mb()
                    logger.info(
                        f"[VRAMArbiter] Смена GPUOwner: {old_owner.value} -> {self._current_owner.value} | "
                        f"Инициатор: task_type='{task_type}' | VRAM used={used_vram:.1f} MB | Время переключения: {dt_ms:.1f}мс"
                    )

            # ── 2. ЗАДАЧИ ДИФФУЗИИ (Forge txt2img, scene_art, scene_background) ──
            elif task_type in ("image", "scene_art", "scene_background"):
                from utils.config_manager import is_cloud_image_enabled
                if is_cloud_image_enabled():
                    logger.debug(
                        f"[VRAMArbiter] Пропуск выгрузки локальной LLM для '{task_type}': активен облачный Image API."
                    )
                    return
                if meta.get("needs_llm_prompt_gen"):
                    logger.info("[VRAMArbiter] Пропуск предварительной выгрузки LLM: сначала требуется генерация арт-промта в РП.")
                    return
                self.release_llm_for_diffusion()

            # ── 3. СЕРВИСНЫЕ И CPU ЗАДАЧИ (Memory, File/Sandbox, TTS) ──
            else:
                # Не требуют монопольной смены владельца GPU
                pass

    def release_llm_for_diffusion(self) -> bool:
        """Гарантированно выгружает LLM из VRAM в RAM и ожидает освобождения памяти драйвером перед стартом Forge."""
        from utils.config_manager import is_cloud_image_enabled
        if is_cloud_image_enabled():
            logger.debug("[VRAMArbiter] Облачный Image API: локальная LLM не выгружается из VRAM.")
            return True

        with self._lock:
            if self._current_owner == GPUOwner.DIFFUSION:
                lm_unloaded = getattr(self.lm_client, "_is_model_unloaded", False) is True
                pm = getattr(self.lm_client, "process_manager", None)
                pm_evicted = False
                if pm is not None:
                    state = getattr(pm, "_server_state", None)
                    state_val = getattr(state, "value", state)
                    if state_val in ("EVICTED_FOR_FORGE", "STOPPED"):
                        pm_evicted = True
                if lm_unloaded or pm_evicted:
                    logger.debug("[VRAMArbiter] LLM уже выгружен и GPU принадлежит DIFFUSION — пропуск повторной выгрузки.")
                    return True

            old_owner = self._current_owner
            t0 = time.monotonic()
            from utils.config_manager import is_cloud_api_enabled
            pm = getattr(self.lm_client, "process_manager", None) if self.lm_client else None
            pm_running = bool(pm and hasattr(pm, "is_lm_studio_running") and pm.is_lm_studio_running())
            if is_cloud_api_enabled() and self._current_owner != GPUOwner.LLM and not pm_running:
                logger.debug("[VRAMArbiter] Облачный режим: локальная LLM не запущена, выгрузка пропущена.")
            elif self.lm_client and hasattr(self.lm_client, "unload_models_cli"):
                logger.info("[VRAMArbiter] Синхронная выгрузка LLM перед стартом диффузии...")
                self.lm_client.unload_models_cli()
            if self.forge_client:
                self.forge_client._last_vram_wait_ts = 0.0
                if hasattr(self.forge_client, "_wait_for_vram_clear"):
                    self.forge_client._wait_for_vram_clear()
            self._current_owner = GPUOwner.DIFFUSION
            dt_ms = (time.monotonic() - t0) * 1000
            from services.layer_budgeter import LayerBudgeter
            used_vram = LayerBudgeter.get_current_used_vram_mb()
            logger.info(
                f"[VRAMArbiter] Смена GPUOwner: {old_owner.value} -> {self._current_owner.value} | "
                f"Инициатор: release_llm_for_diffusion | VRAM used={used_vram:.1f} MB | Время: {dt_ms:.1f}мс"
            )
            return True

    def _release_forge_vram(self, force: bool = False, wait_stabilization: bool = True, was_diffusion: bool = False):
        if not self.forge_client:
            return
        if not force and getattr(self.forge_client, "_checkpoint_unloaded", False) is True:
            logger.debug("[VRAMArbiter] Чекпоинт Forge уже выгружен (_checkpoint_unloaded=True) — пропуск повторного запроса.")
            if wait_stabilization and was_diffusion:
                self._wait_for_vram_stabilization()
            return
        is_ready = False
        try:
            is_ready = self.forge_client.is_server_ready(timeout=0.3)
        except Exception:
            is_ready = False
        if is_ready:
            try:
                if hasattr(self.forge_client, "unload_checkpoint"):
                    self.forge_client.unload_checkpoint()
                if hasattr(self.forge_client, "free_vram"):
                    self.forge_client.free_vram(unload_models=True, force=True)
                logger.info("[VRAMArbiter] Чекпоинт Forge успешно выгружен в RAM.")
            except Exception as e:
                logger.error(f"[VRAMArbiter] Критический сбой выгрузки Forge VRAM: {e}. Риск OOM при запуске LLM!")
                raise

        if wait_stabilization and (is_ready or was_diffusion):
            # Цикл стабилизации VRAM перед передачей GPU под LLM (до 2.5 с с шагом 0.1 с)
            self._wait_for_vram_stabilization()

    def _wait_for_vram_stabilization(self, timeout_s: float = 2.5, step_s: float = 0.1, dwell_s: float = 0.6):
        """
        Ожидает, пока фактическая занятость VRAM опустится ниже 750 МБ и стабилизируется
        (разница < 15 МБ между двумя соседними замерами) в течение окна выдержки dwell_s (0.6 с),
        прежде чем отдавать владение GPUOwner.LLM, чтобы WDDM успел завершить рекультивацию после cudaMallocAsync.
        """
        from services.layer_budgeter import LayerBudgeter

        start_t = time.monotonic()
        prev_used: Optional[float] = None
        stable_start: Optional[float] = None

        while time.monotonic() - start_t < timeout_s:
            curr_used = LayerBudgeter.get_current_used_vram_mb()
            if curr_used <= 0.0:
                logger.debug("[VRAMArbiter] VRAM телеметрия недоступна (0.0 MB). Пропуск ожидания.")
                break

            delta = abs(curr_used - prev_used) if prev_used is not None else 0.0
            is_low = (curr_used < 1500.0 and prev_used is not None and abs(curr_used - prev_used) < 15.0)
            is_stable = is_low

            if is_low and is_stable:
                if stable_start is None:
                    stable_start = time.monotonic()
                elif (time.monotonic() - stable_start) >= dwell_s:
                    logger.debug(
                        f"[VRAMArbiter] VRAM стабилизирована в окне {dwell_s}с: "
                        f"{curr_used:.1f} MB (плато < 1500 MB, delta={delta:.1f} MB)."
                    )
                    break
            else:
                stable_start = None

            prev_used = curr_used
            time.sleep(step_s)

        if (time.monotonic() - start_t) >= timeout_s:
            curr_used = LayerBudgeter.get_current_used_vram_mb()
            logger.warning(
                f"[VRAMArbiter] Таймаут стабилизации VRAM ({timeout_s}с). "
                f"Текущая занятость: {curr_used:.1f} MB (порог 1500 MB не достигнут)."
            )

    def release_diffusion_for_llm(self, force: bool = True, wait_stabilization: bool = False) -> bool:
        """Освобождает VRAM от диффузии и сбрасывает владельца GPU перед последующим запуском LLM."""
        from utils.config_manager import is_cloud_image_enabled
        if is_cloud_image_enabled() and getattr(self.forge_client, "_has_loaded_model_in_vram", False) is not True:
            logger.debug("[VRAMArbiter] Облачный Image API: локальный Forge не занимал VRAM, сброс пропущен.")
            return True

        with self._lock:
            old_owner = self._current_owner
            t0 = time.monotonic()
            try:
                self._release_forge_vram(force=force, wait_stabilization=wait_stabilization)
            except Exception:
                pass
            self._last_diffusion_release_ts = time.monotonic()
            self._current_owner = GPUOwner.NONE
            dt_ms = (time.monotonic() - t0) * 1000
            from services.layer_budgeter import LayerBudgeter
            used_vram = LayerBudgeter.get_current_used_vram_mb()
            logger.info(
                f"[VRAMArbiter] Смена GPUOwner: {old_owner.value} -> {self._current_owner.value} | "
                f"Инициатор: release_diffusion_for_llm | VRAM used={used_vram:.1f} MB | Время: {dt_ms:.1f}мс"
            )
            return True

    def release_all(self) -> Dict[str, str]:
        """Полностью освобождает VRAM от обеих подсистем (LLM и Forge) и сбрасывает владельца GPU."""
        with self._lock:
            details: Dict[str, str] = {}

            if self.lm_client and hasattr(self.lm_client, "unload_models_cli"):
                try:
                    self.lm_client.unload_models_cli()
                    details["lm_studio"] = "unloaded"
                except Exception as e:
                    details["lm_studio"] = f"error: {e}"
            else:
                details["lm_studio"] = "skipped"

            if self.forge_client:
                try:
                    self._release_forge_vram(force=False, wait_stabilization=False)
                    details["forge"] = "unloaded"
                except Exception as e:
                    details["forge"] = f"error: {e}"
            else:
                details["forge"] = "skipped"

            self._current_owner = GPUOwner.NONE
            logger.info(f"[VRAMArbiter] Полная очистка VRAM завершена: {details}")
            return details

    def cancel_llm_reload(self, reason: str = "") -> bool:
        """Отменяет отложенный таймер возврата LLM в VRAM (потокобезопасно)."""
        with self._lock:
            self._reload_generation += 1
            timer = self._reload_timer
            self._reload_timer = None
            if timer is not None:
                try:
                    timer.cancel()
                except Exception:
                    pass
                if reason:
                    logger.debug(f"[VRAMArbiter] Отложенный возврат LLM отменён ({reason}).")
                return True
            return False

    def schedule_llm_reload(
        self,
        delay: float = 1.2,
        session_id: Optional[str] = None,
        mode: Optional[str] = None,
        fallback_model: Optional[str] = None,
    ) -> bool:
        """Планирует тихий возврат активной LLM в VRAM после освобождения Forge (без привязки к Qt)."""
        from utils.config_manager import is_cloud_api_enabled, is_cloud_image_enabled, is_cloud_model_ref
        if is_cloud_api_enabled() or is_cloud_model_ref(fallback_model):
            self.cancel_llm_reload(reason="cloud_api_enabled")
            logger.debug("[VRAMArbiter] Возврат локальной LLM в VRAM пропущен: активен облачный API.")
            return False
        if is_cloud_image_enabled() and getattr(self.lm_client, "_is_model_unloaded", False) is not True:
            logger.debug("[VRAMArbiter] Возврат локальной LLM в VRAM пропущен: облачный Image API не выгружал LLM.")
            return False

        if not self.lm_client or not hasattr(self.lm_client, "ensure_model_loaded"):
            return False

        from services.task_queue import get_task_queue
        tq = get_task_queue()
        if tq is not None and tq.has_pending_tasks(("scene_art", "image", "scene_background")):
            self.cancel_llm_reload(reason="pending_forge_tasks")
            logger.info("[VRAMArbiter] Возврат LLM отменён: в очереди ожидают задачи Forge.")
            return False

        with self._lock:
            self.cancel_llm_reload()
            gen = self._reload_generation
            wait_s = max(0.05, float(delay))
            timer = threading.Timer(
                wait_s,
                self._on_reload_timer,
                args=(gen, session_id, mode, fallback_model),
            )
            timer.daemon = True
            self._reload_timer = timer
            timer.start()
            logger.debug(f"[VRAMArbiter] Запланирован возврат LLM в VRAM через {wait_s:.1f}с (session={session_id or 'active'}).")
            return True

    def _on_reload_timer(
        self,
        expected_gen: int,
        session_id: Optional[str],
        mode: Optional[str],
        fallback_model: Optional[str],
    ) -> None:
        """Ставит фоновую задачу возврата LLM в VRAM, если GPU свободен и очередь пуста."""
        with self._lock:
            if expected_gen != self._reload_generation:
                return
            self._reload_timer = None
            if self._current_owner != GPUOwner.NONE:
                return

        if not self.lm_client or not hasattr(self.lm_client, "ensure_model_loaded"):
            return

        from utils.config_manager import is_cloud_api_enabled, is_cloud_model_ref
        if is_cloud_api_enabled() or is_cloud_model_ref(fallback_model):
            return

        pm = getattr(self.lm_client, "process_manager", None)
        if pm is not None:
            state = getattr(pm, "_server_state", None)
            state_val = getattr(state, "value", state)
            if state_val == "ERROR" and hasattr(pm, "is_server_binary_available") and not pm.is_server_binary_available():
                logger.debug("[VRAMArbiter] Пропуск возврата LLM: сервер в ERROR и бинарники отсутствуют.")
                return

        from services.task_queue import get_task_queue, InferenceTask, PRIORITY_LOW
        tq = get_task_queue()
        if tq is None or not getattr(tq, "_running", True):
            return
        if tq.current_task is not None:
            return
        if tq.has_pending_tasks(("llm", "scene_art", "image", "scene_background")):
            return

        target_model, ctx_len, is_eng, is_rp = resolve_active_llm_target(
            session_id=session_id,
            mode=mode,
            fallback_model=fallback_model,
        )
        if not target_model or target_model.startswith("default") or is_cloud_model_ref(target_model):
            return

        task = InferenceTask(
            name="Возврат LLM в VRAM",
            task_type="llm",
            func=self.lm_client.ensure_model_loaded,
            kwargs={
                "preferred_model": target_model,
                "context_length": ctx_len,
                "is_engineer": is_eng,
                "is_roleplay": is_rp,
            },
            priority=PRIORITY_LOW,
            metadata={"silent": True, "is_llm_reload": True},
        )
        tq.enqueue(task)

    def cancel_idle_consolidation(self) -> bool:
        """Отменяет отложенный таймер фоновой консолидации портрета (потокобезопасно)."""
        with self._lock:
            self._idle_generation += 1
            timer = self._idle_timer
            self._idle_timer = None
            if timer is not None:
                try:
                    timer.cancel()
                except Exception:
                    pass
                return True
            return False

    def notify_user_activity(self, reason: str = "activity") -> None:
        """
        Фиксирует активность пользователя, сбрасывает таймер простоя
        и мгновенно прерывает активную фоновую консолидацию строго вне self._lock
        через локальный abort_event задачи (без глобального lm_client.abort()).
        """
        with self._lock:
            self._last_user_activity_ts = time.monotonic()
            self._idle_generation += 1
            timer = self._idle_timer
            self._idle_timer = None
            if timer is not None:
                try:
                    timer.cancel()
                except Exception:
                    pass

        from services.task_queue import get_task_queue
        tq = get_task_queue()
        if tq is not None:
            tq.abort_current_if_type(("memory_consolidation",), reason=reason)

    def schedule_idle_consolidation(self, delay: Optional[float] = None) -> bool:
        """Планирует проверку и запуск фоновой консолидации портрета в простое."""
        if delay is None and os.environ.get("PYTEST_CURRENT_TEST"):
            return False

        from services.memory_consolidator import MemoryConsolidator
        wait_s = max(0.05, float(delay if delay is not None else MemoryConsolidator.IDLE_CONSOLIDATION_DELAY_SEC))

        with self._lock:
            self._idle_generation += 1
            if self._idle_timer is not None:
                try:
                    self._idle_timer.cancel()
                except Exception:
                    pass
            gen = self._idle_generation
            timer = threading.Timer(wait_s, self._on_idle_timer, args=(gen, delay))
            timer.daemon = True
            self._idle_timer = timer
            timer.start()
            return True

    def schedule_idle_consolidation_if_dirty(
        self,
        delay: Optional[float] = None,
        memory_db_instance: Optional[Any] = None,
    ) -> bool:
        """Взводит таймер консолидации при старте, если в БД уже выставлен __meta_dirty__."""
        if delay is None and os.environ.get("PYTEST_CURRENT_TEST"):
            return False

        try:
            if memory_db_instance is not None:
                db = memory_db_instance
            else:
                from services.memory_db import memory_db as global_memory_db
                db = global_memory_db
            if db is not None and db.is_dossier_dirty():
                return self.schedule_idle_consolidation(delay=delay)
        except Exception as e:
            logger.debug(f"[MemoryConsolidator] Ошибка проверки dirty при старте: {e}")
        return False

    def _on_idle_timer(self, expected_gen: int, retry_delay: Optional[float] = None) -> None:
        """Ставит задачу консолидации в TaskQueueWorker, если все инварианты соблюдены."""
        with self._lock:
            if expected_gen != self._idle_generation:
                return
            self._idle_timer = None

        from services.memory_consolidator import MemoryConsolidator
        from services.task_queue import get_task_queue, InferenceTask, PRIORITY_LOW

        consolidator = MemoryConsolidator.get_instance()
        ok, skip_reason = consolidator.can_run_consolidation(ignore_idle_timer=True)
        tq = get_task_queue()

        if not ok:
            logger.info(f"[MemoryConsolidator] Отложено планирование в простое: {skip_reason}")
            is_running = tq is not None and getattr(tq, "_running", True)
            if is_running and consolidator._get_db().is_dossier_dirty():
                with self._lock:
                    if expected_gen != self._idle_generation:
                        return
                self.schedule_idle_consolidation(delay=retry_delay)
            return

        if tq is None or not getattr(tq, "_running", True):
            return

        task = InferenceTask(
            name="🧠 Консолидация портрета пользователя",
            task_type="memory_consolidation",
            func=consolidator.run_consolidation_task,
            priority=PRIORITY_LOW,
            metadata={"silent": True},
        )
        task.args = (task,)
        tq.enqueue(task)

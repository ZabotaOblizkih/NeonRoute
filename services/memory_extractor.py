import re
"""
Asynchronous User Fact Extractor for NeonRoute.
Periodically scans assistant conversations to persist long-term user facts into MemoryDB.
Runs sequentially via TaskQueue (PRIORITY_LOW) to eliminate VRAM and socket collisions.
Includes signature deduplication and debounce to avoid queue spam.
"""

import time
import json
import logging
import threading
from typing import List, Dict, Any, Optional

from services.memory_db import memory_db, ALLOWED_MEMORY_SLOTS, MemoryDB

logger = logging.getLogger("NeonRoute.MemoryExtractor")

EXTRACTION_SYSTEM_PROMPT = """Ты — аналитический модуль извлечения долговременной памяти о пользователе.
Твоя задача — находить стабильные факты О ПОЛЬЗОВАТЕЛЕ (человеке) для сохранения в базу знаний.

КАТЕГОРИЧЕСКИЕ ПРАВИЛА:
1. ИЗВЛЕКАЙ ФАКТЫ ТОЛЬКО О ПОЛЬЗОВАТЕЛЕ. Источник факта — исключительно слова Пользователя.
2. СТРОЖАЙШИЙ ЗАПРЕТ: Никогда не приписывай навыки, инструменты или свойства Ассистента (Эларии) Пользователю! 
   Если Ассистент пишет: «Я умею писать код на Python, создавать Excel-таблицы, генерировать арты», это функции ИИ, а НЕ Пользователя! Запрещено создавать факты вроде «Пользователь умеет программировать на Python».
3. Игнорируй очевидные мета-факты («пользователь общается на русском», «пользователь пишет сообщение»).
4. Формат вывода: краткий JSON-список строк в третьем лице («Пользователь предпочитает...», «Пользователь живет в...»). Если новых фактов о человеке нет, верни пустой список [].
5. СТРОЖАЙШИЙ ЗАПРЕТ НА МЕТА-ФАКТЫ И ИНВЕРСИЮ: Вопросы пользователя к ИИ («что ты умеешь?», «почему так?») НЕ являются интересами пользователя. Категорически запрещено создавать факты о том, что пользователь «задает вопросы», «может общаться» или «интересуется возможностями ИИ». Если пользователь прямо не говорит о своих увлечениях или фактах жизни от первого лица — верни пустой список [].
6. ПОЛЕ slot_key: используй `"none"` во всех случаях, когда факт не относится напрямую к конкретному слоту (`user_name`, `os`, `cpu`, `gpu`, `vram_ram`, `primary_language`, `gui_framework`, `ide_editor`, `current_project`, `communication_style`) — например, хобби, привычки, планы, события или эмоции."""

# Алиас для обратной совместимости
EXTRACTOR_SYSTEM_PROMPT = EXTRACTION_SYSTEM_PROMPT


class MemoryExtractor:
    _lock = threading.Lock()
    _is_running = False
    _processed_signatures = set()
    _last_enqueue_time: float = 0.0
    COOLDOWN_SECONDS: float = 8.0

    @staticmethod
    def _has_user_fact_potential(text: str) -> bool:
        raw = text.strip()
        if len(raw) < 8:
            return False

        lowered = raw.lower()

        # 1. Отсекаем чистый этикет и междометия
        etiquette = {
            "привет", "здравствуй", "добрый день", "добрый вечер", "доброе утро",
            "спасибо", "благодарю", "понятно", "ясно", "ок", "хорошо", "отлично",
            "пока", "до свидания", "да", "нет", "не знаю", "согласен"
        }
        if lowered in etiquette or any(lowered.startswith(w) and len(lowered) < len(w) + 4 for w in etiquette):
            return False

        # 2. Выявляем прямые вопросы о возможностях бота (без личного контекста)
        bot_query_prefixes = (
            "что ты ", "кто ты", "как ты", "умеешь ли", "расскажи о себе",
            "что можешь", "какие у тебя", "почему ты", "помоги мне с", "покажи "
        )
        is_pure_bot_query = any(lowered.startswith(p) for p in bot_query_prefixes)

        # 3. Маркеры самораскрытия (факты о пользователе)
        self_markers = (
            "я ", "я,", "я —", "я -", "меня ", "мне ", "мой ", "моя ", "мое ", "моё ", "мои ",
            "у меня ", "обо мне ", "со мной ", "живу ", "работаю ", "занимаюсь ", "учусь ",
            "люблю ", "предпочитаю ", "ненавижу ", "разрабатываю ", "создаю ", "пишу на "
        )
        has_self_marker = any(m in lowered for m in self_markers)

        # Если это вопрос о боте и при этом нет личных маркеров о себе — отсекаем
        if is_pure_bot_query and not has_self_marker:
            return False

        # Если нет ни одного маркера о пользователе — отсекаем
        return has_self_marker

    @staticmethod
    def _is_extractable_user_text(user_text: str) -> bool:
        clean = (user_text or "").strip()
        if not clean:
            return False
        art_cmd_prefixes = (
            "нарисуй", "покажи", "изобрази", "визуализируй",
            "сгенерируй", "сделай арт", "сделай картинку", "!art", "!арт",
        )
        if any(clean.lower().startswith(p) for p in art_cmd_prefixes):
            logger.debug(f"[MemoryExtractor] Пропуск: арт-команда '{clean[:40]}'.")
            return False
        from services.memory_db import handle_memory_command
        if handle_memory_command(clean)[0]:
            logger.debug(f"[MemoryExtractor] Пропуск: сервисная команда памяти '{clean[:40]}'.")
            return False
        if not MemoryExtractor._has_user_fact_potential(clean):
            logger.debug(f"[MemoryExtractor] Пропуск: реплика не содержит маркеров фактов о пользователе: '{clean[:40]}'.")
            return False
        return True

    @staticmethod
    def extract_facts_async(
        messages_history: List[Dict[str, Any]], 
        lm_client: Optional[Any] = None,
        min_messages: int = 2,
        context: Optional[Any] = None
    ) -> None:
        """
        Отправляет задачу экстракции памяти в приоритетную очередь TaskQueue.
        Исполняется строго 1 раз на раунд диалога с низким приоритетом (PRIORITY_LOW).
        """
        if context is not None:
            # Защита от преждевременного извлечения памяти
            if getattr(context, "_is_initializing", False) or getattr(context, "_is_switching_session", False):
                logger.debug("[Memory] Экстракция памяти пропущена: идет инициализация или смена сессии.")
                return

            # Защита от извлечения в инженерном режиме
            if getattr(context, "_engineering_mode_active", False):
                logger.debug("[MemoryExtractor] Пропуск: инженерный режим активен.")
                return

            # Проверка наличия сообщений: извлекать факты можно только если есть реальный диалог пользователя
            if not getattr(context, "chat_history", None) or len(context.chat_history) < 2:
                logger.debug("[MemoryExtractor] Пропуск: недостаточно сообщений в истории (<2).")
                return

        if not messages_history or len(messages_history) < min_messages:
            return

        # 1. Запуск строго после завершения ответа ассистента
        last_msg = messages_history[-1]
        if last_msg.get("is_user") or last_msg.get("role") == "user":
            return

        # 2. Поиск последней реплики пользователя для формирования сигнатуры раунда
        last_user_text = ""
        for m in reversed(messages_history):
            if m.get("is_user") or m.get("role") == "user":
                last_user_text = str(m.get("content") or m.get("text") or "").strip()
                break

        if not last_user_text:
            return

        if not MemoryExtractor._is_extractable_user_text(last_user_text):
            return

        turn_sig = f"{len(messages_history)}:{last_user_text[:80]}"

        with MemoryExtractor._lock:
            now = time.time()
            # Отсекаем повторные вызовы save_session для того же самого шага диалога
            if turn_sig in MemoryExtractor._processed_signatures:
                return
            # Дебаунс по времени между анализами
            if now - MemoryExtractor._last_enqueue_time < MemoryExtractor.COOLDOWN_SECONDS:
                return

            MemoryExtractor._processed_signatures.add(turn_sig)
            MemoryExtractor._last_enqueue_time = now

            if len(MemoryExtractor._processed_signatures) > 100:
                MemoryExtractor._processed_signatures.clear()
                MemoryExtractor._processed_signatures.add(turn_sig)

        from services.task_queue import get_task_queue, InferenceTask, PRIORITY_LOW
        tq = get_task_queue()

        if tq:
            task = InferenceTask(
                name="🧠 Извлечение фактов памяти",
                task_type="memory",
                func=MemoryExtractor._run_extraction,
                args=(messages_history, lm_client),
                priority=PRIORITY_LOW,
                metadata={"silent": True}
            )
            task.kwargs["abort_event"] = task.is_aborted
            tq.enqueue(task)
        else:
            threading.Thread(
                target=MemoryExtractor._run_extraction,
                args=(messages_history, lm_client),
                daemon=True,
                name="FactExtractorThread"
            ).start()

    @staticmethod
    def _run_extraction(
        messages_history: List[Dict[str, Any]],
        lm_client: Optional[Any] = None,
        abort_event: Optional[threading.Event] = None,
    ):
        with MemoryExtractor._lock:
            if MemoryExtractor._is_running:
                logger.debug("[MemoryExtractor] Экстракция уже запущена, пропуск дубликата.")
                return
            MemoryExtractor._is_running = True

        try:
            client = lm_client
            if client is None:
                try:
                    from services.lm_studio import LMStudioClient
                    from config import DEFAULT_LM_STUDIO_URL
                    client = LMStudioClient(DEFAULT_LM_STUDIO_URL)
                except Exception as _e_init:
                    logger.debug(f"[MemoryExtractor] Ошибка инициализации клиента: {_e_init}")
                    return

            # 1. Берем СТРОГО последние 4 сообщения хода диалога
            recent_messages = messages_history[-4:] if len(messages_history) > 4 else messages_history

            # 2. Очищаем реплики и обрезаем длинные дампы (код, OCR), чтобы не превысить 1000 токенов
            dialog_lines = []
            for m in recent_messages:
                role = m.get("role") or ("user" if m.get("is_user") else "assistant")
                sender = "Пользователь" if role == "user" else "Ассистент (Элария)"
                txt = str(m.get("text") or m.get("content") or "").strip()
                # Вырезаем системные блоки базы знаний и цитаты
                txt = re.sub(r"<KnowledgeBase>[\s\S]*?</KnowledgeBase>", "", txt, flags=re.IGNORECASE)
                txt = re.sub(r"<Document[\s\S]*?</Document>", "", txt, flags=re.IGNORECASE)
                txt = re.sub(r"<AttachedDocument[\s\S]*?</AttachedDocument>", "", txt, flags=re.IGNORECASE)
                txt = re.sub(r"\[Источник:\s*[^\]]+\]", "", txt, flags=re.IGNORECASE)
                txt = re.sub(r"\[Документ:\s*[^\]]+\]", "", txt, flags=re.IGNORECASE)
                txt = re.sub(r"\[Chunk\s*#?[0-9a-zA-Z_-]+\]", "", txt, flags=re.IGNORECASE)
                txt = txt.strip()
                # Пропускаем сервисные теги инструментов, системные логи и команды управления памятью
                if txt.startswith(("[IMAGE_PROMPT", "<<TOOL:", "[Системный", "Забыла:", "Удалила из памяти", "Записала в долговременную память", "Очистила всю память")):
                    continue
                from services.memory_db import handle_memory_command
                if handle_memory_command(txt)[0]:
                    continue
                if len(txt) > 800:
                    txt = txt[:800] + "..."
                dialog_lines.append(f"{sender}: {txt}")

            dialog_text = "\n".join(dialog_lines)
            if not dialog_text.strip():
                return

            req_messages = [
                {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
                {"role": "user", "content": f"Фрагмент диалога для анализа:\n{dialog_text}"}
            ]

            raw_resp = ""
            # Спецификация Structured Outputs под требования LM Studio / llama-server
            slot_enum = ["none"] + sorted(ALLOWED_MEMORY_SLOTS)
            schema_payload = {
                "type": "json_schema",
                "json_schema": {
                    "name": "extracted_user_facts",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "properties": {
                            "facts": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "fact": {"type": "string"},
                                        "category": {
                                            "type": "string",
                                            "enum": ["hardware", "stack", "project", "preference", "personal", "general"]
                                        },
                                        "slot_key": {
                                            "type": "string",
                                            "enum": slot_enum,
                                            "description": "Используй 'none', если факт не относится напрямую к конкретному слоту (user_name, os, cpu, gpu, vram_ram, primary_language, gui_framework, ide_editor, current_project, communication_style)."
                                        }
                                    },
                                    "required": ["fact", "category", "slot_key"],
                                    "additionalProperties": False
                                }
                            }
                        },
                        "required": ["facts"],
                        "additionalProperties": False
                    }
                }
            }
            try:
                raw_resp = client.chat_completion(
                    messages=req_messages,
                    temperature=0.1,
                    max_tokens=2000,
                    stream=True,
                    emit_signal=False,
                    enable_thinking=False,
                    id_slot=None,
                    purpose="memory_fact_extraction",
                    abort_event=abort_event,
                    response_format=schema_payload
                )
            except InterruptedError:
                logger.info("[MemoryExtractor] Экстракция прервана по abort_event.")
                return
            except Exception as _e_json:
                logger.debug(f"[MemoryExtractor] Structured outputs fallback: {_e_json}")
                try:
                    raw_resp = client.chat_completion(
                        messages=req_messages,
                        temperature=0.1,
                        max_tokens=2000,
                        stream=True,
                        emit_signal=False,
                        enable_thinking=False,
                        id_slot=None,
                        purpose="memory_fact_extraction",
                        abort_event=abort_event,
                    )
                except InterruptedError:
                    logger.info("[MemoryExtractor] Экстракция прервана по abort_event (fallback).")
                    return
                except Exception as _e_raw:
                    logger.debug(f"[MemoryExtractor] Raw chat_completion failed: {_e_raw}")

            clean_resp = str(raw_resp or "").strip()
            # Санация тегов рассуждений <think> (парные, одиночные и оборванные хвосты)
            clean_resp = re.sub(r'<think>[\s\S]*?</think>', '', clean_resp, flags=re.IGNORECASE)
            clean_resp = re.sub(r'</think>', '', clean_resp, flags=re.IGNORECASE)
            clean_resp = re.sub(r'<think>[\s\S]*$', '', clean_resp, flags=re.IGNORECASE)
            clean_resp = clean_resp.strip()

            facts: List[Any] = []

            # 1. Прямой детерминированный разбор чистого JSON-объекта
            try:
                parsed_data = json.loads(clean_resp)
                if isinstance(parsed_data, dict):
                    facts = parsed_data.get("facts", [])
                elif isinstance(parsed_data, list):
                    facts = parsed_data
            except json.JSONDecodeError as _jde:
                logger.debug(f"[MemoryExtractor] Прямой json.loads не удался: {_jde}. Пробуем поиск среза JSON...")
                # 2. Фоллбэк-парсинг среза на случай сторонних моделей
                start_obj = clean_resp.find("{")
                end_obj = clean_resp.rfind("}")
                if start_obj != -1 and end_obj != -1 and end_obj > start_obj:
                    try:
                        p_obj = json.loads(clean_resp[start_obj:end_obj + 1])
                        if isinstance(p_obj, dict):
                            facts = p_obj.get("facts", [])
                    except Exception as _e_fobj:
                        logger.debug(f"[MemoryExtractor] Фоллбэк среза объекта не удался: {_e_fobj}")
                if not facts:
                    start_arr = clean_resp.find("[")
                    end_arr = clean_resp.rfind("]")
                    if start_arr != -1 and end_arr != -1 and end_arr > start_arr:
                        try:
                            p_arr = json.loads(clean_resp[start_arr:end_arr + 1])
                            if isinstance(p_arr, list):
                                facts = p_arr
                        except Exception as _e_farr:
                            logger.debug(f"[MemoryExtractor] Фоллбэк среза массива не удался: {_e_farr}")

            if isinstance(facts, list) and facts:
                saved_count = 0
                for item in facts:
                    if isinstance(item, dict):
                        f_str = str(item.get("fact") or "").strip()
                        f_cat = str(item.get("category") or "general").strip().lower() or "general"
                        f_slot = item.get("slot_key")
                        if f_str and len(f_str) > 5:
                            row_id = memory_db.add_fact(f_str, category=f_cat, slot_key=f_slot)
                            if row_id is not None and row_id != -1:
                                saved_count += 1
                    else:
                        f_str = str(item).strip()
                        if f_str and len(f_str) > 5:
                            row_id = memory_db.add_fact(f_str)
                            if row_id is not None and row_id != -1:
                                saved_count += 1
                if saved_count > 0:
                    logger.info(f"[MemoryExtractor] Автоматически извлечено и сохранено новых фактов: {saved_count}")
        except Exception as e:
            logger.warning(f"[MemoryExtractor] Ошибка при извлечении фактов: {e}")
        finally:
            with MemoryExtractor._lock:
                MemoryExtractor._is_running = False

    @staticmethod
    def extract_facts_batch_async(
        turns: List[List[Dict[str, Any]]],
        lm_client: Optional[Any] = None,
    ) -> int:
        """
        Запускает фоновое извлечение фактов для списка новых оффлайн-раундов (user -> assistant)
        в обход 8-секундного дебаунса, чтобы не потерять факты при пакетной синхронизации.
        Возвращает число раундов, поставленных в обработку.
        """
        eligible_turns: List[List[Dict[str, Any]]] = []
        for turn in (turns or []):
            if not isinstance(turn, list) or not turn:
                continue
            user_texts = [
                str(m.get("content") or m.get("text") or "").strip()
                for m in turn
                if isinstance(m, dict) and (m.get("is_user") or m.get("role") == "user")
            ]
            if not any(MemoryExtractor._is_extractable_user_text(ut) for ut in user_texts):
                continue
            sig_seed = "|".join(
                f"{m.get('id') or ''}:{(m.get('content') or '')[:60]}"
                for m in turn
                if isinstance(m, dict)
            )
            turn_sig = f"sync:{sig_seed}"
            with MemoryExtractor._lock:
                if turn_sig in MemoryExtractor._processed_signatures:
                    continue
                MemoryExtractor._processed_signatures.add(turn_sig)
                if len(MemoryExtractor._processed_signatures) > 200:
                    MemoryExtractor._processed_signatures.clear()
                    MemoryExtractor._processed_signatures.add(turn_sig)
            eligible_turns.append(turn)

        if not eligible_turns:
            return 0

        def _run_batch(abort_event: Optional[threading.Event] = None):
            for turn_msgs in eligible_turns:
                if abort_event is not None and abort_event.is_set():
                    break
                MemoryExtractor._run_extraction(turn_msgs, lm_client, abort_event=abort_event)

        from services.task_queue import get_task_queue, InferenceTask, PRIORITY_LOW
        tq = get_task_queue()
        if tq:
            task = InferenceTask(
                name="🧠 Пакетное извлечение фактов (Sync)",
                task_type="memory",
                func=_run_batch,
                priority=PRIORITY_LOW,
                metadata={"silent": True, "source": "mobile_sync"},
            )
            task.kwargs["abort_event"] = task.is_aborted
            tq.enqueue(task)
        else:
            threading.Thread(
                target=_run_batch,
                daemon=True,
                name="FactExtractorSyncBatchThread",
            ).start()
        return len(eligible_turns)


_TECH_STYLE_RE = re.compile(
    r"```|[A-Za-z]:\\|/[a-zA-Z0-9_.-]+|\b[a-z]+_[a-z0-9_]+\b|\b[A-Z][a-z]+[A-Z][A-Za-z0-9]*\b|\.(?:py|json|sql|ts|js|cpp)\b"
)


def update_user_style_metrics(
    user_text: str,
    mode: str = "assistant",
    memory_db_instance: Optional[MemoryDB] = None,
    **kwargs,
) -> None:
    """
    Обновляет CPU-метрики стиля общения пользователя (EMA, alpha=0.15)
    строго в режиме 'assistant' и без выставления dossier_dirty.
    """
    if mode != "assistant":
        return
    clean = (user_text or "").strip()
    if not clean:
        return

    from services.memory_db import handle_memory_command, memory_db as global_memory_db
    if handle_memory_command(clean)[0]:
        return

    target_db = memory_db_instance or kwargs.get("memory_db") or global_memory_db
    if target_db is None:
        return

    has_code = 1.0 if _TECH_STYLE_RE.search(clean) else 0.0
    is_question = 1.0 if "?" in clean else 0.0
    char_len = float(len(clean))

    entries = target_db.get_dossier_entries()
    prev_raw = (entries.get("style_metrics") or {}).get("value")
    prev = prev_raw if isinstance(prev_raw, dict) else {}
    sample_count = int(prev.get("sample_count", 0) or 0)

    alpha = 0.15
    if sample_count <= 0:
        avg_chars = char_len
        code_ratio = has_code
        question_ratio = is_question
    else:
        avg_chars = (1.0 - alpha) * float(prev.get("avg_chars", char_len)) + alpha * char_len
        code_ratio = (1.0 - alpha) * float(prev.get("code_ratio", has_code)) + alpha * has_code
        question_ratio = (1.0 - alpha) * float(prev.get("question_ratio", is_question)) + alpha * is_question

    target_db.upsert_dossier_entry(
        "style_metrics",
        {
            "avg_chars": round(avg_chars, 2),
            "code_ratio": round(code_ratio, 4),
            "question_ratio": round(question_ratio, 4),
            "sample_count": sample_count + 1,
        },
    )

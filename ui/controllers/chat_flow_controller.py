"""
Chat Flow & Generation Controller (Mixin) for NeonRoute MainWindow.
Handles message dispatch, context & system prompt formulation, streaming chunk processing,
TaskQueue background coordination, Forge image triggers, and tool execution callbacks.
"""

import os
import re
import time
import json
import uuid
import shutil
import logging
from pathlib import Path
from datetime import datetime
from typing import TYPE_CHECKING, Optional, List, Dict, Any, Union, Callable

from PyQt6 import sip
from PyQt6.QtCore import Qt, QPoint, QRect, QSize, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QWidget, QMessageBox, QApplication, QFileDialog
)
from PyQt6.QtGui import QIcon

import config
from config import BASE_DIR, DATA_DIR
CHARACTERS_DIR = getattr(config, "CHARACTERS_DIR", Path("characters"))
ASSETS_DIR = getattr(config, "ASSETS_DIR", getattr(config, "BASE_DIR", Path(".")) / "assets")

from services.session_manager import SessionManager
from services.roleplay_state_manager import RoleplayStateManager
from config import WORKSPACE_DIR
from utils.config_manager import ConfigManager

logger = logging.getLogger("NeonRoute.ChatFlowController")

_SYNC_MAX_DELIVERABLE_PATHS = 8
_SYNC_MAX_DELIVERABLE_LABEL = 120

try:
    from services.document_parser import DocumentParser
except ImportError:
    DocumentParser = None

try:
    from services.sandbox_manager import SandboxManager
except ImportError:
    SandboxManager = None

try:
    from services.tool_engine import ToolEngine
except ImportError:
    ToolEngine = None

from services.task_queue import InferenceTask
from ui.controllers.assistant_flow_controller import run_assistant_inference_deferred
from services.roleplay_flow_controller import run_roleplay_inference_deferred

if TYPE_CHECKING:
    from ui.main_window import MainWindow

from services.art_director import GenerationPlan, VisualIntent, TargetSubject
from ui.components.chat_bubble import ChatMessageWidget
import base64

from services.regex_filter import TextRegexFilter
RE_IMAGE_TAG = TextRegexFilter.RE_IMAGE_TAG


def _resolve_target_image(prompt: str) -> Optional[str]:
    from services.sandbox_manager import SandboxManager
    prompt_str = prompt or ""
    prompt_lower = prompt_str.lower()

    # 0. Проверка явного пути к файлу в тексте запроса
    m_path = re.search(r'([a-zA-Z]:[\\/][^\s<>"\'\n\r\t]+?\.(?:png|jpg|jpeg|webp))', prompt_str, re.IGNORECASE)
    if m_path:
        cand_p = Path(m_path.group(1).strip())
        if cand_p.is_file():
            return str(cand_p.resolve())

    workspace_dir = SandboxManager.get_workspace_dir()
    if not workspace_dir.exists():
        return None

    image_extensions = ('.png', '.jpg', '.jpeg', '.webp')
    image_files = [f for f in workspace_dir.iterdir() if f.is_file() and f.suffix.lower() in image_extensions]
    if not image_files:
        return None

    # 1. Поиск по прямому совпадению имени или stem в тексте запроса
    for img in image_files:
        if img.name.lower() in prompt_lower or img.stem.lower() in prompt_lower:
            return str(img.resolve())

    # 2. Если в запросе есть маркеры работы с изображением, берем самый свежий файл изображения
    vision_markers = ("макет", "скриншот", "снимок", "изображен", "картинк", "фото", "рисунк", "график")
    if any(m in prompt_lower for m in vision_markers):
        # Сортировка по времени последней модификации (самый свежий — первым)
        image_files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
        return str(image_files[0].resolve())

    return None


class ChatFlowControllerMixin:
    app_config: Dict[str, Any] = {}

    def update_config(self, new_config: dict):
        self.app_config = new_config
        logger.info("[ChatFlowController] Конфигурация успешно обновлена на лету (Hot Reload).")

    # ── СИСТЕМА ДИНАМИЧЕСКИХ ДИРЕКТИВ ──

    @staticmethod
    def _get_ephemeral_art_directive(target_model_id: str = "realistic", target_model_desc: str = "", is_roleplay: bool = False) -> str:
        if not target_model_desc and target_model_id:
            try:
                from services.model_router import ModelRouter
                router = ModelRouter.get_instance() if hasattr(ModelRouter, "get_instance") else ModelRouter()
                for m in getattr(router, "profiles", []):
                    if m.get("id") == target_model_id:
                        guidance = (m.get("llm_guidance") or "").strip()
                        target_model_desc = guidance if guidance else (m.get("routing_description") or m.get("name") or "")
                        break
            except Exception:
                pass
        model_hint = f"{target_model_id} ({target_model_desc})" if target_model_desc else target_model_id

        return (
            f"\n\n[СИСТЕМНАЯ ДИРЕКТИВА: Генерация изображения для SD 1.5]\n"
            f"Пользователь запросил визуализацию. Выступи в роли эксперта промпт-инжиниринга для чекпоинтов Stable Diffusion 1.5.\n"
            f"Целевая модель / эмбеддинги стиля: {model_hint}.\n\n"
            f"Правила составления промпта для SD 1.5:\n"
            f"1. Язык тегов: ИСКЛЮЧИТЕЛЬНО английский.\n"
            f"2. Структура: плотный список ключевых слов и коротких фраз через запятую (БЕЗ полных предложений и вводных слов).\n"
            f"3. Приоритет порядка слов (токены в начале имеют максимальный вес):\n"
            f"   [Главный объект и действие] -> [Окружение и локация] -> [Освещение и атмосфера] -> [Стиль и медиум] -> [Ракурс / план камеры] -> [Модификаторы качества].\n"
            f"4. Плотность: 40–70 ёмких токенов без словесного мусора.\n"
            f"5. Веса токенов: используй синтаксис Automatic1111/Forge умеренно, например (masterpiece:1.2), (photorealistic:1.1).\n"
            f"6. Негативный промпт писать НЕ НУЖНО (он инжектируется системой автоматически).\n\n"
            f"Формат ответа:\n"
            f"1. Ответь пользователю кратко и доброжелательно на русском языке (1-2 живых предложения).\n"
            f"2. В самом конце ответа с новой строки выведи команду генерации строго в формате:\n"
            f"[IMAGE_PROMPT: <comma-separated SD 1.5 positive tags> --model {target_model_id}]\n\n"
            f"Пример окончания ответа:\n"
            f"Секунду, перевожу образ в кадр...\n"
            f"[IMAGE_PROMPT: 1girl, female samurai, holding katana, detailed traditional armor with cyberpunk accents, standing in neo-tokyo street, night, heavy rain, wet pavement, puddles with neon reflections, cinematic lighting, dramatic rim light, upper body shot, photorealistic, 8k uhd, highly detailed, sharp focus --model {target_model_id}]"
        )

    @staticmethod
    def _resolve_target_image(prompt: str) -> Optional[str]:
        return _resolve_target_image(prompt)

    def is_engineer_mode_active(self) -> bool:
        """Определяет активность режима Инженера строго по текущей сессии."""
        if getattr(self, "current_session", None) and isinstance(self.current_session, dict):
            raw_mode = str(self.current_session.get("mode") or "").lower()
            raw_type = str(self.current_session.get("type") or "").lower()
            return raw_mode in ("engineer", "engineering") or raw_type == "engineering"
        return bool(getattr(self, "_engineering_mode_active", False))

    def get_effective_mode(self) -> str:
        """Возвращает нормализованный строковый ключ активного режима (SSOT)."""
        if hasattr(self, "mode_coordinator") and getattr(self.mode_coordinator, "current_mode", None):
            return self.mode_coordinator.current_mode.value
        is_eng = self.is_engineer_mode_active()
        if is_eng:
            return "engineer"
        if getattr(self, "current_mode", None) == "roleplay":
            return "roleplay"
        return "assistant"

    def _force_reset_busy_state(self, task_id: Optional[str] = None):
        """Гарантированно возвращает поле ввода и кнопки в активное состояние."""
        try:
            # 1. Удаляем конкретную завершенную/упавшую задачу из учета
            if task_id and hasattr(self, "_active_tasks") and isinstance(self._active_tasks, dict):
                self._active_tasks.pop(task_id, None)

            # 2. Сбрасываем флаг занятости контроллера
            self.is_busy = False
            if task_id is None or task_id == getattr(self, "_active_task_id", None):
                self._active_task_id = None
                self._active_task_session_id = None

            # 3. Разблокируем компонент ввода
            if hasattr(self, "input_panel") and self.input_panel:
                self.input_panel.set_busy(False)
            if hasattr(self, "input_box") and self.input_box:
                self.input_box.set_busy(False)
                if hasattr(self.input_box, "setEnabled"):
                    self.input_box.setEnabled(True)
                if hasattr(self.input_box, "text_input") and self.input_box.text_input:
                    self.input_box.text_input.setReadOnly(False)
                    self.input_box.text_input.setFocus()
                elif hasattr(self.input_box, "setReadOnly"):
                    self.input_box.setReadOnly(False)
                    self.input_box.setFocus()

            # 4. Проверяем кнопку отправки на случай раздельного управления
            if hasattr(self, "btn_send") and self.btn_send:
                self.btn_send.setEnabled(True)

            # 5. Скрываем индикатор набора/статуса
            if hasattr(self, "typing_indicator") and self.typing_indicator:
                self.typing_indicator.stop()
            if hasattr(self, "_remove_typing_loader"):
                self._remove_typing_loader()
        except Exception as e:
            logger.error(f"[ChatFlowController] Ошибка при принудительном сбросе UI: {e}")

    def _on_task_failed(self, task_id: str, error: str):
        """Гарантированно сбрасывает состояние занятости при сбое задачи."""
        self._force_reset_busy_state(task_id)

    def _on_task_aborted(self, task_id: str):
        """Гарантированно сбрасывает состояние занятости при отмене задачи."""
        self._force_reset_busy_state(task_id)

    def abort_generation(self) -> None:
        """Безопасно прерывает текущую генерацию нейросети и сбрасывает стриминговые буферы."""
        try:
            if hasattr(self, "_cancel_dsh_engineer"):
                self._cancel_dsh_engineer()
        except Exception as e:
            logger.debug(f"[ChatFlowController] Ошибка отмены DSH: {e}")
        try:
            if hasattr(self, "task_queue") and self.task_queue:
                self.task_queue.abort_current()
        except Exception as e:
            logger.debug(f"[ChatFlowController] Ошибка task_queue.abort_current: {e}")

        try:
            if hasattr(self, "lm_client") and hasattr(self.lm_client, "abort"):
                self.lm_client.abort()
        except Exception as e:
            logger.debug(f"[ChatFlowController] Ошибка lm_client.abort: {e}")

        if hasattr(self, "_stream_flush_timer") and self._stream_flush_timer is not None:
            try:
                self._stream_flush_timer.stop()
            except Exception:
                pass

        self._stream_token_buffer = ""
        self._turn_bubble = None
        self._current_streaming_widget = None

        self._force_reset_busy_state()

    def clear_chat_view(self) -> None:
        """Очищает графическую область сообщений и сбрасывает оперативные указатели хода."""
        self._turn_bubble = None
        self._current_streaming_widget = None
        self._stream_token_buffer = ""
        if hasattr(self, "_stream_flush_timer") and self._stream_flush_timer is not None:
            try:
                self._stream_flush_timer.stop()
            except Exception:
                pass
        if hasattr(self, "_clear_chat_widgets"):
            self._clear_chat_widgets()



    def _append_assistant_tool_trace(self, trace: List[Dict[str, Any]]) -> None:
        """Persists assistant(tool_calls)/tool messages in the model-facing history.

        UI message rendering remains unchanged: tool trace lives in chat_history and
        is mirrored to session["chat_history"] by _sync_turn().
        """
        if not trace:
            return
        if not hasattr(self, "chat_history") or not isinstance(self.chat_history, list):
            return
        self.chat_history.extend([dict(message) for message in trace if isinstance(message, dict)])
        if getattr(self, "current_session", None) and isinstance(self.current_session, dict):
            self.current_session["chat_history"] = list(self.chat_history)


    def _sync_turn(
        self,
        role: str = "assistant",
        content: str = "",
        replace_last: bool = True,
        trigger_memory: bool = False,
        image_path: Optional[Union[str, Path]] = None,
        file_paths: Optional[List[Union[str, Path]]] = None,
        knowledge_sources: Optional[List[Dict[str, Any]]] = None,
        thought: Optional[Dict[str, Any]] = None,
        mode: Optional[str] = None,
        steps: Optional[List[Dict[str, Any]]] = None,
        is_error: Optional[bool] = None,
        error: Optional[str] = None,
        schema_version: Optional[int] = None,
        deliverable_paths: Optional[List[Union[str, Path]]] = None,
        deliverable_label: Optional[str] = None,
        degraded_no_tools: Optional[bool] = None,
        degraded_reason: Optional[str] = None,
    ) -> None:
        """
        Единый адаптер синхронизации состояния диалога (Single Source of Truth).
        Синхронизирует chat_history (формат LLM) и current_session['messages'] (UI/JSON),
        предотвращая рассинхрон состояния диалога и потерю сообщений.
        Сохраняет knowledge_sources и thought для персистентности в session.json.
        """
        is_user = (role.lower() in ("user", "вы", "пользователь"))
        clean_content = str(content or "").strip()
        str_img = str(image_path) if image_path else None
        str_files = [str(p) for p in file_paths] if file_paths else []
        sources = knowledge_sources if knowledge_sources is not None else getattr(self, "_pending_knowledge_sources", None)
        t_data = thought if thought is not None else getattr(self, "_pending_thought_data", None)
        error_text = str(error).strip() if error is not None else ""
        steps_payload: Optional[List[Dict[str, Any]]] = None
        if steps is not None:
            if isinstance(steps, list):
                steps_payload = [dict(s) for s in steps if isinstance(s, dict)]
            else:
                logger.warning(
                    "[Session] Игнорирую steps: ожидался list, получен %s",
                    type(steps).__name__,
                )
        deliverable_payload: Optional[List[str]] = None
        if deliverable_paths is not None:
            if isinstance(deliverable_paths, list):
                deliverable_payload = []
                seen_paths = set()
                for raw_path in deliverable_paths:
                    if not isinstance(raw_path, (str, Path)):
                        continue
                    path_text = str(raw_path).strip()
                    if not path_text or path_text in seen_paths:
                        continue
                    seen_paths.add(path_text)
                    deliverable_payload.append(path_text)
                    if len(deliverable_payload) >= _SYNC_MAX_DELIVERABLE_PATHS:
                        break
            else:
                logger.warning(
                    "[Session] Игнорирую deliverable_paths: ожидался list, получен %s",
                    type(deliverable_paths).__name__,
                )
                deliverable_payload = []
        deliverable_label_payload: Optional[str] = None
        if deliverable_label is not None:
            deliverable_label_payload = str(deliverable_label or "").strip()[
                :_SYNC_MAX_DELIVERABLE_LABEL
            ]
        degraded_payload: Optional[bool] = None
        if degraded_no_tools is not None:
            degraded_payload = bool(degraded_no_tools)
        degraded_reason_payload: Optional[str] = None
        if degraded_reason is not None:
            degraded_reason_payload = str(degraded_reason or "").strip()[:240]

        if mode:
            effective_mode = mode.strip().lower()
        elif hasattr(self, "get_effective_mode"):
            effective_mode = self.get_effective_mode()
        else:
            effective_mode = str(getattr(self, "current_mode", "assistant") or "assistant").strip().lower()

        # 1. Синхронизация chat_history (OpenAI формат для модели)
        # Добавляем <think>...</think> в chat_history ТОЛЬКО когда mode == "engineer"
        llm_content = clean_content
        if effective_mode == "engineer" and not is_user and t_data and isinstance(t_data, dict):
            thought_body = str(t_data.get("content") or "").strip()
            if thought_body and "<think>" not in clean_content:
                llm_content = f"<think>\n{thought_body}\n</think>\n\n{clean_content}"

        if hasattr(self, "chat_history") and isinstance(self.chat_history, list):
            if replace_last and self.chat_history and self.chat_history[-1].get("role") == role:
                self.chat_history[-1]["content"] = llm_content
            else:
                self.chat_history.append({"role": role, "content": llm_content})

        # 2. Синхронизация current_session['messages'] (JSON для диска и UI)
        if getattr(self, "current_session", None) and isinstance(self.current_session, dict):
            if "messages" not in self.current_session or not isinstance(self.current_session["messages"], list):
                self.current_session["messages"] = []

            messages = self.current_session["messages"]
            updated = False

            if replace_last:
                for m in reversed(messages):
                    if m.get("is_user", False) == is_user or m.get("role") == role:
                        m["text"] = clean_content
                        if str_img:
                            m["image_path"] = str_img
                        if str_files:
                            m["file_paths"] = str_files
                        # Сброс устаревшего visual_intent при перегенерации текстового ответа
                        if not is_user:
                            m.pop("visual_intent", None)
                            if sources:
                                m["knowledge_sources"] = list(sources)
                            if t_data:
                                m["thought"] = dict(t_data)
                            if steps_payload is not None:
                                m["steps"] = list(steps_payload)
                        if is_error is not None:
                            m["is_error"] = bool(is_error)
                        if error is not None:
                            if error_text:
                                m["error"] = error_text
                            else:
                                m.pop("error", None)
                        if schema_version is not None:
                            m["schema_version"] = schema_version
                        if deliverable_payload is not None:
                            if deliverable_payload:
                                m["deliverable_paths"] = list(deliverable_payload)
                            else:
                                m.pop("deliverable_paths", None)
                        if deliverable_label_payload is not None:
                            if deliverable_label_payload:
                                m["deliverable_label"] = deliverable_label_payload
                            else:
                                m.pop("deliverable_label", None)
                        if not is_user and degraded_payload is not None:
                            if degraded_payload:
                                m["degraded_no_tools"] = True
                                if degraded_reason_payload:
                                    m["degraded_reason"] = degraded_reason_payload
                                else:
                                    m.pop("degraded_reason", None)
                            else:
                                m.pop("degraded_no_tools", None)
                                m.pop("degraded_reason", None)
                        updated = True
                        break

            if not updated:
                sender_name = "Вы" if is_user else (
                    getattr(self.active_character, "name", "Элария")
                    if hasattr(self, "active_character") and self.active_character
                    else "Элария"
                )
                msg_entry = {
                    "role": role,
                    "sender": sender_name,
                    "text": clean_content,
                    "is_user": is_user,
                    "timestamp": datetime.now().isoformat()
                }
                if str_img:
                    msg_entry["image_path"] = str_img
                if str_files:
                    msg_entry["file_paths"] = str_files
                if not is_user:
                    if sources:
                        msg_entry["knowledge_sources"] = list(sources)
                    if t_data:
                        msg_entry["thought"] = dict(t_data)
                    if steps_payload is not None:
                        msg_entry["steps"] = list(steps_payload)
                    if degraded_payload:
                        msg_entry["degraded_no_tools"] = True
                        if degraded_reason_payload:
                            msg_entry["degraded_reason"] = degraded_reason_payload
                if is_error:
                    msg_entry["is_error"] = True
                if error_text:
                    msg_entry["error"] = error_text
                if schema_version is not None:
                    msg_entry["schema_version"] = schema_version
                if deliverable_payload:
                    msg_entry["deliverable_paths"] = list(deliverable_payload)
                if deliverable_label_payload:
                    msg_entry["deliverable_label"] = deliverable_label_payload
                messages.append(msg_entry)

            # Гарантируем персистентность структуры OpenAI-истории для LLM
            if hasattr(self, "chat_history") and isinstance(self.chat_history, list):
                self.current_session["chat_history"] = list(self.chat_history)

            # 3. Детерминированное сохранение на диск
            SessionManager.save_session(self.current_session, trigger_memory=trigger_memory)

    def _trigger_memory_extraction(self):
        """
        Ленивая экстракция долговременной памяти (Lazy Memory Extraction).
        Исполняется строго в конце завершённого хода диалога после ответа ассистента.
        """
        # Защита от преждевременного извлечения памяти
        if getattr(self, "_is_initializing", False) or getattr(self, "_is_switching_session", False):
            logger.debug("[Memory] Экстракция памяти пропущена: идет инициализация или смена сессии.")
            return

        # Защита от извлечения в инженерном режиме (изоляция LanceDB)
        if (hasattr(self, "is_engineer_mode_active") and self.is_engineer_mode_active()) or getattr(self, "_engineering_mode_active", False):
            return

        # Проверка наличия сообщений: извлекать факты можно только если есть реальный диалог пользователя
        if not getattr(self, "chat_history", None) or len(self.chat_history) < 2:
            return

        messages = self.current_session.get("messages", []) if getattr(self, "current_session", None) else []
        if not messages or len(messages) < 2:
            return

        # 1. Режим Ассистента: долгосрочные факты о пользователе
        if getattr(self, "current_mode", None) == "assistant":
            from services.memory_extractor import MemoryExtractor
            MemoryExtractor.extract_facts_async(messages, context=self)

        # 2. Режим Ролевого чата: NPC и факты сцены (history/cast_<id>.json)
        elif getattr(self, "current_mode", None) == "roleplay":
            if hasattr(self, "_trigger_roleplay_memory_extraction"):
                self._trigger_roleplay_memory_extraction()

    def append_message(self, role: str, content: str) -> Any:
        """Выводит сообщение в чат по роли (user / assistant)."""
        is_user = (role.lower() in ("user", "вы", "пользователь"))
        sender_name = "Вы" if is_user else (self.active_character.name if (hasattr(self, "active_character") and self.active_character) else "Элария")
        avatar = None
        if not is_user and hasattr(self, "_get_current_avatar_path"):
            avatar = self._get_current_avatar_path()
        return self._append_message(sender_name, content, is_user=is_user, avatar_path=avatar)
    def _check_text_loop(self, text: str, min_len: int = 35, max_len: int = 400) -> tuple[bool, str]:
        n = len(text)
        if n < min_len * 2:
            return False, text

        # 1. Быстрая эвристика: проверка повторения по последнему законченному предложению
        last_punct = max(text.rfind(". "), text.rfind("! "), text.rfind("? "))
        if last_punct > min_len:
            tail = text[last_punct + 2:].strip()
            if len(tail) >= min_len:
                prev_pos = text.rfind(tail, 0, last_punct)
                if prev_pos != -1 and (last_punct - prev_pos) <= len(tail) + 4:
                    logger.warning(f"[NeonRoute.AntiLoop] Обнаружен повтор фразы ({len(tail)} симв.). Срез.")
                    return True, text[:last_punct + 2].rstrip()

        # 2. Прореженный перебор с шагом 8 (снижение нагрузки на CPU в 8 раз)
        limit = min(max_len, n // 2) + 1
        for length in range(min_len, limit, 8):
            chunk = text[-length:]
            if len(set(chunk.strip())) < 6:
                continue
            if chunk == text[-2 * length : -length]:
                logger.warning(
                    f"[NeonRoute.AntiLoop] Обнаружен цикл повторения токенов ({length} симв.). Прерывание стрима."
                )
                return True, text[:-length].rstrip()

        return False, text

    def _detect_repetition_loop(self, text: str, min_len: int = 35, max_len: int = 400) -> tuple[bool, str]:
        open_matches = list(re.finditer(r'<(?:think|thought|reasoning|analyze)\b[^>]*>', text, re.IGNORECASE))
        close_matches = list(re.finditer(r'</(?:think|thought|reasoning|analyze)>', text, re.IGNORECASE))

        # Если открывающий тег есть, а закрывающего еще нет (или последний открывающий после последнего закрывающего)
        if open_matches:
            if not close_matches or open_matches[-1].start() > close_matches[-1].end():
                return False, text

        # Если закрывающий тег есть — отдели префикс до конца последнего </think>,
        # прогоняй эвристики зацикливания только по чистовому хвосту после </think>
        if close_matches:
            last_close_end = close_matches[-1].end()
            thought_prefix = text[:last_close_end]
            clean_tail = text[last_close_end:]
            is_loop, cut_tail = self._check_text_loop(clean_tail, min_len=min_len, max_len=max_len)
            if is_loop:
                return True, thought_prefix + cut_tail
            return False, text

        return self._check_text_loop(text, min_len=min_len, max_len=max_len)

    def _handle_user_submit(self, text: Optional[str] = None, attached_files: Optional[List[Path]] = None):
        """
        Точка входа обработки пользовательского ввода (или вызова из маршрутизации).
        """
        if text is not None and hasattr(self, "input_box") and self.input_box:
            self.input_box.setPlainText(text)
        return self._on_send_clicked()

    def _on_send_clicked(self):
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        if hasattr(self, "_remove_greeting_cycler_chip"):
            self._remove_greeting_cycler_chip()
        if hasattr(self, "_cancel_lms_reload"):
            self._cancel_lms_reload()

        text = self.input_box.toPlainText().strip()
        if not text and not self.attached_files:
            return

        # Гарантируем активную сессию при раннем клике до завершения фоновой загрузки списка сессий
        if getattr(self, "current_session", None) is None and hasattr(self, "_create_new_session"):
            self._create_new_session(getattr(self, "current_mode", "assistant") or "assistant")

        if hasattr(self, "ui_context") and self.ui_context and hasattr(self.ui_context, "get_service_state"):
            from ui.common.ui_context import ServiceReadiness
            llm_state = self.ui_context.get_service_state("llm_server")
            if llm_state == ServiceReadiness.WARMING:
                if hasattr(self, "statusBar") and callable(self.statusBar) and self.statusBar():
                    self.statusBar().showMessage("⏳ Сервер LLM ещё запускается — запрос поставлен в очередь...", 4000)
            elif llm_state == ServiceReadiness.ERROR:
                if hasattr(self, "statusBar") and callable(self.statusBar) and self.statusBar():
                    self.statusBar().showMessage("⚠️ Сервер LLM в состоянии ошибки — проверьте модель или настройки движка.", 5000)

        logger.info(
            "[SendFlow] _on_send_clicked: mode=%r, is_busy=%r, has_session=%s, text_len=%d, attachments=%d",
            getattr(self, "current_mode", None),
            getattr(self, "is_busy", None),
            bool(getattr(self, "current_session", None)),
            len(text),
            len(self.attached_files) if hasattr(self, "attached_files") and self.attached_files else 0,
        )

        self._send_click_ts = time.perf_counter()
        self._last_llm_msg_text = None

        try:
            self.input_box.clear()
            attached_copy = list(self.attached_files)
            if hasattr(self, "input_panel") and hasattr(self.input_panel, "clear_attachments"):
                self.input_panel.clear_attachments()
            else:
                self.attached_files.clear()
                self._update_attachments_ui()

            user_text = text
            self._current_user_request = (user_text or "").strip()
            lower_text = user_text.lower()

            # Выбор стиля арта полностью делегирован LLM через протокол --model
            guidance = None
            self._pre_routed_art_style = None
            self._pre_routed_art_guidance = None

            from services.sandbox_manager import SandboxManager
            from services.vision_utils import VisionUtils

            image_exts = {".png", ".jpg", ".jpeg", ".webp"}
            image_attachments = [p for p in attached_copy if p.suffix.lower() in image_exts and p.exists()]

            resolved_image_path = _resolve_target_image(user_text)
            if not resolved_image_path and image_attachments:
                resolved_image_path = str(image_attachments[0].resolve())

            is_eng_for_img = self.is_engineer_mode_active() if hasattr(self, "is_engineer_mode_active") else False
            doc_creation_verbs = ("создай", "сделай", "сверстай", "построй", "перенеси", "таблиц", "документ", "excel", "word", "docx", "xlsx")
            is_doc_task = bool(is_eng_for_img and resolved_image_path and any(v in user_text.lower() for v in doc_creation_verbs))

            if is_doc_task and resolved_image_path:
                # Отображение сообщения в UI и отправка в инженерный воркер
                img_path = Path(resolved_image_path)
                display_text = user_text or f"🖼️ [Макет: {img_path.name}]"
                self._append_message("Вы", display_text, is_user=True, image_path=img_path, file_paths=attached_copy)

                if getattr(self, "current_session", None) and not self.current_session.get("is_custom_titled", False):
                    char_name = getattr(self.active_character, "name", "") if hasattr(self, "active_character") and self.active_character else ""
                    new_title = SessionManager.generate_smart_title(
                        prompt=user_text or getattr(self, "_current_user_request", ""),
                        mode=getattr(self, "current_mode", "assistant"),
                        character_name=char_name
                    )
                    self.current_session["title"] = new_title
                    self.current_session["is_custom_titled"] = True
                    SessionManager.save_session(self.current_session)

                    sess_id = self.current_session.get("id")
                    if sess_id and hasattr(self, "_session_items") and sess_id in self._session_items:
                        _, it_w = self._session_items[sess_id]
                        it_w.update_title(new_title)

                self.chat_history.append({"role": "user", "content": user_text or ""})
                self._save_current_session()
                self._scroll_to_bottom()

                dispatcher = getattr(self, "_dispatch_dsh_engineer_worker", None)
                if dispatcher is None:
                    self._append_message(
                        "Элария",
                        "⚠️ DSH-диспетчер недоступен; старый инженерный конвейер отключён.",
                        is_user=False,
                        is_error=True,
                    )
                    return
                if not dispatcher(
                    task_prompt=user_text,
                    attached_files=attached_copy,
                    image_path=resolved_image_path,
                ):
                    self._append_message(
                        "Элария",
                        "⚠️ Не удалось запустить DSH-агента для этой задачи.",
                        is_user=False,
                        is_error=True,
                    )
                return

            # 3. ИНАЧЕ (обычный диалоговый режим чата, например вопросы "что на картинке?", "опиши скриншот"):
            vision_content: Optional[List[Dict[str, Any]]] = None
            primary_user_image: Optional[Path] = None

            if resolved_image_path and Path(resolved_image_path).exists():
                image_payload = VisionUtils.prepare_image_payload(resolved_image_path, max_dim=768)
                content = [
                    {"type": "text", "text": user_text},
                    image_payload
                ]
                vision_content = content
                primary_user_image = Path(resolved_image_path)
                logger.info(f"Vision payload: изображение {primary_user_image.name} подготовлено через VisionUtils (max_dim=768)")
            else:
                content = user_text
                vision_content = None

            # Add user message to UI and history (displaying user attached image thumbnail in bubble)
            display_text = user_text or ("🖼️ [Прикреплено изображение]" if primary_user_image else "📄 [Прикреплен файл]")
            self._append_message("Вы", display_text, is_user=True, image_path=primary_user_image, file_paths=attached_copy)

            if getattr(self, "current_session", None) and not self.current_session.get("is_custom_titled", False):
                char_name = getattr(self.active_character, "name", "") if hasattr(self, "active_character") and self.active_character else ""
                new_title = SessionManager.generate_smart_title(
                    prompt=user_text or getattr(self, "_current_user_request", ""),
                    mode=getattr(self, "current_mode", "assistant"),
                    character_name=char_name
                )
                self.current_session["title"] = new_title
                self.current_session["is_custom_titled"] = True
                SessionManager.save_session(self.current_session)

                sess_id = self.current_session.get("id")
                if sess_id and hasattr(self, "_session_items") and sess_id in self._session_items:
                    _, it_w = self._session_items[sess_id]
                    it_w.update_title(new_title)

            # В историю для LLM кладем сформированное сообщение
            self.chat_history.append({"role": "user", "content": content})
            if hasattr(self, "btn_load_character") and self.current_mode == "roleplay":
                self.btn_load_character.setEnabled(False)
                self.btn_load_character.setText("🔒 Компаньон зафиксирован")
                self.btn_load_character.setToolTip("Смена персонажа заблокирована после старта диалога. Для выбора другого начните новый чат (+ Новый).")
            if hasattr(self, "_check_mode_lock"):
                self._check_mode_lock()

            # Интеллектуальное чтение документов и вложений через DocumentParser
            from services.document_parser import DocumentParser

            attached_texts = []
            docs_meta = []
            is_eng_active = self.is_engineer_mode_active() if hasattr(self, "is_engineer_mode_active") else False
            is_asst_mode = (getattr(self, "current_mode", "assistant") == "assistant") and not is_eng_active

            for p in attached_copy:
                if DocumentParser.is_supported(p) and p.exists():
                    try:
                        if is_asst_mode:
                            parsed_doc = DocumentParser.parse_file(p)
                            if parsed_doc:
                                from services.assistant_prompt_builder import AssistantPromptBuilder
                                prefix = "\n\n" + AssistantPromptBuilder.build_document_context(parsed_doc)
                                attached_texts.append(prefix)
                                docs_meta.append({
                                    "filename": parsed_doc.filename,
                                    "extension": parsed_doc.extension,
                                    "summary": parsed_doc.summary_header,
                                    "is_truncated": parsed_doc.is_truncated,
                                    "size_kb": parsed_doc.size_kb,
                                    "page_count": parsed_doc.page_count
                                })
                                logger.info(f"Документ {p.name} разобран через parse_file ({len(parsed_doc.content)} симв.)")
                        else:
                            f_content = DocumentParser.extract_text(p)
                            if f_content and f_content.strip():
                                if is_eng_active:
                                    prefix = f"\n\n[ВХОДЯЩИЙ МАТЕРИАЛ ДЛЯ ОЗНАКОМЛЕНИЯ В ОЗУ: Файл '{p.name}']\n(Справочный документ. Это не запрос на изменение диска за пределами workspace):\n\"\"\"\n{f_content}\n\"\"\""
                                else:
                                    prefix = f"\n\n### Содержимое прикрепленного файла [{p.name}]:\n\"\"\"\n{f_content}\n\"\"\""
                                attached_texts.append(prefix)
                                logger.info(f"Документ {p.name} успешно прочитан ({len(f_content)} симв.)")
                    except Exception as e:
                        logger.warning(f"Ошибка чтения {p.name}: {e}")

            # Сохранение метаданных прикрепленного документа в сессию для истории
            if docs_meta and getattr(self, "current_session", None) and isinstance(self.current_session, dict):
                messages = self.current_session.get("messages", [])
                if messages:
                    for m in reversed(messages):
                        if m.get("is_user") or m.get("role") == "user":
                            m["attached_documents"] = docs_meta
                            break

            user_query = user_text.strip()
            if attached_texts:
                base_q = user_query if user_query else "Изучи прикрепленный файл и предоставь краткую выжимку его сути и содержания."
                full_prompt_for_llm = (base_q + "".join(attached_texts)).strip()
            else:
                full_prompt_for_llm = user_query or "Опиши изображение"

            if self.chat_history and self.chat_history[-1]["role"] == "user":
                if vision_content is not None:
                    if attached_texts:
                        content[0]["text"] = full_prompt_for_llm
                    self.chat_history[-1]["content"] = content
                else:
                    self.chat_history[-1]["content"] = full_prompt_for_llm

            # Lock model on first message in this chat
            if self.current_session:
                self.current_session["is_model_locked"] = True
                if hasattr(self, "lm_combo") and self.lm_combo:
                    self.lm_combo.setEnabled(False)
                    self.lm_combo.setToolTip("Модель зафиксирована для этого диалога")

            self._save_current_session()
            self._tool_loop_count = 0
            self._tool_executed_this_turn = False
            self._turn_bubble = None
            self._is_post_tool_synthesis = False
            self._synthesis_first_chunk = False
            self._turn_assistant_widget = None
            self._pending_workspace_file = None
            self._last_tool_bubble = None
            self._script_executed_this_turn = False
            # Сброс буфера потокового вывода
            self._stream_token_buffer = ""
            if hasattr(self, "_stream_flush_timer") and self._stream_flush_timer is not None:
                self._stream_flush_timer.stop()
            self._scroll_to_bottom()

            # Проверка возврата модели из RAM при переходе от !art к обычному диалогу (выполняется в воркере)
            lower_t = user_query.lower()
            is_art_cmd = lower_t.startswith(('!art', '!арт', '!img', '!картинка'))
            if not is_art_cmd and getattr(self, 'current_mode_is_art', False):
                self.current_mode_is_art = False

            # Приоритетная маршрутизация: исключительно при активном режиме «Инженер»
            is_eng_active = self.is_engineer_mode_active()
            if is_eng_active:
                if self.chat_history and self.chat_history[-1]["role"] == "user":
                    self.chat_history[-1]["content"] = user_text or user_query
                dispatcher = getattr(self, "_dispatch_dsh_engineer_worker", None)
                if dispatcher is None:
                    self._append_message(
                        "Элария",
                        "⚠️ DSH-диспетчер недоступен; старый инженерный конвейер отключён.",
                        is_user=False,
                        is_error=True,
                    )
                    return
                if not dispatcher(
                    task_prompt=user_text or user_query,
                    attached_files=attached_copy,
                ):
                    self._append_message(
                        "Элария",
                        "⚠️ Не удалось запустить DSH-агента для этой задачи.",
                        is_user=False,
                        is_error=True,
                    )
                return

            # Если сформирован мультимодальный контент (Vision анализ скриншота/изображения), 
            # передаем задачу с сохранением активного режима (RP vs Assistant)
            self._last_has_vision_flag = bool(vision_content)
            if vision_content is not None:
                is_rp = (getattr(self, "current_mode", "assistant") == "roleplay")
                self._enqueue_llm_task(is_roleplay=is_rp, vision_content=vision_content, art_guidance=None)
                return

            # Передаем полный промпт для модели, но исходный user_query для проверки намерений
            self._route_and_enqueue(full_prompt_for_llm, attached_files=attached_copy, vision_content=None, user_query=user_query, art_guidance=None)
        except Exception:
            logger.exception("[SendFlow] Необработанное исключение в _on_send_clicked")

    def _enqueue_llm_task(
        self,
        is_roleplay: bool = False,
        is_excel: bool = False,
        is_word: bool = False,
        vision_content: Optional[List[Dict[str, Any]]] = None,
        art_guidance: Optional[str] = None
    ):
        if is_roleplay:
            if hasattr(self, "_enqueue_roleplay_llm_task"):
                return self._enqueue_roleplay_llm_task(vision_content=vision_content, art_guidance=art_guidance)
        else:
            is_eng_mode = self.is_engineer_mode_active() if hasattr(self, "is_engineer_mode_active") else False
            if not is_eng_mode and hasattr(self, "_enqueue_assistant_llm_task"):
                return self._enqueue_assistant_llm_task(
                    is_excel=is_excel,
                    is_word=is_word,
                    vision_content=vision_content,
                    art_guidance=art_guidance
                )

        self._requested_word_export = is_word
        self._requested_excel_export = is_excel

        if art_guidance is None:
            art_guidance = getattr(self, "_pre_routed_art_guidance", None)


        is_eng = self.is_engineer_mode_active() if hasattr(self, "is_engineer_mode_active") else False
        active_mode = "engineer" if is_eng else ("roleplay" if is_roleplay else "assistant")

        from utils.config_manager import (
            ConfigManager,
            resolve_session_model,
            resolve_session_thinking_override,
        )
        _cfg_m = getattr(self, "app_config", None)
        _live_cfg = ConfigManager.load_config() or (_cfg_m if isinstance(_cfg_m, dict) else {})
        _curr_sess_obj = getattr(self, "current_session", None)
        _fallback_model = (
            (self.lm_combo.currentText().strip() if hasattr(self, "lm_combo") and self.lm_combo else "")
            or getattr(self, "active_lms_model", "")
            or (_curr_sess_obj.get("model_id") if isinstance(_curr_sess_obj, dict) else "")
            or (getattr(self.lm_client, "_last_loaded_model_id", None) if getattr(self, "lm_client", None) else None)
            or ""
        )
        model_name = resolve_session_model(
            _curr_sess_obj,
            mode=active_mode,
            cfg=_live_cfg,
            fallback_model=_fallback_model,
        )
        if model_name.startswith("default"):
            model_name = None

        # ── ПРОВЕРКА ТРИГГЕРА АРТА ДО СБОРКИ КОНТЕКСТА ──
        _req = getattr(self, "_current_user_request", "")
        if not _req and hasattr(self, "chat_history") and self.chat_history:
            for _h in reversed(self.chat_history):
                if _h.get("role") == "user":
                    _req = str(_h.get("content", ""))
                    break

        from ui.controllers.assistant_flow_controller import AssistantFlowControllerMixin
        _should_art = (not is_roleplay and not is_eng and not vision_content and AssistantFlowControllerMixin._should_trigger_assistant_art(_req))

        from services.session_manager import get_mode_profile
        from services.token_budget_manager import TokenBudgetManager
        from services.assistant_prompt_builder import AssistantPromptBuilder
        from services.roleplay_prompt_builder import RoleplayPromptBuilder
        _app_cfg = (
            getattr(self, "app_config", None)
            if isinstance(getattr(self, "app_config", None), dict)
            else None
        )
        from services.telemetry import resolve_context_limit
        context_limit = resolve_context_limit(
            mode=active_mode,
            model_name=model_name,
            session=getattr(self, "current_session", None),
            app_config=_app_cfg,
        )
        target_ctx_len = context_limit.limit_tokens
        target_ctx_source = context_limit.source
        mode_profile = get_mode_profile(active_mode, model_name=model_name, app_config=_app_cfg)
        base_history_limit = mode_profile.get("history_limit", 35)

        active_cast_block = ""
        recalled_lore_block = ""
        meta_context_block = ""
        effective_world_facts = None

        # Разрешение имени пользователя строго по типу режима
        curr_sess_id = self.current_session.get("id") if self.current_session else None
        sess_persona_id = self.current_session.get("user_persona_id") if self.current_session else None
        active_p = SessionManager.get_active_user_persona(is_roleplay=is_roleplay, session_persona_id=sess_persona_id)
        effective_user_name = active_p.get("name") or "Пользователь"
        is_dm = bool(self.current_session.get("is_dm_mode", False)) if self.current_session else False

        current_session = self.current_session if getattr(self, "current_session", None) else {}
        from services.session_manager import get_effective_sampling_params
        mode_str = "engineer" if is_eng else ("roleplay" if is_roleplay else "assistant")

        extra_req_overrides: Dict[str, Any] = {}
        if isinstance(current_session.get("sampling_overrides"), dict):
            extra_req_overrides.update(current_session["sampling_overrides"])
        elif is_roleplay and getattr(self, "active_character", None):
            char_ovr = getattr(self.active_character, "sampling_overrides", {}) or getattr(self.active_character, "sampling_params", {}) or {}
            if isinstance(char_ovr, dict):
                extra_req_overrides.update(char_ovr)

        effective_sampling = get_effective_sampling_params(
            mode=mode_str,
            model_name=model_name or "",
            session=current_session,
            request_overrides=extra_req_overrides or None,
            app_config=_app_cfg,
        )

        temp = float(effective_sampling.get("temperature", 0.70))
        min_p = float(effective_sampling.get("min_p", 0.05))
        rep_pen = float(effective_sampling.get("repeat_penalty", effective_sampling.get("repetition_penalty", 1.05)))
        top_p_val = effective_sampling.get("top_p", 0.95)
        top_p = float(top_p_val) if top_p_val is not None else 0.95
        dry_mult = 0.00 if is_eng else float(effective_sampling.get("dry_multiplier", 0.80))
        xtc_prob = 0.00 if is_eng else float(effective_sampling.get("xtc_probability", 0.30 if self.current_mode == "roleplay" else 0.20))
        xtc_thresh = float(effective_sampling.get("xtc_threshold", 0.10))

        # ── ЕДИНЫЙ БЮДЖЕТ КОНТЕКСТА ДЛЯ ВСЕХ ТРЁХ РЕЖИМОВ ──
        decision = None
        trim_threshold_tokens = int(
            getattr(context_limit, "trim_threshold_tokens", 0)
            or int(target_ctx_len * 0.9)
        )
        if _should_art:
            effective_history_limit = 6
            effective_max_tokens = 512
            history_slice = AssistantPromptBuilder.slice_history(self.chat_history, max_history_messages=effective_history_limit)
        else:
            free_vram = None
            if hasattr(self, "system_monitor") and self.system_monitor:
                try:
                    free_vram = self.system_monitor.get_free_vram_mb()
                except Exception:
                    free_vram = None
            prompt_tokens = TokenBudgetManager.estimate_messages_tokens(self.chat_history)
            if _req and (not self.chat_history or self.chat_history[-1].get("content") != _req):
                prompt_tokens += TokenBudgetManager.estimate_text_tokens(_req) + 5
            decision = TokenBudgetManager.calculate_context_budget(
                current_prompt_tokens=prompt_tokens,
                mode=active_mode,
                free_vram_mb=free_vram,
                target_context_window=target_ctx_len,
                model_name=model_name,
                configured_limit=target_ctx_len,
                trim_threshold=trim_threshold_tokens,
                response_reserve_tokens=int(effective_sampling.get("max_tokens") or mode_profile.get("sampling", {}).get("max_tokens", 0) or 0),
                source=target_ctx_source,
            )
            effective_history_limit = decision.history_limit
            effective_max_tokens = decision.max_tokens
            if is_eng:
                # Engineer keeps root anchors; ContextWindowBuilder trims by trim_threshold.
                history_slice = self.chat_history
            elif is_roleplay:
                history_slice = RoleplayPromptBuilder.slice_history(self.chat_history, max_history_messages=effective_history_limit)
            else:
                history_slice = AssistantPromptBuilder.slice_history(self.chat_history, max_history_messages=effective_history_limit)

        has_custom_max_tok = ("max_tokens" in effective_sampling)
        user_max_tokens = effective_sampling.get("max_tokens")
        if _should_art:
            target_max_tokens = 512
        elif decision and decision.is_emergency:
            # Аварийный аппаратный предохранитель: принудительно Ступень 3 (512 токенов)
            target_max_tokens = 512
        elif has_custom_max_tok and user_max_tokens:
            # Пользовательские настройки (глобальные или сессионные)
            target_max_tokens = int(user_max_tokens)
        else:
            # Штатная динамическая подстановка ступени двухконтурной модели (1024, 768, 512)
            target_max_tokens = effective_max_tokens

        effective_temp = 0.15 if is_eng else temp
        stop_tokens = None if is_roleplay else ["\n\nПользователь:", "\n\nUser:"]

        messages = SessionManager.get_lm_studio_messages(
            history=history_slice,
            mode="engineer" if is_eng else "assistant",
            is_roleplay=False,
            character_card=None,
            is_excel=is_excel,
            is_word=is_word,
            vision_content=vision_content,
            history_limit=effective_history_limit,
            model=model_name,
            max_context_tokens=target_ctx_len,
            response_reserve_tokens=target_max_tokens,
            configured_limit=target_ctx_len,
            trim_threshold=trim_threshold_tokens,
            context_source=target_ctx_source,
            user_name=effective_user_name,
            session_id=curr_sess_id,
            session_persona_id=sess_persona_id,
            is_engineer=is_eng,
            world_facts=None,
            art_guidance=art_guidance,
            active_cast_block="",
            recalled_lore_block="",
            meta_context_block="",
            is_dm_mode=is_dm,
            user_query=_req,
            task_text=_req
        )

        from services.assistant_flow import resolve_effective_thinking
        mode_str = "engineer" if is_eng else ("roleplay" if is_roleplay else "assistant")
        sess_thinking_override = resolve_session_thinking_override(
            getattr(self, "current_session", None),
            model_name or "",
        )
        enable_thinking = resolve_effective_thinking(
            mode=mode_str,
            model_name=model_name,
            active_skill=None,
            explicit_override=sess_thinking_override,
        )

        llm_kwargs = {
            "messages": messages,
            "model": model_name,
            "temperature": effective_temp,
            "stop": stop_tokens,
            "is_roleplay": is_roleplay,
            "is_engineer": is_eng,
            "context_length": target_ctx_len,
            "max_tokens": target_max_tokens,
            "configured_limit": target_ctx_len,
            "trim_threshold": trim_threshold_tokens,
            "response_reserve_tokens": target_max_tokens,
            "context_source": target_ctx_source,
            "min_p": min_p,
            "top_p": top_p,
            "repetition_penalty": rep_pen,
            "repeat_penalty": rep_pen,
            "dry_multiplier": dry_mult,
            "dry_base": 1.75,
            "dry_allowed_length": 2,
            "dry_penalty_last_n": 0,
            "xtc_probability": xtc_prob,
            "xtc_threshold": xtc_thresh,
            "stream": True,
            "enable_thinking": enable_thinking
        }

        from utils.config_manager import is_cloud_model_ref
        task = InferenceTask(
            name="LLM Ответ",
            task_type="llm",
            func=self.lm_client.chat_completion,
            kwargs=llm_kwargs,
            abort_fn=self.lm_client.abort,
            metadata={
                "is_excel": is_excel,
                "is_word": is_word,
                "is_roleplay": is_roleplay,
                "has_vision": bool(vision_content),
                "model": model_name,
                "is_cloud_llm": is_cloud_model_ref(model_name),
                "session_id": curr_sess_id,
                "mode": active_mode,
            }
        )

        self._attach_telemetry_context(
            task,
            curr_sess_id,
            context_limit_source=target_ctx_source,
        )
        self._active_tasks[task.id] = task
        self.task_queue.enqueue(task)

    def _attach_telemetry_context(
        self,
        task: Any,
        session_id: Optional[str],
        context_limit_source: str = "unknown",
    ) -> None:
        """Привязывает LLM-задачу к сервисной телеметрии без разбора ответа в UI."""
        try:
            from services.telemetry import TelemetryContext
            task.kwargs["telemetry_context"] = TelemetryContext(
                session_id=str(session_id) if session_id else None,
                turn_id=str(getattr(task, "id", "") or uuid.uuid4()),
                request_id=str(getattr(task, "id", "") or uuid.uuid4()),
                purpose="dialog",
                is_service=False,
                enqueued_at_mono=float(
                    getattr(task, "created_at", time.perf_counter())
                ),
                context_limit_source=str(context_limit_source or "unknown"),
            )
        except Exception as exc:
            logger.debug("[ChatFlow] Не удалось привязать telemetry context: %s", exc)

    def _flush_stream_buffer(self, force: bool = False):
        """Сбрасывает накопленный буфер токенов в бабл текущего хода с частотой ~28 FPS с подавлением служебных тегов."""
        if not hasattr(self, "_stream_token_buffer") or not self._stream_token_buffer:
            if not force and hasattr(self, "_stream_flush_timer") and self._stream_flush_timer.isActive():
                if getattr(self, "_current_streaming_widget", None) is None:
                    self._stream_flush_timer.stop()
            return

        buf = self._stream_token_buffer
        bubble = getattr(self, "_turn_bubble", None)

        held_tool_tail = ""
        m_tool_stream = re.search(r'<<TOOL|<<$', buf, flags=re.IGNORECASE)
        if m_tool_stream:
            held_tool_tail = buf[m_tool_stream.start():]
            buf = buf[:m_tool_stream.start()]

        from services.assistant_flow import StreamArtTagFilter
        art_filter = getattr(self, "_stream_art_filter", None)
        if art_filter is None:
            art_filter = StreamArtTagFilter()
            self._stream_art_filter = art_filter

        prior_text = getattr(bubble, "raw_text", "") if bubble is not None else ""
        chunk_to_render, has_art_trigger = art_filter.process_buffer(buf, prior_text=prior_text, force=force)
        self._stream_token_buffer = art_filter.buffer + held_tool_tail

        from services.service_state import service_is_online
        if getattr(self, "service_state_store", None) is not None:
            forge_online = service_is_online(self, "forge", "pill_forge")
        else:
            pill_forge = getattr(self, "pill_forge", None)
            forge_online = True if pill_forge is None else bool(getattr(pill_forge, "is_online", False))

        if forge_online and has_art_trigger and bubble is not None and hasattr(bubble, "show_art_loading_placeholder"):
            extracted_prompt = None
            cast_ar = None
            if getattr(art_filter, "is_json_stream", False):
                m_ar = re.search(r'["\']aspect_ratio["\']\s*:\s*["\']([^"\']+)["\']', buf or "")
                if m_ar:
                    cast_ar = m_ar.group(1).strip()
                    bubble.show_art_loading_placeholder(aspect_ratio=cast_ar, prompt=None)
            else:
                full_text = (prior_text or "") + (buf or "")
                img_match = art_filter.RE_IMAGE_FULL.search(full_text)
                if img_match:
                    tag_content = img_match.group(0)
                    m_prompt = TextRegexFilter.RE_IMAGE_TAG.search(tag_content)
                    if m_prompt:
                        extracted_prompt = m_prompt.group(1).strip()
                bubble.show_art_loading_placeholder(aspect_ratio=cast_ar, prompt=extracted_prompt)

        if not chunk_to_render:
            return

        if bubble is not None:
            try:
                bubble.append_stream_chunk(chunk_to_render)
                self._scroll_to_bottom()

                # Анти-зацикливание (Anti-Loop Guard): активно только в диалогах, в коде инженера отключено
                raw = getattr(bubble, "raw_text", "")
                is_eng = hasattr(self, "is_engineer_mode_active") and self.is_engineer_mode_active()
                if not is_eng and len(raw) > 250:
                    is_loop, clean_text = self._detect_repetition_loop(raw)
                    if is_loop:
                        self._antiloop_aborted = True
                        loop_preview = raw[-120:].replace('\n', ' ') if len(raw) > 120 else raw.replace('\n', ' ')
                        logger.warning(
                            f"[AntiLoopGuard] Обнаружено зацикливание текста ({len(raw)} симв.). "
                            f"Поток прерван, ответ усечен до {len(clean_text)} симв. Хвост: '{loop_preview}'"
                        )
                        if hasattr(self, "task_queue") and hasattr(self.task_queue, "abort_current"):
                            self.task_queue.abort_current()
                        elif hasattr(self, "lm_client") and hasattr(self.lm_client, "abort"):
                            self.lm_client.abort()
                        bubble.set_text(clean_text)
                        if hasattr(self, "_stream_flush_timer") and self._stream_flush_timer.isActive():
                            self._stream_flush_timer.stop()
            except (RuntimeError, AttributeError):
                self._turn_bubble = None
                self._current_streaming_widget = None

    def _get_active_task_session_id(self, task: Optional[Any] = None) -> Optional[str]:
        if task is not None and isinstance(getattr(task, "metadata", None), dict):
            sid = task.metadata.get("session_id")
            if sid:
                return str(sid)
        tq = getattr(self, "task_queue", None)
        cur_task = getattr(tq, "current_task", None) if tq is not None else None
        if cur_task is not None and isinstance(getattr(cur_task, "metadata", None), dict):
            sid = cur_task.metadata.get("session_id")
            if sid:
                return str(sid)
        sid = getattr(self, "_active_task_session_id", None)
        return str(sid) if sid else None

    def _is_task_for_current_session(self, task: Optional[Any] = None) -> bool:
        task_sid = self._get_active_task_session_id(task=task)
        if not task_sid:
            return True
        curr_sess = getattr(self, "current_session", None)
        curr_sid = curr_sess.get("id") if isinstance(curr_sess, dict) else None
        if not curr_sid:
            return True
        return str(task_sid) == str(curr_sid)

    def _on_token_streamed(self, chunk: str):
        """Потоковый прием токенов с неблокирующим буферизированным батчингом."""
        if not chunk:
            return

        # Изоляция контекста: сброс в буфер обмена запрещен, если задача отменена или идет смена режима
        if not getattr(self, "is_busy", False) or getattr(self, "_is_switching_session", False):
            return
        if not self._is_task_for_current_session():
            return

        # Защита от Use-After-Free, если бабл был удален в C++
        turn_bubble = getattr(self, "_turn_bubble", None)
        if turn_bubble is not None and isinstance(turn_bubble, QWidget) and sip.isdeleted(turn_bubble):
            self._turn_bubble = None
            self._current_streaming_widget = None

        # Создаем бабл только тогда, когда пришел первый видимый печатный символ
        has_loader = (
            self._has_active_typing_loader()
            if hasattr(self, "_has_active_typing_loader")
            else (getattr(self, "typing_loader", None) is not None)
        )
        if getattr(self, "_turn_bubble", None) is None:
            if not chunk.strip():
                return
            if getattr(self, "_send_click_ts", None) is not None:
                e2e_ttft = time.perf_counter() - self._send_click_ts
                self._send_click_ts = None
                logger.info(f"[UI-TELEMETRY] End-to-End TTFT: {e2e_ttft:.2f} сек (Send -> UI First Token)")
            if has_loader:
                self._remove_typing_loader()

            sender_name = self.active_character.name if (hasattr(self, "active_character") and self.active_character) else "Элария"
            avatar = self.active_character.avatar_path if (self.current_mode == "roleplay" and self.active_character) else self._get_current_avatar_path()

            self._turn_bubble = self._append_message(
                sender_name, "", is_user=False, avatar_path=avatar
            )
            if hasattr(self._turn_bubble, "set_knowledge_sources"):
                p_sources = getattr(self, "_pending_knowledge_sources", None)
                if p_sources:
                    self._turn_bubble.set_knowledge_sources(p_sources)
        elif has_loader:
            self._remove_typing_loader()
            # Гарантированный сброс устаревшего visual_intent у нового бабла
            if hasattr(self._turn_bubble, "visual_intent"):
                self._turn_bubble.visual_intent = None
            if getattr(self._turn_bubble, "art_proposal_chip", None) is not None:
                try:
                    self._turn_bubble.art_proposal_chip.deleteLater()
                    self._turn_bubble.art_proposal_chip = None
                except Exception:
                    pass

        self._current_streaming_widget = self._turn_bubble

        # Если идет итоговый синтез после выполнения инструментов, очищаем статус при первом токене
        if getattr(self, "_is_post_tool_synthesis", False) and getattr(self, "_synthesis_first_chunk", False):
            self._synthesis_first_chunk = False
            try:
                if self._turn_bubble is not None:
                    self._turn_bubble.set_text("")
            except (RuntimeError, AttributeError):
                self._turn_bubble = None
                self._current_streaming_widget = None

        # Маршрутизация токенов через ThoughtStreamParser (если активен)
        if getattr(self, "_thought_stream_parser", None) is not None:
            if not getattr(self, "_diag_chunk_logged", False):
                self._diag_chunk_logged = True
                print(f"[DIAG_THINK][2. STREAM FIRST CHUNKS] First chunk received: {repr(chunk)}")
            events = self._thought_stream_parser.feed(chunk)
            for ev_type, ev_data in events:
                try:
                    if ev_type == "start_think":
                        if self._turn_bubble and hasattr(self._turn_bubble, "get_or_create_thought_spoiler"):
                            spoiler = self._turn_bubble.get_or_create_thought_spoiler()
                            if spoiler is not None and hasattr(spoiler, "start_thinking"):
                                spoiler.start_thinking()
                    elif ev_type == "thought_chunk":
                        if self._turn_bubble and hasattr(self._turn_bubble, "append_thought_chunk"):
                            self._turn_bubble.append_thought_chunk(ev_data)
                    elif ev_type == "reset_normal":
                        self._stream_token_buffer = ""
                        if self._turn_bubble and hasattr(self._turn_bubble, "set_text"):
                            self._turn_bubble.set_text("")
                    elif ev_type == "end_think":
                        if self._turn_bubble and hasattr(self._turn_bubble, "finalize_thought"):
                            dur = getattr(self._thought_stream_parser, "duration", 0.0)
                            tc = getattr(self._thought_stream_parser, "token_count", 0)
                            self._turn_bubble.finalize_thought(dur, tc)
                    elif ev_type == "normal_chunk":
                        if ev_data:
                            if not hasattr(self, "_stream_token_buffer"):
                                self._stream_token_buffer = ""
                            self._stream_token_buffer += ev_data
                except (RuntimeError, AttributeError):
                    self._turn_bubble = None
                    self._current_streaming_widget = None
        else:
            # Накопление токенов в буфер
            if not hasattr(self, "_stream_token_buffer"):
                self._stream_token_buffer = ""
            self._stream_token_buffer += chunk

        # Высокоточный таймер сброса (интервал 35 мс ≈ 28 FPS)
        if not hasattr(self, "_stream_flush_timer") or self._stream_flush_timer is None:
            self._stream_flush_timer = QTimer(self)
            self._stream_flush_timer.setInterval(35)
            self._stream_flush_timer.timeout.connect(self._flush_stream_buffer)

        if not self._stream_flush_timer.isActive():
            self._stream_flush_timer.start()

    def _extract_generation_params(self, result: any) -> Optional[Dict[str, Any]]:
        """Extracts generation metadata dictionary from Art Director / Forge result."""
        if not isinstance(result, dict):
            return None
        plan = result.get("plan")
        checkpoint = result.get("checkpoint")
        if not checkpoint and plan:
            checkpoint = getattr(plan, "target_checkpoint", None) or getattr(plan, "model_title", None)
        if not checkpoint:
            checkpoint = "SD Forge"

        forge_info = getattr(self.forge_client, "last_generation_info", {}) or {}
        is_cloud = bool(forge_info.get("is_cloud")) or str(checkpoint or "").startswith("cloud::")
        seed = forge_info.get("seed")
        if seed is None and plan:
            seed = getattr(plan, "seed", -1)
        if seed is None:
            seed = -1

        pos_prompt = ""
        neg_prompt = ""
        steps = 28
        sampler = "DPM++ 2M"
        cfg = 6.0
        denoise = 0.35

        if plan:
            pos_prompt = getattr(plan, "positive_prompt", "") or ""
            neg_prompt = getattr(plan, "negative_prompt", "") or ""
            steps = getattr(plan, "steps", 28)
            sampler = getattr(plan, "sampler_name", "DPM++ 2M")
            cfg = getattr(plan, "cfg_scale", 6.0)
            denoise = getattr(plan, "denoising_strength", 0.35)

        if not pos_prompt and "prompt" in forge_info:
            pos_prompt = forge_info.get("prompt", "")
        if is_cloud:
            if "negative_prompt" in forge_info:
                neg_prompt = forge_info.get("negative_prompt") or ""
            steps = forge_info.get("steps") if "steps" in forge_info else (steps if steps else None)
            sampler = forge_info.get("sampler_name") if "sampler_name" in forge_info else (sampler or None)
            cfg = forge_info.get("cfg_scale") if "cfg_scale" in forge_info else (cfg if cfg else None)
            denoise = forge_info.get("denoising_strength") if "denoising_strength" in forge_info else (denoise if denoise else None)
        else:
            if not neg_prompt and "negative_prompt" in forge_info:
                neg_prompt = forge_info.get("negative_prompt", "")
            if "steps" in forge_info:
                steps = forge_info.get("steps", steps)
            if "sampler_name" in forge_info:
                sampler = forge_info.get("sampler_name", sampler)
            if "cfg_scale" in forge_info:
                cfg = forge_info.get("cfg_scale", cfg)
            if "denoising_strength" in forge_info:
                denoise = forge_info.get("denoising_strength", denoise)

        raw_img_path = result.get("image_path")
        actual_w = getattr(plan, "width", None) if plan else None
        actual_h = getattr(plan, "height", None) if plan else None
        if raw_img_path:
            try:
                p_img = Path(raw_img_path)
                if p_img.is_file():
                    from PIL import Image
                    with Image.open(p_img) as _im_out:
                        actual_w, actual_h = _im_out.size
            except Exception:
                pass

        return {
            "is_cloud": is_cloud,
            "checkpoint": str(checkpoint),
            "seed": seed,
            "positive_prompt": pos_prompt,
            "negative_prompt": neg_prompt,
            "steps": steps,
            "sampler_name": sampler,
            "cfg_scale": cfg,
            "denoising_strength": denoise,
            "image_path": str(raw_img_path) if raw_img_path else None,
            "width": actual_w,
            "height": actual_h,
        }

    @staticmethod
    def _is_normal_model_completion(task: Any, is_background: bool) -> bool:
        """True for a foreground LLM/engineer answer, not for long background work."""
        if task is None or is_background:
            return False
        metadata = getattr(task, "metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
        task_type = getattr(task, "task_type", None)
        return task_type in ("llm", "image", "scene_art", "scene_background") or bool(metadata.get("is_ephemeral_doc"))

    @staticmethod
    def _should_suppress_completion_toast(task: Any, is_background: bool) -> bool:
        """True for tasks that should finish silently without a generic toast."""
        if task is None or is_background:
            return True
        metadata = getattr(task, "metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
        task_type = getattr(task, "task_type", None)
        return task_type in ("knowledge_sync", "memory_consolidation") or bool(metadata.get("silent", False))

    def _on_task_finished(self, task_id: str, result: any):
        self._remove_typing_loader()
        if hasattr(self, "_stream_flush_timer") and self._stream_flush_timer is not None:
            self._stream_flush_timer.stop()

        task = self._active_tasks.get(task_id) if hasattr(self, "_active_tasks") and isinstance(self._active_tasks, dict) else None
        is_background = bool(task and (task.metadata.get("silent", False) or getattr(task, "task_type", None) == "memory"))
        task_sess_id = self._get_active_task_session_id(task=task)
        same_session = self._is_task_for_current_session(task=task)

        if same_session:
            self._flush_stream_buffer(force=True)
        else:
            self._stream_token_buffer = ""
            if hasattr(self, "_stream_art_filter") and self._stream_art_filter is not None:
                self._stream_art_filter.reset()
            self._turn_bubble = None
            self._current_streaming_widget = None

        if self._is_normal_model_completion(task, is_background):
            logger.info(
                "[TaskLifecycle] Штатное завершение ответа модели: task_id=%s type=%s session=%s",
                task_id,
                getattr(task, "task_type", None),
                task_sess_id,
            )
        elif self._should_suppress_completion_toast(task, is_background):
            logger.debug(
                "[TaskLifecycle] Тихое завершение фоновой/служебной задачи: task_id=%s type=%s session=%s",
                task_id,
                getattr(task, "task_type", None),
                task_sess_id,
            )
        else:
            self.statusBar().showMessage("Задача успешно завершена.", 4000)
        self._update_header_for_current_state()

        if not is_background:
            self._force_reset_busy_state(task_id)
        elif task_id and hasattr(self, "_active_tasks") and isinstance(self._active_tasks, dict):
            self._active_tasks.pop(task_id, None)

        # 4. Фон сцены (Scene Background) допускает фоновое сохранение в целевую неактивную сессию
        is_scene_bg = bool(
            (task and task.metadata and task.metadata.get("is_scene_background"))
            or (isinstance(result, dict) and result.get("is_scene_background"))
        )
        if not same_session and not is_background and not is_scene_bg:
            curr_sid = self.current_session.get("id") if getattr(self, "current_session", None) else None
            logger.info(
                f"[ContextIsolation] Пропущен UI-рендер результата задачи для сессии '{task_sess_id}' "
                f"(текущая активная сессия: '{curr_sid}')"
            )
            return

        # 0. Ambiguity Gate: образ не распознан
        if isinstance(result, dict) and result.get("is_ambiguous"):
            plan = result.get("plan")
            clarification = getattr(plan, "clarification_message", "Не удалось распознать образ для генерации.")
            sender_name = getattr(self.active_character, "name", "Элария") if hasattr(self, "active_character") and self.active_character else "Элария"
            
            target_widget = task.metadata.get("target_widget") if (task and task.metadata) else None
            if target_widget and hasattr(target_widget, "set_text"):
                try:
                    target_widget.set_text(clarification)
                except RuntimeError:
                    target_widget = None
            if not target_widget:
                self._append_message(sender_name, clarification, is_user=False)
            self._sync_turn(role="assistant", content=clarification, replace_last=True)
            return

        # 2. Ephemeral Document / Sandbox Script
        if task and task.metadata and task.metadata.get("is_ephemeral_doc"):
            self._handle_engineer_task_finished(task, result)
            return

        # 3. Перевод текста
        if task and task.metadata and task.metadata.get("is_translation"):
            target_widget = task.metadata.get("target_widget")
            translated_text = str(result or "").strip()
            if target_widget and isinstance(target_widget, ChatMessageWidget):
                if translated_text:
                    target_widget.set_translation(translated_text)
                    self._update_message_translation_in_session(target_widget, translated_text)
                else:
                    if getattr(target_widget, "btn_translate", None):
                        target_widget.btn_translate.setText("🌐 Перевести")
            return

        # 4. Фон сцены (Scene Background)
        if (task and task.metadata and task.metadata.get("is_scene_background")) or (isinstance(result, dict) and result.get("is_scene_background")):
            img_p = result.get("image_path") if isinstance(result, dict) else result
            if img_p and Path(img_p).exists():
                norm_img = str(Path(img_p).resolve())
                target_sess_id = task.metadata.get("session_id") if (task and task.metadata) else None
                cur_sess_id = self.current_session.get("id") if self.current_session else None
                if target_sess_id and cur_sess_id != target_sess_id:
                    target_sess = SessionManager.load_session(target_sess_id)
                    if isinstance(target_sess, dict):
                        target_sess["background_image"] = norm_img
                        SessionManager.save_session(target_sess)
                else:
                    if self.current_session:
                        self.current_session["background_image"] = norm_img
                        self._save_current_session()
                    if hasattr(self, "_apply_chat_background"):
                        self._apply_chat_background()
                if hasattr(self, "statusBar") and callable(self.statusBar) and self.statusBar():
                    self.statusBar().showMessage("🖼️ Фон сцены обновлён.", 4000)
            return

        # 5. Генерация изображений (Scene Art vs Standalone Art)
        if isinstance(result, dict) and "image_path" in result:
            captured_mode = self.get_effective_mode() if hasattr(self, "get_effective_mode") else getattr(self, "current_mode", "assistant")
            if captured_mode == "assistant" and hasattr(self, "_handle_assistant_art_completed"):
                if self._handle_assistant_art_completed(task, result):
                    return

            img_path = Path(result["image_path"]) if result.get("image_path") else None
            plan: Optional[GenerationPlan] = result.get("plan")
            gen_params = self._extract_generation_params(result)
            sender_name = getattr(self.active_character, "name", "Элария") if hasattr(self, "active_character") and self.active_character else "Элария"

            if gen_params:
                last_seed = gen_params.get("seed", -1)
                last_prompt = getattr(self, "_last_art_prompt", "") or (task.metadata.get("prompt") if task and task.metadata else "")
                last_meta = {
                    "seed": last_seed,
                    "prompt": last_prompt,
                    "positive_prompt": gen_params.get("positive_prompt", ""),
                    "checkpoint": gen_params.get("checkpoint", ""),
                    "image_path": str(img_path) if img_path else gen_params.get("image_path"),
                    "width": gen_params.get("width"),
                    "height": gen_params.get("height"),
                }
                self._last_art_meta = last_meta
                if self.current_session and isinstance(self.current_session, dict):
                    self.current_session["last_generation"] = last_meta
                if img_path:
                    logger.info(
                        f"[LastArt] Saved: file={img_path.name}, size={last_meta['width']}x{last_meta['height']}, "
                        f"seed={last_seed}, ckpt='{last_meta['checkpoint']}'"
                    )

            target_widget = task.metadata.get("target_widget") if (task and task.metadata) else None

            # А. РЕЖИМ INLINE (Иллюстрация сцены): встраиваем в существующий бабл ответа
            if target_widget or (task and task.metadata and task.metadata.get("is_scene_art")):
                widget_to_update = None
                if target_widget:
                    try:
                        _ = target_widget.objectName()
                        widget_to_update = target_widget
                    except (RuntimeError, AttributeError):
                        widget_to_update = None

                if widget_to_update is None and hasattr(self, "chat_layout"):
                    for i in reversed(range(self.chat_layout.count())):
                        item = self.chat_layout.itemAt(i)
                        w = item.widget() if item else None
                        if w and isinstance(w, ChatMessageWidget) and not getattr(w, "is_user", True):
                            widget_to_update = w
                            break

                if widget_to_update and img_path and img_path.exists():
                    try:
                        # 1. Текст реплики сохраняется: заглушка ставится ТОЛЬКО если бабл изначально был пуст
                        existing_text = getattr(widget_to_update, "raw_text", "") or ""
                        # Без текстовых заглушек при пустом бабле

                        # 2. Изображение монтируется в контейнер бабла (с пропуском дубля при раннем показе)
                        already_early_mounted = (getattr(widget_to_update, "_early_mounted_path", None) == str(img_path))
                        if not already_early_mounted:
                            if hasattr(widget_to_update, "set_image"):
                                widget_to_update.set_image(str(img_path))
                            else:
                                widget_to_update.attach_file(img_path, generation_params=gen_params)

                        if widget_to_update and hasattr(widget_to_update, "set_scene_art_busy"):
                            widget_to_update.set_scene_art_busy(False)

                        if plan and getattr(plan, "negative_prompt", None) and hasattr(widget_to_update, "set_negative_prompt"):
                            widget_to_update.set_negative_prompt(plan.negative_prompt)
                        if gen_params and hasattr(widget_to_update, "set_generation_params"):
                            widget_to_update.set_generation_params(gen_params)
                        if not already_early_mounted and hasattr(self, "_update_message_attachment"):
                            self._update_message_attachment(widget_to_update, img_path, generation_params=gen_params)
                    except RuntimeError:
                        widget_to_update = None
                if task and getattr(task, "metadata", None) and isinstance(task.metadata, dict):
                    task.metadata.pop("pending_early_art_path", None)
                self._pending_early_art_path = None

                if widget_to_update and hasattr(widget_to_update, "set_scene_art_busy"):
                    widget_to_update.set_scene_art_busy(False)

                if not widget_to_update and img_path and img_path.exists():
                    self._append_message(
                        sender_name,
                        "🎨 Иллюстрация сцены готова:",
                        is_user=False,
                        image_path=img_path,
                        negative_prompt=plan.negative_prompt if plan else None,
                        generation_params=gen_params
                    )

                # 3. Синхронизация сессии: сохраняем литературный текст реплики в JSON и добавляем image_path
                if self.current_session and "messages" in self.current_session and img_path:
                    for m in reversed(self.current_session["messages"]):
                        if not m.get("is_user") and m.get("role") in ("assistant", None):
                            m["image_path"] = str(img_path)
                            if gen_params:
                                m["generation_params"] = gen_params
                            # Заглушка выставляется ТОЛЬКО если в сообщении изначально не было текста
                            if not (m.get("text") or "").strip():
                                m["text"] = "🎨 Иллюстрация сцены готова:"
                            break
                    self._save_current_session()

            # Б. РЕЖИМ STANDALONE (Прямой вызов !art / Командный рендер): создаём новый бабл
            elif img_path and img_path.exists():
                model_title = plan.model_title if plan else "SD Forge"
                style_name = plan.style_badge if (plan and plan.style_badge) else "Арт"
                caption = f"🎨 Арт-директор ({model_title} • {style_name}):"
                self._append_message(
                    sender_name,
                    caption,
                    is_user=False,
                    image_path=img_path,
                    negative_prompt=plan.negative_prompt if plan else None,
                    generation_params=gen_params
                )

            self.statusBar().showMessage("Изображение готово.", 5000)
            if hasattr(self, "_check_mode_lock"):
                self._check_mode_lock()
            return

        # 6. Текстовые ответы LLM (если не прошли стримингом)
        if isinstance(result, str):
            self._current_streaming_widget = None
            self._on_llm_response_received(result)
            self._last_llm_msg_text = result

        # 7. Аудио TTS (fallback если задача пришла через общую очередь)
        elif isinstance(result, Path) and result.suffix.lower() == ".wav":
            target_widget = task.metadata.get("target_widget") if (task and task.metadata) else None
            sess_id_meta = task.metadata.get("session_id") if (task and task.metadata) else None
            if target_widget and not getattr(target_widget, "_is_deleted", False) and hasattr(target_widget, "attach_audio"):
                try:
                    _ = target_widget.objectName()
                    target_widget.attach_audio(result)
                    if hasattr(self, "_persist_message_audio_path"):
                        self._persist_message_audio_path(
                            result,
                            target_message=target_widget,
                            session_id=sess_id_meta,
                        )
                    return
                except RuntimeError:
                    pass
            sender_name = self.active_character.name if (hasattr(self, "active_character") and self.active_character) else "Элария"
            self._append_message(sender_name, "Аудиозапись готова:", is_user=False, audio_path=result)

    def _on_tool_execution_finished(self, data: Any):
        """
        Универсальный обработчик завершения выполнения инструментов.
        Безопасно извлекает данные как из словаря dict, так и из объекта ToolResult.
        Гарантирует разблокировку интерфейса в блоке finally.
        """
        if not data:
            logger.warning("[ChatFlowController] Получен пустой ответ от ToolExecutionWorker")
            if hasattr(self, "_force_reset_busy_state"):
                self._force_reset_busy_state()
            return

        # Универсальное извлечение статуса успеха и параметров
        if isinstance(data, dict):
            success = data.get("overall_success", data.get("success", False))
            results = data.get("results", [])
            error_msg = data.get("error", "")
            tool_name = data.get("tool_name", "")
            artifacts = data.get("artifacts", [])
        else:
            success = getattr(data, "success", getattr(data, "overall_success", False))
            results = getattr(data, "results", [])
            error_msg = getattr(data, "error", "")
            tool_name = getattr(data, "tool_name", "")
            artifacts = getattr(data, "artifacts", [])

        try:
            self._tool_executed_this_turn = True
            if hasattr(self, "_remove_typing_loader"):
                self._remove_typing_loader()

            # Если передан единичный результат через ToolResult без списка results
            if not results:
                raw_out = getattr(data, "output", "") if not isinstance(data, dict) else data.get("result", "")
                results = [{
                    "tool_name": tool_name,
                    "result": error_msg if not success and error_msg else raw_out,
                    "success": success
                }]

            # Отрисовка артефактов / файлов в чате, если они присутствуют
            if artifacts:
                for art in artifacts:
                    art_path = Path(art) if not isinstance(art, Path) else art
                    if art_path.exists() and hasattr(self, "_turn_bubble") and self._turn_bubble is not None:
                        if hasattr(self._turn_bubble, "add_workspace_file_card"):
                            self._turn_bubble.add_workspace_file_card(
                                art_path,
                                on_run=getattr(self, "_execute_workspace_script", None)
                            )
                        if hasattr(self, "_update_message_attachment"):
                            self._update_message_attachment(self._turn_bubble, art_path)

            single_artifact = getattr(data, "artifact_path", None) if not isinstance(data, dict) else data.get("artifact_path")
            if single_artifact:
                single_path = Path(single_artifact) if not isinstance(single_artifact, Path) else single_artifact
                if single_path.exists() and hasattr(self, "_turn_bubble") and self._turn_bubble is not None:
                    if hasattr(self._turn_bubble, "add_workspace_file_card"):
                        self._turn_bubble.add_workspace_file_card(
                            single_path,
                            on_run=getattr(self, "_execute_workspace_script", None)
                        )
                    if hasattr(self, "_update_message_attachment"):
                        self._update_message_attachment(self._turn_bubble, single_path)

            obs_parts = []
            for item in results:
                if isinstance(item, dict):
                    t_name = item.get("tool_name", "")
                    t_res = item.get("result", item.get("output", ""))
                else:
                    t_name = getattr(item, "tool_name", "")
                    t_res = getattr(item, "output", getattr(item, "result", ""))
                obs_parts.append(f"[{t_name}]: {str(t_res)}")

            obs_payload = (
                "[Tool Observation:\n"
                + "\n\n".join(obs_parts)
                + "\n]\n\n[Подтверди пользователю результат выполненных действий.]"
            )

            if hasattr(self, "chat_history") and isinstance(self.chat_history, list):
                self.chat_history.append({"role": "user", "content": obs_payload})

            self._is_post_tool_synthesis = True
            self._synthesis_first_chunk = True

            if hasattr(self, "_enqueue_llm_task"):
                self._enqueue_llm_task(is_roleplay=False)

        except Exception as e:
            logger.error(f"[ChatFlowController] Ошибка при обработке результатов инструмента: {e}", exc_info=True)
        finally:
            if hasattr(self, "_force_reset_busy_state"):
                self._force_reset_busy_state()

    @pyqtSlot(str)
    def _on_llm_response_received(self, text: str):
        """
        Единый диспетчер завершения ответа LLM.
        Детерминированно направляет поток в целевой контроллер режима без hasattr и теневого кода.
        """
        if getattr(self, "_is_switching_session", False):
            return
        if not self._is_task_for_current_session():
            self._stream_token_buffer = ""
            if hasattr(self, "_stream_art_filter") and self._stream_art_filter is not None:
                self._stream_art_filter.reset()
            self._turn_bubble = None
            self._current_streaming_widget = None
            return

        if hasattr(self, "_stream_flush_timer") and self._stream_flush_timer is not None:
            self._stream_flush_timer.stop()
        self._stream_token_buffer = ""
        if hasattr(self, "_stream_art_filter") and self._stream_art_filter is not None:
            self._stream_art_filter.reset()
        self._current_streaming_widget = None

        if getattr(self, "_last_llm_msg_text", None) == text:
            return
        self._last_llm_msg_text = text

        mode_key = self.get_effective_mode()

        # ── ДОМЕН 1: РОЛЕВОЙ РЕЖИМ ──
        if mode_key == "roleplay":
            return self._handle_roleplay_llm_response(text)

        # ── ДОМЕН 2: ИНЖЕНЕРНЫЙ РЕЖИМ (ПЕСОЧНИЦА И ИНСТРУМЕНТЫ) ──
        if mode_key == "engineer":
            return self._handle_engineering_llm_flow(text)

        # ── ДОМЕН 3: РЕЖИМ АССИСТЕНТА (ЭЛАРИЯ) ──
        return self._handle_assistant_llm_response(text)

    def _handle_engineering_llm_flow(self, text: str):
        """Текстовый рендер ответа Инженера; инструменты исполняет только DSH."""
        from services.regex_filter import TextRegexFilter

        clean_text = TextRegexFilter.process_output(text, format_dialogue_dashes=False).strip()
        if self._turn_bubble is not None:
            try:
                self._turn_bubble.set_text(clean_text)
            except RuntimeError:
                pass
        self._sync_turn(role="assistant", content=clean_text, replace_last=True)

    def _handle_legacy_engineering_llm_flow(self, text: str):
        """Изолированная обработка ответа LLM для инженерного режима."""
        from services.tool_engine import ToolEngine
        from services.sandbox_manager import SandboxManager

        # 1. Завершение итогового синтеза после выполнения инструментов
        if getattr(self, "_is_post_tool_synthesis", False):
            clean_ans = ToolEngine.strip_tool_tags(text).strip() if ToolEngine else text.strip()
            if not clean_ans:
                clean_ans = "✅ Операция успешно выполнена в рабочей песочнице."
            if self._turn_bubble is not None:
                try:
                    self._turn_bubble.set_text(clean_ans)
                except RuntimeError:
                    pass
            self._sync_turn(role="assistant", content=clean_ans, replace_last=True)
            self._is_post_tool_synthesis = False
            self._synthesis_first_chunk = False
            self._tool_loop_count = 0
            self._script_executed_this_turn = False
            return

        # 2. Перехват вызовов инструментов
        if ToolEngine and ToolEngine.has_tool_call(text):
            if hasattr(self, "_handle_tool_call_flow"):
                self._handle_tool_call_flow(text)
            return

        # 3. Fallback: перехват чистого блока кода
        if ToolEngine and not ToolEngine.has_tool_call(text) and not getattr(self, "_tool_executed_this_turn", False):
            extracted_code = ""
            code_block_match = re.search(r'```(?:python|py)?\s*[\r\n]+(.*?)(?:```|$)', text, flags=re.DOTALL | re.IGNORECASE)
            if code_block_match:
                extracted_code = code_block_match.group(1).strip()
            elif any(k in text for k in ("import ", "from ", "def ", "print(")):
                raw_lines = text.splitlines()
                code_lines = [l for l in raw_lines if not any(l.strip().startswith(p) for p in ("Этот скрипт", "Вывод программы", "Запуск"))]
                cand = "\n".join(code_lines).strip()
                if "print(" in cand or "import " in cand or "def " in cand:
                    extracted_code = cand

            if extracted_code:
                last_u = ""
                for m in reversed(self.chat_history):
                    if m.get("role") == "user" and not str(m.get("content", "")).startswith("[Системный результат"):
                        last_u = str(m.get("content", "")).lower()
                        break

                directives = ["сохрани", "напиши программу", "напиши скрипт", "создай файл", "создай скрипт", "создай", "запиши", "запусти", "выполни"]
                if any(d in last_u for d in directives):
                    fn_match = re.search(r'\b([a-zA-Z0-9_\-]+\.(?:py|json|txt|md|csv|ini))\b', last_u, re.IGNORECASE)
                    clean_fn = SandboxManager.clean_workspace_filename(fn_match.group(1) if fn_match else "test_app.py") if SandboxManager else (fn_match.group(1) if fn_match else "test_app.py")
                    ToolEngine.write_file(clean_fn, extracted_code)
                    self._tool_executed_this_turn = True

                    if self._turn_bubble is None:
                        sender_name = self.active_character.name if (hasattr(self, "active_character") and self.active_character) else "Элария"
                        self._turn_bubble = self._append_message(sender_name, "", is_user=False)
                    f_path = SandboxManager.get_workspace_dir() / clean_fn if SandboxManager else Path(clean_fn)
                    if hasattr(self._turn_bubble, "add_workspace_file_card"):
                        self._turn_bubble.add_workspace_file_card(f_path, on_run=getattr(self, "_execute_workspace_script", None))
                    if hasattr(self, "_update_message_attachment"):
                        self._update_message_attachment(self._turn_bubble, f_path)

                    should_run = any(w in last_u for w in ("запусти", "выполни", "run", "execute", "проверь"))
                    if should_run and clean_fn.lower().endswith(".py"):
                        run_res = ToolEngine.run_script(clean_fn)
                        rc = getattr(run_res, "exit_code", 0) if not isinstance(run_res, str) else 0
                        out_text = getattr(run_res, "output", str(run_res))
                        is_err = not getattr(run_res, "success", rc == 0)
                        if hasattr(self._turn_bubble, "add_console_spoiler"):
                            self._turn_bubble.add_console_spoiler(
                                title=f"Консоль: {clean_fn}",
                                output=out_text,
                                is_error=is_err,
                                return_code=rc
                            )
                        fin_text = f"✅ Скрипт `{clean_fn}` создан в песочнице и успешно выполнен."
                    else:
                        fin_text = f"📄 Файл `{clean_fn}` сохранен в рабочей песочнице (workspace)."

                    if hasattr(self._turn_bubble, "set_text"):
                        self._turn_bubble.set_text(fin_text)
                    self._sync_turn(role="assistant", content=fin_text, replace_last=True)
                    return

        # 4. Если инструментов нет — стандартный вывод отчета инженера
        from services.regex_filter import TextRegexFilter
        clean_text = TextRegexFilter.process_output(text, format_dialogue_dashes=False).strip()
        if self._turn_bubble is not None:
            try:
                self._turn_bubble.set_text(clean_text)
            except RuntimeError:
                pass
        self._sync_turn(role="assistant", content=clean_text, replace_last=True)

    # =========================================================================
    # Smart Sticky Bottom, SmoothScrollBar Sync & Floating Scroll Down Button
    # =========================================================================

    def _sync_scroll_to(self, value: int):
        """
        Программно перемещает чат на указанную позицию, останавливая анимации SmoothScrollBar
        и синхронизируя targetValue, предотвращая срыв (катапультирование) скролла.
        """
        if not hasattr(self, "scroll_area") or not self.scroll_area:
            return

        v_bar = self.scroll_area.verticalScrollBar()
        delegate = getattr(self.scroll_area, "delegate", None)
        delegate_vbar = getattr(delegate, "vScrollBar", None) if delegate else None

        min_val = v_bar.minimum() if v_bar else 0
        max_val = v_bar.maximum() if v_bar else value
        target_val = max(min_val, min(int(value), max_val))

        bars = []
        if v_bar:
            bars.append(v_bar)
        if delegate_vbar and delegate_vbar not in bars:
            bars.append(delegate_vbar)

        for bar in bars:
            # 1. Остановка активной анимации
            ani = getattr(bar, "ani", None)
            if ani is not None:
                try:
                    ani.stop()
                except Exception:
                    pass

            # 2. Синхронизация targetValue и сброс внутренних значений
            if hasattr(bar, "resetValue"):
                try:
                    bar.resetValue(target_val)
                except Exception:
                    pass

            if hasattr(bar, "_SmoothScrollBar__value"):
                try:
                    setattr(bar, "_SmoothScrollBar__value", target_val)
                except Exception:
                    pass

            try:
                setattr(bar, "targetValue", target_val)
            except Exception:
                pass

            # 3. Детерминированное выставление позиции
            try:
                if hasattr(bar, "setValue"):
                    try:
                        bar.setValue(target_val, False)
                    except TypeError:
                        bar.setValue(target_val)
            except Exception:
                pass

        if v_bar and v_bar.value() != target_val:
            try:
                v_bar.setValue(target_val)
            except Exception:
                pass

    def _scroll_to_bottom(self):
        """Прижимает чат к самому низу, синхронизирует SmoothScrollBar и скрывает кнопку."""
        if hasattr(self, "scroll_area") and self.scroll_area:
            v_bar = self.scroll_area.verticalScrollBar()
            max_val = v_bar.maximum()
            self._sync_scroll_to(max_val)
            self._is_at_bottom = True
            self._prev_scroll_max = max_val
            self._hide_scroll_down_button()

    def _on_chat_scroll_value_changed(self, val: int):
        """Отслеживает позицию скролла: если max_val - val <= 50px, мы у самого дна."""
        if not hasattr(self, "scroll_area") or not self.scroll_area:
            return
        v_bar = self.scroll_area.verticalScrollBar()
        max_val = v_bar.maximum()

        if max_val - val <= 50:
            self._is_at_bottom = True
            self._hide_scroll_down_button()
        else:
            self._is_at_bottom = False

    def _on_chat_scroll_range_changed(self, min_val: Any, max_val: Optional[int] = None):
        """
        Обработчик изменения высоты контента чата.
        Реализует логику «Липкого дна» (Sticky Bottom) и Event-driven появление кнопки 'Вниз'.
        """
        if max_val is None and isinstance(min_val, (tuple, list)):
            min_val, max_val = min_val[0], min_val[1]
        if max_val is None:
            if hasattr(self, "scroll_area") and self.scroll_area:
                max_val = self.scroll_area.verticalScrollBar().maximum()
            else:
                return

        # Во время переключения сессии или первичной инициализации не показываем кнопку
        if getattr(self, "_is_switching_session", False) or getattr(self, "_is_initializing", False):
            self._prev_scroll_max = max_val
            self._hide_scroll_down_button()
            return

        # При загрузке более ранних сообщений (вверху) не триггерим появление кнопки
        if getattr(self, "_is_loading_more_history", False):
            self._prev_scroll_max = max_val
            return

        prev_max = getattr(self, "_prev_scroll_max", 0)

        # 1. Если пользователь был у дна: плавно/детерминированно прижимать чат ко дну
        if getattr(self, "_is_at_bottom", True):
            now = time.monotonic()
            last_sync = float(getattr(self, "_sticky_bottom_sync_mono", 0.0) or 0.0)
            delta = max_val - prev_max
            v_bar = None
            if hasattr(self, "scroll_area") and self.scroll_area:
                v_bar = self.scroll_area.verticalScrollBar()
            near_bottom = bool(
                v_bar is not None and max_val - v_bar.value() <= 50
            )
            # Потоковые 30–40-Гц тики обычно добавляют считаные пиксели.
            # Не останавливаем уже идущую плавную прокрутку на каждом из них:
            # подтягиваемся не чаще ~12 раз/с, сохраняя «липкое дно».
            if (
                prev_max > 0
                and 0 < delta <= 48
                and near_bottom
                and now - last_sync < 0.08
            ):
                self._prev_scroll_max = max_val
                return
            self._sticky_bottom_sync_mono = now
            self._sync_scroll_to(max_val)
            self._is_at_bottom = True
            self._hide_scroll_down_button()
        else:
            # 2. Пользователь читает историю выше: экран обязан оставаться строго зафиксированным.
            # Кнопка появляется ТОЛЬКО если внизу появился новый контент (max_val > prev_max)
            if max_val > prev_max:
                self._show_scroll_down_button()

        self._prev_scroll_max = max_val

    def _reposition_floating_status(self):
        """Позиционирует прозрачный плавающий индикатор статуса в нижней левой зоне вьюпорта чата."""
        floating = getattr(self, "floating_status", None)
        if not floating:
            return
        if not hasattr(self, "scroll_area") or not self.scroll_area:
            return
        vp = self.scroll_area.viewport()
        if not vp:
            return
        try:
            floating.adjustSize()
            vp_h = vp.height()
            fw = floating.width()
            fh = floating.height()
            x = 18
            y = max(8, vp_h - fh - 14)

            btn_down = getattr(self, "btn_scroll_down", None)
            if btn_down and btn_down.isVisible():
                if x + fw + 10 > btn_down.x():
                    y = max(8, btn_down.y() - fh - 8)

            floating.move(x, y)
        except RuntimeError:
            pass

    def _reposition_scroll_down_button(self):
        """Позиционирует кнопку 'Вниз' строго по центру чата на 18px выше нижней границы вьюпорта."""
        if not hasattr(self, "btn_scroll_down") or not self.btn_scroll_down:
            return
        if not hasattr(self, "scroll_area") or not self.scroll_area:
            return
        vp = self.scroll_area.viewport()
        if not vp:
            return

        vp_w = vp.width()
        vp_h = vp.height()
        bw = self.btn_scroll_down.width()
        bh = self.btn_scroll_down.height()

        x = (vp_w - bw) // 2
        bottom_margin = 18
        y = vp_h - bh - bottom_margin
        self.btn_scroll_down.move(x, y)

    def _show_scroll_down_button(self):
        """Отображает плавающую кнопку 'Вниз', обновляя ее позицию."""
        if not hasattr(self, "btn_scroll_down") or not self.btn_scroll_down:
            return
        self._reposition_scroll_down_button()
        if not self.btn_scroll_down.isVisible():
            self.btn_scroll_down.show()
            self.btn_scroll_down.raise_()
        self._reposition_floating_status()

    def _hide_scroll_down_button(self):
        """Скрывает плавающую кнопку 'Вниз'."""
        if hasattr(self, "btn_scroll_down") and self.btn_scroll_down and self.btn_scroll_down.isVisible():
            self.btn_scroll_down.hide()
            self._reposition_floating_status()

    def _on_scroll_down_clicked(self):
        """Обработка клика по кнопке 'Вниз': переход ко дну и скрытие кнопки."""
        self._scroll_to_bottom()

ChatFlowController = ChatFlowControllerMixin

"""
Chat Bubble & Message Renderer (Mixin) for NeonRoute MainWindow.
Handles message bubble creation, formatting, rendering stored history,
and message interaction actions (translate, regenerate, delete).
"""

import os
import re
import html
import time
import json
import shutil
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Optional, List, Dict, Any, Union, Callable

from PyQt6.QtCore import Qt, QPoint, QRect, QSize, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import (
    QPixmap, QImage, QIcon, QColor, QFont, QCursor, QClipboard,
    QAction, QPainter, QPen, QBrush, QDesktopServices, QTextDocument, QTextCursor
)
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QFrame, QTextEdit, QTextBrowser, QMenu, QApplication, QFileDialog,
    QScrollArea, QSizePolicy, QToolButton, QMessageBox
)

import config
from config import BASE_DIR, DATA_DIR
CHARACTERS_DIR = getattr(config, "CHARACTERS_DIR", Path("characters"))
ASSETS_DIR = getattr(config, "ASSETS_DIR", getattr(config, "BASE_DIR", Path(".")) / "assets")

from services.session_manager import SessionManager
from utils.config_manager import ConfigManager
from services.regex_filter import TextRegexFilter

# Импорты компонентов интерфейса
from ui.components.search_bar import SearchBarWidget
from ui.components.status_pill import StatusPill
from ui.components.input_box import ChatInputBox
from ui.components.typing_loader import TypingLoaderWidget
from ui.components.chat_list_item import ChatSessionItemWidget
from ui.components.chat_background import ChatBackgroundViewport
from ui.components.reminder_toast import ReminderToastWidget
from ui.components.chat_bubble import (
    ChatMessageWidget,
    render_circular_avatar,
    WorkspaceFileCardWidget,
    ConsoleOutputSpoilerWidget
)
from ui.components.assistant_chat_bubble import AssistantChatMessageWidget
from ui.components.rp.rp_chat_bubble import RPChatMessageWidget

if TYPE_CHECKING:
    from ui.main_window import MainWindow

logger = logging.getLogger("NeonRoute.ChatBubbleBuilder")


class ChatBubbleBuilderMixin:
    """
    Миксин сборки и рендеринга сообщений для MainWindow.
    """

    def _load_previous_messages_chunk(self):
        """Бесшовно подгружает предыдущую пачку сообщений с сохранением скролла."""
        if not hasattr(self, "_all_session_messages") or not self._all_session_messages:
            return

        chunk_size = 25
        cur_offset = getattr(self, "_rendered_messages_offset", 0)
        if cur_offset <= 0:
            if self._btn_load_more_widget:
                self._btn_load_more_widget.deleteLater()
                self._btn_load_more_widget = None
            return

        new_offset = max(0, cur_offset - chunk_size)
        slice_to_insert = self._all_session_messages[new_offset:cur_offset]
        self._rendered_messages_offset = new_offset
        self._is_loading_more_history = True

        # Фиксируем текущий scroll bar через реальные свойства MainWindow
        v_bar = None
        if hasattr(self, "scroll_area") and self.scroll_area:
            v_bar = self.scroll_area.verticalScrollBar()
        elif hasattr(self, "chat_stream") and hasattr(self.chat_stream, "scroll_area") and self.chat_stream.scroll_area:
            v_bar = self.chat_stream.scroll_area.verticalScrollBar()

        old_val = v_bar.value() if v_bar else 0
        old_max = v_bar.maximum() if v_bar else 0

        # Временно блокируем перерисовку для исключения мерцания
        if hasattr(self, "chat_container"):
            self.chat_container.setUpdatesEnabled(False)

        try:
            # Находим индекс вставки (сразу после кнопки load_more)
            insert_idx = 1 if self._btn_load_more_widget else 0
            for msg in slice_to_insert:
                widget = self._render_stored_message(msg, target_index=insert_idx)
                insert_idx += 1

            if new_offset <= 0:
                if self._btn_load_more_widget:
                    self._btn_load_more_widget.deleteLater()
                    self._btn_load_more_widget = None
            else:
                if self._btn_load_more_widget:
                    self._btn_load_more_widget.setText(f"▲ Загрузить более ранние сообщения (осталось: {new_offset})")
        finally:
            if hasattr(self, "chat_container"):
                self.chat_container.setUpdatesEnabled(True)

            # Восстанавливаем позицию скролла, чтобы экран не прыгал
            if v_bar:
                from PyQt6.QtCore import QTimer
                def _restore_scroll():
                    new_max = v_bar.maximum()
                    diff = new_max - old_max
                    target_pos = old_val + diff
                    if hasattr(self, "_sync_scroll_to"):
                        self._sync_scroll_to(target_pos)
                    else:
                        v_bar.setValue(target_pos)
                    self._prev_scroll_max = new_max
                    self._is_loading_more_history = False
                QTimer.singleShot(20, _restore_scroll)

    def _render_stored_message(self, msg: dict, target_index: Optional[int] = None) -> ChatMessageWidget:
        sender = msg.get("sender", "NeonRoute")
        text = msg.get("text", "")
        # Очистка технического тега генерации перед выводом в UI бабл (в памяти модели тег сохраняется)
        if not msg.get("is_user", False) and text:
            text = TextRegexFilter.strip_image_tags(text)
        # Если в истории остался пустой ответ ИИ, восстанавливаем видимый текст
        if not text and not msg.get("is_user") and not msg.get("image_path"):
            text = msg.get("translated_text") or "..." 
        is_user = msg.get("is_user", False)
        is_error = msg.get("is_error", False)
        img_p = Path(msg["image_path"]) if msg.get("image_path") else None
        if img_p and not img_p.exists():
            img_p = None
        audio_p = Path(msg["audio_path"]) if msg.get("audio_path") else None
        
        avatar_p = Path(msg["avatar_path"]) if msg.get("avatar_path") else None
        if not avatar_p or not avatar_p.exists():
            avatar_p = self._get_user_avatar_path() if is_user else self._get_current_avatar_path()

        trans_text = msg.get("translated_text")
        is_showing_trans = msg.get("is_showing_translation", False)
        timestamp = msg.get("timestamp")

        file_ps = []
        for p in msg.get("file_paths", []):
            try:
                pth = Path(p)
                if pth.exists():
                    file_ps.append(pth)
            except Exception:
                pass

        eff_mode = getattr(self, "active_mode", getattr(self, "current_mode", "assistant"))
        is_eng = (eff_mode in ("engineer", "engineering")) or (hasattr(self, "is_engineer_mode_active") and self.is_engineer_mode_active()) or (self.current_session.get("type") == "engineering" if getattr(self, "current_session", None) and isinstance(self.current_session, dict) else False)
        is_rp = (eff_mode == "roleplay") or bool(msg.get("is_roleplay", False))
        if is_rp:
            widget_cls = RPChatMessageWidget
        elif is_eng and not is_user:
            from ui.widgets.engineer_task_card import EngineerTaskCardWidget
            widget_cls = EngineerTaskCardWidget
        elif eff_mode == "assistant" and not is_user:
            widget_cls = AssistantChatMessageWidget
        else:
            widget_cls = ChatMessageWidget

        session_id_val = getattr(self, "current_session", {}).get("id") if hasattr(self, "current_session") and isinstance(self.current_session, dict) else None

        extra_kw = {}
        if widget_cls.__name__ == "EngineerTaskCardWidget":
            extra_kw["is_active"] = False
            if msg.get("elapsed_time"):
                extra_kw["elapsed_time"] = msg.get("elapsed_time")

        widget = widget_cls(
            sender=sender,
            text=text,
            is_user=is_user,
            is_error=is_error,
            image_path=img_p,
            file_paths=file_ps,
            audio_path=audio_p,
            avatar_path=avatar_p,
            translated_text=trans_text,
            is_showing_translation=is_showing_trans,
            font_size=getattr(self, "font_size", getattr(self, "chat_font_size", 13)),
            negative_prompt=msg.get("negative_prompt"),
            timestamp=timestamp,
            is_roleplay=is_rp,
            generation_params=msg.get("generation_params"),
            visual_intent=msg.get("visual_intent"),
            message_id=msg.get("id"),
            session_id=session_id_val,
            parent=getattr(self, "chat_scroll_content", getattr(self, "chat_container", None)),
            **extra_kw
        )
        if msg.get("visual_intent"):
            widget.visual_intent = msg.get("visual_intent")
            if hasattr(widget, "set_scene_art_state"):
                cue_t = widget.visual_intent.get("prompt", "") if isinstance(widget.visual_intent, dict) else getattr(widget.visual_intent, "prompt", "")
                widget.set_scene_art_state(is_ready=True, cue_text=cue_t)
        if msg.get("knowledge_sources") and hasattr(widget, "set_knowledge_sources"):
            widget.set_knowledge_sources(msg.get("knowledge_sources"))
        if msg.get("steps") and hasattr(widget, "add_step"):
            for _st in msg.get("steps") or []:
                if not isinstance(_st, dict):
                    continue
                _act = str(_st.get("action_text") or "").strip()
                if not _act:
                    continue
                _fp_raw = _st.get("file_path")
                _fp = Path(_fp_raw) if _fp_raw else None
                widget.add_step(
                    _act,
                    status=str(_st.get("status") or "completed"),
                    file_path=_fp,
                    on_run=getattr(self, "_execute_workspace_script", None) if _fp else None,
                    step_key=_st.get("step_key"),
                )
            if text and hasattr(widget, "set_final_summary"):
                widget.set_final_summary(text)

        if msg.get("thought") and hasattr(widget, "set_thought_data"):
            if is_rp and hasattr(widget, "apply_thought_style"):
                from services.thought_styles import resolve_thought_style
                active_card = getattr(self, "active_character", None)
                widget.apply_thought_style(resolve_thought_style(active_card))
            t = msg["thought"]
            if isinstance(t, dict):
                thought_kw = {
                    "text": t.get("content", ""),
                    "duration": float(t.get("duration", 0.0)),
                    "token_count": int(t.get("token_count", 0)),
                }
                if widget_cls.__name__ == "EngineerTaskCardWidget":
                    thought_kw["phase"] = str(t.get("phase") or ("worker" if msg.get("steps") else "architect"))
                widget.set_thought_data(**thought_kw)
            elif isinstance(t, str) and t.strip():
                thought_kw = {"text": t, "duration": 0.0, "token_count": 0}
                if widget_cls.__name__ == "EngineerTaskCardWidget":
                    thought_kw["phase"] = "worker" if msg.get("steps") else "architect"
                widget.set_thought_data(**thought_kw)
        widget.tts_requested.connect(lambda txt, w=widget: self._enqueue_tts_task(txt, w))
        widget.translate_requested.connect(self._on_message_translate_requested)
        widget.regenerate_requested.connect(self._on_message_regenerate_requested)
        widget.delete_requested.connect(self._on_message_delete_requested)
        widget.scene_art_requested.connect(self._on_scene_art_requested)
        widget.run_script_requested.connect(self._execute_workspace_script)
        widget.choice_selected.connect(self._on_rpg_choice_selected)

        is_eng_canvas = (is_eng and not is_user) or widget.__class__.__name__ == "EngineerTaskCardWidget"
        align = Qt.AlignmentFlag(0) if is_eng_canvas else Qt.AlignmentFlag.AlignTop

        if target_index is not None:
            self.chat_layout.insertWidget(target_index, widget, alignment=align)
        else:
            self.chat_layout.insertWidget(self.chat_layout.count() - 1, widget, alignment=align)
        return widget

    def _clear_chat_widgets(self):
        """
        Мгновенно размонтирует и уничтожает все виджеты сообщений из контейнера чата.
        Предотвращает появление плавающих окон-призраков (HWND leak в Windows DWM) за счет
        сохранения иерархии родителей до момента уничтожения в deleteLater().
        """
        had_turn_bubble = getattr(self, "_turn_bubble", None) is not None
        is_busy = bool(getattr(self, "is_busy", False))
        if had_turn_bubble or is_busy:
            logger.info(f"[UI.ClearChat] Clearing chat widgets (is_busy={is_busy}, had_turn_bubble={had_turn_bubble})")
        self._turn_bubble = None
        self._current_streaming_widget = None

        if hasattr(self, "_remove_greeting_cycler_chip"):
            self._remove_greeting_cycler_chip()
        if hasattr(self, "_remove_typing_loader"):
            self._remove_typing_loader()

        self._rendered_messages_offset = 0
        self._all_session_messages = []
        self._btn_load_more_widget = None

        container = getattr(self, "chat_container", None)
        if container is not None:
            container.setUpdatesEnabled(False)

        try:
            if hasattr(self, "chat_layout") and self.chat_layout is not None:
                # Зачищаем абсолютно все элементы без исключения до 0
                while self.chat_layout.count() > 0:
                    item = self.chat_layout.takeAt(0)
                    if not item:
                        continue
                    w = item.widget()
                    if w is not None:
                        # 1. Мгновенно убираем виджет с экрана
                        w.hide()
                        # 2. Очищаем дочерние ресурсы, анимации и таймеры
                        if hasattr(w, "cleanup"):
                            try:
                                w.cleanup()
                            except Exception:
                                pass
                        if hasattr(w, "audio_widget") and w.audio_widget:
                            try:
                                w.audio_widget.cleanup()
                            except Exception:
                                pass
                        # 3. НЕ вызываем w.setParent(None)! В Qt w.setParent(None) превращает
                        # виджет в top-level Win32 HWND окно на рабочем столе, перекрывающее интерфейс.
                        # 4. Безопасно освобождаем память C++
                        w.deleteLater()

                # Восстанавливаем чистый концевой распорочный элемент
                self.chat_layout.addStretch()
        finally:
            if container is not None:
                container.setUpdatesEnabled(True)
                container.updateGeometry()

        # Сбрасываем позицию скролла в 0, чтобы предотвратить залипание геометрии сплиттера
        v_bar = None
        if hasattr(self, "scroll_area") and self.scroll_area:
            v_bar = self.scroll_area.verticalScrollBar()
        elif hasattr(self, "chat_stream") and hasattr(self.chat_stream, "scroll_area") and self.chat_stream.scroll_area:
            v_bar = self.chat_stream.scroll_area.verticalScrollBar()
        if v_bar is not None:
            v_bar.setValue(0)

    def _update_message_attachment(self, widget: ChatMessageWidget, file_path: Path, generation_params: Optional[dict] = None):
        """Appends generated document or image to the message in session storage."""
        if self.current_session and self.current_session.get("messages"):
            str_path = str(file_path)
            target_mid = getattr(widget, "message_id", None)
            target_msg = None
            messages = self.current_session["messages"]

            if target_mid:
                for m in reversed(messages):
                    if m.get("id") == target_mid:
                        target_msg = m
                        break

            if target_msg is None:
                for m in reversed(messages):
                    if m.get("text") == widget.original_text or m.get("text") == widget.raw_text:
                        target_msg = m
                        break

            if target_msg:
                if "file_paths" not in target_msg:
                    target_msg["file_paths"] = []
                if str_path not in target_msg["file_paths"]:
                    target_msg["file_paths"].append(str_path)
                if generation_params:
                    target_msg["generation_params"] = generation_params

            self._save_current_session()

    def _update_last_message_attachment(self, file_path: Path):
        """Appends generated document to the last message in session storage."""
        if self.current_session and self.current_session.get("messages"):
            last_msg = self.current_session["messages"][-1]
            if "file_paths" not in last_msg:
                last_msg["file_paths"] = []
            str_path = str(file_path)
            if str_path not in last_msg["file_paths"]:
                last_msg["file_paths"].append(str_path)
            self._save_current_session()

    def _on_message_translate_requested(self, text: str, widget: ChatMessageWidget):
        self._enqueue_translation_task(text, widget)

    def _update_message_translation_in_session(self, widget: ChatMessageWidget, translated_text: str):
        if not self.current_session or not self.current_session.get("messages"):
            return
        for m in self.current_session["messages"]:
            if m.get("text") == widget.original_text or m.get("text") == widget.raw_text:
                m["translated_text"] = translated_text
                m["is_showing_translation"] = widget.is_showing_translation
                break
        self._save_current_session()

    def _on_rpg_choice_selected(self, choice_text: str):
        if hasattr(self, "input_panel") and self.input_panel and hasattr(self.input_panel, "input_box"):
            self.input_panel.input_box.setPlainText(choice_text)
            if hasattr(self, "_on_send_clicked"):
                self._on_send_clicked()

    def _on_message_regenerate_requested(self, widget: ChatMessageWidget):
        if self.is_busy:
            self.statusBar().showMessage("Дождитесь завершения текущей задачи перед регенерацией.", 4000)
            return

        if not self.current_session or not self.current_session.get("messages"):
            return

        # Find preceding user prompt
        last_user_prompt = ""
        found_widget_idx = None
        target_mid = getattr(widget, "message_id", None)
        messages_list = self.current_session["messages"]

        if target_mid:
            for idx in range(len(messages_list) - 1, -1, -1):
                if messages_list[idx].get("id") == target_mid:
                    found_widget_idx = idx
                    break

        if found_widget_idx is None:
            for idx in range(len(messages_list) - 1, -1, -1):
                m = messages_list[idx]
                if m.get("is_user") == widget.is_user and m.get("text") in (widget.original_text, widget.raw_text):
                    found_widget_idx = idx
                    break

        if found_widget_idx is not None:
            for m in reversed(self.current_session["messages"][:found_widget_idx]):
                if m.get("is_user") and m.get("text"):
                    last_user_prompt = m["text"]
                    break

            # Remove this assistant message from session
            self.current_session["messages"].pop(found_widget_idx)
            if self.chat_history and self.chat_history[-1].get("role") == "assistant":
                self.chat_history.pop()

            self._save_current_session()

        self._remove_message_widget(widget)

        if last_user_prompt:
            self.statusBar().showMessage("Регенерация ответа...", 3000)
            self._route_and_enqueue(last_user_prompt)
        else:
            self.statusBar().showMessage("Предыдущий запрос пользователя не найден.", 4000)

    def _on_message_delete_requested(self, widget: ChatMessageWidget):
        is_busy = bool(getattr(self, "is_busy", False))
        is_turn_bubble = widget is getattr(self, "_turn_bubble", None)
        if is_busy:
            logger.info(
                f"[UI.MessageDelete] Blocked: is_busy=True, is_user={getattr(widget, 'is_user', None)}, "
                f"is_turn_bubble={is_turn_bubble}"
            )
            if hasattr(self, "statusBar") and self.statusBar():
                self.statusBar().showMessage("Дождитесь завершения текущей задачи перед удалением сообщения.", 4000)
            return

        if widget.is_user:
            confirm_msg = "Удалить ваше сообщение и связанный с ним ответ (откат диалога)?"
        else:
            confirm_msg = "Вы уверены, что хотите удалить это сообщение из диалога?"

        reply = QMessageBox.question(
            self,
            "Удаление сообщения",
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # 1. Update session messages & chat_history
        if self.current_session and self.current_session.get("messages"):
            idx_to_remove = None
            target_mid = getattr(widget, "message_id", None)
            messages_list = self.current_session["messages"]

            if target_mid:
                for idx in range(len(messages_list) - 1, -1, -1):
                    if messages_list[idx].get("id") == target_mid:
                        idx_to_remove = idx
                        break

            if idx_to_remove is None:
                for idx in range(len(messages_list) - 1, -1, -1):
                    m = messages_list[idx]
                    if m.get("is_user") == widget.is_user and m.get("text") in (widget.original_text, widget.raw_text):
                        idx_to_remove = idx
                        break

            if idx_to_remove is not None:
                if widget.is_user:
                    # Pop subsequent assistant message if present
                    if idx_to_remove + 1 < len(self.current_session["messages"]):
                        next_msg = self.current_session["messages"][idx_to_remove + 1]
                        if not next_msg.get("is_user"):
                            self.current_session["messages"].pop(idx_to_remove + 1)

                    # Pop user message
                    self.current_session["messages"].pop(idx_to_remove)
                else:
                    # Assistant message deletion
                    self.current_session["messages"].pop(idx_to_remove)

                # Детерминированная синхронизация chat_history из оставшихся сообщений сессии
                rebuilt_history = []
                for m in self.current_session.get("messages", []):
                    if m.get("is_error"):
                        continue
                    m_role = "user" if m.get("is_user") else "assistant"
                    raw_text = m.get("text") if m.get("text") is not None else m.get("content", "")
                    if isinstance(raw_text, list):
                        txt_parts = [
                            str(p.get("text", ""))
                            for p in raw_text
                            if isinstance(p, dict) and p.get("type") == "text"
                        ]
                        m_text = " ".join(tp for tp in txt_parts if tp).strip()
                    else:
                        m_text = str(raw_text or "").strip()
                    if not m_text and m_role == "assistant":
                        saved_p = m.get("image_prompt")
                        if not saved_p and isinstance(m.get("generation_params"), dict):
                            saved_p = m["generation_params"].get("positive_prompt") or m["generation_params"].get("prompt")
                        if saved_p:
                            neg = (m.get("visual_intent", {}).get("user_neg") if isinstance(m.get("visual_intent"), dict) else None) or (m.get("generation_params", {}).get("negative_prompt") if isinstance(m.get("generation_params"), dict) else None)
                            if neg and "--neg" not in saved_p and "--negative" not in saved_p:
                                saved_p = f"{saved_p} --neg {neg}"
                            m_text = f"[IMAGE_PROMPT: {saved_p}]"
                        elif m.get("image_path") or m.get("file_paths"):
                            m_text = "[Generated image]"
                    if m_text and m_text != "🎨 Иллюстрация сцены готова:":
                        entry: Dict[str, Any] = {"role": m_role, "content": m_text}
                        if not m.get("is_user") and m.get("thought"):
                            entry["thought"] = dict(m["thought"]) if isinstance(m["thought"], dict) else m["thought"]
                        rebuilt_history.append(entry)

                from services.context_window_builder import ContextWindowBuilder
                eff_mode = str(
                    getattr(self, "current_mode", None)
                    or self.current_session.get("mode", "assistant")
                ).lower()
                self.chat_history = ContextWindowBuilder.normalize_role_alternation(
                    rebuilt_history,
                    strip_leading_assistant=(eff_mode != "roleplay"),
                )
                self.current_session["chat_history"] = list(self.chat_history)
                self._save_current_session()

        # 2. Update UI widgets
        if widget.is_user:
            w_idx = self.chat_layout.indexOf(widget)
            if w_idx >= 0:
                for idx in range(w_idx + 1, self.chat_layout.count()):
                    item = self.chat_layout.itemAt(idx)
                    if item and item.widget():
                        w = item.widget()
                        if isinstance(w, ChatMessageWidget):
                            if not w.is_user:
                                self._remove_message_widget(w)
                            break

        self._remove_message_widget(widget)
        self.statusBar().showMessage("Сообщение удалено.", 3000)

    def _remove_message_widget(self, widget: QWidget):
        is_turn_bubble = widget is getattr(self, "_turn_bubble", None)
        is_streaming_widget = widget is getattr(self, "_current_streaming_widget", None)
        logger.info(
            f"[UI.MessageDelete] Removed widget: is_user={getattr(widget, 'is_user', None)}, "
            f"is_turn_bubble={is_turn_bubble}, is_busy={bool(getattr(self, 'is_busy', False))}"
        )
        if is_turn_bubble:
            self._turn_bubble = None
            if hasattr(self, "_stream_flush_timer") and self._stream_flush_timer is not None:
                try:
                    if self._stream_flush_timer.isActive():
                        self._stream_flush_timer.stop()
                except Exception:
                    pass
        if is_streaming_widget:
            self._current_streaming_widget = None

        widget._is_deleted = True
        if hasattr(widget, "audio_widget") and widget.audio_widget:
            try:
                widget.audio_widget.cleanup()
            except RuntimeError:
                pass
            widget.audio_widget = None
        if hasattr(widget, "audio_path"):
            widget.audio_path = None
        self.chat_layout.removeWidget(widget)
        widget.deleteLater()

    def _append_message(
        self,
        sender: str,
        text: str,
        is_user: bool = False,
        is_error: bool = False,
        image_path: Optional[Path] = None,
        file_paths: Optional[List[Path]] = None,
        audio_path: Optional[Path] = None,
        avatar_path: Optional[Path] = None,
        translated_text: Optional[str] = None,
        is_showing_translation: bool = False,
        negative_prompt: Optional[str] = None,
        timestamp: Optional[str] = None,
        generation_params: Optional[dict] = None,
        is_roleplay: bool = False,
        visual_intent: Optional[Union[dict, Any]] = None,
        **kwargs
    ) -> ChatMessageWidget:
        # Resolve avatar automatically if not explicitly given
        resolved_avatar = avatar_path
        if not resolved_avatar:
            if is_user:
                resolved_avatar = self._get_user_avatar_path()
            else:
                resolved_avatar = self._get_current_avatar_path()

        eff_mode = getattr(self, "active_mode", getattr(self, "current_mode", "assistant"))
        is_eng = (eff_mode in ("engineer", "engineering")) or (hasattr(self, "is_engineer_mode_active") and self.is_engineer_mode_active())

        if eff_mode == "roleplay" or is_roleplay or (getattr(self, "current_mode", "") == "roleplay"):
            widget_cls = RPChatMessageWidget
        elif is_eng and not is_user:
            from ui.widgets.engineer_task_card import EngineerTaskCardWidget
            widget_cls = EngineerTaskCardWidget
        elif eff_mode == "assistant" and not is_user:
            widget_cls = AssistantChatMessageWidget
        else:
            widget_cls = ChatMessageWidget

        session_id_val = getattr(self, "current_session", {}).get("id") if hasattr(self, "current_session") and isinstance(self.current_session, dict) else None

        msg = widget_cls(
            sender=sender,
            text=text,
            is_user=is_user,
            is_error=is_error,
            image_path=image_path,
            file_paths=file_paths,
            audio_path=audio_path,
            avatar_path=resolved_avatar,
            translated_text=translated_text,
            is_showing_translation=is_showing_translation,
            font_size=getattr(self, "font_size", getattr(self, "chat_font_size", 13)),
            negative_prompt=negative_prompt,
            timestamp=timestamp,
            generation_params=generation_params,
            visual_intent=visual_intent,
            session_id=session_id_val,
            parent=getattr(self, "chat_scroll_content", getattr(self, "chat_container", None)),
            **kwargs
        )
        if (eff_mode == "roleplay" or is_roleplay or getattr(self, "current_mode", "") == "roleplay") and hasattr(msg, "apply_thought_style"):
            from services.thought_styles import resolve_thought_style
            active_card = getattr(self, "active_character", None)
            msg.apply_thought_style(resolve_thought_style(active_card))

        k_sources = kwargs.get("knowledge_sources") or (getattr(self, "_pending_knowledge_sources", None) if not is_user else None)
        if k_sources and hasattr(msg, "set_knowledge_sources"):
            msg.set_knowledge_sources(k_sources)
        msg.tts_requested.connect(lambda txt, w=msg: self._enqueue_tts_task(txt, w))
        msg.translate_requested.connect(self._on_message_translate_requested)
        msg.regenerate_requested.connect(self._on_message_regenerate_requested)
        msg.delete_requested.connect(self._on_message_delete_requested)
        msg.scene_art_requested.connect(self._on_scene_art_requested)
        msg.run_script_requested.connect(self._execute_workspace_script)
        msg.choice_selected.connect(self._on_rpg_choice_selected)

        is_eng_canvas = (is_eng and not is_user) or msg.__class__.__name__ == "EngineerTaskCardWidget"
        align = Qt.AlignmentFlag(0) if is_eng_canvas else Qt.AlignmentFlag.AlignTop

        # Insert before typing_loader if present, else before bottom stretch
        if self.typing_loader is not None:
            idx = self.chat_layout.indexOf(self.typing_loader)
            if idx >= 0:
                self.chat_layout.insertWidget(idx, msg, alignment=align)
            else:
                self.chat_layout.insertWidget(self.chat_layout.count() - 1, msg, alignment=align)
        else:
            self.chat_layout.insertWidget(self.chat_layout.count() - 1, msg, alignment=align)

        # Record in active session and auto-save to history
        if self.current_session is not None and not self._is_switching_session:
            msg_record = {
                "id": getattr(msg, "message_id", None),
                "sender": sender,
                "text": text,
                "is_user": is_user,
                "is_error": is_error,
                "image_path": str(image_path) if image_path else None,
                "file_paths": [str(p) for p in file_paths] if file_paths else [],
                "audio_path": str(audio_path) if audio_path else None,
                "avatar_path": str(resolved_avatar) if resolved_avatar else None,
                "translated_text": translated_text,
                "is_showing_translation": is_showing_translation,
                "negative_prompt": negative_prompt,
                "generation_params": generation_params,
                "timestamp": msg.timestamp,
            }
            if "messages" not in self.current_session:
                self.current_session["messages"] = []
            self.current_session["messages"].append(msg_record)
            self._save_current_session()

        self._scroll_to_bottom()
        return msg

    def _clear_chat(self):
        """Redirects to new session creation."""
        self._on_new_chat_clicked()

    def _get_chat_message_widgets(self) -> List[Any]:
        widgets = []
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            if item and item.widget():
                w = item.widget()
                if isinstance(w, ChatMessageWidget) or w.__class__.__name__ == "EngineerTaskCardWidget":
                    widgets.append(w)
        return widgets



# Псевдоним для совместимости
ChatBubbleBuilder = ChatBubbleBuilderMixin

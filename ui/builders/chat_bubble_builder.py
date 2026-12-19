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
import difflib
import inspect
import shutil
import logging
from dataclasses import replace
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
from services.tool_presentation import (
    SEMANTIC_PRESENT,
    ToolStepView,
    get_tool_presentation,
    resolve_legacy_step_view,
    resolve_tool_view,
)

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


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _format_restored_diffs(diffs: Any) -> str:
    if isinstance(diffs, str):
        return diffs
    if not isinstance(diffs, list):
        return ""
    blocks: List[str] = []
    for item in diffs:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        path_text = str(path) if isinstance(path, (str, Path)) else ""
        old_text = item.get("oldText")
        new_text = item.get("newText")
        old_lines = (
            ""
            if old_text is None
            else str(old_text)
        ).splitlines()
        new_lines = (
            ""
            if new_text is None
            else str(new_text)
        ).splitlines()
        try:
            diff_lines = list(
                difflib.unified_diff(
                    old_lines,
                    new_lines,
                    fromfile=path_text or "before",
                    tofile=path_text or "after",
                    lineterm="",
                    n=3,
                )
            )
        except Exception:
            continue
        if diff_lines:
            blocks.append("\n".join(diff_lines))
    return "\n\n".join(blocks)


def _accepts_kwarg(method: Any, name: str) -> bool:
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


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
        if not isinstance(msg, dict):
            msg = {}
        sender = msg.get("sender", "NeonRoute")
        raw_text = msg.get("text", "")
        text = raw_text if isinstance(raw_text, str) else str(raw_text or "")
        # Очистка технического тега генерации перед выводом в UI бабл (в памяти модели тег сохраняется)
        if not msg.get("is_user", False) and text:
            text = TextRegexFilter.strip_image_tags(text)
        # Если в истории остался пустой ответ ИИ, восстанавливаем видимый текст
        if not text and not msg.get("is_user") and not msg.get("image_path"):
            raw_translated = msg.get("translated_text")
            text = raw_translated if isinstance(raw_translated, str) and raw_translated else "..."
        is_user = msg.get("is_user", False)
        is_error = bool(msg.get("is_error", False))
        img_p = None
        if msg.get("image_path"):
            try:
                img_p = Path(str(msg["image_path"]))
            except (TypeError, ValueError, OSError):
                img_p = None
        if img_p and not img_p.exists():
            img_p = None
        audio_p = None
        if msg.get("audio_path"):
            try:
                audio_p = Path(str(msg["audio_path"]))
            except (TypeError, ValueError, OSError):
                audio_p = None

        avatar_p = None
        if msg.get("avatar_path"):
            try:
                avatar_p = Path(str(msg["avatar_path"]))
            except (TypeError, ValueError, OSError):
                avatar_p = None
        if not avatar_p or not avatar_p.exists():
            avatar_p = self._get_user_avatar_path() if is_user else self._get_current_avatar_path()

        trans_text = msg.get("translated_text")
        is_showing_trans = msg.get("is_showing_translation", False)
        timestamp = msg.get("timestamp")

        file_ps = []
        raw_file_paths = msg.get("file_paths", [])
        if not isinstance(raw_file_paths, list):
            raw_file_paths = []
        for p in raw_file_paths:
            try:
                pth = Path(p)
                if pth.exists():
                    file_ps.append(pth)
            except (TypeError, ValueError, OSError):
                continue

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
        raw_schema_version = msg.get("schema_version")
        if isinstance(raw_schema_version, int) and not isinstance(raw_schema_version, bool):
            try:
                widget.schema_version = raw_schema_version
            except Exception:
                pass
        steps_payload = msg.get("steps")
        if not isinstance(steps_payload, list):
            steps_payload = []
        if steps_payload and hasattr(widget, "add_step"):
            for _st in steps_payload:
                if not isinstance(_st, dict):
                    continue
                view, _step_key, _file_path = self._restore_tool_step_view(_st)
                if view is None:
                    continue
                widget.add_step(
                    view,
                    on_run=getattr(self, "_execute_workspace_script", None) if _file_path else None,
                    step_key=_step_key,
                )
                self._restore_step_output_blocks(widget, _st, _step_key, view)
                self._restore_deliverable_block(
                    widget,
                    _st.get("deliverable_paths"),
                    step_key=_step_key,
                    label=_st.get("deliverable_label"),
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
                t_content = t.get("content", "")
                if not isinstance(t_content, str):
                    t_content = str(t_content or "")
                thought_kw = {
                    "text": t_content,
                    "duration": _safe_float(t.get("duration", 0.0), 0.0),
                    "token_count": max(0, _safe_int(t.get("token_count", 0), 0)),
                }
                if widget_cls.__name__ == "EngineerTaskCardWidget":
                    thought_kw["phase"] = str(t.get("phase") or ("worker" if steps_payload else "architect"))
                widget.set_thought_data(**thought_kw)
            elif isinstance(t, str) and t.strip():
                thought_kw = {"text": t, "duration": 0.0, "token_count": 0}
                if widget_cls.__name__ == "EngineerTaskCardWidget":
                    thought_kw["phase"] = "worker" if steps_payload else "architect"
                widget.set_thought_data(**thought_kw)
        self._restore_deliverable_block(
            widget,
            msg.get("deliverable_paths"),
            step_key=None,
            label=msg.get("deliverable_label"),
        )
        if is_error and hasattr(widget, "mark_failed"):
            widget.mark_failed("")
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

    def _restore_deliverable_block(
        self,
        widget: Any,
        raw_paths: Any,
        *,
        step_key: Optional[str],
        label: Any = None,
    ) -> None:
        """Восстанавливает компактный блок файлов результата из сохранённых путей."""
        add_block = getattr(widget, "add_deliverable_block", None)
        if not callable(add_block) or not isinstance(raw_paths, list):
            return
        paths: List[Path] = []
        seen = set()
        for raw_path in raw_paths:
            if not isinstance(raw_path, (str, Path)):
                continue
            try:
                path = Path(raw_path)
            except (TypeError, ValueError, OSError):
                continue
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            paths.append(path)
            if len(paths) >= 8:
                break
        if not paths:
            return
        label_text = str(label or "").strip()[:120] if isinstance(label, str) else ""
        try:
            add_block(
                paths,
                step_key=step_key,
                title="Файлы результата",
                label=label_text,
                descriptions=None,
            )
        except Exception as exc:
            logger.warning(
                "[ChatBubbleBuilder] Не удалось восстановить файлы результата шага %r: %s",
                step_key,
                exc,
            )

    @staticmethod
    def _restore_tool_step_view(
        step: Dict[str, Any],
    ) -> tuple[Optional[ToolStepView], str, Optional[Path]]:
        """Rebuild a ToolStepView, including v1 action_text migration."""

        if not isinstance(step, dict):
            return None, "", None

        action_raw = step.get("action_text")
        if action_raw is None:
            action_raw = step.get("display_label")
        if action_raw is None:
            action_raw = step.get("text")
        action_text = str(action_raw or "").strip()
        tool_name = str(step.get("tool_name") or "").strip()

        paths: List[Path] = []
        file_path: Optional[Path] = None
        raw_file_path = step.get("file_path")
        if isinstance(raw_file_path, (str, Path)) and str(raw_file_path).strip():
            try:
                file_path = Path(str(raw_file_path))
                paths.append(file_path)
            except (TypeError, ValueError, OSError):
                file_path = None
        affected_raw = step.get("affected_paths")
        if isinstance(affected_raw, list):
            for raw_path in affected_raw:
                if not isinstance(raw_path, (str, Path)):
                    continue
                try:
                    path = Path(str(raw_path))
                except (TypeError, ValueError, OSError):
                    continue
                if path not in paths:
                    paths.append(path)
        presentation = get_tool_presentation(tool_name)
        if presentation is not None and presentation.semantic_kind == SEMANTIC_PRESENT:
            deliverable_raw = step.get("deliverable_paths")
            if isinstance(deliverable_raw, list):
                for raw_path in deliverable_raw:
                    if not isinstance(raw_path, (str, Path)):
                        continue
                    try:
                        path = Path(str(raw_path))
                    except (TypeError, ValueError, OSError):
                        continue
                    if path not in paths:
                        paths.append(path)

        status_raw = step.get("status")
        status = (
            status_raw.strip()
            if isinstance(status_raw, str) and status_raw.strip()
            else "completed"
        )
        line_number = _safe_int(step.get("line_number"), 0)
        is_test_run = bool(step.get("is_test_run"))
        schema_version = _safe_int(step.get("schema_version"), 0)
        path_strings = [str(path) for path in paths]

        if (
            schema_version >= 2
            and tool_name
        ):
            view = resolve_tool_view(
                tool_name,
                {},
                path_strings,
                status,
                "",
                is_test_run,
                result_meta={"offset": line_number} if line_number > 0 else None,
            )
            stored_detail = step.get("detail")
            if isinstance(stored_detail, str) and stored_detail.strip():
                stored_full = step.get("detail_full")
                full = (
                    str(stored_full).strip()
                    if isinstance(stored_full, str) and stored_full.strip()
                    else stored_detail
                )
                tooltip = view.title + (f"\n{full}" if full else "")
                view = replace(
                    view,
                    detail=stored_detail,
                    detail_full=full,
                    tooltip=tooltip,
                )
        else:
            view = resolve_legacy_step_view(
                action_text,
                tool_name=tool_name,
                paths=path_strings,
                status=status,
                line_number=line_number if line_number > 0 else None,
                is_test_run=is_test_run,
            )

        if not action_text and not tool_name and not paths:
            return None, "", None

        step_key_raw = step.get("step_key")
        if not isinstance(step_key_raw, str) or not step_key_raw.strip():
            step_key_raw = step.get("call_id")
        if not isinstance(step_key_raw, str) or not step_key_raw.strip():
            step_key_raw = tool_name or action_text or view.tool_name or view.label
        return view, str(step_key_raw), file_path

    def _restore_step_output_blocks(
        self,
        widget: Any,
        step: Dict[str, Any],
        step_key: str,
        view: Optional[ToolStepView] = None,
    ) -> None:
        """Восстанавливает консольный/diff-блоки шага с валидацией старых данных."""
        if not isinstance(step, dict):
            return
        add_console = getattr(widget, "add_console_spoiler", None)
        if not callable(add_console):
            return

        diff_output = step.get("diff_output")
        if not isinstance(diff_output, str) or not diff_output.strip():
            diff_output = ""
            diffs_value = step.get("diffs")
            if isinstance(diffs_value, list):
                diff_output = _format_restored_diffs(diffs_value)
            elif isinstance(diffs_value, str):
                diff_output = diffs_value
        diff_note = step.get("diffs_note")
        if (
            diff_output
            and isinstance(diff_note, str)
            and diff_note.strip()
            and diff_note not in diff_output
            and "усеч" not in diff_output.lower()
        ):
            diff_output = f"{diff_output}\n\n{diff_note}"
        if diff_output:
            diff_title = step.get("diff_title")
            if not isinstance(diff_title, str) or not diff_title.strip():
                diff_title = self._restored_diff_title(step)
            diff_is_error = step.get("diff_is_error")
            if not isinstance(diff_is_error, bool):
                diff_is_error = bool(step.get("stopped"))
            self._add_restored_console_block(
                widget,
                add_console,
                title=diff_title,
                output=diff_output,
                is_error=diff_is_error,
                return_code=1 if diff_is_error else 0,
                step_key=step_key,
            )

        console_output = step.get("console_output")
        if isinstance(console_output, str) and console_output.strip():
            console_is_error = step.get("console_is_error")
            if not isinstance(console_is_error, bool):
                console_is_error = bool(step.get("is_error"))
            console_title = step.get("console_title")
            if view is not None:
                title = view.title
                console_title = (
                    ("Ошибка: " if console_is_error else "")
                    + title
                )
            elif not isinstance(console_title, str) or not console_title.strip():
                console_title = "Ошибка: Инструмент" if console_is_error else "Инструмент"
            return_code = _safe_int(step.get("console_return_code"), -1)
            if return_code < 0:
                exit_code = step.get("exit_code")
                if isinstance(exit_code, int) and not isinstance(exit_code, bool):
                    return_code = exit_code
                else:
                    return_code = 1 if console_is_error else 0
            self._add_restored_console_block(
                widget,
                add_console,
                title=console_title,
                output=console_output,
                is_error=console_is_error,
                return_code=return_code,
                step_key=step_key,
            )

    @staticmethod
    def _restored_diff_title(step: Dict[str, Any]) -> str:
        names: List[str] = []
        raw_paths = step.get("affected_paths")
        if isinstance(raw_paths, list):
            for path in raw_paths:
                if isinstance(path, (str, Path)) and str(path).strip():
                    names.append(Path(str(path)).name)
        if not names:
            diffs = step.get("diffs")
            if isinstance(diffs, list):
                for item in diffs:
                    if not isinstance(item, dict):
                        continue
                    path = item.get("path")
                    if isinstance(path, (str, Path)) and str(path).strip():
                        names.append(Path(str(path)).name)
        summary = ", ".join(names[:3]) + ("…" if len(names) > 3 else "") if names else ""
        if step.get("stopped"):
            return "Diff (частично)" + (f": {summary}" if summary else "")
        if len(names) == 1 and summary:
            return f"Diff: {summary}"
        if names:
            return f"Diff: {len(names)} файлов"
        return "Diff"

    def _add_restored_console_block(
        self,
        widget: Any,
        add_console: Callable,
        *,
        title: str,
        output: str,
        is_error: bool,
        return_code: int,
        step_key: str,
    ) -> None:
        kwargs: Dict[str, Any] = {
            "title": str(title or "Консоль вывода"),
            "output": str(output or ""),
            "is_error": bool(is_error),
            "return_code": _safe_int(return_code, 0),
        }
        if step_key and _accepts_kwarg(add_console, "step_key"):
            kwargs["step_key"] = step_key
        try:
            add_console(**kwargs)
        except Exception as exc:
            logger.warning(
                "[ChatBubbleBuilder] Не удалось восстановить блок вывода шага %r: %s",
                step_key,
                exc,
            )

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

"""UI-мост между DSH SDK-событиями и существующими виджетами «Инженера»."""

from __future__ import annotations

import difflib
import inspect
import logging
import re
import threading
import time
import uuid

from services.dsh_tool_event_normalizer import (
    DshToolEventNormalizer,
    NormalizedToolEvent,
)
from services.tool_presentation import (
    SEMANTIC_FILE,
    SEMANTIC_GENERIC,
    SEMANTIC_IMAGE,
    SEMANTIC_PATCH,
    SEMANTIC_PRESENT,
    SEMANTIC_SEARCH,
    SEMANTIC_SHELL,
    ToolStepView,
    get_status_label,
    get_tool_presentation,
    normalize_tool_status,
    resolve_legacy_step_view,
    resolve_tool_view,
)
from services.thought_stream_parser import ThoughtStreamParser
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QDialog


logger = logging.getLogger("NeonRoute.DshEngineerController")

DSH_DIFF_MAX_FILES = 20
DSH_DIFF_MAX_LINES = 800
DSH_DIFF_MAX_CHARS = 48_000
DSH_MESSAGE_SCHEMA_VERSION = 2
DSH_PERSIST_MAX_CONSOLE_LINES = 200
DSH_PERSIST_MAX_CONSOLE_CHARS = 16_000
DSH_PERSIST_MAX_DIFF_FILES = 10
DSH_PERSIST_MAX_DIFF_ENTRY_LINES = 120
DSH_PERSIST_MAX_DIFF_ENTRY_CHARS = 4_000
DSH_DELIVERABLE_MAX_FILES = 8
DSH_DELIVERABLE_LABEL_MAX_CHARS = 120


class DshEngineerControllerMixin:
    """Принимает DSH-события и обновляет штатные виджеты без парсинга текста."""

    def _init_dsh_engineer_controller(self) -> None:
        if getattr(self, "_dsh_state_ready", False):
            return
        self._dsh_state_ready = True
        self._dsh_runtime = None
        self._dsh_runtime_lock = threading.RLock()
        self._dsh_worker_thread: Optional[threading.Thread] = None
        self._dsh_session_id: Optional[str] = None
        self._dsh_session_snapshot: Optional[Dict[str, Any]] = None
        self._dsh_runtime_session_id: Optional[str] = None
        self._dsh_active_session_id: Optional[str] = None
        self._dsh_busy = False
        self._dsh_cancel_requested = False
        self._dsh_bubble = None
        self._dsh_final_text = ""
        self._dsh_reasoning_text = ""
        self._dsh_persisted_turn = False
        self._dsh_turn_failed = False
        self._dsh_tool_steps: Dict[str, Any] = {}
        self._dsh_recorded_steps: Dict[str, Dict[str, Any]] = {}
        self._dsh_normalized_steps: Dict[str, NormalizedToolEvent] = {}
        self._dsh_result_files: List[str] = []
        self._dsh_result_files_label: str = ""
        self._dsh_tool_event_normalizer = DshToolEventNormalizer()
        self._dsh_active_turn: Optional[int] = None
        self._dsh_closed_turn: Optional[int] = None
        self._dsh_ignore_events: bool = False
        self._dsh_turn_stats: Dict[str, int] = {"reasoning_blocks": 0, "text_blocks": 0, "tool_call_blocks": 0}
        self._dsh_live_text_keys: set[tuple[int, int]] = set()
        self._dsh_stream_logged_start: bool = False
        self._dsh_stream_target_text: str = ""
        self._dsh_stream_rendered_len: int = 0
        self._dsh_stream_timer: Optional[QTimer] = None
        self._dsh_thought_parser = ThoughtStreamParser()
        self._dsh_started_sessions: set[str] = set()
        self._dsh_pending_host_requests: Dict[str, Dict[str, Any]] = {}
        self._dsh_pending_host_lock = threading.Lock()
        self._dsh_worker_owner_session_id: Optional[str] = None
        self._dsh_todo_snapshots_by_session: Dict[str, Optional[Dict[str, Any]]] = {}
        self._dsh_todo_activity_by_session: Dict[str, bool] = {}
        self._dsh_live_stream_received_text: bool = False
        self._dsh_live_stream_received_reasoning: bool = False
        self._dsh_live_attempt_open: bool = False
        self._dsh_live_attempt_text: str = ""
        self._dsh_live_attempt_reasoning: str = ""
        self._dsh_live_attempt_baseline_text: str = ""
        self._dsh_live_attempt_baseline_reasoning: str = ""

    def _ensure_dsh_state(self) -> None:
        if not getattr(self, "_dsh_state_ready", False):
            self._init_dsh_engineer_controller()

    # ── Dispatch / lifecycle ─────────────────────────────────────────────

    def _dispatch_dsh_engineer_worker(
        self,
        task_prompt: str,
        attached_files: Optional[List[Path]] = None,
        image_path: Optional[str] = None,
        is_analysis: bool = False,
        **kwargs: Any,
    ) -> bool:
        """Запускает DSH-рантайм для текущей инженерной сессии."""
        self._ensure_dsh_state()
        if self._dsh_busy or (self._dsh_worker_thread and self._dsh_worker_thread.is_alive()):
            if hasattr(self, "statusBar") and callable(self.statusBar) and self.statusBar():
                self.statusBar().showMessage("DSH уже выполняет задачу.", 3000)
            return False

        current = getattr(self, "current_session", None)
        if not isinstance(current, dict) or not current.get("id"):
            self._dsh_report_dispatch_error("нет активной инженерной сессии.")
            return False
        session_id = str(current.get("id"))

        try:
            from services.dsh_agent_runtime import check_dsh_availability

            if not check_dsh_availability().ready:
                from ui.dialogs.dsh_install_dialog import ensure_dsh_available_with_dialog

                if not ensure_dsh_available_with_dialog(self):
                    if hasattr(self, "statusBar") and callable(self.statusBar) and self.statusBar():
                        self.statusBar().showMessage("Режим «Инженер» требует установленный DSH CLI.", 4000)
                    return False
        except Exception as exc:
            logger.warning("[DSH-Controller] Не удалось проверить готовность DSH CLI: %s", exc)

        try:
            from services.engineer_workspace import EngineerWorkspace

            workspace = EngineerWorkspace.get_workspace_dir(create=True)
            workspace_path = Path(workspace)
            try:
                from services.git_sandbox import GitSandboxManager
                # В произвольной выбранной папке не создаём скрытый Git-репозиторий
                # молча. Существующий репозиторий используем как есть.
                if EngineerWorkspace.is_default() or (workspace_path / ".git").exists():
                    GitSandboxManager.init_repo(workspace)
            except Exception as git_exc:
                logger.warning(f"[DSH-Controller] Не удалось инициализировать Git в песочнице {workspace}: {git_exc}")
        except Exception as exc:
            logger.error(f"[DSH-Controller] Не удалось получить workspace: {exc}")
            self._dsh_report_dispatch_error(f"не удалось подготовить рабочую папку: {exc}")
            return False

        self._dsh_session_id = session_id
        self._dsh_worker_owner_session_id = session_id
        self._dsh_session_snapshot = dict(current)
        # До старта нового worker-потока активный DSH-ID сбрасывается:
        # запоздавшие события прошлой DSH-сессии не должны попасть в новый UI-ход.
        self._dsh_active_session_id = None
        fallback_model = (
            getattr(self, "active_lms_model", "")
            or str(current.get("model_id") or "")
        )
        self._dsh_cancel_requested = False
        self._dsh_ignore_events = False
        self._dsh_active_turn = None
        self._dsh_closed_turn = None
        self._dsh_reset_turn_state()
        self._dsh_bubble = None
        self._dsh_ensure_bubble()
        self._set_dsh_busy(True)

        worker = threading.Thread(
            target=self._run_dsh_prompt,
            args=(
                session_id,
                self._dsh_compose_prompt(task_prompt, attached_files, image_path),
                Path(workspace),
                self._dsh_session_snapshot,
                fallback_model,
            ),
            name="DSHEngineerPrompt",
            daemon=True,
        )
        self._dsh_worker_thread = worker
        worker.start()
        return True

    def _on_engineer_workspace_change_requested(self) -> None:
        """Выбрать другую рабочую папку для всего инженерного режима."""
        self._ensure_dsh_state()
        from services.engineer_workspace import EngineerWorkspace, EngineerWorkspaceError
        from PyQt6.QtWidgets import QDialog, QFileDialog
        from ui.common.isolated_frameless_dialog import ConfirmDialog
        from ui.common.toast_helper import toast_warning

        worker = getattr(self, "_dsh_worker_thread", None)
        if getattr(self, "_dsh_busy", False) or (worker is not None and worker.is_alive()):
            self._dsh_notify_workspace_change("Дождитесь завершения текущей задачи инженера.")
            return

        inspector = getattr(self, "_workspace_inspector", None)
        if inspector is not None and getattr(inspector, "is_dirty", False):
            dialog = ConfirmDialog(
                "Несохранённые изменения",
                "В редакторе есть несохранённые изменения. Сохранить их перед сменой рабочей папки?",
                self,
                yes_text="Сохранить",
                cancel_text="Отмена",
                discard_text="Не сохранять",
            )
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            if dialog.choice == "save" or dialog.choice == "yes":
                inspector.save_manual_edits()
                if getattr(inspector, "is_dirty", False):
                    return

        try:
            current = EngineerWorkspace.get_workspace_dir(create=True)
        except EngineerWorkspaceError:
            current = EngineerWorkspace.default_dir()

        selected = QFileDialog.getExistingDirectory(
            self,
            "Выберите рабочую папку инженера",
            str(current),
        )
        if not selected:
            return

        try:
            new_workspace = EngineerWorkspace.validate_candidate(selected)
            if new_workspace == current.resolve():
                self._dsh_notify_workspace_change(f"Рабочая папка не изменилась: {new_workspace}")
                return
            # Меняем папку только при остановленном агенте. Иначе его процесс
            # продолжит писать в старую директорию после переключения.
            self._stop_dsh_engineer_runtime(synchronous=True)
            EngineerWorkspace.set_workspace_dir(new_workspace)
        except EngineerWorkspaceError as exc:
            toast_warning(self, "Не удалось выбрать рабочую папку", str(exc))
            return
        except Exception as exc:
            logger.error("[DSH-Controller] Не удалось сменить рабочую папку: %s", exc, exc_info=True)
            toast_warning(
                self,
                "Не удалось выбрать рабочую папку",
                f"Папка не изменена: {exc}",
            )
            return

        # DSH-сессия привязана к прежней директории. Следующий запрос должен
        # получить новый контекст DSH, но история диалога NeonRoute сохраняется.
        self._dsh_runtime_session_id = None
        self._dsh_active_session_id = None
        self._dsh_started_sessions.clear()
        if inspector is not None:
            reset_view = getattr(inspector, "reset_for_workspace_change", None)
            if callable(reset_view):
                reset_view()
            else:
                inspector.refresh_files()
        update_mode_ui = getattr(self, "_update_mode_ui", None)
        if callable(update_mode_ui):
            update_mode_ui()
        self._dsh_notify_workspace_change(f"Рабочая папка изменена: {new_workspace}")

    def _dsh_notify_workspace_change(self, message: str) -> None:
        try:
            status_bar = self.statusBar() if hasattr(self, "statusBar") else None
            if status_bar is not None:
                status_bar.showMessage(message, 5000)
        except Exception:
            logger.debug("[DSH-Controller] Не удалось показать сообщение о рабочей папке.")

    @staticmethod
    def _dsh_compose_prompt(
        task_prompt: str,
        attached_files: Optional[List[Path]],
        image_path: Optional[str],
    ) -> str:
        """Передаёт DSH пользовательский запрос и пути уже приложенных файлов."""
        text = str(task_prompt or "").strip()
        lines = [text] if text else []
        if attached_files:
            lines.append("Прикреплённые файлы:")
            for item in attached_files:
                try:
                    lines.append(f"- {Path(item).resolve()}")
                except Exception:
                    lines.append(f"- {item}")
        if image_path:
            lines.append(f"Изображение-макет: {Path(image_path).resolve()}")
        return "\n".join(lines)

    def _run_dsh_prompt(
        self,
        session_id: str,
        prompt: str,
        workspace: Path,
        session_snapshot: Optional[Dict[str, Any]],
        fallback_model: str,
    ) -> None:
        runtime = None
        dsh_session_id: Optional[str] = None
        try:
            from services.dsh_agent_runtime import DshAgentRuntime

            with self._dsh_runtime_lock:
                runtime = self._dsh_runtime
            if (
                runtime is not None
                and getattr(self, "_dsh_runtime_session_id", None) != session_id
            ):
                try:
                    runtime.stop()
                except Exception:
                    pass
                with self._dsh_runtime_lock:
                    self._dsh_runtime = None
                runtime = None
            dsh_session_id = str(uuid.uuid4())
            self._dsh_active_session_id = dsh_session_id

            if runtime is not None and (
                not runtime.is_running
                or getattr(self, "_dsh_runtime_session_id", None) != dsh_session_id
            ):
                try:
                    runtime.stop()
                except Exception:
                    pass
                with self._dsh_runtime_lock:
                    self._dsh_runtime = None
                runtime = None

            if runtime is None:
                runtime = DshAgentRuntime(
                    self.lm_client,
                    workspace=workspace,
                    session=session_snapshot,
                    fallback_model=fallback_model,
                    neonroute_session_id=session_id,
                    event_callback=self._dsh_emit_event,
                    status_callback=self._dsh_emit_status,
                    approval_handler=self._dsh_approval_handler,
                    question_handler=self._dsh_question_handler,
                    delta_callback=lambda chunk_type, text, owner=session_id: self._dsh_emit_live_delta(
                        owner, chunk_type, text
                    ),
                )
                with self._dsh_runtime_lock:
                    self._dsh_runtime = runtime
            else:
                runtime.configure_session(
                    session_snapshot,
                    fallback_model=fallback_model,
                )
                set_session_id = getattr(runtime, "set_neonroute_session_id", None)
                if callable(set_session_id):
                    set_session_id(session_id)
                gateway = getattr(runtime, "gateway", None)
                set_delta_callback = getattr(gateway, "set_delta_callback", None)
                if callable(set_delta_callback):
                    set_delta_callback(
                        lambda chunk_type, text, owner=session_id: self._dsh_emit_live_delta(
                            owner, chunk_type, text
                        )
                    )

            self._dsh_runtime_session_id = dsh_session_id

            if runtime is not None and not runtime.is_running:
                runtime.start()
                if dsh_session_id in self._dsh_started_sessions:
                    try:
                        runtime.resume_session(dsh_session_id)
                    except Exception as exc:
                        logger.warning(
                            f"[DSH-Controller] Не удалось восстановить DSH-сессию "
                            f"{dsh_session_id}: {exc}"
                        )

            if self._dsh_cancel_requested:
                if runtime is not None:
                    runtime.stop()
                self._sig_dsh_run_finished.emit(
                    session_id,
                    self._dsh_build_run_finish_payload(
                        dsh_session_id,
                        cancelled=True,
                    ),
                )
                return

            events = runtime.prompt(dsh_session_id, prompt, timeout=3600.0)
            run_turn = self._dsh_turn_from_events(events)
            self._dsh_started_sessions.add(dsh_session_id)
            self._dsh_started_sessions.add(session_id)
            self._sig_dsh_run_finished.emit(
                session_id,
                self._dsh_build_run_finish_payload(
                    dsh_session_id,
                    turn=run_turn,
                ),
            )
        except Exception as exc:
            message = str(exc)
            if self._dsh_cancel_requested:
                logger.info("[DSH-Controller] Выполнение отменено пользователем.")
            else:
                logger.error(f"[DSH-Controller] Ошибка DSH-рантайма: {exc}", exc_info=True)
            with self._dsh_runtime_lock:
                if runtime is not None and not runtime.is_running:
                    self._dsh_runtime = None
            self._sig_dsh_run_finished.emit(
                session_id,
                self._dsh_build_run_finish_payload(
                    dsh_session_id,
                    cancelled=bool(self._dsh_cancel_requested),
                    error="" if self._dsh_cancel_requested else message,
                ),
            )

    def _dsh_report_dispatch_error(self, message: str) -> None:
        try:
            if hasattr(self, "_append_message") and callable(self._append_message):
                self._append_message(
                    "Элария",
                    f"DSH: {message}",
                    is_user=False,
                )
        except Exception:
            logger.debug("[DSH-Controller] Не удалось показать ошибку запуска DSH.")
        try:
            if hasattr(self, "statusBar") and callable(self.statusBar) and self.statusBar():
                self.statusBar().showMessage(f"DSH: {message}", 5000)
        except Exception:
            pass

    def _set_dsh_busy(self, busy: bool) -> None:
        self._dsh_busy = bool(busy)
        self.is_busy = bool(busy)
        try:
            if hasattr(self, "input_panel") and self.input_panel and hasattr(self.input_panel, "set_busy"):
                self.input_panel.set_busy(bool(busy))
        except Exception:
            pass

    def _dsh_ensure_bubble(self):
        bubble = getattr(self, "_dsh_bubble", None)
        try:
            from PyQt6 import sip

            if bubble is not None and sip.isdeleted(bubble):
                bubble = None
                self._dsh_bubble = None
        except Exception:
            pass
        if bubble is None:
            avatar = None
            if hasattr(self, "_get_current_avatar_path"):
                try:
                    avatar = self._get_current_avatar_path()
                except Exception:
                    avatar = None
            bubble = self._append_message(
                "Элария",
                "**DSH**: выполнение задачи...",
                is_user=False,
                avatar_path=avatar,
            )
            self._dsh_bubble = bubble
        return bubble

    def _dsh_emit_event(self, session_id: str, event: Dict[str, Any]) -> None:
        try:
            self._sig_dsh_event.emit(session_id, event)
        except RuntimeError:
            pass

    def _dsh_emit_status(self, session_id: str, status: str) -> None:
        try:
            self._sig_dsh_status.emit(session_id, status)
        except RuntimeError:
            pass

    def _dsh_emit_live_delta(self, owner_session_id: str, chunk_type: str, text: str) -> None:
        """Потокобезопасно поставить живой text/reasoning-фрагмент в GUI-поток."""
        try:
            self._sig_dsh_live_delta.emit(owner_session_id, chunk_type, text)
        except (AttributeError, RuntimeError):
            pass

    # ── Per-session todo/write state ─────────────────────────────────────

    @staticmethod
    def _dsh_session_id_from(session: Any) -> Optional[str]:
        if not isinstance(session, dict):
            return None
        value = str(session.get("id") or "").strip()
        return value or None

    def _dsh_owner_session_id(self) -> Optional[str]:
        value = getattr(self, "_dsh_worker_owner_session_id", None)
        if not value:
            value = getattr(self, "_dsh_session_id", None)
        value = str(value or "").strip()
        return value or None

    def _dsh_owner_matches_current_session(self, owner_session_id: Optional[str] = None) -> bool:
        owner = str(owner_session_id or self._dsh_owner_session_id() or "").strip()
        current_id = self._dsh_session_id_from(getattr(self, "current_session", None))
        return bool(owner and current_id and owner == current_id)

    @staticmethod
    def _dsh_normalize_todos(raw: Any) -> Optional[List[Dict[str, str]]]:
        """Строго принять канонический data.todos; невалидный снимок не заменяет старый."""
        if not isinstance(raw, list):
            return None
        normalized: List[Dict[str, str]] = []
        for item in raw[:100]:
            if not isinstance(item, Mapping):
                return None
            content = item.get("content")
            status = item.get("status")
            if not isinstance(content, str) or not content.strip():
                return None
            if status not in ("pending", "in_progress", "completed"):
                return None
            normalized.append({"content": content.strip(), "status": str(status)})
        return normalized

    @classmethod
    def _dsh_validate_todo_snapshot(
        cls,
        raw: Any,
        owner_session_id: str,
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(raw, Mapping):
            return None
        if raw.get("schema_version") != 1:
            return None
        if str(raw.get("owner_session_id") or "").strip() != owner_session_id:
            return None
        todos = cls._dsh_normalize_todos(raw.get("todos"))
        if todos is None:
            return None
        updated_at = raw.get("updated_at")
        if not isinstance(updated_at, (int, float)) or isinstance(updated_at, bool):
            updated_at = 0.0
        return {
            "schema_version": 1,
            "owner_session_id": owner_session_id,
            "todos": todos,
            "updated_at": float(updated_at),
        }

    def _dsh_store_todo_snapshot(
        self,
        owner_session_id: str,
        todos: Optional[List[Dict[str, str]]],
    ) -> Optional[Dict[str, Any]]:
        owner = str(owner_session_id or "").strip()
        if not owner:
            return None
        snapshot: Optional[Dict[str, Any]]
        if todos is None:
            snapshot = None
        else:
            snapshot = {
                "schema_version": 1,
                "owner_session_id": owner,
                "todos": [dict(item) for item in todos[:100]],
                "updated_at": time.time(),
            }
        self._dsh_todo_snapshots_by_session[owner] = snapshot
        current = getattr(self, "current_session", None)
        if isinstance(current, dict) and self._dsh_session_id_from(current) == owner:
            current["dsh_todo_snapshot"] = snapshot
        worker_snapshot = getattr(self, "_dsh_session_snapshot", None)
        if isinstance(worker_snapshot, dict) and self._dsh_session_id_from(worker_snapshot) == owner:
            worker_snapshot["dsh_todo_snapshot"] = snapshot
        return snapshot

    def _dsh_render_todo_panel(self) -> None:
        """Показать панели строго снимок и активность текущей сессии NeonRoute."""
        input_panel = getattr(self, "input_panel", None)
        panel = getattr(input_panel, "todo_panel", None)
        if panel is None:
            return
        session_id = self._dsh_session_id_from(getattr(self, "current_session", None))
        is_engineer = True
        checker = getattr(self, "is_engineer_mode_active", None)
        if callable(checker):
            try:
                is_engineer = bool(checker())
            except Exception:
                is_engineer = False
        if not session_id or not is_engineer:
            panel.set_snapshot(None, active=False)
            return

        snapshots = getattr(self, "_dsh_todo_snapshots_by_session", None)
        if not isinstance(snapshots, dict):
            snapshots = {}
            self._dsh_todo_snapshots_by_session = snapshots
        if session_id in snapshots:
            snapshot = snapshots[session_id]
        else:
            current = getattr(self, "current_session", None)
            raw_snapshot = current.get("dsh_todo_snapshot") if isinstance(current, dict) else None
            snapshot = None
            if isinstance(raw_snapshot, Mapping):
                snapshot = self._dsh_validate_todo_snapshot(raw_snapshot, session_id)
            snapshots[session_id] = snapshot
        current = getattr(self, "current_session", None)
        if isinstance(current, dict):
            current["dsh_todo_snapshot"] = snapshot

        active_map = getattr(self, "_dsh_todo_activity_by_session", None)
        if not isinstance(active_map, dict):
            active_map = {}
            self._dsh_todo_activity_by_session = active_map
        active = bool(active_map.get(session_id, False))
        if active and self._dsh_owner_session_id() != session_id:
            active = False
        panel.set_snapshot(snapshot, active=active)

    def _dsh_handle_todo_write(self, data: Dict[str, Any], owner_session_id: str) -> bool:
        raw_todos = data.get("todos") if isinstance(data, dict) else None
        todos = self._dsh_normalize_todos(raw_todos)
        if todos is None:
            return False
        self._dsh_store_todo_snapshot(owner_session_id, todos)
        if self._dsh_owner_matches_current_session(owner_session_id):
            self._dsh_render_todo_panel()
        return True

    def _dsh_clear_shown_todo_snapshot(self, owner_session_id: str) -> None:
        self._dsh_store_todo_snapshot(owner_session_id, None)

    def _dsh_set_todo_activity(self, owner_session_id: str, active: bool) -> None:
        owner = str(owner_session_id or "").strip()
        if not owner:
            return
        activity = getattr(self, "_dsh_todo_activity_by_session", None)
        if not isinstance(activity, dict):
            activity = {}
            self._dsh_todo_activity_by_session = activity
        activity[owner] = bool(active)
        if self._dsh_owner_matches_current_session(owner):
            self._dsh_render_todo_panel()

    def _dsh_refresh_todo_panel(self) -> None:
        """Хук смены/создания сессии и переключения режима."""
        self._dsh_render_todo_panel()

    def _dsh_stop_stream_timer(self) -> None:
        timer = getattr(self, "_dsh_stream_timer", None)
        if timer is not None:
            try:
                if timer.isActive():
                    timer.stop()
            except Exception:
                pass

    # ── Attempt-scoped live stream gate ──────────────────────────────────

    def _dsh_open_live_attempt(self) -> None:
        """Открыть приём дельт только для агентной попытки текущего step."""
        self._dsh_live_attempt_open = True
        self._dsh_live_attempt_text = ""
        self._dsh_live_attempt_reasoning = ""
        self._dsh_live_attempt_baseline_text = (
            getattr(self, "_dsh_stream_target_text", "") or ""
        )
        self._dsh_live_attempt_baseline_reasoning = (
            getattr(self, "_dsh_reasoning_text", "") or ""
        )

    def _dsh_clear_live_attempt(self) -> None:
        self._dsh_live_attempt_open = False
        self._dsh_live_attempt_text = ""
        self._dsh_live_attempt_reasoning = ""
        self._dsh_live_attempt_baseline_text = ""
        self._dsh_live_attempt_baseline_reasoning = ""
        self._dsh_live_stream_received_text = False
        self._dsh_live_stream_received_reasoning = False

    def _dsh_rewind_live_attempt_preview(self) -> None:
        """Вернуть UI/буферы к состоянию до начала незакоммиченной попытки."""
        baseline_text = getattr(self, "_dsh_live_attempt_baseline_text", "") or ""
        baseline_reasoning = (
            getattr(self, "_dsh_live_attempt_baseline_reasoning", "") or ""
        )
        self._dsh_stream_target_text = baseline_text
        self._dsh_final_text = baseline_text
        self._dsh_stream_rendered_len = len(baseline_text)
        self._dsh_reasoning_text = baseline_reasoning
        self._dsh_thought_parser = ThoughtStreamParser()

        bubble = getattr(self, "_dsh_bubble", None)
        if bubble is not None:
            try:
                self._dsh_apply_bubble_summary(bubble, baseline_text)
            except Exception:
                logger.debug(
                    "[DSH-Controller] Не удалось откатить текстовый предпросмотр.",
                    exc_info=True,
                )
            try:
                restore_thought = getattr(bubble, "restore_thought_text", None)
                if callable(restore_thought):
                    restore_thought(baseline_reasoning, phase="worker")
            except Exception:
                logger.debug(
                    "[DSH-Controller] Не удалось откатить мысли предпросмотра.",
                    exc_info=True,
                )
        self._dsh_live_stream_received_text = False
        self._dsh_live_stream_received_reasoning = False

    def _dsh_abort_live_attempt(self, *, rollback: bool = True) -> None:
        was_open = bool(getattr(self, "_dsh_live_attempt_open", False))
        if was_open and rollback:
            self._dsh_rewind_live_attempt_preview()
        self._dsh_clear_live_attempt()

    def _dsh_handle_assistant_attempt(self) -> None:
        """Неудачная попытка: убрать её предпросмотр, оставить step открытым для retry."""
        if not getattr(self, "_dsh_live_attempt_open", False):
            return
        self._dsh_rewind_live_attempt_preview()
        self._dsh_live_attempt_open = True
        self._dsh_live_attempt_text = ""
        self._dsh_live_attempt_reasoning = ""

    # ── Approval / user-question ─────────────────────────────────────────

    def _dsh_approval_handler(self, params: Dict[str, Any]) -> str:
        return str(self._dsh_request_host_input("approval", params) or "cancelled")

    def _dsh_question_handler(self, params: Dict[str, Any]) -> Dict[str, Any]:
        result = self._dsh_request_host_input("question", params)
        return result if isinstance(result, dict) else {"cancelled": True}

    def _dsh_request_host_input(self, kind: str, params: Dict[str, Any]) -> Any:
        self._ensure_dsh_state()
        if getattr(self, "_dsh_cancel_requested", False):
            return "cancelled" if kind == "approval" else {"cancelled": True}
        token = uuid.uuid4().hex
        fallback: Any = "cancelled" if kind == "approval" else {"cancelled": True}
        waiter = {"event": threading.Event(), "result": fallback}
        with self._dsh_pending_host_lock:
            self._dsh_pending_host_requests[token] = waiter
        try:
            self._sig_dsh_host_request.emit(token, {"kind": kind, "params": params})
        except Exception as exc:
            logger.error(f"[DSH-Controller] Не удалось отправить host-запрос в UI: {exc}")
            with self._dsh_pending_host_lock:
                self._dsh_pending_host_requests.pop(token, None)
            return fallback
        if not waiter["event"].wait(timeout=1800.0):
            logger.warning(f"[DSH-Controller] Таймаут ответа пользователя на {kind}.")
        with self._dsh_pending_host_lock:
            self._dsh_pending_host_requests.pop(token, None)
        return waiter.get("result", fallback)

    def _on_dsh_host_request(self, token: str, request: Any) -> None:
        self._ensure_dsh_state()
        with self._dsh_pending_host_lock:
            waiter = self._dsh_pending_host_requests.get(token)
        if waiter is None or waiter["event"].is_set():
            return
        kind = request.get("kind") if isinstance(request, dict) else ""
        params = request.get("params") if isinstance(request, dict) else {}
        params = params if isinstance(params, dict) else {}
        try:
            if kind == "approval":
                result: Any = self._dsh_show_approval_dialog(params)
            elif kind == "question":
                result = self._dsh_show_question_dialog(params)
            else:
                result = "cancelled" if kind == "approval" else {"cancelled": True}
        except Exception as exc:
            logger.error(f"[DSH-Controller] Ошибка UI-запроса '{kind}': {exc}", exc_info=True)
            result = "cancelled" if kind == "approval" else {"cancelled": True}
        waiter["result"] = result
        waiter["event"].set()

    def _dsh_show_approval_dialog(self, params: Dict[str, Any]) -> str:
        from ui.common.isolated_frameless_dialog import ConfirmDialog

        tool_name = str(params.get("toolName") or "")
        reason = str(params.get("reason") or "").strip()
        view = resolve_tool_view(tool_name, {}, [], "running", "", False)
        content = f"Действие: {view.title}"
        if view.detail:
            content += f" — {view.detail}"
        if reason:
            content += f"\n\n{reason}"
        dialog = ConfirmDialog(
            "DSH запрашивает разрешение",
            content,
            parent=self,
            yes_text="Разрешить один раз",
            cancel_text="Отклонить",
        )
        dialog.contentLabel.setTextFormat(Qt.TextFormat.PlainText)
        return (
            "allowed-once"
            if dialog.exec() == QDialog.DialogCode.Accepted
            else "rejected"
        )

    def _dsh_show_question_dialog(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from ui.dialogs.dsh_user_question_dialog import DshUserQuestionDialog

        questions = params.get("questions") if isinstance(params.get("questions"), list) else []
        dialog = DshUserQuestionDialog(questions, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dict(dialog.result_payload)
        return {"cancelled": True}

    def _dsh_cancel_pending_host_requests(self) -> None:
        with self._dsh_pending_host_lock:
            pending = list(self._dsh_pending_host_requests.values())
            self._dsh_pending_host_requests.clear()
        for waiter in pending:
            if not waiter["event"].is_set():
                waiter["result"] = "cancelled"
                waiter["event"].set()

    # ── DSH event rendering ─────────────────────────────────────────────

    def _on_dsh_status(self, session_id: str, status: str) -> None:
        expected_dsh_id = (
            getattr(self, "_dsh_active_session_id", None)
            or getattr(self, "_dsh_session_id", None)
        )
        if session_id != expected_dsh_id or not self._dsh_owner_matches_current_session():
            return
        try:
            if hasattr(self, "statusBar") and callable(self.statusBar) and self.statusBar():
                if status == "running":
                    self.statusBar().showMessage("DSH: выполнение задачи...")
                elif status == "idle":
                    self.statusBar().showMessage("DSH: готово.", 3000)
        except Exception:
            pass

    def _on_dsh_live_delta(
        self,
        owner_session_id: str,
        chunk_type: str,
        text: str,
    ) -> None:
        """Принять живой фрагмент из loopback-шлюза, не дублируя его потом сообщением."""
        self._ensure_dsh_state()
        owner = str(owner_session_id or "").strip()
        if chunk_type not in ("text-delta", "reasoning-delta"):
            return
        if not isinstance(text, str) or not text:
            return
        if owner != str(self._dsh_owner_session_id() or ""):
            return
        if not self._dsh_owner_matches_current_session(owner):
            self._dsh_abort_live_attempt(rollback=False)
            return
        if getattr(self, "_dsh_cancel_requested", False) or getattr(self, "_dsh_ignore_events", False):
            return
        if getattr(self, "_dsh_active_turn", None) is None:
            return
        # Живые дельты допустимы только внутри одной агентной попытки:
        # step/start … assistant/message|assistant/attempt|step/end.
        # Compaction и дочерние LLM-вызовы происходят при закрытом gate.
        if not getattr(self, "_dsh_live_attempt_open", False):
            return
        try:
            if chunk_type == "reasoning-delta":
                self._dsh_live_attempt_reasoning += text
                self._dsh_append_reasoning(text, is_delta=True)
            else:
                self._dsh_live_attempt_text += text
                self._dsh_append_text(text, is_stream=True)
        except Exception as exc:
            logger.error(f"[DSH-Controller] Ошибка живого фрагмента '{chunk_type}': {exc}", exc_info=True)

    @staticmethod
    def _dsh_event_turn(data: Dict[str, Any]) -> Optional[int]:
        value = data.get("turn") if isinstance(data, dict) else None
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    @staticmethod
    def _dsh_turn_from_events(events: Any) -> Optional[int]:
        if not isinstance(events, list):
            return None
        last_turn: Optional[int] = None
        for event in events:
            if not isinstance(event, dict):
                continue
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            turn = DshEngineerControllerMixin._dsh_event_turn(data)
            if turn is not None:
                last_turn = turn
        return last_turn

    def _dsh_build_run_finish_payload(
        self,
        dsh_session_id: Optional[str],
        *,
        cancelled: bool = False,
        error: str = "",
        turn: Optional[int] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = (
            {"cancelled": True}
            if cancelled
            else {"error": str(error or "")}
        )
        if dsh_session_id:
            payload["dsh_session_id"] = str(dsh_session_id)
        if turn is None:
            turn = getattr(self, "_dsh_active_turn", None)
            if turn is None:
                turn = getattr(self, "_dsh_closed_turn", None)
        if isinstance(turn, int) and not isinstance(turn, bool):
            payload["turn"] = turn
        return payload

    def _dsh_run_finish_is_stale(self, result: Dict[str, Any]) -> bool:
        """Отсечь finish старого DSH-запуска или устаревшего turn."""
        run_dsh_id = result.get("dsh_session_id")
        if run_dsh_id is not None:
            current_dsh_id = getattr(self, "_dsh_active_session_id", None)
            if current_dsh_id is None or str(run_dsh_id) != str(current_dsh_id):
                return True
        run_turn = result.get("turn")
        if isinstance(run_turn, int) and not isinstance(run_turn, bool):
            active_turn = getattr(self, "_dsh_active_turn", None)
            closed_turn = getattr(self, "_dsh_closed_turn", None)
            if active_turn is not None and run_turn != active_turn:
                return True
            if active_turn is None and closed_turn is not None and run_turn != closed_turn:
                return True
        return False

    def _dsh_event_is_stale(self, event_type: str, data: Dict[str, Any]) -> bool:
        """Отсечь события чужой сессии/завершённого или устаревшего хода."""
        active_turn = getattr(self, "_dsh_active_turn", None)
        closed_turn = getattr(self, "_dsh_closed_turn", None)
        turn = self._dsh_event_turn(data)

        if event_type == "turn/start":
            if turn is None:
                return False
            if active_turn is not None and turn <= active_turn:
                return True
            if closed_turn is not None and turn <= closed_turn:
                return True
            return False

        if event_type == "turn/end":
            if turn is None:
                return False
            if active_turn is not None and turn != active_turn:
                return True
            if active_turn is None and closed_turn is not None and turn <= closed_turn:
                return True
            return False

        if turn is not None:
            if active_turn is not None and turn != active_turn:
                return True
            if active_turn is None and closed_turn is not None and turn <= closed_turn:
                return True
            return False

        return active_turn is None and closed_turn is not None

    def _dsh_close_active_turn(self) -> None:
        active_turn = getattr(self, "_dsh_active_turn", None)
        if active_turn is None:
            return
        self._dsh_active_turn = None
        closed_turn = getattr(self, "_dsh_closed_turn", None)
        self._dsh_closed_turn = (
            active_turn if closed_turn is None else max(active_turn, closed_turn)
        )

    def _on_dsh_event(self, session_id: str, event: Any) -> None:
        self._ensure_dsh_state()
        expected_sid = getattr(self, "_dsh_active_session_id", None) or getattr(self, "_dsh_session_id", None)
        if session_id != expected_sid or not isinstance(event, dict):
            return
        event_type = str(event.get("type") or "")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}

        if getattr(self, "_dsh_ignore_events", False):
            return

        owner = self._dsh_owner_session_id()
        if owner and not self._dsh_owner_matches_current_session(owner):
            # Старый worker продолжает жить в фоне, но не имеет права создавать
            # карточку/шаги или менять виджеты уже открытой другой сессии.
            try:
                self._dsh_abort_live_attempt(rollback=False)
                if event_type == "todo/write":
                    self._dsh_handle_todo_write(data, owner)
                elif event_type == "turn/start":
                    self._dsh_active_turn = self._dsh_event_turn(data)
                    self._dsh_closed_turn = None
                    self._dsh_reset_turn_state()
                    self._dsh_clear_shown_todo_snapshot(owner)
                    self._dsh_set_todo_activity(owner, True)
                elif event_type == "turn/end":
                    closing_turn = self._dsh_event_turn(data)
                    if closing_turn is None:
                        closing_turn = getattr(self, "_dsh_active_turn", None)
                    self._dsh_active_turn = None
                    if closing_turn is not None:
                        closed_turn = getattr(self, "_dsh_closed_turn", None)
                        self._dsh_closed_turn = (
                            closing_turn
                            if closed_turn is None
                            else max(closing_turn, closed_turn)
                        )
                    self._dsh_set_todo_activity(owner, False)
                    self._dsh_stop_stream_timer()
            except Exception as exc:
                logger.debug(
                    f"[DSH-Controller] Ошибка фоновой обработки '{event_type}' "
                    f"для неактивной сессии: {exc}"
                )
            return

        if self._dsh_event_is_stale(event_type, data):
            logger.debug(
                f"[DSH-Controller] Игнорирую устаревшее событие '{event_type}' "
                f"(turn={self._dsh_event_turn(data)}, "
                f"active={getattr(self, '_dsh_active_turn', None)}, "
                f"closed={getattr(self, '_dsh_closed_turn', None)})"
            )
            return

        try:
            if event_type == "todo/write":
                owner = self._dsh_owner_session_id()
                if owner:
                    self._dsh_handle_todo_write(data, owner)
                return

            if event_type == "turn/start":
                self._dsh_active_turn = self._dsh_event_turn(data)
                self._dsh_closed_turn = None
                self._dsh_reset_turn_state()
                owner = self._dsh_owner_session_id()
                if owner:
                    self._dsh_clear_shown_todo_snapshot(owner)
                    self._dsh_set_todo_activity(owner, True)
                self._dsh_ensure_bubble()
                return
            if event_type == "assistant/attempt":
                self._dsh_handle_assistant_attempt()
                return
            if event_type == "assistant/message":
                message = data.get("message") if isinstance(data.get("message"), dict) else {}
                content = message.get("content") if isinstance(message.get("content"), list) else []
                is_stream = data.get("stream") is True
                legacy_live_text = bool(
                    getattr(self, "_dsh_live_stream_received_text", False)
                )
                legacy_live_reasoning = bool(
                    getattr(self, "_dsh_live_stream_received_reasoning", False)
                )
                gateway_attempt_open = bool(
                    getattr(self, "_dsh_live_attempt_open", False)
                )
                gateway_live_text = (
                    getattr(self, "_dsh_live_attempt_text", "") or ""
                    if gateway_attempt_open
                    else ""
                )
                gateway_live_reasoning = (
                    getattr(self, "_dsh_live_attempt_reasoning", "") or ""
                    if gateway_attempt_open
                    else ""
                )
                self._dsh_live_attempt_open = False
                b_types = [b.get("type") for b in content if isinstance(b, dict)]
                logger.debug(
                    f"[DSH-Diag] assistant/message blocks={b_types} msg_keys={list(message.keys())} stream={is_stream!r}"
                )
                has_tool_call = any(
                    isinstance(b, dict) and b.get("type") in ("tool-call", "tool_call", "toolCall")
                    for b in content
                ) or bool(message.get("tool_calls"))

                saw_reasoning = False
                saw_text = False
                reasoning_parts: List[str] = []
                text_parts: List[str] = []
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    block_type = block.get("type")
                    if block_type in ("reasoning", "thinking"):
                        chunk = str(block.get("text") or block.get("reasoning") or "")
                        if chunk.strip():
                            saw_reasoning = True
                            self._dsh_turn_stats["reasoning_blocks"] += 1
                            reasoning_parts.append(chunk)
                    elif block_type == "text":
                        chunk = str(block.get("text") or "")
                        if chunk.strip() or (is_stream and chunk):
                            saw_text = True
                            self._dsh_turn_stats["text_blocks"] += 1
                            text_parts.append(chunk)
                    elif block_type in ("tool-call", "tool_call", "toolCall"):
                        self._dsh_turn_stats["tool_call_blocks"] += 1

                if not saw_reasoning:
                    fb_reasoning = str(message.get("reasoning") or message.get("reasoning_content") or "")
                    if fb_reasoning.strip():
                        self._dsh_turn_stats["reasoning_blocks"] += 1
                        reasoning_parts.append(fb_reasoning)
                if not saw_text:
                    fb_text = str(message.get("text") or "")
                    if fb_text.strip() or (is_stream and fb_text):
                        self._dsh_turn_stats["text_blocks"] += 1
                        text_parts.append(fb_text)

                canonical_reasoning = "".join(reasoning_parts)
                canonical_text = "".join(text_parts)
                live_text_received = legacy_live_text
                live_reasoning_received = legacy_live_reasoning
                if gateway_attempt_open:
                    # canonical assistant/message всегда авторитетнее предпросмотра:
                    # при любом расхождении откатываем attempt целиком и рендерим его заново.
                    gateway_matches = (
                        gateway_live_text == canonical_text
                        and gateway_live_reasoning == canonical_reasoning
                    )
                    if not gateway_matches:
                        self._dsh_rewind_live_attempt_preview()
                        live_text_received = False
                        live_reasoning_received = False
                    else:
                        live_text_received = True
                        live_reasoning_received = True

                if has_tool_call:
                    self._dsh_promote_pending_text_to_thought()
                if not live_reasoning_received and canonical_reasoning:
                    self._dsh_append_reasoning(canonical_reasoning)
                if not live_text_received and canonical_text:
                    self._dsh_route_message_text(
                        canonical_text,
                        is_stream=is_stream,
                        is_tool_step=has_tool_call,
                    )

                delta = data.get("delta")
                if isinstance(delta, dict):
                    d_type = delta.get("type")
                    d_reason = str(delta.get("reasoning") or delta.get("reasoning_content") or (delta.get("text") if d_type in ("reasoning", "thinking") else "") or "")
                    if d_reason and not live_reasoning_received:
                        self._dsh_append_reasoning(d_reason)
                    d_text = str((delta.get("text") if d_type in (None, "text") else "") or delta.get("content") or "")
                    if d_text and not live_text_received:
                        self._dsh_route_message_text(d_text, is_stream=True, is_tool_step=has_tool_call)
                elif isinstance(delta, str) and delta:
                    if not live_text_received:
                        self._dsh_route_message_text(delta, is_stream=True, is_tool_step=has_tool_call)
                self._dsh_clear_live_attempt()
                return

            if event_type == "assistant/live-chunk":
                self._dsh_handle_live_chunk(data)
                return

            if event_type == "deliverables/presented":
                self._dsh_handle_deliverables_presented(event, session_id=session_id)
                return

            if event_type == "tool/call":
                self._dsh_handle_tool_call(event, session_id=session_id)
                return

            if event_type == "tool/result":
                self._dsh_handle_tool_result(event, session_id=session_id)
                return

            if event_type == "step/start":
                self._dsh_open_live_attempt()
                return

            if event_type == "step/end":
                self._dsh_abort_live_attempt(rollback=True)
                self._dsh_finalize_thought()
                return

            if event_type == "compaction/start":
                self._dsh_abort_live_attempt(rollback=True)
                return

            if event_type == "turn/end":
                closing_turn = self._dsh_event_turn(data)
                if closing_turn is None:
                    closing_turn = getattr(self, "_dsh_active_turn", None)
                self._dsh_active_turn = None
                if closing_turn is not None:
                    closed_turn = getattr(self, "_dsh_closed_turn", None)
                    self._dsh_closed_turn = (
                        closing_turn
                        if closed_turn is None
                        else max(closing_turn, closed_turn)
                    )
                self._dsh_handle_turn_end(data)
                return
        except Exception as exc:
            logger.error(f"[DSH-Controller] Ошибка обработки события '{event_type}': {exc}", exc_info=True)

    def _dsh_reset_turn_state(self) -> None:
        self._dsh_final_text = ""
        self._dsh_reasoning_text = ""
        self._dsh_persisted_turn = False
        self._dsh_turn_failed = False
        self._dsh_tool_steps = {}
        self._dsh_recorded_steps = {}
        self._dsh_normalized_steps = {}
        self._dsh_result_files = []
        self._dsh_result_files_label = ""
        normalizer = getattr(self, "_dsh_tool_event_normalizer", None)
        if normalizer is not None:
            normalizer.reset()
        self._dsh_turn_stats = {"reasoning_blocks": 0, "text_blocks": 0, "tool_call_blocks": 0}
        self._dsh_live_text_keys = set()
        self._dsh_stream_logged_start = False
        self._dsh_stream_target_text = ""
        self._dsh_stream_rendered_len = 0
        self._dsh_clear_live_attempt()
        self._dsh_thought_parser = ThoughtStreamParser()
        self._dsh_stop_stream_timer()

    def _dsh_handle_live_chunk(self, data: Dict[str, Any]) -> None:
        chunk = data.get("chunk") if isinstance(data.get("chunk"), dict) else {}
        if not chunk:
            return
        ctype = str(chunk.get("type") or "")
        step_num = int(data.get("step") or 0)
        block_idx = int(chunk.get("index") or 0)
        block_key = (step_num, block_idx)

        if ctype == "reasoning-delta":
            delta = str(chunk.get("text") or "")
            if delta:
                self._dsh_live_stream_received_reasoning = True
                self._dsh_append_reasoning(delta, is_delta=True)
            return

        if ctype == "text-delta":
            delta = str(chunk.get("text") or "")
            if not delta:
                return
            payload = delta
            if block_key not in self._dsh_live_text_keys:
                self._dsh_live_text_keys.add(block_key)
                if not getattr(self, "_dsh_stream_logged_start", False):
                    self._dsh_stream_logged_start = True
                    logger.info(f"[DSH-Controller] Старт потокового вывода финального ответа (step={step_num})")
                prev = getattr(self, "_dsh_stream_target_text", "") or ""
                if prev and not prev.endswith("\n") and not delta.startswith("\n") and delta.strip():
                    payload = f"\n{delta}"
            self._dsh_live_stream_received_text = True
            self._dsh_append_text(payload, is_stream=True)
            return

        # tool-call-delta, block-start, usage и др. никогда не попадают в текст ответа пользователя
        return

    def _dsh_append_reasoning(self, text: str, is_delta: bool = False) -> None:
        if is_delta:
            if not text:
                return
            prev = getattr(self, "_dsh_reasoning_text", "") or ""
            self._dsh_reasoning_text = prev + text
            chunk_to_append = text
        else:
            if not text or not text.strip():
                return
            prev = getattr(self, "_dsh_reasoning_text", "") or ""
            prev_s = prev.strip()
            text_s = text.strip()
            chunk_to_append = text
            if not prev:
                self._dsh_reasoning_text = text
            elif text_s == prev_s or prev_s.endswith(text_s):
                return
            elif text.startswith(prev):
                chunk_to_append = text[len(prev):]
                self._dsh_reasoning_text = text
            elif text_s.startswith(prev_s):
                chunk_to_append = text_s[len(prev_s):]
                self._dsh_reasoning_text = text
            else:
                if not prev.endswith("\n") and not text.startswith("\n"):
                    sep = "\n\n"
                elif prev.endswith("\n") and not prev.endswith("\n\n") and not text.startswith("\n"):
                    sep = "\n"
                else:
                    sep = ""
                chunk_to_append = f"{sep}{text}"
                self._dsh_reasoning_text = f"{prev}{chunk_to_append}"
        if not chunk_to_append:
            return
        bubble = self._dsh_ensure_bubble()
        if bubble is None:
            return
        try:
            bubble.get_or_create_thought_spoiler(phase="worker")
            bubble.append_thought_chunk(chunk_to_append, phase="worker")
        except Exception as exc:
            logger.debug(f"[DSH-Controller] Не удалось добавить reasoning: {exc}")

    def _dsh_ensure_stream_timer(self) -> QTimer:
        timer = getattr(self, "_dsh_stream_timer", None)
        if timer is None:
            parent_obj = self if hasattr(self, "blockSignals") else None
            timer = QTimer(parent_obj)
            timer.setInterval(30)
            timer.timeout.connect(self._dsh_flush_stream_step)
            self._dsh_stream_timer = timer
        return timer

    @staticmethod
    def _dsh_next_phrase_end(text: str, start: int, max_step: int = 18) -> int:
        n = len(text)
        if start >= n:
            return n
        pos = start
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n:
            return n
        end = pos
        while end < n and not text[end].isspace() and end - start < max_step:
            end += 1
        if end == pos:
            return min(n, start + max(1, max_step))
        # Забираем один следующий пробел вместе со словом, чтобы не отдавать
        # отдельный пустой тик; длинное слово режется по max_step.
        if end < n and text[end].isspace():
            end += 1
        return min(n, end)

    def _dsh_flush_stream_step(self, force: bool = False) -> None:
        target = getattr(self, "_dsh_stream_target_text", "") or ""
        rendered = int(getattr(self, "_dsh_stream_rendered_len", 0) or 0)
        if rendered >= len(target):
            timer = getattr(self, "_dsh_stream_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            return
        bubble = getattr(self, "_dsh_bubble", None) or self._dsh_ensure_bubble()
        if bubble is None:
            return
        next_end = len(target) if force else self._dsh_next_phrase_end(target, rendered, max_step=18)
        self._dsh_stream_rendered_len = next_end
        partial = target[:next_end]
        try:
            bubble.raw_text = partial
            bubble.original_text = partial
            if force and hasattr(bubble, "set_final_summary"):
                bubble.set_final_summary(partial)
            elif hasattr(bubble, "_set_summary_text"):
                bubble._set_summary_text(partial)
                if hasattr(bubble, "_update_bubble_geometry"):
                    bubble._update_bubble_geometry()
            if hasattr(self, "_scroll_to_bottom") and getattr(self, "_is_at_bottom", True):
                self._scroll_to_bottom()
        except Exception as exc:
            logger.debug(f"[DSH-Controller] Ошибка шага стриминга: {exc}")

    @staticmethod
    def _dsh_extract_think_tags(text: str) -> tuple[str, str]:
        if not text:
            return "", ""
        if not re.search(r"<(?:/?(?:think|thought|reasoning|analyze)|\|channel>)|<channel\|>", text, re.IGNORECASE):
            return "", text
        thoughts: List[str] = []

        def _collect(m):
            inner = (m.group(2) or "").strip()
            if inner:
                thoughts.append(inner)
            return ""

        clean = re.sub(r"<(think|thought|reasoning|analyze)>([\s\S]*?)(?:</\1>|$)", _collect, text, flags=re.IGNORECASE)
        clean = re.sub(r"^([\s\S]*?)</(?:think|thought|reasoning|analyze)>", lambda m: (thoughts.append(m.group(1).strip()) or "") if (m.group(1) or "").strip() else "", clean, flags=re.IGNORECASE)
        clean = re.sub(r"<\|channel>(?:thought|analysis)([\s\S]*?)(?:<channel\|>|<\|channel>(?:response|final)|$)", lambda m: (thoughts.append(m.group(1).strip()) or "") if (m.group(1) or "").strip() else "", clean, flags=re.IGNORECASE)
        clean = re.sub(r"</?(?:think|thought|reasoning|analyze)>|<\|channel>(?:thought|analysis|response|final)|<channel\|>", "", clean, flags=re.IGNORECASE)
        return "\n\n".join(t for t in thoughts if t), clean

    def _dsh_route_message_text(self, text: str, is_stream: bool = False, is_tool_step: bool = False) -> None:
        if not text:
            return
        if is_tool_step:
            thought_part, clean_part = self._dsh_extract_think_tags(text)
            if thought_part.strip():
                self._dsh_append_reasoning(thought_part)
            if clean_part.strip():
                self._dsh_append_reasoning(clean_part)
            return
        if not is_stream:
            thought_part, clean_part = self._dsh_extract_think_tags(text)
            if thought_part.strip():
                self._dsh_append_reasoning(thought_part)
            if clean_part.strip():
                self._dsh_append_text(clean_part, is_stream=False)
            return
        self._dsh_append_text(text, is_stream=True)

    def _dsh_promote_pending_text_to_thought(self) -> None:
        timer = getattr(self, "_dsh_stream_timer", None)
        if timer is not None:
            try:
                if timer.isActive():
                    timer.stop()
            except Exception:
                pass
        parser = getattr(self, "_dsh_thought_parser", None)
        leftover_thought = ""
        leftover_normal = ""
        if parser is not None and getattr(parser, "buffer", ""):
            if parser.state.name == "IN_THINK":
                leftover_thought = parser.buffer
            else:
                leftover_normal = parser.buffer
            parser.buffer = ""
        pending = (getattr(self, "_dsh_stream_target_text", "") or getattr(self, "_dsh_final_text", "") or "") + leftover_normal
        pending_clean = pending.strip()
        self._dsh_stream_target_text = ""
        self._dsh_final_text = ""
        self._dsh_stream_rendered_len = 0
        self._dsh_thought_parser = ThoughtStreamParser()

        bubble = getattr(self, "_dsh_bubble", None)
        if bubble is not None and (pending_clean or getattr(bubble, "raw_text", "")):
            try:
                bubble.raw_text = ""
                bubble.original_text = ""
                if hasattr(bubble, "_set_summary_text"):
                    bubble._set_summary_text("")
                if hasattr(bubble, "_update_bubble_geometry"):
                    bubble._update_bubble_geometry()
            except Exception:
                pass

        if leftover_thought.strip():
            self._dsh_append_reasoning(leftover_thought.strip())
        if pending_clean:
            self._dsh_append_reasoning(pending_clean)

    def _dsh_append_text(self, text: str, is_stream: bool = False) -> None:
        if is_stream:
            if not text:
                return
            prev = getattr(self, "_dsh_stream_target_text", "") or ""
            parser = getattr(self, "_dsh_thought_parser", None)
            if parser is not None and (
                getattr(parser, "buffer", "")
                or getattr(parser.state, "name", "") == "IN_THINK"
                or "<" in text
            ):
                feed_input = text[len(prev):] if (prev and text.startswith(prev)) else text
                if prev and text == prev:
                    return
                events = parser.feed(feed_input)
                normal_parts: List[str] = []
                for ev_type, ev_val in events:
                    if ev_type == "thought_chunk" and ev_val:
                        self._dsh_append_reasoning(ev_val, is_delta=True)
                    elif ev_type == "end_think":
                        self._dsh_finalize_thought()
                    elif ev_type == "normal_chunk" and ev_val:
                        normal_parts.append(ev_val)
                if not normal_parts:
                    return
                text = "".join(normal_parts)

            if not prev:
                merged_target = text
            elif text.startswith(prev):
                merged_target = text
            elif prev.endswith(text):
                merged_target = prev
            else:
                merged_target = prev + text
        else:
            if not text or not text.strip():
                return
            clean_block = text.strip()
            prev = (getattr(self, "_dsh_stream_target_text", "") or "").strip()
            if not prev:
                merged_target = clean_block
            elif clean_block.startswith(prev):
                merged_target = clean_block
            elif prev.endswith(clean_block):
                merged_target = prev
            else:
                merged_target = f"{prev}\n{clean_block}"
        self._dsh_stream_target_text = merged_target
        self._dsh_final_text = merged_target
        if self._dsh_stream_rendered_len > len(merged_target):
            self._dsh_stream_rendered_len = 0
        self._dsh_ensure_bubble()
        timer = self._dsh_ensure_stream_timer()
        if not timer.isActive():
            timer.start()
        self._dsh_flush_stream_step(force=False)

    def _dsh_finalize_thought(self) -> None:
        bubble = getattr(self, "_dsh_bubble", None)
        if bubble is None:
            return
        try:
            bubble.finalize_thought(0.0, 0, phase="worker")
        except Exception:
            pass

    def _dsh_tool_workspace_dir(self) -> Optional[Path]:
        try:
            from services.engineer_workspace import EngineerWorkspace

            return Path(EngineerWorkspace.get_workspace_dir(create=False))
        except Exception:
            return None

    def _dsh_finalize_pending_steps(self, final_status: str) -> None:
        """Перевести незавершённые шаги в финальный статус, не теряя их данные."""
        status = "cancelled" if final_status == "cancelled" else "error"
        for recorded in self._dsh_recorded_steps.values():
            current = str(recorded.get("status") or "").strip().lower()
            if current in ("", "running", "progress", "active"):
                recorded["status"] = status
        for event in self._dsh_normalized_steps.values():
            if event.status == "running":
                event.status = status
                if status == "error":
                    event.is_error = True
        for step in self._dsh_tool_steps.values():
            current = str(getattr(step, "status", "running")).strip().lower()
            if current in ("", "running", "progress", "active"):
                try:
                    step.set_status(status)
                except Exception:
                    pass

    def _dsh_resolve_step_paths(self, raw_paths: List[str]) -> List[Path]:
        workspace = self._dsh_tool_workspace_dir()
        resolved: List[Path] = []
        for raw in raw_paths or []:
            if not isinstance(raw, str) or not raw.strip():
                continue
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute() and workspace is not None:
                candidate = workspace / candidate
            try:
                candidate = candidate.resolve()
            except Exception:
                pass
            resolved.append(candidate)
        return resolved

    @staticmethod
    def _dsh_view_paths(
        tool_name: str,
        file_path: Optional[Path],
        affected_paths: List[Path],
    ) -> List[str]:
        presentation = get_tool_presentation(tool_name)
        semantic_kind = (
            presentation.semantic_kind
            if presentation is not None
            else SEMANTIC_GENERIC
        )
        if semantic_kind in (SEMANTIC_PATCH, SEMANTIC_PRESENT):
            return [str(path) for path in affected_paths]
        if semantic_kind in (SEMANTIC_FILE, SEMANTIC_IMAGE):
            return [str(file_path)] if file_path is not None else []
        if semantic_kind in (SEMANTIC_SEARCH, SEMANTIC_SHELL):
            return []
        if file_path is not None:
            return [str(file_path)]
        return []

    def _dsh_step_view(
        self,
        normalized: NormalizedToolEvent,
        *,
        status: Optional[str] = None,
        paths: Optional[List[str]] = None,
        result_meta: Optional[Dict[str, Any]] = None,
    ) -> ToolStepView:
        file_path = Path(normalized.file_path) if normalized.file_path else None
        raw_affected = list(normalized.affected_paths or [])
        if not raw_affected:
            recorded = self._dsh_recorded_steps.get(normalized.call_id) or {}
            recorded_paths = recorded.get("deliverable_paths") or recorded.get("affected_paths")
            if isinstance(recorded_paths, list):
                raw_affected = list(recorded_paths)
        affected_paths = self._dsh_resolve_step_paths(raw_affected)
        if file_path is None and len(affected_paths) == 1:
            file_path = affected_paths[0]
        view_paths = (
            list(paths)
            if paths is not None
            else self._dsh_view_paths(normalized.tool_name, file_path, affected_paths)
        )
        meta = dict(result_meta or {})
        if normalized.line_number and "offset" not in meta:
            meta["offset"] = normalized.line_number
        return resolve_tool_view(
            normalized.tool_name,
            normalized.arguments,
            view_paths,
            status if status is not None else normalized.status,
            normalized.raw_arguments,
            normalized.is_test_run,
            result_meta=meta or None,
        )

    def _dsh_update_step_view(
        self,
        bubble: Any,
        step_key: str,
        view: ToolStepView,
    ) -> None:
        update = getattr(bubble, "update_step", None)
        if callable(update):
            try:
                update(step_key, view)
            except Exception as exc:
                logger.debug(f"[DSH-Controller] Не удалось обновить шаг: {exc}")
            return
        add_step = getattr(bubble, "add_step", None)
        if callable(add_step):
            try:
                add_step(view, step_key=step_key)
            except Exception as exc:
                logger.debug(f"[DSH-Controller] Не удалось добавить обновлённый шаг: {exc}")

    @staticmethod
    def _dsh_callable_accepts_keyword(func: Any, name: str) -> bool:
        try:
            parameters = inspect.signature(func).parameters
        except (TypeError, ValueError):
            return False
        return name in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )

    def _dsh_add_console_spoiler(
        self,
        bubble: Any,
        *,
        title: str,
        output: str,
        is_error: bool,
        return_code: int,
        step_key: Optional[str] = None,
    ) -> Any:
        add_console = getattr(bubble, "add_console_spoiler", None)
        if not callable(add_console):
            return None
        kwargs = {
            "title": title,
            "output": output,
            "is_error": is_error,
            "return_code": return_code,
        }
        if step_key and self._dsh_callable_accepts_keyword(add_console, "step_key"):
            kwargs["step_key"] = step_key
        return add_console(**kwargs)

    @staticmethod
    def _dsh_format_diffs(
        diffs: List[Dict[str, Any]],
        *,
        max_files: Optional[int] = DSH_DIFF_MAX_FILES,
        max_lines: Optional[int] = DSH_DIFF_MAX_LINES,
        max_chars: Optional[int] = DSH_DIFF_MAX_CHARS,
    ) -> str:
        valid_items = [item for item in (diffs or []) if isinstance(item, dict)]
        total_files = len(valid_items)
        blocks: List[str] = []
        shown_files = 0
        shown_lines = 0
        shown_chars = 0
        truncated = False

        for item in valid_items:
            if max_files is not None and shown_files >= max_files:
                truncated = True
                break
            path = str(item.get("path") or "").strip()
            old_text = item.get("oldText")
            new_text = item.get("newText")
            old_lines = ("" if old_text is None else str(old_text)).splitlines()
            new_lines = ("" if new_text is None else str(new_text)).splitlines()
            diff_lines = difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=path or "before",
                tofile=path or "after",
                lineterm="",
                n=3,
            )
            file_lines: List[str] = []
            had_diff_line = False
            for line in diff_lines:
                had_diff_line = True
                if max_lines is not None and shown_lines >= max_lines:
                    truncated = True
                    break
                addition = len(line) + (1 if file_lines else 0)
                if max_chars is not None and shown_chars + addition > max_chars:
                    remaining = max_chars - shown_chars
                    if remaining > 1:
                        file_lines.append(line[: max(0, remaining - 1)] + "…")
                    truncated = True
                    break
                file_lines.append(line)
                shown_lines += 1
                shown_chars += addition
            if not had_diff_line:
                file_lines = [f"--- {path or 'before'}", "Изменения отсутствуют"]
                shown_lines += len(file_lines)
                shown_chars += sum(len(line) + 1 for line in file_lines)
            if file_lines:
                blocks.append("\n".join(file_lines))
                shown_files += 1
            if truncated:
                break

        result = "\n\n".join(blocks)
        if truncated:
            note = (
                f"… Diff усечён: показано {shown_files} из {total_files} файлов, "
                f"лимит {max_lines} строк / {max_chars} символов; "
                "полный diff сохранён в данных шага."
            )
            result = f"{result}\n\n{note}" if result else note
        return result

    @staticmethod
    def _dsh_short_path_names(paths: List[str], limit: int = 3) -> str:
        names = [Path(str(path)).name for path in paths if str(path).strip()]
        if len(names) > limit:
            return ", ".join(names[:limit]) + "…"
        return ", ".join(names)

    def _dsh_diff_title(self, normalized: NormalizedToolEvent) -> str:
        paths = normalized.affected_paths or [
            item.get("path", "")
            for item in normalized.diffs
            if isinstance(item, dict)
        ]
        summary = self._dsh_short_path_names(paths)
        if normalized.stopped:
            return "Diff (частично)" + (f": {summary}" if summary else "")
        if len(paths) == 1 and summary:
            return f"Diff: {summary}"
        if paths:
            return f"Diff: {len(paths)} файлов"
        return "Diff"

    @staticmethod
    def _dsh_truncate_storage_text(
        text: str,
        max_lines: int,
        max_chars: int,
    ) -> tuple[str, int, int, int, int, bool]:
        source = str(text or "")
        lines = source.splitlines()
        if len(lines) <= max_lines and len(source) <= max_chars:
            return source, len(lines), len(source), len(lines), len(source), False

        preview_lines: List[str] = []
        used_chars = 0
        for line in lines[:max_lines]:
            addition = len(line) + (1 if preview_lines else 0)
            if used_chars + addition > max_chars:
                remaining = max_chars - used_chars
                if remaining > 1:
                    preview_lines.append(line[: max(0, remaining - 1)] + "…")
                break
            preview_lines.append(line)
            used_chars += addition

        preview = "\n".join(preview_lines)
        if not preview and source and max_chars > 0:
            preview = source[: max(0, max_chars - 1)] + "…"
        return preview, len(lines), len(source), len(preview_lines), len(preview), True

    def _dsh_persist_console_output(self, text: str) -> str:
        preview, total_lines, total_chars, shown_lines, shown_chars, truncated = (
            self._dsh_truncate_storage_text(
                text,
                DSH_PERSIST_MAX_CONSOLE_LINES,
                DSH_PERSIST_MAX_CONSOLE_CHARS,
            )
        )
        if truncated:
            preview += (
                "\n\n… Консольный вывод усечён для сохранения: "
                f"показано {shown_lines} из {total_lines} строк "
                f"({shown_chars} из {total_chars} символов)."
            )
        return preview

    def _dsh_compact_diff_items(
        self,
        diffs: List[Dict[str, Any]],
    ) -> tuple[List[Dict[str, Any]], bool, str]:
        valid_items = [item for item in (diffs or []) if isinstance(item, dict)]
        truncated = len(valid_items) > DSH_PERSIST_MAX_DIFF_FILES
        kept: List[Dict[str, Any]] = []
        for item in valid_items[:DSH_PERSIST_MAX_DIFF_FILES]:
            entry: Dict[str, Any] = {"path": str(item.get("path") or "")}
            for key in ("oldText", "newText"):
                value = item.get(key)
                if value is None:
                    entry[key] = None
                    continue
                preview, _, _, _, _, cut = self._dsh_truncate_storage_text(
                    str(value),
                    DSH_PERSIST_MAX_DIFF_ENTRY_LINES,
                    DSH_PERSIST_MAX_DIFF_ENTRY_CHARS,
                )
                entry[key] = preview
                if cut:
                    truncated = True
            kept.append(entry)
        note = ""
        if truncated:
            note = (
                "… Diff-данные усечены для сохранения: "
                f"сохранено {len(kept)} из {len(valid_items)} файлов."
            )
        return kept, truncated, note

    @staticmethod
    def _dsh_step_storage_fields(
        normalized: NormalizedToolEvent,
        view: Optional[ToolStepView] = None,
    ) -> Dict[str, Any]:
        fields: Dict[str, Any] = {
            "call_id": normalized.call_id,
            "tool_name": normalized.tool_name,
            "status": view.status if view is not None else normalized.status,
            "is_test_run": bool(normalized.is_test_run),
            "is_error": bool(normalized.is_error),
            "error_code": normalized.error_code,
            "exit_code": normalized.exit_code,
            "signal": normalized.signal,
            "duration_ms": normalized.duration_ms,
            "stopped": bool(normalized.stopped),
            "file_path": normalized.file_path,
            "affected_paths": list(normalized.affected_paths or []),
            "line_number": normalized.line_number,
            "schema_version": DSH_MESSAGE_SCHEMA_VERSION,
        }
        if view is not None:
            fields.update({
                "title": view.title,
                "detail": view.detail,
                "detail_full": view.detail_full,
                "action_text": view.label,
            })
        return fields

    def _dsh_build_diff_block_spec(
        self,
        normalized: NormalizedToolEvent,
    ) -> Optional[Dict[str, Any]]:
        if not normalized.diffs:
            return None
        output = self._dsh_format_diffs(normalized.diffs)
        if not output:
            return None
        return {
            "title": self._dsh_diff_title(normalized),
            "output": output,
            "is_error": bool(normalized.stopped),
            "return_code": 1 if normalized.stopped else 0,
        }

    def _dsh_build_console_block_spec(
        self,
        normalized: NormalizedToolEvent,
        view: Optional[ToolStepView] = None,
    ) -> Optional[Dict[str, Any]]:
        presentation = get_tool_presentation(normalized.tool_name)
        semantic_kind = (
            presentation.semantic_kind
            if presentation is not None
            else SEMANTIC_GENERIC
        )
        if not normalized.output_text:
            return None
        if not (normalized.is_error or semantic_kind == SEMANTIC_SHELL):
            return None
        if (
            normalized.stopped
            and normalized.diffs
            and semantic_kind == SEMANTIC_PATCH
        ):
            return None

        return_code = (
            normalized.exit_code
            if normalized.exit_code is not None
            else (1 if normalized.is_error else 0)
        )
        title = ("Ошибка: " if normalized.is_error else "") + (
            view.title if view is not None else "Инструмент"
        )
        if normalized.stopped and semantic_kind == SEMANTIC_PATCH:
            names = self._dsh_short_path_names(normalized.affected_paths)
            if names:
                title += f" ({names})"
        return {
            "title": title,
            "output": normalized.output_text,
            "is_error": bool(normalized.is_error),
            "return_code": return_code,
        }

    def _dsh_update_recorded_step_blocks(
        self,
        normalized: NormalizedToolEvent,
        diff_spec: Optional[Dict[str, Any]],
        console_spec: Optional[Dict[str, Any]],
        view: Optional[ToolStepView] = None,
    ) -> None:
        recorded = self._dsh_recorded_steps.get(normalized.call_id)
        if recorded is None:
            return
        recorded["status"] = view.status if view is not None else normalized.status
        storage_fields = self._dsh_step_storage_fields(normalized, view)
        if not storage_fields.get("file_path"):
            existing_file_path = recorded.get("file_path")
            if isinstance(existing_file_path, (str, Path)) and str(existing_file_path).strip():
                storage_fields["file_path"] = str(existing_file_path)
        if not storage_fields.get("affected_paths"):
            deliverable_paths = recorded.get("deliverable_paths")
            existing_paths = recorded.get("affected_paths")
            if isinstance(deliverable_paths, list) and deliverable_paths:
                storage_fields["affected_paths"] = list(deliverable_paths)
            elif isinstance(existing_paths, list) and existing_paths:
                storage_fields["affected_paths"] = list(existing_paths)
        recorded.update(storage_fields)
        for key in (
            "console_title",
            "console_output",
            "console_is_error",
            "console_return_code",
            "diff_title",
            "diff_output",
            "diff_is_error",
            "diffs",
            "diffs_truncated",
            "diffs_note",
        ):
            recorded.pop(key, None)
        if diff_spec is not None:
            compact_diffs, diffs_truncated, diffs_note = self._dsh_compact_diff_items(
                normalized.diffs
            )
            recorded.update({
                "diffs": compact_diffs,
                "diffs_truncated": diffs_truncated,
                "diffs_note": diffs_note,
                "diff_title": diff_spec["title"],
                "diff_output": diff_spec["output"],
                "diff_is_error": bool(diff_spec["is_error"]),
            })
        if console_spec is not None:
            recorded.update({
                "console_title": console_spec["title"],
                "console_output": self._dsh_persist_console_output(console_spec["output"]),
                "console_is_error": bool(console_spec["is_error"]),
                "console_return_code": int(console_spec["return_code"]),
            })

    @staticmethod
    def _dsh_extract_deliverable_files(data: Dict[str, Any]) -> List[Dict[str, str]]:
        raw_files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(raw_files, list):
            return []
        files: List[Dict[str, str]] = []
        seen = set()
        for item in raw_files:
            if len(files) >= DSH_DELIVERABLE_MAX_FILES:
                break
            if isinstance(item, dict):
                raw_path = item.get("path") or item.get("file_path")
                raw_description = item.get("description") or ""
            elif isinstance(item, (str, Path)):
                raw_path = item
                raw_description = ""
            else:
                continue
            if not isinstance(raw_path, (str, Path)):
                continue
            path_text = str(raw_path).strip()
            if not path_text or path_text in seen:
                continue
            seen.add(path_text)
            files.append({
                "path": path_text,
                "description": (
                    str(raw_description).strip()
                    if isinstance(raw_description, str)
                    else ""
                ),
            })
        return files

    @staticmethod
    def _dsh_compact_deliverable_label(paths: List[Any]) -> str:
        names: List[str] = []
        for raw_path in paths or []:
            name = Path(str(raw_path)).name.strip()
            if not name:
                name = str(raw_path).strip()
            if name and name not in names:
                names.append(name)
        if not names:
            return ""
        label = ", ".join(names[:3])
        if len(names) > 3:
            label += f" +{len(names) - 3}"
        if len(label) > DSH_DELIVERABLE_LABEL_MAX_CHARS:
            label = label[: DSH_DELIVERABLE_LABEL_MAX_CHARS - 1].rstrip() + "…"
        return label

    def _dsh_add_deliverable_block(
        self,
        bubble: Any,
        paths: List[Path],
        *,
        step_key: Optional[str],
        label: str,
        descriptions: List[str],
    ) -> Any:
        add_block = getattr(bubble, "add_deliverable_block", None)
        if callable(add_block):
            try:
                return add_block(
                    [Path(path) for path in paths],
                    step_key=step_key,
                    title="Файлы результата",
                    label=label,
                    descriptions=descriptions,
                )
            except Exception:
                logger.exception(
                    "[DSH-Controller] Не удалось добавить блок файлов результата "
                    "(step_key=%r)",
                    step_key,
                )
                return None

        fallback_output = "\n".join(str(path) for path in paths)
        try:
            return self._dsh_add_console_spoiler(
                bubble,
                title="Файлы результата",
                output=fallback_output,
                is_error=False,
                return_code=0,
                step_key=step_key,
            )
        except Exception:
            logger.exception(
                "[DSH-Controller] Не удалось добавить fallback-блок файлов результата "
                "(step_key=%r)",
                step_key,
            )
            return None

    def _dsh_handle_deliverables_presented(
        self,
        event: Dict[str, Any],
        session_id: Optional[str] = None,
    ) -> None:
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        raw_call_id = data.get("callId")
        if raw_call_id is None:
            raw_call_id = data.get("call_id")
        call_id = str(raw_call_id).strip() if raw_call_id is not None else ""

        extracted = self._dsh_extract_deliverable_files(data)
        if not extracted:
            return
        resolved_files: List[Dict[str, Any]] = []
        for item in extracted:
            resolved = self._dsh_resolve_step_paths([item["path"]])
            if not resolved:
                continue
            resolved_files.append({
                "path": resolved[0],
                "description": item.get("description", ""),
            })
        if not resolved_files:
            return

        paths = [item["path"] for item in resolved_files]
        descriptions = [item["description"] for item in resolved_files]
        path_strings = [str(path) for path in paths]
        label = self._dsh_compact_deliverable_label(path_strings)
        recorded = self._dsh_recorded_steps.get(call_id) if call_id else None

        if recorded is not None:
            recorded["file_path"] = path_strings[0] if len(path_strings) == 1 else None
            existing_affected = recorded.get("affected_paths")
            if not isinstance(existing_affected, list):
                existing_affected = []
            merged_affected = list(dict.fromkeys([
                *path_strings,
                *[str(path) for path in existing_affected if isinstance(path, (str, Path))],
            ]))
            recorded["affected_paths"] = merged_affected
            recorded["deliverable_paths"] = list(path_strings)
            recorded["deliverable_label"] = label
            if not recorded.get("tool_name"):
                recorded["tool_name"] = "present"
        else:
            existing_result_files = list(getattr(self, "_dsh_result_files", []) or [])
            merged_result_files = list(dict.fromkeys([
                *existing_result_files,
                *path_strings,
            ]))[:DSH_DELIVERABLE_MAX_FILES]
            self._dsh_result_files = merged_result_files
            self._dsh_result_files_label = (
                self._dsh_compact_deliverable_label(merged_result_files) or label
            )

        bubble = self._dsh_ensure_bubble()
        if bubble is None:
            return
        if recorded is not None:
            normalized = self._dsh_normalized_steps.get(call_id)
            if normalized is not None:
                view = self._dsh_step_view(
                    normalized,
                    paths=path_strings,
                    status="completed",
                )
            else:
                view = resolve_tool_view(
                    str(recorded.get("tool_name") or "present"),
                    {"files": [{"path": path} for path in path_strings]},
                    path_strings,
                    "completed",
                    "",
                    bool(recorded.get("is_test_run")),
                )
            recorded.update({
                "tool_name": view.tool_name or "present",
                "title": view.title,
                "detail": view.detail,
                "detail_full": view.detail_full,
                "action_text": view.label,
                "status": view.status,
                "is_test_run": bool(view.is_test_run),
            })
            self._dsh_update_step_view(bubble, call_id, view)
            self._dsh_add_deliverable_block(
                bubble,
                paths,
                step_key=call_id,
                label=label,
                descriptions=descriptions,
            )
        else:
            self._dsh_add_deliverable_block(
                bubble,
                paths,
                step_key=None,
                label=self._dsh_result_files_label or label,
                descriptions=descriptions,
            )

    def _dsh_handle_tool_call(self, event: Dict[str, Any], session_id: Optional[str] = None) -> None:
        self._dsh_promote_pending_text_to_thought()
        normalizer = getattr(self, "_dsh_tool_event_normalizer", None)
        if normalizer is None:
            return
        normalized = normalizer.normalize_tool_call(
            event,
            session_id=session_id,
            workspace_dir=self._dsh_tool_workspace_dir(),
        )
        self._dsh_normalized_steps[normalized.call_id] = normalized
        bubble = self._dsh_ensure_bubble()
        if bubble is None:
            return
        try:
            view = self._dsh_step_view(normalized)
            recorded_step = {
                "step_key": normalized.call_id,
            }
            recorded_step.update(self._dsh_step_storage_fields(normalized, view))
            self._dsh_recorded_steps[normalized.call_id] = recorded_step
            file_path = Path(normalized.file_path) if normalized.file_path else None
            step = bubble.add_step(
                view,
                on_run=getattr(self, "_execute_workspace_script", None) if file_path else None,
                step_key=normalized.call_id,
            )
            if step is not None:
                self._dsh_tool_steps[normalized.call_id] = step
        except Exception as exc:
            logger.debug(f"[DSH-Controller] Не удалось добавить tool-step: {exc}")

    def _dsh_handle_tool_result(self, event: Dict[str, Any], session_id: Optional[str] = None) -> None:
        normalizer = getattr(self, "_dsh_tool_event_normalizer", None)
        if normalizer is None:
            return
        normalized = normalizer.normalize_tool_result(
            event,
            session_id=session_id,
            workspace_dir=self._dsh_tool_workspace_dir(),
        )
        self._dsh_normalized_steps[normalized.call_id] = normalized

        view = self._dsh_step_view(normalized)
        diff_spec = self._dsh_build_diff_block_spec(normalized)
        console_spec = self._dsh_build_console_block_spec(normalized, view)
        self._dsh_update_recorded_step_blocks(
            normalized,
            diff_spec,
            console_spec,
            view,
        )

        bubble = getattr(self, "_dsh_bubble", None)
        if bubble is not None:
            self._dsh_update_step_view(bubble, normalized.call_id, view)

        if diff_spec is None and console_spec is None:
            return
        bubble = self._dsh_ensure_bubble()
        if bubble is None:
            return

        if diff_spec is not None:
            try:
                self._dsh_add_console_spoiler(
                    bubble,
                    title=diff_spec["title"],
                    output=diff_spec["output"],
                    is_error=diff_spec["is_error"],
                    return_code=diff_spec["return_code"],
                    step_key=normalized.call_id,
                )
            except Exception:
                logger.exception(
                    "[DSH-Controller] Не удалось добавить diff-блок для call_id=%r (step_key=%r)",
                    normalized.call_id,
                    normalized.call_id,
                )

        if console_spec is not None:
            try:
                self._dsh_add_console_spoiler(
                    bubble,
                    title=console_spec["title"],
                    output=console_spec["output"],
                    is_error=console_spec["is_error"],
                    return_code=console_spec["return_code"],
                    step_key=normalized.call_id,
                )
            except Exception:
                logger.exception(
                    "[DSH-Controller] Не удалось добавить консольный блок для call_id=%r (step_key=%r)",
                    normalized.call_id,
                    normalized.call_id,
                )

    def _dsh_build_fallback_summary(
        self,
        reason_kind: str,
        stop_reason: str,
        usage: Dict[str, Any],
    ) -> str:
        if reason_kind == "max-tokens" or stop_reason == "length":
            out_tok = usage.get("outputTokens") or usage.get("completion_tokens") or usage.get("output_tokens")
            tok_hint = f" ({out_tok} токенов)" if out_tok else ""
            header = (
                f"Генерация прервана по лимиту выходных токенов (`max-tokens`{tok_hint}) "
                f"до формирования итогового ответа."
            )
        elif self._dsh_recorded_steps or (getattr(self, "_dsh_reasoning_text", "") or "").strip():
            header = "Модель завершила ход без отдельного текстового резюме."
        else:
            header = "Выполнение завершено без текстового ответа."

        return self._dsh_format_steps_summary(
            list(self._dsh_recorded_steps.values()),
            header,
        )

    @staticmethod
    def _dsh_format_steps_summary(steps: List[Dict[str, Any]], header: str) -> str:
        if not steps:
            return header
        lines = [header, "", "Шаги выполнения:"]
        for st in steps:
            if not isinstance(st, dict):
                continue
            st_status = normalize_tool_status(st.get("status") or "completed")
            title = str(st.get("title") or "").strip()
            detail = str(st.get("detail") or "").strip()
            if not title:
                legacy = resolve_legacy_step_view(
                    st.get("action_text") or "",
                    tool_name=st.get("tool_name") or "",
                    paths=st.get("affected_paths") or [],
                    status=st_status,
                    line_number=st.get("line_number"),
                    is_test_run=bool(st.get("is_test_run")),
                )
                title = legacy.title
                detail = legacy.detail
            if not title:
                title = "Шаг"
            line = f"- {title}"
            if detail:
                line += f": {detail}"
            if st_status != "completed":
                line += f" — {get_status_label(st_status)}"
            lines.append(line)
        return "\n".join(lines)

    @staticmethod
    def _dsh_extract_error_text(reason: Dict[str, Any]) -> str:
        if not isinstance(reason, dict):
            return ""
        raw_error = reason.get("error")
        if isinstance(raw_error, dict):
            return str(raw_error.get("message") or raw_error.get("code") or "").strip()
        if raw_error:
            return str(raw_error).strip()
        return ""

    def _dsh_current_thought_payload(self) -> Dict[str, Any]:
        reasoning_text = (getattr(self, "_dsh_reasoning_text", "") or "").strip()
        if not reasoning_text:
            return {}
        return {
            "content": reasoning_text,
            "duration": 0.0,
            "token_count": 0,
            "phase": "worker",
        }

    def _dsh_persist_current_turn(
        self,
        content: str,
        *,
        is_error: bool = False,
        error: str = "",
        thought: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Сохранить текущий ход (включая ошибки/отмену) через штатный _sync_turn."""
        if getattr(self, "_dsh_persisted_turn", False):
            return False
        try:
            sync_kwargs: Dict[str, Any] = {
                "role": "assistant",
                "content": content,
                "replace_last": True,
                "knowledge_sources": [],
                "thought": thought if thought is not None else self._dsh_current_thought_payload(),
                "mode": "assistant",
                "steps": [
                    dict(step)
                    for step in self._dsh_recorded_steps.values()
                    if isinstance(step, dict)
                ],
            }
            result_file_paths = list(getattr(self, "_dsh_result_files", []) or [])[
                :DSH_DELIVERABLE_MAX_FILES
            ]
            result_files_label = (
                str(getattr(self, "_dsh_result_files_label", "") or "")[
                    :DSH_DELIVERABLE_LABEL_MAX_CHARS
                ]
                or self._dsh_compact_deliverable_label(result_file_paths)
            )
            for key, value in (
                ("is_error", bool(is_error)),
                ("error", str(error or "")),
                ("schema_version", DSH_MESSAGE_SCHEMA_VERSION),
                ("deliverable_paths", result_file_paths),
                ("deliverable_label", result_files_label),
            ):
                if self._dsh_callable_accepts_keyword(self._sync_turn, key):
                    sync_kwargs[key] = value
            self._sync_turn(**sync_kwargs)
            self._dsh_persisted_turn = True
            return True
        except Exception as exc:
            logger.error(
                f"[DSH-Controller] Ошибка сохранения ответа (is_error={is_error}): {exc}",
                exc_info=True,
            )
            return False

    def _dsh_failure_content(
        self,
        reason_kind: str,
        stop_reason: str = "",
        error_text: str = "",
    ) -> str:
        cancelled = (
            reason_kind in ("cancelled", "aborted")
            or bool(getattr(self, "_dsh_cancel_requested", False))
        )
        if cancelled:
            header = "Выполнение остановлено пользователем."
        elif error_text:
            header = f"DSH: {error_text}"
        else:
            header = (
                "DSH: ошибка выполнения "
                f"({stop_reason or reason_kind or 'error'})."
            )
        summary = self._dsh_format_steps_summary(
            list(self._dsh_recorded_steps.values()),
            header,
        )
        partial = (
            getattr(self, "_dsh_final_text", "")
            or getattr(self, "_dsh_stream_target_text", "")
            or ""
        ).strip()
        if partial and partial not in summary:
            return f"{partial}\n\n{summary}"
        return summary

    def _dsh_apply_bubble_summary(self, bubble: Any, text: str) -> None:
        if bubble is None:
            return
        try:
            bubble.raw_text = text
            bubble.original_text = text
            if hasattr(bubble, "set_final_summary"):
                bubble.set_final_summary(text)
            elif hasattr(bubble, "_set_summary_text"):
                bubble._set_summary_text(text)
                if hasattr(bubble, "_update_bubble_geometry"):
                    bubble._update_bubble_geometry()
        except Exception as exc:
            logger.debug(f"[DSH-Controller] Не удалось обновить итог карточки: {exc}")

    def _dsh_mark_bubble_failed(
        self,
        bubble: Any,
        status_message: str,
        summary_text: str,
    ) -> None:
        if bubble is None:
            return
        try:
            if hasattr(bubble, "mark_failed"):
                bubble.mark_failed(status_message)
        except Exception:
            logger.debug("[DSH-Controller] Не удалось пометить карточку как failed.")
        if summary_text:
            self._dsh_apply_bubble_summary(bubble, summary_text)

    def _dsh_handle_turn_end(self, data: Dict[str, Any]) -> None:
        self._dsh_abort_live_attempt(rollback=True)
        owner = self._dsh_owner_session_id()
        if owner:
            self._dsh_set_todo_activity(owner, False)
        self._dsh_finalize_thought()
        reason = data.get("reason") if isinstance(data.get("reason"), dict) else {}
        reason_kind = str(reason.get("kind") or data.get("stopReason") or "completed")
        stop_reason = str(data.get("stopReason") or reason.get("stopReason") or "")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        stats = dict(getattr(self, "_dsh_turn_stats", {}) or {})
        bubble = getattr(self, "_dsh_bubble", None)
        if reason_kind in ("error", "aborted"):
            self._dsh_turn_failed = True
            self._dsh_finalize_pending_steps(
                "cancelled"
                if reason_kind == "aborted" or getattr(self, "_dsh_cancel_requested", False)
                else "error"
            )
            error_text = self._dsh_extract_error_text(reason)
            failure_text = self._dsh_failure_content(reason_kind, stop_reason, error_text)
            self._dsh_final_text = failure_text
            self._dsh_stream_target_text = failure_text
            self._dsh_stream_rendered_len = len(failure_text)
            self._dsh_persist_current_turn(
                failure_text,
                is_error=True,
                error=error_text or reason_kind,
            )
            logger.info(
                f"[DSH-Controller] turn/end failed reason={reason_kind} stopReason={stop_reason or '-'} "
                f"usage={usage} blocks={stats} steps={len(self._dsh_recorded_steps)}"
            )
            self._dsh_mark_bubble_failed(bubble, f"DSH: {reason_kind}", failure_text)
            self._dsh_stop_stream_timer()
            return
        parser = getattr(self, "_dsh_thought_parser", None)
        if parser is not None and getattr(parser, "buffer", ""):
            leftover = parser.buffer
            parser.buffer = ""
            if getattr(parser.state, "name", "") == "IN_THINK":
                self._dsh_append_reasoning(leftover, is_delta=True)
            else:
                self._dsh_stream_target_text = (getattr(self, "_dsh_stream_target_text", "") or "") + leftover
                self._dsh_final_text = self._dsh_stream_target_text
        if hasattr(self, "_dsh_flush_stream_step"):
            self._dsh_flush_stream_step(force=True)
        self._dsh_stop_stream_timer()

        final_text = (self._dsh_final_text or "").strip()
        used_fallback = False
        if not final_text:
            used_fallback = True
            final_text = self._dsh_build_fallback_summary(reason_kind, stop_reason, usage)
            self._dsh_final_text = final_text
            self._dsh_stream_target_text = final_text
            self._dsh_stream_rendered_len = len(final_text)

        self._dsh_apply_bubble_summary(bubble, final_text)

        logger.info(
            f"[DSH-Controller] turn/end reason={reason_kind} stopReason={stop_reason or '-'} "
            f"usage={usage} blocks={stats} steps={len(self._dsh_recorded_steps)} "
            f"final_len={len(final_text)} fallback={used_fallback}"
        )

        if final_text:
            self._dsh_persist_current_turn(
                final_text,
                is_error=False,
                thought=self._dsh_current_thought_payload(),
            )
        if bubble is not None:
            try:
                bubble.mark_completed()
            except Exception:
                pass

    def _on_dsh_run_finished(self, session_id: str, result: Any) -> None:
        self._ensure_dsh_state()
        if session_id != getattr(self, "_dsh_session_id", None):
            return
        result = result if isinstance(result, dict) else {}
        if self._dsh_run_finish_is_stale(result):
            logger.debug(
                "[DSH-Controller] Игнорирую устаревший finish "
                f"(dsh_session_id={result.get('dsh_session_id')!r}, turn={result.get('turn')!r}, "
                f"active_dsh={getattr(self, '_dsh_active_session_id', None)!r}, "
                f"active_turn={getattr(self, '_dsh_active_turn', None)}, "
                f"closed_turn={getattr(self, '_dsh_closed_turn', None)})"
            )
            return
        cancelled = bool(result.get("cancelled")) or self._dsh_cancel_requested
        error = str(result.get("error") or "").strip()
        owner = self._dsh_owner_session_id() or str(session_id or "")
        if owner:
            self._dsh_set_todo_activity(owner, False)
        owner_is_current = self._dsh_owner_matches_current_session(owner)
        if cancelled or error:
            self._dsh_stop_stream_timer()
            self._dsh_finalize_thought()
        if cancelled or error:
            self._dsh_ignore_events = True
        if not owner_is_current:
            # Финал фонового worker-а: только погасить его анимации и снять
            # занятость, не создавая карточку в уже открытой другой сессии.
            self._dsh_abort_live_attempt(rollback=False)
            self._dsh_worker_thread = None
            self._dsh_busy = False
            self._dsh_cancel_requested = False
            if hasattr(self, "_force_reset_busy_state"):
                self._force_reset_busy_state()
            else:
                self._set_dsh_busy(False)
            return
        self._dsh_abort_live_attempt(rollback=True)
        if cancelled:
            self._dsh_finalize_pending_steps("cancelled")
        elif error:
            self._dsh_finalize_pending_steps("error")
        if cancelled or error:
            if not getattr(self, "_dsh_persisted_turn", False):
                reason_kind = "cancelled" if cancelled else "error"
                failure_text = self._dsh_failure_content(
                    reason_kind,
                    "",
                    "" if cancelled else error,
                )
                self._dsh_final_text = failure_text
                self._dsh_stream_target_text = failure_text
                self._dsh_stream_rendered_len = len(failure_text)
                self._dsh_persist_current_turn(
                    failure_text,
                    is_error=True,
                    error="cancelled" if cancelled else (error or "error"),
                )
            else:
                failure_text = getattr(self, "_dsh_final_text", "") or ""
            bubble = self._dsh_ensure_bubble()
            self._dsh_mark_bubble_failed(
                bubble,
                "Выполнение остановлено пользователем."
                if cancelled
                else f"DSH: {error}",
                failure_text,
            )
        elif not self._dsh_turn_failed:
            bubble = self._dsh_ensure_bubble()
            if bubble is not None:
                try:
                    bubble.mark_completed()
                except Exception:
                    pass
        self._dsh_worker_thread = None
        self._dsh_busy = False
        self._dsh_cancel_requested = False
        if hasattr(self, "_force_reset_busy_state"):
            self._force_reset_busy_state()
        else:
            self._set_dsh_busy(False)

    # ── Cancellation / teardown ──────────────────────────────────────────

    def _cancel_dsh_engineer(self) -> None:
        self._ensure_dsh_state()
        self._dsh_cancel_requested = True
        self._dsh_ignore_events = True
        self._dsh_abort_live_attempt(rollback=True)
        owner = self._dsh_owner_session_id()
        if owner:
            self._dsh_set_todo_activity(owner, False)
        self._dsh_stop_stream_timer()
        self._dsh_finalize_thought()
        self._dsh_close_active_turn()
        self._dsh_finalize_pending_steps("cancelled")
        self._dsh_cancel_pending_host_requests()
        if getattr(self, "_dsh_busy", False) and not getattr(self, "_dsh_persisted_turn", False):
            failure_text = self._dsh_failure_content("cancelled")
            self._dsh_final_text = failure_text
            self._dsh_stream_target_text = failure_text
            self._dsh_stream_rendered_len = len(failure_text)
            self._dsh_persist_current_turn(
                failure_text,
                is_error=True,
                error="cancelled",
            )
        with self._dsh_runtime_lock:
            runtime = self._dsh_runtime
        if runtime is None:
            return

        def _stop_runtime() -> None:
            try:
                runtime.stop()
            except Exception as exc:
                logger.debug(f"[DSH-Controller] Ошибка остановки DSH: {exc}")

        threading.Thread(
            target=_stop_runtime,
            name="DSHCancel",
            daemon=True,
        ).start()

    def _stop_dsh_engineer_runtime(self, *, synchronous: bool = False) -> None:
        self._ensure_dsh_state()
        self._dsh_cancel_requested = True
        self._dsh_ignore_events = True
        self._dsh_abort_live_attempt(rollback=True)
        owner = self._dsh_owner_session_id()
        if owner:
            self._dsh_set_todo_activity(owner, False)
        self._dsh_stop_stream_timer()
        self._dsh_finalize_thought()
        self._dsh_close_active_turn()
        self._dsh_finalize_pending_steps("cancelled")
        self._dsh_cancel_pending_host_requests()
        with self._dsh_runtime_lock:
            runtime = self._dsh_runtime
            self._dsh_runtime = None
        self._dsh_runtime_session_id = None
        if runtime is None:
            return
        if synchronous:
            try:
                runtime.stop()
            except Exception as exc:
                logger.debug(f"[DSH-Controller] Ошибка остановки DSH: {exc}")
        else:
            threading.Thread(
                target=runtime.stop,
                name="DSHTeardown",
                daemon=True,
            ).start()


__all__ = ["DshEngineerControllerMixin"]

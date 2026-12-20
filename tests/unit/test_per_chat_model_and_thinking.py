"""Integration and unit tests for per-chat model/thinking isolation and streaming guards."""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

from config import MASTER_MAX_RESPONSE_TOKENS
from services.roleplay_flow_controller import (
    RoleplayFlowControllerMixin,
    build_roleplay_sampling_params,
)
from services.session_manager import SessionManager
from ui.controllers.assistant_flow_controller import AssistantFlowControllerMixin
from ui.controllers.chat_flow_controller import ChatFlowControllerMixin
from ui.controllers.engineer_controller import EngineerControllerMixin
from ui.controllers.session_controller import SessionControllerMixin
from ui.controllers.task_lifecycle_controller import TaskLifecycleMixin
from ui.common.notification_presenter import LegacyStatusBarAdapter, NotificationPresenter
from utils.config_manager import (
    ConfigManager,
    resolve_session_model,
    resolve_session_thinking_override,
)


def _patch_isolated_sessions(monkeypatch, tmp_path):
    hist_dir = tmp_path / "history"
    hist_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("services.session_manager.HISTORY_DIR", hist_dir)
    monkeypatch.setattr("services.session_manager.OUTPUTS_DIR", tmp_path / "outputs")
    return hist_dir


def test_session_persists_per_chat_model_and_thinking_flags(tmp_path, monkeypatch):
    _patch_isolated_sessions(monkeypatch, tmp_path)

    s1 = SessionManager.create_session(
        mode="assistant",
        title="Chat A",
        model_id="Qwen3-8B-Instruct-Q4_K_M.gguf",
        is_custom_model=True,
        thinking_enabled=True,
    )
    s2 = SessionManager.create_session(
        mode="assistant",
        title="Chat B",
        model_id="Llama-3.1-8B-Instruct-Q4_K_M.gguf",
    )

    assert s1["is_custom_model"] is True
    assert s1["thinking_enabled"] is True
    assert s2["is_custom_model"] is False
    assert s2["thinking_enabled"] is None

    SessionManager.save_session(s1)
    SessionManager.save_session(s2)

    loaded_1 = SessionManager.load_session(s1["id"])
    loaded_2 = SessionManager.load_session(s2["id"])
    assert loaded_1["is_custom_model"] is True
    assert loaded_1["thinking_enabled"] is True
    assert loaded_1["model_id"] == "Qwen3-8B-Instruct-Q4_K_M.gguf"
    assert loaded_2["is_custom_model"] is False
    assert loaded_2["thinking_enabled"] is None

    s1["thinking_enabled"] = False
    SessionManager.save_session(s1)
    reloaded_1 = SessionManager.load_session(s1["id"])
    assert reloaded_1["thinking_enabled"] is False

    sessions = {item["id"]: item for item in SessionManager.list_sessions()}
    assert sessions[s1["id"]]["is_custom_model"] is True
    assert sessions[s1["id"]]["thinking_enabled"] is False
    assert sessions[s2["id"]]["is_custom_model"] is False
    assert sessions[s2["id"]]["thinking_enabled"] is None


def test_resolve_session_model_and_thinking_override():
    cfg = {
        "assistant_model_name": "Qwen3-8B-Instruct-Q4_K_M.gguf",
        "rp_model_name": "RP-Default-Model.gguf",
        "engineer_model_name": "Engineer-Default.gguf",
        "thinking_mode": "auto",
    }

    custom_sess = {
        "id": "c1",
        "is_custom_model": True,
        "model_id": "DeepSeek-R1-Distill-Qwen-7B.gguf",
        "thinking_enabled": True,
    }
    default_sess = {
        "id": "c2",
        "is_custom_model": False,
        "model_id": "Old-Mode-Model.gguf",
        "thinking_enabled": None,
    }
    regular_sess = {
        "id": "c3",
        "is_custom_model": True,
        "model_id": "Llama-3.1-8B-Instruct-Q4_K_M.gguf",
        "thinking_enabled": True,  # Guard must block True on non-thinking model
    }

    assert resolve_session_model(custom_sess, mode="assistant", cfg=cfg) == "DeepSeek-R1-Distill-Qwen-7B.gguf"
    assert resolve_session_model(default_sess, mode="assistant", cfg=cfg) == "Qwen3-8B-Instruct-Q4_K_M.gguf"
    assert resolve_session_thinking_override(custom_sess, "DeepSeek-R1-Distill-Qwen-7B.gguf") is True
    assert resolve_session_thinking_override(default_sess, "Qwen3-8B-Instruct-Q4_K_M.gguf") is None
    assert resolve_session_thinking_override(regular_sess, "Llama-3.1-8B-Instruct-Q4_K_M.gguf") is None


class _MockTimer:
    def __init__(self):
        self.started = 0
        self.stopped = 0
        self._active = False

    def start(self):
        self.started += 1
        self._active = True

    def stop(self):
        self.stopped += 1
        self._active = False

    def isActive(self):
        return self._active


class _HarnessController(
    AssistantFlowControllerMixin,
    RoleplayFlowControllerMixin,
    EngineerControllerMixin,
    ChatFlowControllerMixin,
    TaskLifecycleMixin,
    SessionControllerMixin,
):
    def __init__(self, app_config):
        self.app_config = dict(app_config)
        self.current_session = None
        self.current_mode = "assistant"
        self.active_character = None
        self.active_lms_model = app_config.get("assistant_model_name", "")
        self.is_busy = False
        self._is_switching_session = False
        self._engineering_mode_active = False
        self.chat_history = []
        self._active_tasks = {}
        self._active_task_id = None
        self._active_task_session_id = None
        self._pending_switch_model = None
        self._pending_switch_mode = None
        self._model_switch_timer = _MockTimer()
        self._stream_token_buffer = ""
        self._stream_flush_timer = _MockTimer()
        self._stream_art_filter = None
        self._turn_bubble = None
        self._current_streaming_widget = None
        self._last_llm_msg_text = None
        self.typing_loader = None
        self.chat_container = None
        self.chat_layout = None
        self.lm_client = SimpleNamespace(
            _last_loaded_model_id=app_config.get("assistant_model_name", ""),
            chat_completion=lambda **kw: kw,
            abort=lambda: None,
            ensure_model_loaded=MagicMock(),
        )
        self.task_queue = SimpleNamespace(
            current_task=None,
            enqueue=MagicMock(),
            has_pending_tasks=lambda: False,
        )
        self.input_panel = SimpleNamespace(
            view_state=None,
            busy_calls=[],
            set_chat_model_view_state=lambda st: setattr(self.input_panel, "view_state", st),
            set_busy=lambda b: self.input_panel.busy_calls.append(bool(b)),
        )
        self.input_box = SimpleNamespace(
            set_busy=MagicMock(),
            set_engineer_mode=MagicMock(),
            is_busy=False,
        )
        self.saved_sessions = {}
        self._status = MagicMock()
        self.rendered_messages = []

    def statusBar(self):
        return self._status

    def get_effective_mode(self):
        return self._resolve_session_mode_str(self.current_session)

    def _save_current_session(self):
        if isinstance(self.current_session, dict):
            self.saved_sessions[self.current_session["id"]] = dict(self.current_session)
            SessionManager.save_session(self.current_session)

    def _apply_engine_mode_styling(self, checked: bool):
        pass

    def _remove_typing_loader(self):
        pass

    def _update_header_for_current_state(self):
        pass

    def _check_mode_lock(self):
        pass

    def _get_current_avatar_path(self):
        return None

    def _append_message(self, sender, text, **kwargs):
        bubble = MagicMock()
        bubble.raw_text = text
        self.rendered_messages.append((self.current_session.get("id") if self.current_session else None, sender, text, bubble))
        return bubble


def test_chat_a_override_does_not_leak_to_chat_b_or_global_config(tmp_path, monkeypatch):
    _patch_isolated_sessions(monkeypatch, tmp_path)
    cfg = {
        "assistant_model_name": "Qwen3-8B-Instruct-Q4_K_M.gguf",
        "rp_model_name": "RP-Default.gguf",
        "engineer_model_name": "Engineer-Default.gguf",
        "active_model": "Qwen3-8B-Instruct-Q4_K_M.gguf",
        "thinking_mode": "auto",
    }
    monkeypatch.setattr(ConfigManager, "load_config", staticmethod(lambda: dict(cfg)))
    save_spy = MagicMock()
    update_spy = MagicMock()
    monkeypatch.setattr(ConfigManager, "save_config", staticmethod(save_spy))
    monkeypatch.setattr(ConfigManager, "update_setting", staticmethod(update_spy))

    chat_a = SessionManager.create_session(mode="assistant", title="Chat A", model_id=cfg["assistant_model_name"])
    chat_b = SessionManager.create_session(mode="assistant", title="Chat B", model_id=cfg["assistant_model_name"])
    SessionManager.save_session(chat_a)
    SessionManager.save_session(chat_b)

    ctrl = _HarnessController(cfg)
    ctrl.current_session = chat_a
    ctrl._on_chat_model_override_selected("DeepSeek-R1-Distill-Qwen-7B.gguf")
    ctrl._on_chat_thinking_override_selected("on")

    # 1. Global config untouched
    assert save_spy.call_count == 0
    assert update_spy.call_count == 0
    assert ctrl.app_config["assistant_model_name"] == "Qwen3-8B-Instruct-Q4_K_M.gguf"

    # 2. Chat A updated, Chat B untouched
    assert chat_a["is_custom_model"] is True
    assert chat_a["model_id"] == "DeepSeek-R1-Distill-Qwen-7B.gguf"
    assert chat_a["thinking_enabled"] is True

    reloaded_b = SessionManager.load_session(chat_b["id"])
    assert reloaded_b["is_custom_model"] is False
    assert reloaded_b["thinking_enabled"] is None
    assert resolve_session_model(reloaded_b, mode="assistant", cfg=cfg) == "Qwen3-8B-Instruct-Q4_K_M.gguf"

    # 3. Switching Engineer / Assistant toggle does not clobber custom Chat A model
    ctrl._on_engine_mode_toggled(True)
    assert chat_a["is_custom_model"] is True
    assert chat_a["model_id"] == "DeepSeek-R1-Distill-Qwen-7B.gguf"

    # 4. Switching Chat A to non-thinking model clears thinking_enabled
    ctrl._on_chat_model_override_selected("Llama-3.1-8B-Instruct-Q4_K_M.gguf")
    assert chat_a["model_id"] == "Llama-3.1-8B-Instruct-Q4_K_M.gguf"
    assert chat_a["thinking_enabled"] is None
    assert ctrl.input_panel.view_state.is_effective_thinking_model() is False


def test_enqueue_assistant_rp_chat_and_engineer_use_per_chat_model_and_thinking(tmp_path, monkeypatch):
    _patch_isolated_sessions(monkeypatch, tmp_path)
    cfg = {
        "assistant_model_name": "Global-Assistant-Model.gguf",
        "rp_model_name": "Global-RP-Model.gguf",
        "engineer_model_name": "Global-Eng-Model.gguf",
        "thinking_mode": "auto",
        "default_sampling_assistant": {
            "max_tokens": 1024,
            "xtc_probability": 0.25,
        },
    }
    monkeypatch.setattr(ConfigManager, "load_config", staticmethod(lambda: dict(cfg)))
    monkeypatch.setattr("services.session_manager.UserProfileManager.get_active_profile", staticmethod(lambda: None), raising=False)
    monkeypatch.setattr(
        "services.session_manager.SessionManager.get_active_user_persona",
        staticmethod(lambda is_roleplay=False, session_persona_id=None: {"name": "User"}),
    )
    monkeypatch.setattr(
        "services.token_budget_manager.TokenBudgetManager.calculate_context_budget",
        staticmethod(lambda **kw: SimpleNamespace(history_limit=20, max_tokens=1024)),
    )

    ctrl = _HarnessController(cfg)
    ctrl.chat_history = [{"role": "user", "content": "Привет, проверь логику"}]

    # Assistant with thinking model + thinking OFF -> enable_thinking=False, XTC preserved (> 0)
    ctrl.current_session = {
        "id": "sess_asst_off",
        "mode": "assistant",
        "is_custom_model": True,
        "model_id": "Qwen3-8B-Instruct-Q4_K_M.gguf",
        "thinking_enabled": False,
        "is_custom_sampling": False,
    }
    ctrl._enqueue_assistant_llm_task()
    t1 = ctrl.task_queue.enqueue.call_args_list[-1].args[0]
    assert t1.kwargs["model"] == "Qwen3-8B-Instruct-Q4_K_M.gguf"
    assert t1.kwargs["enable_thinking"] is False
    assert t1.kwargs["xtc_probability"] > 0.0
    assert t1.kwargs["max_tokens"] != MASTER_MAX_RESPONSE_TOKENS

    # Assistant with thinking model + thinking ON -> enable_thinking=True, XTC=0.0, max_tokens=MASTER
    ctrl.current_session["thinking_enabled"] = True
    ctrl._enqueue_assistant_llm_task()
    t2 = ctrl.task_queue.enqueue.call_args_list[-1].args[0]
    assert t2.kwargs["enable_thinking"] is True
    assert t2.kwargs["xtc_probability"] == 0.0
    assert t2.kwargs["max_tokens"] == MASTER_MAX_RESPONSE_TOKENS

    # Assistant with NON-thinking model -> enable_thinking is not True even if stale flag was True
    ctrl.current_session["model_id"] = "Llama-3.1-8B-Instruct-Q4_K_M.gguf"
    ctrl.current_session["thinking_enabled"] = True
    ctrl._enqueue_assistant_llm_task()
    t3 = ctrl.task_queue.enqueue.call_args_list[-1].args[0]
    assert t3.kwargs["model"] == "Llama-3.1-8B-Instruct-Q4_K_M.gguf"
    assert t3.kwargs["enable_thinking"] is not True

    # Roleplay sampling & enqueue
    rp_sess = {
        "id": "sess_rp",
        "mode": "roleplay",
        "is_custom_model": True,
        "model_id": "Qwen3-32B-RP-Q4_K_M.gguf",
        "thinking_enabled": True,
        "is_custom_sampling": False,
    }
    rp_params = build_roleplay_sampling_params(
        model_name=rp_sess["model_id"],
        session=rp_sess,
        app_config=cfg,
    )
    assert rp_params["enable_thinking"] is True
    assert rp_params["xtc_probability"] == 0.0

    ctrl.current_session = rp_sess
    ctrl._enqueue_roleplay_llm_task()
    t_rp = ctrl.task_queue.enqueue.call_args_list[-1].args[0]
    assert t_rp.kwargs["model"] == "Qwen3-32B-RP-Q4_K_M.gguf"
    assert t_rp.kwargs["enable_thinking"] is True

    # Generic _enqueue_llm_task (including post-tool synthesis path)
    ctrl.current_session = {
        "id": "sess_generic",
        "mode": "assistant",
        "is_custom_model": True,
        "model_id": "DeepSeek-R1-Distill-Qwen-7B.gguf",
        "thinking_enabled": False,
    }
    ctrl._enqueue_llm_task(is_roleplay=False)
    t_gen = ctrl.task_queue.enqueue.call_args_list[-1].args[0]
    assert t_gen.kwargs["model"] == "DeepSeek-R1-Distill-Qwen-7B.gguf"
    assert t_gen.kwargs["enable_thinking"] is False

    # Engineer active dispatch: DSH owns the agent loop, legacy task queue is not used.
    monkeypatch.setattr(
        "services.sandbox_manager.SandboxManager.get_workspace_dir",
        staticmethod(lambda *a, **kw: tmp_path / "ws"),
    )
    ctrl.current_session = {
        "id": "sess_eng",
        "mode": "engineer",
        "type": "engineering",
        "is_custom_model": True,
        "model_id": "Qwen3-Coder-30B-Q4_K_M.gguf",
        "thinking_enabled": False,
    }
    enqueue_calls_before = ctrl.task_queue.enqueue.call_count
    dsh_dispatch = MagicMock(return_value=True)
    ctrl._dispatch_dsh_engineer_worker = dsh_dispatch
    dispatched = ctrl._dispatch_ephemeral_doc_worker(task_prompt="Сделай скрипт report.py")
    assert dispatched is True
    dsh_dispatch.assert_called_once()
    assert dsh_dispatch.call_args.kwargs["task_prompt"] == "Сделай скрипт report.py"
    assert ctrl.task_queue.enqueue.call_count == enqueue_calls_before


def test_busy_guard_and_streaming_isolation_across_chat_switches(tmp_path, monkeypatch, qapp):
    from PyQt6.QtWidgets import QWidget

    _patch_isolated_sessions(monkeypatch, tmp_path)
    cfg = {
        "assistant_model_name": "Qwen3-8B-Instruct-Q4_K_M.gguf",
        "rp_model_name": "Llama-3.1-8B-Instruct-Q4_K_M.gguf",
        "thinking_mode": "auto",
    }
    monkeypatch.setattr(ConfigManager, "load_config", staticmethod(lambda: dict(cfg)))

    chat_a = SessionManager.create_session(
        mode="assistant",
        title="Chat A",
        model_id="Qwen3-8B-Instruct-Q4_K_M.gguf",
        is_custom_model=True,
    )
    chat_b = SessionManager.create_session(
        mode="roleplay",
        title="Chat B",
        model_id="Llama-3.1-8B-Instruct-Q4_K_M.gguf",
        is_custom_model=True,
    )
    SessionManager.save_session(chat_a)
    SessionManager.save_session(chat_b)

    ctrl = _HarnessController(cfg)
    container = QWidget()
    ctrl.chat_container = container
    ctrl.chat_layout = MagicMock()
    ctrl.current_session = chat_a

    # Prevent real TypingLoaderWidget QTimer threads from lingering after test
    monkeypatch.setattr("ui.controllers.task_lifecycle_controller.TypingLoaderWidget", lambda **kw: QWidget(container))

    # 1. Start task on Chat A -> locks busy and records session_id
    task_a = SimpleNamespace(
        id="task_a",
        task_type="llm",
        metadata={"session_id": chat_a["id"], "model": "Qwen3-8B-Instruct-Q4_K_M.gguf"},
    )
    ctrl._active_tasks["task_a"] = task_a
    ctrl.task_queue.current_task = task_a
    ctrl._on_task_started("task_a", "LLM Ответ", "llm")

    assert ctrl.is_busy is True
    assert ctrl.input_panel.busy_calls[-1] is True

    # 2. Switching model or thinking during generation is blocked
    ctrl._on_chat_model_override_selected("Llama-3.1-8B-Instruct-Q4_K_M.gguf")
    ctrl._on_chat_thinking_override_selected("off")
    assert chat_a["model_id"] == "Qwen3-8B-Instruct-Q4_K_M.gguf"
    assert chat_a["thinking_enabled"] is None

    # 3. Switching active chat during streaming does NOT start debounced model switch
    ctrl.current_session = chat_b
    ctrl.on_active_chat_changed(chat_b["id"])
    assert ctrl._model_switch_timer.started == 0

    # Even direct timer callback aborts while busy
    ctrl._pending_switch_model = chat_b["model_id"]
    ctrl._execute_debounced_model_switch()
    assert ctrl.lm_client.ensure_model_loaded.call_count == 0

    # 4. Chunks and completion from Chat A do NOT render into Chat B
    ctrl._on_token_streamed("Секретный чанк для Чата А")
    assert ctrl.rendered_messages == []
    assert ctrl._turn_bubble is None

    ctrl._handle_assistant_llm_response = MagicMock()
    ctrl._handle_roleplay_llm_response = MagicMock()
    ctrl._on_llm_response_received("Финальный ответ Чата А")
    assert ctrl._handle_assistant_llm_response.call_count == 0
    assert ctrl._handle_roleplay_llm_response.call_count == 0

    ctrl._on_task_finished("task_a", "Финальный ответ Чата А")
    assert ctrl.rendered_messages == []
    assert ctrl.is_busy is False
    assert ctrl.input_panel.busy_calls[-1] is False

    container.close()
    container.deleteLater()


def test_model_and_silent_background_completions_suppress_generic_toast(caplog):
    cfg = {"assistant_model_name": "Qwen3-8B-Instruct-Q4_K_M.gguf"}
    ctrl = _HarnessController(cfg)
    toasts = []
    dispatched = []
    presenter = NotificationPresenter(
        window=None,
        toast_fn=lambda **kwargs: toasts.append(kwargs),
        parent=None,
    )
    presenter.notification_dispatched.connect(
        lambda channel, kind, text: dispatched.append((channel, kind, text))
    )
    ctrl._status = LegacyStatusBarAdapter(presenter, bar=None)
    ctrl.current_session = {"id": "current-session", "mode": "assistant"}

    # A normal foreground model answer must go to the log, not the generic toast.
    task_llm = SimpleNamespace(
        id="task_llm",
        task_type="llm",
        metadata={"session_id": "other-session", "mode": "assistant"},
    )
    ctrl._active_tasks[task_llm.id] = task_llm
    with caplog.at_level(logging.INFO, logger="NeonRoute.ChatFlowController"):
        ctrl._on_task_finished(task_llm.id, "Ответ модели")

    completion_logs = [
        record.getMessage()
        for record in caplog.records
        if "Штатное завершение ответа модели" in record.getMessage()
    ]
    assert completion_logs
    assert "task_llm" in completion_logs[-1]
    assert dispatched == []
    assert toasts == []

    # Silent, memory, service, and unknown tasks must NOT show the generic toast.
    for silent_task in (
        SimpleNamespace(id="task_silent", task_type="llm", metadata={"session_id": "other-session", "silent": True}),
        SimpleNamespace(id="task_memory", task_type="memory", metadata={"session_id": "other-session"}),
        SimpleNamespace(id="task_ksync", task_type="knowledge_sync", metadata={"session_id": "other-session"}),
        SimpleNamespace(id="task_consol", task_type="memory_consolidation", metadata={"session_id": "other-session"}),
    ):
        ctrl._active_tasks[silent_task.id] = silent_task
        ctrl._on_task_finished(silent_task.id, None)
    # Unknown task_id (task is None)
    ctrl._on_task_finished("unknown_task_id", None)

    assert dispatched == []
    assert toasts == []

    # Explicit non-silent, non-model foreground task still shows the toast once.
    task_fg = SimpleNamespace(
        id="task_translation",
        task_type="translation",
        metadata={"session_id": "other-session"},
    )
    ctrl._active_tasks[task_fg.id] = task_fg
    ctrl._on_task_finished(task_fg.id, None)

    assert len(dispatched) == 1
    assert dispatched[0] == ("toast", "success", "Задача успешно завершена.")
    assert len(toasts) == 1


def test_sampling_resolve_logs_base_temp_and_art_override_separately(
    tmp_path, monkeypatch, caplog
):
    _patch_isolated_sessions(monkeypatch, tmp_path)
    cfg = {
        "assistant_model_name": "Global-Assistant-Model.gguf",
        "thinking_mode": "auto",
        "default_sampling_assistant": {
            "temperature": 0.7,
            "max_tokens": 1024,
        },
    }
    monkeypatch.setattr(ConfigManager, "load_config", staticmethod(lambda: dict(cfg)))
    monkeypatch.setattr(
        "services.session_manager.UserProfileManager.get_active_profile",
        staticmethod(lambda: None),
        raising=False,
    )
    monkeypatch.setattr(
        "services.session_manager.SessionManager.get_active_user_persona",
        staticmethod(lambda is_roleplay=False, session_persona_id=None: {"name": "User"}),
    )
    monkeypatch.setattr(
        "services.session_manager.get_effective_sampling_params",
        lambda **kwargs: {
            "temperature": 1.0,
            "min_p": 0.05,
            "top_p": 0.95,
            "repeat_penalty": 1.05,
            "dry_multiplier": 0.8,
            "xtc_probability": 0.0,
            "xtc_threshold": 0.0,
            "max_tokens": 4096,
        },
    )
    monkeypatch.setattr(
        "services.token_budget_manager.TokenBudgetManager.calculate_context_budget",
        staticmethod(lambda **kw: SimpleNamespace(history_limit=20, max_tokens=1024)),
    )

    ctrl = _HarnessController(cfg)
    ctrl.current_session = {
        "id": "sess_art_override",
        "mode": "assistant",
        "is_custom_sampling": False,
        "metadata": {"active_assistant_skill": "cinematic"},
    }
    ctrl.chat_history = [{"role": "user", "content": "Нарисуй кинокадр"}]
    ctrl._current_user_request = "Нарисуй кинокадр"

    with caplog.at_level(logging.INFO, logger="NeonRoute.AssistantFlow"):
        ctrl._enqueue_assistant_llm_task()

    task = ctrl.task_queue.enqueue.call_args[0][0]
    assert task.kwargs["temperature"] == 0.4
    assert task.kwargs["enable_thinking"] is False
    assert "response_format" in task.kwargs
    assert "base_temp=1.0" in caplog.text
    assert "art_skill_override=0.4" in caplog.text
    assert "Эффективный источник: per-turn art_skill_override -> temp=0.4" in caplog.text
    assert "skill=cinematic" in caplog.text

"""
Регрессионные тесты текстового рендера Инженера после перехода на DSH.

Старый текстовый протокол `<<TOOL:...>>` и fallback-запись кода больше не
исполняются в активном инженерном пути: инструменты принадлежат DSH.
"""
from unittest.mock import MagicMock

import pytest

import config
import services.session_manager as sm_mod
import services.sandbox_manager as sbm_mod
from services.session_manager import SessionManager
from services.sandbox_manager import SandboxManager
from ui.controllers.chat_flow_controller import ChatFlowControllerMixin


class DummyEngineerFlowHost(ChatFlowControllerMixin):
    """Минимальный изолированный хост для проверки текстового рендера."""

    def __init__(self, session_dict: dict):
        self.current_session = session_dict
        self.current_mode = "engineer"
        self._engineering_mode_active = True
        self.chat_history = []
        self._turn_bubble = MagicMock()
        self._is_post_tool_synthesis = False
        self._synthesis_first_chunk = False
        self._tool_loop_count = 0
        self._script_executed_this_turn = False
        self._tool_executed_this_turn = False
        self.active_character = MagicMock(name="Элария")
        self.active_character.name = "Элария"

    def is_engineer_mode_active(self) -> bool:
        return True

    def get_effective_mode(self) -> str:
        return "engineer"

    def _enqueue_llm_task(self, *args, **kwargs):
        pass

    def _update_message_attachment(self, *args, **kwargs):
        pass

    def _execute_workspace_script(self, *args, **kwargs):
        pass


@pytest.fixture
def isolated_engineer_env(tmp_path, monkeypatch):
    """Изолирует директории истории сессий и песочницы во временную папку tmp_path."""
    test_hist_dir = tmp_path / "history"
    test_hist_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "HISTORY_DIR", test_hist_dir)
    monkeypatch.setattr(sm_mod, "HISTORY_DIR", test_hist_dir)

    test_ws_dir = tmp_path / "workspace"
    test_ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "WORKSPACE_DIR", test_ws_dir)
    if hasattr(sbm_mod, "WORKSPACE_DIR"):
        monkeypatch.setattr(sbm_mod, "WORKSPACE_DIR", test_ws_dir)

    SessionManager._sessions_cache.clear()
    yield tmp_path
    SessionManager._sessions_cache.clear()
    SandboxManager.set_active_session_id(None)


def test_engineer_text_flow_persists_without_executing_tool_protocol(
    isolated_engineer_env,
    monkeypatch,
):
    """Текст с <<TOOL:...>> и кодом остаётся текстом и не пишет файлы."""
    sess = SessionManager.create_session(mode="engineer", title="Текст без инструментов")
    sess["type"] = "engineering"
    SandboxManager.set_active_session_id(sess["id"])
    host = DummyEngineerFlowHost(sess)

    user_prompt = "Создай скрипт test_app.py"
    host.chat_history.append({"role": "user", "content": user_prompt})
    host.current_session["messages"].append({
        "id": "msg_u1",
        "role": "user",
        "sender": "Вы",
        "text": user_prompt,
        "is_user": True,
    })
    SessionManager.save_session(host.current_session)

    raw_text = (
        "<<TOOL:write_file filename='test_app.py'>>print(1)\n"
        "Вот код:\n"
        "```python\n"
        "print(2)\n"
        "```"
    )
    with monkeypatch.context() as m:
        m.setattr("services.tool_engine.ToolEngine.write_file", MagicMock())
        m.setattr("services.tool_engine.ToolEngine.run_script", MagicMock())
        host._handle_engineering_llm_flow(raw_text)
        from services.tool_engine import ToolEngine

        ToolEngine.write_file.assert_not_called()
        ToolEngine.run_script.assert_not_called()

    assert not (SandboxManager.get_workspace_dir() / "test_app.py").exists()
    assert len(host.current_session["messages"]) == 2
    assert host.current_session["messages"][1]["role"] == "assistant"
    assert "print(2)" in host.current_session["messages"][1]["text"]
    assert len(host.chat_history) == 2
    assert host.chat_history[1]["role"] == "assistant"
    assert "print(2)" in host.chat_history[1]["content"]

    SessionManager._sessions_cache.clear()
    reloaded = SessionManager.load_session(sess["id"])
    assert reloaded is not None
    assert len(reloaded["messages"]) == 2
    assert "print(2)" in reloaded["messages"][1]["text"]

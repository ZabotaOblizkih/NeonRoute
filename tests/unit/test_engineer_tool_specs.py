from pathlib import Path
from unittest.mock import MagicMock
import shutil
import pytest

import config
import services.sandbox_manager as sbm
from services.context_window_builder import ContextWindowBuilder
from services.engineer_parser import EngineerResponseParser
from services.engineer_prompts import get_engineer_system_prompt, get_architect_prompt
from services.engineer_skill_router import ENGINEER_SKILLS
from services.sandbox_manager import SandboxManager
from services.subagent_engineer import SubagentEngineer
from services.tool_engine import ToolEngine, ToolCall, TOOL_SPECS, render_tools_prompt


@pytest.fixture
def isolated_ws(tmp_path, monkeypatch):
    sandbox_root = (config.BASE_DIR / "pytest_airgap_sandbox" / f"ts_{tmp_path.name}").resolve()
    ws = sandbox_root / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "WORKSPACE_DIR", ws)
    monkeypatch.setattr(sbm, "WORKSPACE_DIR", ws, raising=False)
    monkeypatch.setattr(SandboxManager, "_workspace_dir_override", ws)
    SandboxManager.set_active_session_id(None)
    try:
        yield ws
    finally:
        SandboxManager.set_active_session_id(None)
        shutil.rmtree(sandbox_root, ignore_errors=True)


def test_prompt_budget_under_3500_chars():
    """1. Длина get_engineer_system_prompt не превышает 3500 символов даже с максимальными worker_rules."""
    max_rules = max((s.get("worker_rules", "") for s in ENGINEER_SKILLS.values()), key=len)
    prompt_eng = get_engineer_system_prompt(is_analysis=False, injected_worker_rules=max_rules)
    prompt_ana = get_engineer_system_prompt(is_analysis=True, injected_worker_rules=max_rules)

    assert len(prompt_eng) <= 3500, f"Engineer prompt exceeded budget: {len(prompt_eng)}"
    assert len(prompt_ana) <= 3500, f"Analysis prompt exceeded budget: {len(prompt_ana)}"

    # Инварианты и новые инструменты присутствуют в engineer-промпте
    for tool_name in ("write_file", "patch_file", "replace_symbol", "run_script", "read_file", "find_files", "get_ast_skeleton"):
        assert tool_name in prompt_eng
    assert "reset --hard" in prompt_eng
    assert "reset --hard" in get_architect_prompt()


def test_analysis_mode_is_strictly_read_only(isolated_ws):
    """2. В режиме is_analysis=True промпт не содержит мутирующих инструкций, а ToolEngine и парсер блокируют мутации."""
    prompt_ana = get_engineer_system_prompt(is_analysis=True)
    for forbidden in ("write_file", "replace_symbol", "run_script", "patch_file"):
        assert forbidden not in prompt_ana
    for allowed_ro in ("read_file", "find_files", "get_ast_skeleton", "summarize_folder", "read_document"):
        assert allowed_ro in prompt_ana

    # ToolEngine отклоняет мутирующие инструменты в mode="analysis" без создания файла
    for mut_tool in ("write_file", "patch_file", "replace_symbol", "run_script", "copy_file", "git_checkpoint"):
        res = ToolEngine.execute_tool_call(
            ToolCall(name=mut_tool, params={"filename": "hacked.py"}, body="print(1)\n"),
            mode="analysis",
        )
        assert res.success is False
        assert "запрещён" in res.output
    assert not (isolated_ws / "hacked.py").exists()

    # EngineerResponseParser при is_analysis=True блокирует write_file/run_script и не запускает markdown-fallback
    raw_mut = (
        "Вот пример:\n"
        "```python\ndef foo():\n    return 1\n```\n"
        '<<TOOL:write_file filename="evil.py">>x = 1<</TOOL:write_file>>\n'
        '<<TOOL:read_file filename="app.py" start_line="1" max_lines="50">>'
    )
    parsed = EngineerResponseParser.parse_turn_actions(
        raw_mut, isolated_ws, None, "проанализируй", "", None, None, None,
        1, False, None, None, False, [], {}, is_analysis=True
    )
    assert parsed.write_blocks == []
    assert parsed.patch_blocks == []
    assert parsed.replace_blocks == []
    assert "write_file" in parsed.blocked_mutating_calls
    assert [c.name for c in parsed.read_only_calls] == ["read_file"]


def test_analysis_worker_loop_executes_read_only_tools_and_finishes(isolated_ws):
    """Сквозной read-only цикл SubagentEngineer: find_files -> read_file -> отказ от write_file -> финальный отчёт."""
    (isolated_ws / "target_mod.py").write_text("def calc(x):\n    return x * 2\n", encoding="utf-8")

    responses = iter([
        '<<TOOL:find_files query="target_mod">>',
        '<<TOOL:write_file filename="target_mod.py">>broken<</TOOL:write_file>>',
        '<<TOOL:read_file filename="target_mod.py" start_line="1" max_lines="50">>',
        "Аудит завершён: в `target_mod.py` функция `calc(x)` умножает вход на 2 (строки 1–2).",
    ])
    mock_client = MagicMock()
    mock_client.chat_completion.side_effect = lambda **kwargs: next(responses)

    res = SubagentEngineer.run_worker(
        task_prompt="Проанализируй target_mod.py",
        is_analysis=True,
        lm_client=mock_client,
        model_id="mock-model",
    )
    assert res["success"] is True
    assert "calc(x)" in res["summary"]
    assert "target_mod.py" in res["stdout"]
    # Файл на диске не изменён
    assert (isolated_ws / "target_mod.py").read_text(encoding="utf-8") == "def calc(x):\n    return x * 2\n"


def test_mobile_server_mode_guard_session_scope_and_context_builder(isolated_ws):
    """3. Assistant allowlist содержит только разрешённые read-only/reminder tools; engineer/analysis не расширены."""
    from mobile_server.services.chat_service import _execute_mobile_tool_calls

    assert {k for k, s in TOOL_SPECS.items() if "assistant" in s.allowed_modes} == {
        "set_reminder",
        "inspect_pc",
        "web_search",
        "get_weather",
        "search_in_files",
        "manage_reminders",
        "fetch_webpage",
    }
    assert {k for k, s in TOOL_SPECS.items() if "roleplay" in s.allowed_modes} == set()
    engineer_tools = {k for k, s in TOOL_SPECS.items() if "engineer" in s.allowed_modes}
    analysis_tools = {k for k, s in TOOL_SPECS.items() if "analysis" in s.allowed_modes}
    assert "inspect_pc" not in engineer_tools
    assert "web_search" not in engineer_tools
    assert "inspect_pc" not in analysis_tools
    assert "web_search" not in analysis_tools

    for forbidden in ("write_file", "patch_file", "run_script", "read_file"):
        res = ToolEngine.execute_tool_call(
            ToolCall(name=forbidden, params={"filename": "app.py"}, body="x=1"),
            mode="assistant",
        )
        assert res.success is False
        assert "запрещён" in res.output

    SandboxManager.set_active_session_id("outer_session")
    clean, summaries = _execute_mobile_tool_calls(
        "mobile_sess_1",
        'Пробую <<TOOL:write_file filename="leak.py">>x=1<</TOOL:write_file>>',
        mode="assistant",
    )
    assert SandboxManager.get_active_session_id() == "outer_session"
    assert "<<TOOL:" not in clean
    assert any("запрещён" in s for s in summaries)
    assert not (isolated_ws / "leak.py").exists()
    SandboxManager.set_active_session_id(None)

    eng_prompt = ContextWindowBuilder.build_system_prompt(
        is_engineer=True,
        task_text="Напиши REST API сервис на FastAPI с эндпоинтами",
    )
    assert "СТАНДАРТЫ АРХЕТИПА" in eng_prompt
    assert len(eng_prompt) <= 3500


def test_read_file_pagination_200_lines_and_eof(isolated_ws):
    """4. Пагинация read_file: не более 200 строк на чанк, подсказка start_line=201 и маркер <EOF> в конце."""
    big_file = isolated_ws / "big_450.py"
    big_file.write_text("\n".join(f"line_{i} = {i}" for i in range(1, 451)), encoding="utf-8")

    # Запрос 500 строк в режиме analysis должен обрезаться до 200
    r1 = ToolEngine.execute_tool_call(
        ToolCall(name="read_file", params={"filename": "big_450.py", "start_line": 1, "max_lines": 500}),
        mode="analysis",
    )
    assert r1.success is True
    assert "0001 | line_1 = 1" in r1.output
    assert "0200 | line_200 = 200" in r1.output
    assert "0201 | line_201" not in r1.output
    assert "start_line=201" in r1.output

    # Чтение среднего чанка
    r2 = ToolEngine.execute_tool_call(
        ToolCall(name="read_file", params={"filename": "big_450.py", "start_line": 201, "max_lines": 200}),
        mode="engineer",
    )
    assert r2.success is True
    assert "0400 | line_400 = 400" in r2.output
    assert "start_line=401" in r2.output

    # Дочитывание до конца -> <EOF>
    r3 = ToolEngine.execute_tool_call(
        ToolCall(name="read_file", params={"filename": "big_450.py", "start_line": 401, "max_lines": 200}),
        mode="analysis",
    )
    assert r3.success is True
    assert "0450 | line_450 = 450" in r3.output
    assert "<EOF>" in r3.output
    assert "всего строк: 450" in r3.output


def test_workspace_boundaries_for_read_file_and_find_files(isolated_ws, tmp_path):
    """5. В режимах engineer/analysis read_file и find_files отклоняют пути вне workspace."""
    outside_file = (tmp_path / "secret_outside.py").resolve()
    outside_file.write_text("SECRET = 'leak'", encoding="utf-8")
    (isolated_ws / "inside.py").write_text("OK = True", encoding="utf-8")

    for mode in ("engineer", "analysis"):
        r_read_abs = ToolEngine.execute_tool_call(
            ToolCall(name="read_file", params={"filename": str(outside_file)}),
            mode=mode,
        )
        assert r_read_abs.success is False
        assert "SECRET" not in r_read_abs.output

        # Путь внутри BASE_DIR, но вне workspace (например config.py) также должен отклоняться
        r_read_base = ToolEngine.execute_tool_call(
            ToolCall(name="read_file", params={"filename": str(config.BASE_DIR / "config.py")}),
            mode=mode,
        )
        assert r_read_base.success is False

        # find_files с внешним search_root и алиасами Desktop/Documents/Downloads отклоняется
        for bad_root in (str(tmp_path), "desktop", "documents", "downloads"):
            r_find_bad = ToolEngine.execute_tool_call(
                ToolCall(name="find_files", params={"query": "secret", "search_root": bad_root}),
                mode=mode,
            )
            assert r_find_bad.success is False
            assert "запрещён" in r_find_bad.output.lower()

        # find_files без search_root ищет только внутри workspace
        r_find_ok = ToolEngine.execute_tool_call(
            ToolCall(name="find_files", params={"query": "inside"}),
            mode=mode,
        )
        assert r_find_ok.success is True
        assert "inside.py" in r_find_ok.output
        assert "secret_outside.py" not in r_find_ok.output

import shutil
from unittest.mock import MagicMock, patch
import pytest

import config
import services.sandbox_manager as sbm
from services.engineer_parser import EngineerResponseParser
from services.engineer_planner import EngineerPlanner
from services.engineer_prompts import get_engineer_system_prompt
from services.engineer_skill_router import ENGINEER_SKILLS
from services.sandbox_manager import SandboxManager
from services.subagent_engineer import SubagentEngineer


@pytest.fixture
def isolated_ws(tmp_path, monkeypatch):
    sandbox_root = (config.BASE_DIR / "pytest_airgap_sandbox" / f"mc_{tmp_path.name}").resolve()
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


def test_engineer_prompt_exposes_all_ro_tools_within_budget():
    """Режим engineer видит полный read-only пул (включая read_document/summarize_folder) и укладывается в <= 3500 символов."""
    max_rules = max((s.get("worker_rules", "") for s in ENGINEER_SKILLS.values()), key=len)
    prompt_eng = get_engineer_system_prompt(is_analysis=False, injected_worker_rules=max_rules)
    prompt_ana = get_engineer_system_prompt(is_analysis=True, injected_worker_rules=max_rules)

    assert len(prompt_eng) <= 3500
    assert len(prompt_ana) <= 3500
    for tool_name in ("read_document", "summarize_folder", "read_file", "get_ast_skeleton", "find_files"):
        assert tool_name in prompt_eng


def test_planner_preserves_review_and_analysis_without_forced_tool_directives(isolated_ws):
    """EngineerPlanner сохраняет intent review/analysis, target_artifact из контекста и не вшивает теги инструментов в план."""
    target = isolated_ws / "assistant_prompt_builder.py"
    target.write_text("\n".join(f"def fn_{i}():\n    return {i}" for i in range(140)), encoding="utf-8")

    p_ana = EngineerPlanner.plan_architecture(
        task_prompt="Проведи аудит assistant_prompt_builder.py",
        context_hint="assistant_prompt_builder.py",
        ws_dir=isolated_ws,
        is_analysis=True,
    )
    assert p_ana.target_artifact == "assistant_prompt_builder.py"
    assert p_ana.intent == "analysis"
    assert p_ana.is_maintenance is False
    assert p_ana.task_type == "ANALYSIS"

    mock_client = MagicMock()
    mock_client.chat_completion.return_value = (
        '{"task_type":"INCREMENTAL_FEATURE","target_file":"assistant_prompt_builder.py",'
        '"target_artifact":"assistant_prompt_builder.py","format":"pure_logic_tdd",'
        '"intent":"review","interface_spec":{"classes":[{"name":"Dummy","methods":[]}]},"plan":"Аудит"}'
    )
    p_rev = EngineerPlanner.plan_architecture(
        task_prompt="Проведи аудит fn_1 в assistant_prompt_builder.py",
        context_hint="assistant_prompt_builder.py",
        ws_dir=isolated_ws,
        client=mock_client,
        is_analysis=False,
    )
    assert p_rev.intent == "review"
    assert p_rev.is_maintenance is False
    assert "<<TOOL:replace_symbol" not in p_rev.plan_content
    assert "<<TOOL:write_file" not in p_rev.plan_content
    assert "<<TOOL:run_script" not in p_rev.plan_content


def test_mixed_cycle_audit_with_markdown_snippet_and_tdd_guard(isolated_ws):
    """Смешанный пул (is_analysis=False): read-only навигация -> текст с ```python``` -> success=True без правок на диске и без TDD."""
    sample = isolated_ws / "sample_mod.py"
    orig_code = "def calc(x):\n    return x * 2\n"
    sample.write_text(orig_code, encoding="utf-8")

    arch_json = (
        '{"task_type":"INCREMENTAL_FEATURE","target_file":"sample_mod.py",'
        '"target_artifact":"sample_mod.py","format":"pure_logic_tdd",'
        '"intent":"review","interface_spec":{"classes":[],"functions":[{"name":"calc","args":["x"],"return_type":"int"}]},'
        '"plan":"Провести аудит sample_mod.py"}'
    )
    worker_turns = iter([
        '<<TOOL:get_ast_skeleton filename="sample_mod.py">>\n<<TOOL:read_file filename="sample_mod.py" start_line="1" max_lines="50">>',
        "Аудит завершён. Функция `calc` работает корректно:\n```python\ndef calc(x):\n    return x * 2\n```\nПравки не требуются.",
    ])

    def fake_chat(**kwargs):
        msgs = kwargs.get("messages", [])
        sys_txt = msgs[0]["content"] if msgs else ""
        if "главный системный архитектор" in sys_txt.lower():
            return arch_json
        return next(worker_turns)

    mock_client = MagicMock()
    mock_client.chat_completion.side_effect = fake_chat

    with patch("services.subagent_engineer.CodeFirstTDDPipeline.run") as tdd_mock:
        res = SubagentEngineer.run_worker(
            task_prompt="Проведи аудит модуля sample_mod.py",
            context_hint="sample_mod.py",
            is_analysis=False,
            lm_client=mock_client,
            model_id="mock-model",
        )
        assert not tdd_mock.called

    assert res["success"] is True
    assert res["artifact_path"] is None
    assert "Аудит завершён" in res["summary"]
    assert sample.read_text(encoding="utf-8") == orig_code


def test_mixed_cycle_read_only_prior_allows_text_finish_even_when_intent_new(isolated_ws):
    """Даже при intent='new' (без явного review) после read_only вызовов текст с примером кода не перезаписывает файл."""
    sample = isolated_ws / "info_mod.py"
    orig_code = "def greet():\n    return 'hi'\n"
    sample.write_text(orig_code, encoding="utf-8")

    arch_json = (
        '{"task_type":"NEW_MODULE","target_file":"info_mod.py",'
        '"target_artifact":"info_mod.py","format":"cli_automation",'
        '"intent":"new","interface_spec":{},"plan":"Изучить info_mod.py"}'
    )
    worker_turns = iter([
        '<<TOOL:read_file filename="info_mod.py" start_line="1" max_lines="50">>',
        "Функция `greet` возвращает `'hi'`:\n```python\ndef greet():\n    return 'hi'\n```",
    ])

    def fake_chat(**kwargs):
        msgs = kwargs.get("messages", [])
        sys_txt = msgs[0]["content"] if msgs else ""
        if "главный системный архитектор" in sys_txt.lower():
            return arch_json
        return next(worker_turns)

    mock_client = MagicMock()
    mock_client.chat_completion.side_effect = fake_chat

    res = SubagentEngineer.run_worker(
        task_prompt="Расскажи, что делает info_mod.py",
        context_hint="info_mod.py",
        is_analysis=False,
        lm_client=mock_client,
        model_id="mock-model",
    )
    assert res["success"] is True
    assert res["artifact_path"] is None
    assert sample.read_text(encoding="utf-8") == orig_code


def test_mixed_cycle_patch_retry_preserves_turn1_read_context(isolated_ws):
    """При ошибке patch_file на 2-м ходе в messages на 3-м ходе сохраняется результат read_file с 1-го хода."""
    sample = isolated_ws / "calc_lib.py"
    sample.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    arch_json = (
        '{"task_type":"INCREMENTAL_FEATURE","target_file":"calc_lib.py",'
        '"target_artifact":"calc_lib.py","format":"cli_automation",'
        '"intent":"maintenance","interface_spec":{},"plan":"Исправить add в calc_lib.py"}'
    )
    captured_turn3_msgs = []
    worker_state = {"n": 0}

    def fake_chat(**kwargs):
        msgs = kwargs.get("messages", [])
        sys_txt = msgs[0]["content"] if msgs else ""
        if "главный системный архитектор" in sys_txt.lower():
            return arch_json
        worker_state["n"] += 1
        if worker_state["n"] == 1:
            return '<<TOOL:read_file filename="calc_lib.py" start_line="1" max_lines="50">>'
        if worker_state["n"] == 2:
            return '<<TOOL:patch_file filename="calc_lib.py">><<<SEARCH\nMISSING_LINE\n===\nreturn a + b\n>>><</TOOL:patch_file>>'
        captured_turn3_msgs.extend(msgs)
        return '<<TOOL:patch_file filename="calc_lib.py">><<<SEARCH\n    return a - b\n===\n    return a + b\n>>><</TOOL:patch_file>>'

    mock_client = MagicMock()
    mock_client.chat_completion.side_effect = fake_chat

    res = SubagentEngineer.run_worker(
        task_prompt="Исправь add в calc_lib.py",
        context_hint="calc_lib.py",
        is_analysis=False,
        lm_client=mock_client,
        model_id="mock-model",
    )
    assert res["success"] is True
    joined_turn3 = "\n".join(str(m.get("content", "")) for m in captured_turn3_msgs)
    assert "0001 | def add(a, b):" in joined_turn3
    assert "return a + b" in sample.read_text(encoding="utf-8")


def test_tdd_guard_blocks_enable_tdd_when_is_analysis(isolated_ws):
    """Даже при enable_tdd=True режим is_analysis=True не запускает CodeFirstTDDPipeline."""
    (isolated_ws / "mod.py").write_text("def x(): return 1\n", encoding="utf-8")
    mock_client = MagicMock()
    mock_client.chat_completion.return_value = "Анализ mod.py завершён."

    with patch("services.subagent_engineer.CodeFirstTDDPipeline.run") as tdd_mock:
        res = SubagentEngineer.run_worker(
            task_prompt="Проанализируй mod.py",
            context_hint="mod.py",
            is_analysis=True,
            lm_client=mock_client,
            model_id="mock-model",
            enable_tdd=True,
        )
        assert not tdd_mock.called
    assert res["success"] is True


def test_parser_single_patch_file_no_duplicate_and_git_checkpoint_returns_actions(isolated_ws):
    """EngineerResponseParser не дублирует patch_file и при git_checkpoint возвращает ParsedTurnActions, а не dict."""
    (isolated_ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    raw_patch = '<<TOOL:patch_file filename="a.py">><<<SEARCH\nx = 1\n===\nx = 2\n>>><</TOOL:patch_file>>'
    parsed = EngineerResponseParser.parse_turn_actions(
        raw_patch, isolated_ws, None, "patch", "", "a.py", "a.py", None,
        1, False, None, "a.py", True, ["a.py"], {}, is_analysis=False
    )
    assert len(parsed.patch_blocks) == 1

    with patch("services.engineer_parser.ToolEngine.execute_tool_call") as exec_mock:
        exec_mock.return_value = MagicMock(output="checkpoint ok")
        raw_cp = '<<TOOL:git_checkpoint message="save">>'
        parsed_cp = EngineerResponseParser.parse_turn_actions(
            raw_cp, isolated_ws, None, "cp", "", None, None, None,
            1, False, None, None, False, [], {}, is_analysis=False
        )
        assert hasattr(parsed_cp, "write_blocks")
        assert parsed_cp.git_checkpoint_results == ["checkpoint ok"]
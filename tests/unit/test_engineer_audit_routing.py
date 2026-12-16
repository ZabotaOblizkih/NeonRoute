import shutil
from unittest.mock import MagicMock
import pytest

import config
import services.sandbox_manager as sbm
from services.sandbox_manager import SandboxManager
from services.subagent_engineer import SubagentEngineer
from services.tool_engine import ToolCall, ToolEngine


@pytest.fixture
def isolated_ws_session(tmp_path, monkeypatch):
    sandbox_root = (config.BASE_DIR / "pytest_airgap_sandbox" / f"ar_{tmp_path.name}").resolve()
    ws = sandbox_root / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "WORKSPACE_DIR", ws)
    monkeypatch.setattr(sbm, "WORKSPACE_DIR", ws, raising=False)
    monkeypatch.delattr(SandboxManager, "_workspace_dir_override", raising=False)
    SandboxManager.set_active_session_id(None)
    try:
        yield ws
    finally:
        SandboxManager.set_active_session_id(None)
        SandboxManager.set_extra_read_files(None)
        shutil.rmtree(sandbox_root, ignore_errors=True)


def test_per_task_allowlist_reads_target_repo_file_and_blocks_config(isolated_ws_session):
    """Per-task allowlist разрешает read_file/get_ast_skeleton только для разрешённого файла BASE_DIR, отклоняя config.py и patch_file."""
    target_repo_file = (config.BASE_DIR / "services" / "assistant_prompt_builder.py").resolve()
    assert target_repo_file.is_file()

    with SandboxManager.session_scope("sess_ar", extra_read_files={target_repo_file}):
        r_skel = ToolEngine.get_ast_skeleton("services/assistant_prompt_builder.py", session_id="sess_ar", mode="analysis")
        assert r_skel.success is True
        assert "AssistantPromptBuilder" in r_skel.output

        r_read = ToolEngine.read_file("assistant_prompt_builder.py", start_line=1, max_lines=30, session_id="sess_ar", mode="analysis")
        assert r_read.success is True
        assert "0001 |" in r_read.output

        # Произвольный файл в BASE_DIR (config.py) по-прежнему отклонён
        r_cfg = ToolEngine.read_file(str(config.BASE_DIR / "config.py"), session_id="sess_ar", mode="analysis")
        assert r_cfg.success is False

        # Мутирующий patch_file не видит extra_read_files (allow_extra_read=False)
        r_patch = ToolEngine.patch_file("assistant_prompt_builder.py", search_block="x", replace_block="y")
        assert r_patch.success is False

    # Глобальный get_allowed_read_roots по-прежнему возвращает строго [workspace]
    assert SandboxManager.get_allowed_read_roots(session_id="sess_ar", mode="analysis") == [
        (isolated_ws_session / "projects" / "sess_ar").resolve()
    ]
    r_after = ToolEngine.read_file("services/assistant_prompt_builder.py", session_id="sess_ar", mode="analysis")
    assert r_after.success is False


def test_resolve_repo_target_rejects_traversal_and_sensitive_paths():
    assert SandboxManager.resolve_repo_target("../secret.py") is None
    assert SandboxManager.resolve_repo_target(".env") is None
    assert SandboxManager.resolve_repo_target(".git/config") is None
    resolved = SandboxManager.resolve_repo_target("services/assistant_prompt_builder.py")
    assert resolved == (config.BASE_DIR / "services" / "assistant_prompt_builder.py").resolve()


def test_subagent_audit_repo_file_injects_ast_and_reads_without_copying(isolated_ws_session):
    """Аудит файла репозитория из BASE_DIR инжектит AST-скелет и читает чанки без копирования в workspace."""
    captured_msgs = []
    turns = iter([
        '<<TOOL:read_file filename="services/assistant_prompt_builder.py" start_line="1" max_lines="40">>',
        "Аудит services/assistant_prompt_builder.py завершён без копирования в workspace.",
    ])

    def fake_chat(**kwargs):
        captured_msgs.append(kwargs.get("messages", []))
        return next(turns)

    mock_client = MagicMock()
    mock_client.chat_completion.side_effect = fake_chat

    with SandboxManager.session_scope("sess_audit"):
        res = SubagentEngineer.run_worker(
            task_prompt="Проведи аудит файла services/assistant_prompt_builder.py",
            context_hint="services/assistant_prompt_builder.py",
            is_analysis=True,
            lm_client=mock_client,
            model_id="mock-model",
        )

    assert res["success"] is True
    assert "Аудит" in res["summary"]
    assert "0001 |" in res["stdout"]
    ws_proj = isolated_ws_session / "projects" / "sess_audit"
    assert not (ws_proj / "assistant_prompt_builder.py").exists()
    assert "AssistantPromptBuilder" in str(captured_msgs[0][1]["content"])
def test_inspect_workspace_file_read_only_omits_codegen_directives(isolated_ws_session):
    """inspect_workspace_file(read_only=True) не добавляет директивы кодогенерации для крупных файлов."""
    from services.engineer_context import EngineerContext

    big_code = "\n".join(f"def fn_{i}(x):\n    return x + {i}\n" for i in range(240))
    target = isolated_ws_session / "assistant_prompt_builder.py"
    target.write_text(big_code, encoding="utf-8")

    ctx = EngineerContext.inspect_workspace_file(
        task_prompt="Проведи аудит assistant_prompt_builder.py",
        context_hint="assistant_prompt_builder.py",
        is_new_intent=False,
        target_file="assistant_prompt_builder.py",
        read_only=True,
    )
    assert ctx is not None
    assert "Внимание: используй существующие сигнатуры и архитектуру классов." not in ctx
    assert "Внимание: строго сохраняй существующие имена атрибутов" not in ctx
    assert "read_file" in ctx
    assert "без генерации кода файла" in ctx


def test_review_plan_forces_strict_readonly_worker_and_blocks_code_validator(isolated_ws_session):
    """При is_analysis=False и plan.intent='review' воркер переводится в read-only и не пускает код в CodeValidator."""
    from unittest.mock import patch
    from services.engineer_planner import ArchitectPlan

    big_code = "\n".join(f"def fn_{i}(x):\n    return x + {i}\n" for i in range(240))
    target = isolated_ws_session / "assistant_prompt_builder.py"
    target.write_text(big_code, encoding="utf-8")

    captured_calls = []
    turns = iter([
        '<<TOOL:write_file filename="assistant_prompt_builder.py">>\ndef broken(:\n<</TOOL:write_file>>',
        '<<TOOL:read_file filename="assistant_prompt_builder.py" start_line="1" max_lines="40">>',
        "Аудит завершён: проверены функции fn_0..fn_239.",
    ])

    def fake_chat(**kwargs):
        captured_calls.append(kwargs.get("messages", []))
        return next(turns)

    mock_client = MagicMock()
    mock_client.chat_completion.side_effect = fake_chat

    bad_plan_content = (
        "\n\n### УТВЕРЖДЁННЫЙ АРХИТЕКТУРНЫЙ ПЛАН (Intent: review):\n"
        "Внимание: используй существующие сигнатуры и архитектуру классов.\n"
        "Внимание: строго сохраняй существующие имена атрибутов, классов и логику при модификации."
    )
    fake_plan = ArchitectPlan(
        artifact_format="cli",
        artifact_type="cli_tool",
        target_artifact="assistant_prompt_builder.py",
        target_entry_file="assistant_prompt_builder.py",
        plan_desc="Аудит assistant_prompt_builder.py",
        is_maintenance=False,
        is_ephemeral=False,
        plan_content=bad_plan_content,
        intent="review",
        task_type="REVIEW",
        target_file="assistant_prompt_builder.py",
    )

    with patch("services.subagent_engineer.EngineerPlanner.plan_architecture", return_value=fake_plan), \
         patch("services.subagent_engineer.CodeValidator.validate_python_syntax", side_effect=AssertionError("CodeValidator must NOT be called")):
        res = SubagentEngineer.run_worker(
            task_prompt="Проведи аудит assistant_prompt_builder.py",
            context_hint="assistant_prompt_builder.py",
            is_analysis=False,
            lm_client=mock_client,
            model_id="mock-model",
        )

    sys_prompt = captured_calls[0][0]["content"]
    user_prompt = str(captured_calls[0][1]["content"])
    for forbidden in ("write_file", "patch_file", "replace_symbol", "run_script"):
        assert forbidden not in sys_prompt
    assert "Внимание: используй существующие сигнатуры и архитектуру классов." not in user_prompt
    assert "Внимание: строго сохраняй существующие имена атрибутов" not in user_prompt
    assert "read_file" in user_prompt
    assert res["success"] is True
    assert res["artifact_path"] is None
    assert res.get("is_analysis") is True
    assert target.read_text(encoding="utf-8") == big_code

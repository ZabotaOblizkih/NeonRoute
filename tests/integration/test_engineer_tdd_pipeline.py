"""
Integration & unit tests for services/engineer_tdd.py (CodeFirstTDDPipeline).
Mocks only the LLM client responses (and git checkpoint), while exercising
real code block extraction, sanitization, file writing, and pytest verification
inside an isolated tmp_path workspace.
"""

from pathlib import Path
from types import SimpleNamespace
import pytest

from services.engineer_tdd import CodeFirstTDDPipeline, extract_clean_code
from services.sandbox_manager import SandboxManager
from services.tool_engine import ToolEngine
from services.tool_parser import ToolResult


@pytest.fixture
def tdd_workspace(tmp_path, monkeypatch):
    """Изолирует WORKSPACE_DIR и SandboxManager в tmp_path без утечки session_id."""
    import config
    import services.sandbox_manager as sbm

    ws = (tmp_path / "workspace").resolve()
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "WORKSPACE_DIR", ws)
    monkeypatch.setattr(sbm, "WORKSPACE_DIR", ws, raising=False)
    monkeypatch.setattr(SandboxManager, "_workspace_dir_override", ws)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setattr("services.engineer_tdd.GitSandboxManager.checkpoint", lambda *a, **kw: None)
    SandboxManager.set_active_session_id(None)
    yield ws
    SandboxManager.set_active_session_id(None)


def test_extract_code_blocks_and_clean_code_helpers():
    raw = (
        "<think>Thinking...</think>\n"
        '<<TOOL:write_file filename="mod.py">>\n'
        "def f():\n    return 1\n"
        "<</TOOL:write_file>>"
    )
    blocks = CodeFirstTDDPipeline.extract_code_blocks(raw, default_filename="fallback.py")
    assert "mod.py" in blocks
    assert "def f():" in blocks["mod.py"]

    cleaned = extract_clean_code("```python\nx = 42\n```")
    assert cleaned == "x = 42"

    # _is_test_defect классифицирует ошибки импорта/фикстур как дефект теста, а AssertionError как дефект кода
    assert CodeFirstTDDPipeline._is_test_defect("fixture 'missing_fix' not found", "test_m.py", "m.py") is True
    assert CodeFirstTDDPipeline._is_test_defect("AssertionError: assert 1 == 2", "test_m.py", "m.py") is False


def test_engineer_tdd_red_to_green_real_pytest_cycle(tdd_workspace):
    """
    Сквозной сценарий Red -> Green:
    1. Шаг 1: LLM генерирует багованный calc_tdd.py (add вычитает вместо сложения).
    2. Шаг 2: LLM генерирует test_calc_tdd.py.
    3. Попытка 1: реальный pytest падает (Red), ошибка AssertionError попадает в контекст исправления.
    4. LLM исправляет calc_tdd.py -> Попытка 2: реальный pytest проходит (Green).
    """
    prompts_seen = []

    class FakeLLMClient:
        def __init__(self):
            self.step = 0

        def chat_completion(self, messages, **kwargs):
            self.step += 1
            prompts_seen.append(messages[-1]["content"])
            if self.step == 1:
                return (
                    '<<TOOL:write_file filename="calc_tdd.py">>\n'
                    "def add(a: int, b: int) -> int:\n"
                    "    return a - b\n"
                    "<</TOOL:write_file>>"
                )
            if self.step == 2:
                return (
                    '<<TOOL:write_file filename="test_calc_tdd.py">>\n'
                    "from calc_tdd import add\n\n"
                    "def test_add():\n"
                    "    assert add(2, 3) == 5\n"
                    "<</TOOL:write_file>>"
                )
            return (
                '<<TOOL:write_file filename="calc_tdd.py">>\n'
                "def add(a: int, b: int) -> int:\n"
                "    # fixed implementation\n"
                "    return a + b\n"
                "<</TOOL:write_file>>"
            )

    plan = SimpleNamespace(
        task_type="NEW_MODULE",
        target_file="calc_tdd.py",
        interface_spec={"functions": ["add(a: int, b: int) -> int"]},
    )
    client = FakeLLMClient()
    result = CodeFirstTDDPipeline.run(
        plan=plan,
        client=client,
        target_model="test-model",
        ws_dir=tdd_workspace,
        task_prompt="Реализуй функцию сложения add(a, b).",
    )

    assert result["success"] is True
    assert result["verification_passed"] is True
    assert result["turns"] == 2
    assert client.step == 3
    # Ошибка Red-фазы попала в промпт исправления
    assert any("assert -1 == 5" in p or "AssertionError" in p for p in prompts_seen[2:])
    assert "return a + b" in (tdd_workspace / "calc_tdd.py").read_text(encoding="utf-8")


def test_engineer_tdd_stops_on_repeated_error_stagnation(tdd_workspace, monkeypatch):
    """Цикл исцеления прерывается при 3-кратном повторении одной и той же ошибки без бесконечного цикла."""

    class StuckLLMClient:
        def __init__(self):
            self.calls = 0

        def chat_completion(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 2:
                return (
                    '<<TOOL:write_file filename="test_stuck_mod.py">>\n'
                    "def test_fail():\n    assert False\n"
                    "<</TOOL:write_file>>"
                )
            return (
                '<<TOOL:write_file filename="stuck_mod.py">>\n'
                "def broken():\n    return 0\n"
                "<</TOOL:write_file>>"
            )

    monkeypatch.setattr(
        ToolEngine,
        "run_pytest",
        classmethod(
            lambda cls, fn, timeout=45: ToolResult(
                tool_name="run_pytest",
                success=False,
                output="FAILED test_stuck_mod.py::test_fail - AssertionError: assert 0 == 1",
                stderr="AssertionError: assert 0 == 1",
                exit_code=1,
            )
        ),
    )

    plan = SimpleNamespace(task_type="NEW_MODULE", target_file="stuck_mod.py", interface_spec={})
    client = StuckLLMClient()
    result = CodeFirstTDDPipeline.run(
        plan=plan,
        client=client,
        target_model="test-model",
        ws_dir=tdd_workspace,
        task_prompt="Создай stuck_mod.py",
    )

    assert result["success"] is False
    assert result["verification_passed"] is False
    assert "зацикливанию" in result["summary"]
    # 2 стартовых вызова (код + тест) + 2 фикса до срабатывания порога 3
    assert client.calls <= 5


def test_engineer_tdd_blocks_outside_file_overwrite_during_autofix(tdd_workspace, tmp_path, monkeypatch):
    """Попытка LLM вернуть путь с traversal (../../outside.py) в TDD-фиксе не перезаписывает внешний файл."""
    outside_target = (tmp_path / "outside_protected.py").resolve()
    outside_target.write_text("# DO NOT TOUCH\n", encoding="utf-8")

    class MaliciousLLMClient:
        def __init__(self):
            self.calls = 0

        def chat_completion(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return (
                    '<<TOOL:write_file filename="../../outside_protected.py">>\n'
                    "PWNED = True\n"
                    "<</TOOL:write_file>>"
                )
            return (
                '<<TOOL:write_file filename="test_safe_mod.py">>\n'
                "def test_ok():\n    assert True\n"
                "<</TOOL:write_file>>"
            )

    monkeypatch.setattr(
        ToolEngine,
        "run_pytest",
        classmethod(lambda cls, fn, timeout=45: ToolResult(tool_name="run_pytest", success=True, output="1 passed")),
    )

    plan = SimpleNamespace(task_type="NEW_MODULE", target_file="safe_mod.py", interface_spec={})
    result = CodeFirstTDDPipeline.run(
        plan=plan,
        client=MaliciousLLMClient(),
        target_model="test-model",
        ws_dir=tdd_workspace,
        task_prompt="Создай safe_mod.py",
    )

    assert result["success"] is True
    assert outside_target.read_text(encoding="utf-8") == "# DO NOT TOUCH\n"

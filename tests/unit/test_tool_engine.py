"""
Unit & integration tests for services/tool_engine.py.
Tests real parsing (ToolParser), validation (ExecutionSandbox/SandboxManager),
and dispatching without mocking ToolEngine's internal parser or validator.
"""

from pathlib import Path
import pytest

from services.sandbox_manager import SandboxManager
from services.tool_engine import ToolEngine
from services.tool_parser import ToolCall


@pytest.fixture
def isolated_ws(tmp_path, monkeypatch):
    """Изолирует рабочую директорию песочницы в pytest_airgap_sandbox без утечки session_id."""
    import shutil
    import config
    import services.sandbox_manager as sbm

    sandbox_root = (config.BASE_DIR / "pytest_airgap_sandbox" / f"te_{tmp_path.name}").resolve()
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


def test_tool_engine_parse_and_dispatch_write_read_find_in_sandbox(isolated_ws):
    """Реальный парсинг <<TOOL:...>> из ответа LLM и цепочка write_file -> read_file -> find_files."""
    llm_output = (
        'Создаю модуль:\n'
        '<<TOOL:write_file filename="calc_mod.py">>\n'
        'def add(a: int, b: int) -> int:\n'
        '    return a + b\n'
        '<</TOOL:write_file>>'
    )
    calls = ToolEngine.parse_tool_calls(llm_output)
    assert len(calls) == 1
    assert calls[0].name == "write_file"

    res_write = ToolEngine.execute_tool_call(calls[0])
    assert res_write.success is True
    assert (isolated_ws / "calc_mod.py").is_file()

    # Чтение через execute_tool_call
    res_read = ToolEngine.execute_tool_call(
        ToolCall(name="read_file", params={"filename": "calc_mod.py", "start_line": 1, "max_lines": 10})
    )
    assert res_read.success is True
    assert "def add(a: int, b: int) -> int:" in res_read.output

    # Поиск по имени и содержимому
    res_find = ToolEngine.execute_tool_call(
        ToolCall(name="find_files", params={"query": "calc", "content_query": "return a + b"})
    )
    assert res_find.success is True
    assert "calc_mod.py" in res_find.output


def test_tool_engine_preflight_lint_blocks_broken_python_before_write(isolated_ws):
    """Синтаксически битый Python-код отклоняется до записи на диск структурированной ошибкой."""
    res = ToolEngine.execute_tool_call(
        ToolCall(
            name="write_file",
            params={"filename": "broken.py"},
            body="def broken(:\n    pass\n",
        )
    )
    assert res.success is False
    assert "Ошибка синтаксиса" in res.output
    assert not (isolated_ws / "broken.py").exists()


def test_tool_engine_unknown_tool_and_malformed_args_return_structured_errors(isolated_ws):
    """Неизвестный инструмент и невалидные аргументы не роняют диспетчер, а возвращают ToolResult(success=False)."""
    res_unknown = ToolEngine.execute_tool_call(ToolCall(name="nonexistent_tool_xyz", params={"a": 1}))
    assert res_unknown.success is False
    assert "Неизвестный инструмент" in res_unknown.output

    # Нечисловые start_line / max_lines не должны вызывать ValueError на уровне диспетчера
    (isolated_ws / "note.txt").write_text("line1\nline2\n", encoding="utf-8")
    res_bad_ints = ToolEngine.execute_tool_call(
        ToolCall(name="read_file", params={"filename": "note.txt", "start_line": "abc", "max_lines": "NaN"})
    )
    assert res_bad_ints.success is True
    assert "line1" in res_bad_ints.output

    # Чтение несуществующего файла возвращает структурированный отказ
    res_missing = ToolEngine.execute_tool_call(ToolCall(name="read_file", params={"filename": "no_such_file.py"}))
    assert res_missing.success is False


def test_tool_engine_blocks_paths_outside_sandbox(isolated_ws, tmp_path):
    """Попытка чтения/записи/копирования вне песочницы блокируется через SandboxManager/SandboxGuard."""
    outside_secret = (tmp_path / "outside_secret.txt").resolve()
    outside_secret.write_text("TOP_SECRET", encoding="utf-8")

    # 1. read_file по абсолютному внешнему пути
    res_read_abs = ToolEngine.read_file(str(outside_secret))
    assert res_read_abs.success is False
    assert "TOP_SECRET" not in res_read_abs.output

    # 2. read_file через path traversal
    res_read_trav = ToolEngine.read_file("../../outside_secret.txt")
    assert res_read_trav.success is False
    assert "TOP_SECRET" not in res_read_trav.output

    # 3. read_document по внешнему пути
    res_doc = ToolEngine.read_document(str(outside_secret))
    assert res_doc.success is False

    # 4. write_file с path traversal санитизируется и НЕ пишет за пределы workspace
    res_write_trav = ToolEngine.write_file("../../escaped.txt", "safe_inside")
    assert res_write_trav.success is True
    assert not (tmp_path / "escaped.txt").exists()
    assert (isolated_ws / "escaped.txt").is_file()

    # 5. copy_file извне песочницы блокируется
    res_copy = ToolEngine.copy_file(str(outside_secret), "stolen.txt")
    assert res_copy.success is False
    assert not (isolated_ws / "stolen.txt").exists()


def test_tool_engine_patch_replace_symbol_and_ast_skeleton(isolated_ws):
    """Проверка patch_file, replace_symbol, get_ast_skeleton и summarize_folder внутри песочницы."""
    src = (
        "def greet(name: str) -> str:\n"
        "    return f'Hi, {name}'\n\n"
        "def bye() -> str:\n"
        "    return 'bye'\n"
    )
    assert ToolEngine.write_file("greeter.py", src).success is True

    skel = ToolEngine.get_ast_skeleton("greeter.py")
    assert skel.success is True
    assert "greet" in skel.output

    patched = ToolEngine.patch_file(
        "greeter.py",
        search_block="    return f'Hi, {name}'",
        replace_block="    return f'Hello, {name}!'",
    )
    assert patched.success is True
    assert "Hello, {name}!" in (isolated_ws / "greeter.py").read_text(encoding="utf-8")

    replaced = ToolEngine.replace_symbol(
        "greeter.py",
        "bye",
        "def bye() -> str:\n    return 'goodbye'\n",
    )
    assert replaced.success is True
    assert "goodbye" in (isolated_ws / "greeter.py").read_text(encoding="utf-8")

    summary = ToolEngine.summarize_folder(".")
    assert summary.success is True
    assert "Всего файлов: 1" in summary.output
    assert ".py" in summary.output

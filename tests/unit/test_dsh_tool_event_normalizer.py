import json

from services.dsh_tool_event_normalizer import (
    DshToolEventNormalizer,
    detect_test_run_command,
    extract_apply_patch_paths,
    parse_tool_arguments,
)


def _call_event(
    call_id,
    name,
    arguments,
    *,
    turn=1,
    step=1,
    seq=1,
    time_ms=1000,
):
    if isinstance(arguments, str):
        raw_arguments = arguments
    else:
        raw_arguments = json.dumps(arguments, ensure_ascii=False)
    return {
        "type": "tool/call",
        "seq": seq,
        "time": time_ms,
        "data": {
            "turn": turn,
            "step": step,
            "callId": call_id,
            "name": name,
            "arguments": raw_arguments,
        },
    }


def _result_event(
    call_id,
    content,
    *,
    is_error=False,
    meta=None,
    error=None,
    turn=1,
    step=1,
    seq=2,
    time_ms=1100,
):
    if isinstance(content, list):
        blocks = content
    else:
        blocks = [{"type": "text", "text": content}]
    message = {
        "role": "tool",
        "toolCallId": call_id,
        "isError": is_error,
        "content": blocks,
    }
    data = {
        "turn": turn,
        "step": step,
        "message": message,
    }
    if meta is not None:
        data["meta"] = meta
    if error is not None:
        data["error"] = error
    return {
        "type": "tool/result",
        "seq": seq,
        "time": time_ms,
        "data": data,
    }


def test_pwsh_failed_pytest_becomes_error_with_exit_code_and_test_run_flag():
    normalizer = DshToolEventNormalizer()
    call = normalizer.normalize_tool_call(
        _call_event(
            "call-tests",
            "pwsh",
            {"description": "Run tests", "command": "pytest -q"},
            time_ms=1000,
        )
    )
    assert call.is_test_run is True

    result = normalizer.normalize_tool_result(
        _result_event(
            "call-tests",
            "1 failed, 2 passed\n[exit code: 1]",
            is_error=False,
            time_ms=1100,
        )
    )

    assert result.tool_name == "pwsh"
    assert result.status == "error"
    assert result.is_error is True
    assert result.exit_code == 1
    assert result.signal is None
    assert result.is_test_run is True
    assert result.output_text == "1 failed, 2 passed"
    assert result.error_code is None
    assert result.error_name is None
    assert result.duration_ms == 100


def test_pwsh_signal_and_clean_exit_are_normalized():
    normalizer = DshToolEventNormalizer()
    normalizer.normalize_tool_call(
        _call_event(
            "call-sig",
            "pwsh",
            {"description": "Run tests", "command": "pytest"},
        )
    )
    signal_result = normalizer.normalize_tool_result(
        _result_event(
            "call-sig",
            "interrupted\n[killed by signal: SIGTERM]",
            is_error=False,
        )
    )
    assert signal_result.is_error is True
    assert signal_result.status == "error"
    assert signal_result.exit_code is None
    assert signal_result.signal == "SIGTERM"
    assert signal_result.is_test_run is True
    assert signal_result.output_text == "interrupted"

    normalizer.normalize_tool_call(
        _call_event(
            "call-ok",
            "pwsh",
            {"description": "Echo", "command": "Write-Output hi"},
        )
    )
    ok_result = normalizer.normalize_tool_result(
        _result_event("call-ok", "hi", is_error=False)
    )
    assert ok_result.is_error is False
    assert ok_result.status == "completed"
    assert ok_result.exit_code == 0
    assert ok_result.signal is None
    assert ok_result.is_test_run is False
    assert ok_result.output_text == "hi"


def test_pwsh_error_metadata_is_not_overwritten_with_binary_status():
    normalizer = DshToolEventNormalizer()
    normalizer.normalize_tool_call(
        _call_event("call-spawn", "pwsh", {"description": "Run", "command": "echo hi"})
    )
    result = normalizer.normalize_tool_result(
        _result_event(
            "call-spawn",
            "Error: spawn failed",
            is_error=True,
            error={"name": "Error", "code": "SPAWN_FAILED"},
        )
    )
    assert result.status == "error"
    assert result.is_error is True
    assert result.error_name == "Error"
    assert result.error_code == "SPAWN_FAILED"
    assert result.exit_code is None


def test_apply_patch_syntax_error_preserves_code_and_extracts_input_paths(tmp_path):
    normalizer = DshToolEventNormalizer()
    patch = (
        "*** Begin Patch\n"
        "*** Update File: src/a.py\n"
        "@@\n"
        "-old\n"
        "+new\n"
        "*** Add File: src/b.py\n"
        "+created\n"
        "*** End Patch"
    )
    call = normalizer.normalize_tool_call(
        _call_event(
            "call-patch-syntax",
            "apply_patch",
            {"input": patch},
            time_ms=2000,
        ),
        workspace_dir=tmp_path,
    )
    assert call.affected_paths == ["src/a.py", "src/b.py"]
    assert call.file_path is None

    result = normalizer.normalize_tool_result(
        _result_event(
            "call-patch-syntax",
            "Error: Invalid patch at line 4: Expected a context (' '), added ('+'), removed ('-') line, or '@@'",
            is_error=True,
            error={"name": "PatchToolError", "code": "PATCH_SYNTAX"},
            time_ms=2100,
        ),
        workspace_dir=tmp_path,
    )

    assert result.status == "error"
    assert result.is_error is True
    assert result.error_code == "PATCH_SYNTAX"
    assert result.error_name == "PatchToolError"
    assert result.affected_paths == ["src/a.py", "src/b.py"]
    assert result.diffs == []
    assert result.stopped is False
    assert result.duration_ms == 100
    assert result.output_text.startswith("Error: Invalid patch at line 4:")


def test_apply_patch_partial_commit_is_not_green_success(tmp_path):
    normalizer = DshToolEventNormalizer()
    normalizer.normalize_tool_call(
        _call_event(
            "call-patch-partial",
            "apply_patch",
            {"input": "*** Begin Patch\n*** Update File: src/a.py\n@@\n-old\n+new\n*** End Patch"},
        ),
        workspace_dir=tmp_path,
    )
    result = normalizer.normalize_tool_result(
        _result_event(
            "call-patch-partial",
            "Patch stopped after 1 of 2 operations.\nCompleted:\nM src/a.py",
            is_error=False,
            meta={
                "diffs": [
                    {"path": "src/a.py", "oldText": "-old", "newText": "+new"}
                ],
                "stopped": True,
            },
        ),
        workspace_dir=tmp_path,
    )
    assert result.is_error is True
    assert result.status == "error"
    assert result.stopped is True
    assert result.diffs == [
        {"path": "src/a.py", "oldText": "-old", "newText": "+new"}
    ]
    assert result.affected_paths == ["src/a.py"]
    assert result.file_path == str((tmp_path / "src/a.py").resolve())


def test_apply_patch_success_normalizes_diffs_and_paths(tmp_path):
    normalizer = DshToolEventNormalizer()
    normalizer.normalize_tool_call(
        _call_event(
            "call-patch-ok",
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n"
                    "*** Update File: src/a.py\n"
                    "@@\n-old\n+new\n"
                    "*** Delete File: src/b.py\n"
                    "*** End Patch"
                )
            },
        ),
        workspace_dir=tmp_path,
    )
    result = normalizer.normalize_tool_result(
        _result_event(
            "call-patch-ok",
            "Success. Updated the following files:\nM src/a.py\nD src/b.py",
            is_error=False,
            meta={
                "diffs": [
                    {"path": "src/a.py", "oldText": "old", "newText": "new"}
                ],
                "stopped": False,
            },
        ),
        workspace_dir=tmp_path,
    )
    assert result.status == "completed"
    assert result.is_error is False
    assert result.stopped is False
    assert result.affected_paths == ["src/a.py", "src/b.py"]
    assert result.file_path is None
    assert result.diffs == [
        {"path": "src/a.py", "oldText": "old", "newText": "new"}
    ]


def test_read_and_glob_use_arguments_and_meta(tmp_path):
    normalizer = DshToolEventNormalizer()
    read_call = normalizer.normalize_tool_call(
        _call_event(
            "call-read",
            "read",
            {"file_path": "src/a.py", "offset": 1, "limit": 50},
        ),
        workspace_dir=tmp_path,
    )
    assert read_call.file_path == str((tmp_path / "src/a.py").resolve())
    assert read_call.line_number == 1
    assert read_call.display_label == "read · a.py"

    read_result = normalizer.normalize_tool_result(
        _result_event(
            "call-read",
            "<path>src/a.py</path>\n<type>file</type>\n<content>\n1: x\n</content>",
            is_error=False,
            meta={
                "path": "src/a.py",
                "offset": 1,
                "lines": [{"number": 1, "text": "x"}],
                "totalLines": 1,
                "lang": "python",
            },
        ),
        workspace_dir=tmp_path,
    )
    assert read_result.file_path == str((tmp_path / "src/a.py").resolve())
    assert read_result.line_number == 1
    assert read_result.status == "completed"
    assert read_result.diffs == []

    glob_call = normalizer.normalize_tool_call(
        _call_event("call-glob", "glob", {"pattern": "**/*.py", "path": "src"}),
        workspace_dir=tmp_path,
    )
    assert glob_call.file_path == str((tmp_path / "src").resolve())

    glob_result = normalizer.normalize_tool_result(
        _result_event(
            "call-glob",
            "src/a.py\nsrc/b.py",
            is_error=False,
            meta={
                "shape": "paths",
                "paths": ["src/a.py", "src/b.py"],
                "truncated": False,
                "total": 2,
            },
        ),
        workspace_dir=tmp_path,
    )
    assert glob_result.affected_paths == ["src/a.py", "src/b.py"]
    assert glob_result.file_path == str((tmp_path / "src").resolve())
    assert glob_result.status == "completed"


def test_broken_arguments_json_preserves_raw_and_extracts_patch_paths(tmp_path):
    raw_arguments = (
        '{"input": "*** Begin Patch\\n'
        "*** Update File: src/broken.py\\n"
        '+pass\\n'
    )
    normalizer = DshToolEventNormalizer()
    call = normalizer.normalize_tool_call(
        _call_event("call-broken", "apply_patch", raw_arguments),
        workspace_dir=tmp_path,
    )
    assert call.arguments == {}
    assert call.raw_arguments == raw_arguments
    assert call.affected_paths == ["src/broken.py"]
    assert call.file_path == str((tmp_path / "src/broken.py").resolve())


def test_synthetic_tool_result_without_call_is_normalized_by_its_call_id():
    normalizer = DshToolEventNormalizer()
    result = normalizer.normalize_tool_result(
        _result_event(
            "synthetic-missing-call",
            "Error: tool call aborted before dispatch",
            is_error=True,
            error={
                "name": "ToolOutcomeUnknownError",
                "code": "TOOL_OUTCOME_UNKNOWN",
            },
        )
    )
    assert result.call_id == "synthetic-missing-call"
    assert result.status == "error"
    assert result.is_error is True
    assert result.error_code == "TOOL_OUTCOME_UNKNOWN"
    assert result.error_name == "ToolOutcomeUnknownError"
    assert result.tool_name == ""
    assert result.duration_ms is None


def test_parallel_results_are_paired_by_call_id_and_use_call_times(tmp_path):
    normalizer = DshToolEventNormalizer()
    normalizer.normalize_tool_call(
        _call_event("call-a", "read", {"file_path": "a.txt"}, time_ms=1000),
        workspace_dir=tmp_path,
    )
    normalizer.normalize_tool_call(
        _call_event("call-b", "read", {"file_path": "b.txt"}, time_ms=1001),
        workspace_dir=tmp_path,
    )
    result_b = normalizer.normalize_tool_result(
        _result_event("call-b", "body-b", time_ms=1050),
        workspace_dir=tmp_path,
    )
    result_a = normalizer.normalize_tool_result(
        _result_event("call-a", "body-a", time_ms=1150),
        workspace_dir=tmp_path,
    )
    assert result_b.call_id == "call-b"
    assert result_b.file_path == str((tmp_path / "b.txt").resolve())
    assert result_b.duration_ms == 49
    assert result_a.call_id == "call-a"
    assert result_a.file_path == str((tmp_path / "a.txt").resolve())
    assert result_a.duration_ms == 150


def test_result_does_not_consume_pending_call_from_other_session():
    normalizer = DshToolEventNormalizer()
    normalizer.normalize_tool_call(
        _call_event("call-shared", "read", {"file_path": "a.txt"}, turn=1),
        session_id="session-a",
    )
    foreign_result = normalizer.normalize_tool_result(
        _result_event("call-shared", "foreign", turn=1),
        session_id="session-b",
    )
    assert foreign_result.tool_name == ""
    assert foreign_result.duration_ms is None
    assert normalizer.pending_call_ids == ("call-shared",)

    matched_result = normalizer.normalize_tool_result(
        _result_event("call-shared", "matched", turn=1),
        session_id="session-a",
    )
    assert matched_result.tool_name == "read"
    assert normalizer.pending_call_ids == ()


def test_public_parsing_helpers():
    assert parse_tool_arguments('{"a": 1}') == ({"a": 1}, '{"a": 1}')
    assert parse_tool_arguments("{broken") == ({}, "{broken")
    assert extract_apply_patch_paths(
        "*** Add File: a.py\n+x\n*** Update File: b.py\n*** Move to: c.py\n"
    ) == ["a.py", "b.py", "c.py"]
    assert detect_test_run_command("python -m pytest -q") is True
    assert detect_test_run_command("npm run test:unit") is True
    assert detect_test_run_command("cargo test") is True
    assert detect_test_run_command("echo pytest") is True
    assert detect_test_run_command("git status") is False


def test_apply_patch_result_without_call_uses_meta_diff_path(tmp_path):
    normalizer = DshToolEventNormalizer()
    result = normalizer.normalize_tool_result(
        _result_event(
            "orphan-patch",
            "Success. Updated the following files:\nM src/x.py",
            is_error=False,
            meta={
                "diffs": [
                    {"path": "src/x.py", "oldText": "old", "newText": "new"}
                ],
                "stopped": False,
            },
        ),
        workspace_dir=tmp_path,
    )
    assert result.status == "completed"
    assert result.affected_paths == ["src/x.py"]
    assert result.file_path == str((tmp_path / "src/x.py").resolve())

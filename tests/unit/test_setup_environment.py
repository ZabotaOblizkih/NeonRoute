import json
from pathlib import Path
from scripts import setup_environment
from services.integrity_service import is_path_in_integrity_perimeter


def test_setup_environment_deps_online_and_offline_wheels(tmp_path, monkeypatch):
    (tmp_path / "requirements.txt").write_text("requests>=2.31.0\n", encoding="utf-8")
    recorded_cmds = []

    def fake_run(cmd, cwd, env):
        recorded_cmds.append(list(cmd))
        return 0

    monkeypatch.setattr(setup_environment, "_run_subprocess", fake_run)

    # 1. Online mode
    rc_online = setup_environment.main(["--step", "deps", "--base-dir", str(tmp_path)])
    assert rc_online == 0
    assert len(recorded_cmds) == 1
    assert "-r" in recorded_cmds[0]
    assert "--no-index" not in recorded_cmds[0]

    state_file = tmp_path / "logs" / "install_state.json"
    assert state_file.is_file()
    state_data = json.loads(state_file.read_text(encoding="utf-8"))
    assert state_data["steps"]["deps"]["status"] == "ok"

    # 2. Offline wheels mode
    wheels_dir = tmp_path / "wheels"
    wheels_dir.mkdir()
    (wheels_dir / "requests-2.31.0-py3-none-any.whl").write_bytes(b"whl")
    recorded_cmds.clear()

    rc_offline = setup_environment.main(["--step", "deps", "--base-dir", str(tmp_path)])
    assert rc_offline == 0
    assert "--no-index" in recorded_cmds[0]
    assert "--find-links" in recorded_cmds[0]


def test_setup_environment_llama_error_writes_state_and_returns_nonzero(tmp_path, monkeypatch):
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "download_llama_server.py").write_text("# stub", encoding="utf-8")

    monkeypatch.setattr(setup_environment, "_run_subprocess", lambda cmd, cwd, env: 2)

    rc = setup_environment.main(["--step", "llama", "--base-dir", str(tmp_path)])
    assert rc == 2

    state_data = json.loads((tmp_path / "logs" / "install_state.json").read_text(encoding="utf-8"))
    assert state_data["steps"]["llama"]["status"] == "error"
    assert state_data["steps"]["llama"]["exit_code"] == 2
    assert "llama-server.exe" in state_data["steps"]["llama"]["detail"]


def test_setup_environment_voice_step_runs_pip_and_downloader(tmp_path, monkeypatch):
    (tmp_path / "requirements-voice.txt").write_text("scipy>=1.10.0\n", encoding="utf-8")
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "download_voice_models.py").write_text("# stub", encoding="utf-8")

    recorded_cmds = []

    def fake_run(cmd, cwd, env):
        recorded_cmds.append(list(cmd))
        return 0

    monkeypatch.setattr(setup_environment, "_run_subprocess", fake_run)

    rc = setup_environment.main(["--step", "voice", "--base-dir", str(tmp_path)])
    assert rc == 0
    assert len(recorded_cmds) == 2
    assert "torch" in recorded_cmds[0]
    assert "download_voice_models.py" in recorded_cmds[1][1]
    assert "--with-ffmpeg" in recorded_cmds[1]


def test_integrity_perimeter_includes_setup_and_voice_requirements():
    assert is_path_in_integrity_perimeter("scripts/setup_environment.py")
    assert is_path_in_integrity_perimeter("requirements-voice.txt")


def test_parse_pip_progress_line_extracts_speed_and_package():
    pkg, text = setup_environment._parse_pip_progress_line(
        "Downloading PyQt6_Qt6-6.7.3-py3-none-win_amd64.whl (62.5 MB)", ""
    )
    assert pkg == "PyQt6_Qt6"
    assert "Скачивание PyQt6_Qt6 (62.5 MB)" in text

    pkg, text = setup_environment._parse_pip_progress_line(
        "   ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 12.4/62.5 MB 4.8 MB/s eta 0:00:11", pkg
    )
    assert "PyQt6_Qt6: 12.4/62.5 МБ — 4.8 МБ/с • ост. 00:11" == text


def test_setup_environment_writes_done_file_and_progress_env(tmp_path, monkeypatch):
    (tmp_path / "requirements.txt").write_text("requests>=2.31.0\n", encoding="utf-8")
    seen_env = {}

    def fake_run(cmd, cwd, env):
        seen_env.update(env)
        return 0

    monkeypatch.setattr(setup_environment, "_run_subprocess", fake_run)

    prog_file = tmp_path / "logs" / "progress.txt"
    done_file = tmp_path / "logs" / "done.txt"
    pid_file = tmp_path / "logs" / "pid.txt"
    rc = setup_environment.main([
        "--step", "deps",
        "--base-dir", str(tmp_path),
        "--progress-file", str(prog_file),
        "--done-file", str(done_file),
        "--pid-file", str(pid_file),
    ])
    assert rc == 0
    assert seen_env.get("NEONROUTE_INSTALL_PROGRESS_FILE") == str(prog_file.resolve())
    assert done_file.read_text(encoding="utf-8").strip() == "0"
    assert not pid_file.exists()

"""
Isolated unit tests for:
1. Forge --ad-no-huggingface extension guard and ordered flag deduplication.
2. forge_launcher.bat single-pass argument forwarding (no COMMANDLINE_ARGS=%* duplication).
3. Graceful ServerState.STOPPED handling on empty model "" during LLM cold start.
4. Path-based Forge process matching without hardcoded neyroGPD marker.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from services.art_director.vram_policy import resolve_forge_startup_flags
from services.forge_downloader import create_forge_launcher_bat
from services.process_manager import ProcessManager, ServerState
from services.server_config import ServerConfigResolver


def _make_mock_forge_tree(root: Path, with_adetailer: bool = False, builtin: bool = False) -> Path:
    webui = root / "webui"
    (webui / "modules").mkdir(parents=True, exist_ok=True)
    (webui / "launch.py").write_text("print('launch')", encoding="utf-8")
    (webui / "modules" / "cmd_args.py").write_text("--api --nowebui", encoding="utf-8")
    ext_parent = webui / ("extensions-builtin" if builtin else "extensions")
    ext_parent.mkdir(parents=True, exist_ok=True)
    if with_adetailer:
        ad_scripts = ext_parent / "adetailer" / "scripts"
        ad_scripts.mkdir(parents=True, exist_ok=True)
        (ad_scripts / "!adetailer.py").write_text("# adetailer", encoding="utf-8")
    (root / "forge_launcher.bat").write_text("@echo off\npython.exe launch.py %*\n", encoding="utf-8")
    return root


def test_ad_no_huggingface_omitted_when_adetailer_missing(tmp_path, monkeypatch):
    """При отсутствии расширения adetailer флаг --ad-no-huggingface не передаётся даже при настройке True."""
    forge_dir = _make_mock_forge_tree(tmp_path / "forge_no_ad", with_adetailer=False)
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: {"forge_ad_no_huggingface": True})

    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_dir,
        launcher_path=forge_dir / "forge_launcher.bat",
        skip_install=True,
        allow_nowebui=True,
    )

    assert "--ad-no-huggingface" not in flags
    assert meta["ad_no_huggingface"] is False
    assert meta["ad_no_huggingface_setting"] is True


@pytest.mark.parametrize("builtin", [False, True])
def test_ad_no_huggingface_present_once_when_adetailer_installed(tmp_path, monkeypatch, builtin):
    """При наличии расширения adetailer (extensions или extensions-builtin) флаг добавляется ровно 1 раз."""
    forge_dir = _make_mock_forge_tree(tmp_path / "forge_with_ad", with_adetailer=True, builtin=builtin)
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: {"forge_ad_no_huggingface": True})

    flags, meta = resolve_forge_startup_flags(
        forge_root=forge_dir,
        launcher_path=forge_dir / "forge_launcher.bat",
        extra_args=["--ad-no-huggingface", "--api"],
        skip_install=True,
        allow_nowebui=True,
    )

    assert flags.count("--ad-no-huggingface") == 1
    assert flags.count("--api") == 1
    assert meta["ad_no_huggingface"] is True


def test_resolve_forge_startup_flags_ordered_deduplication(tmp_path, monkeypatch):
    """Все аргументы запуска дедуплицируются с сохранением порядка."""
    forge_dir = _make_mock_forge_tree(tmp_path / "forge_dedup", with_adetailer=True)
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: {"forge_ad_no_huggingface": True})

    flags, _ = resolve_forge_startup_flags(
        forge_root=forge_dir,
        launcher_path=forge_dir / "forge_launcher.bat",
        extra_args=["--api", "--listen", "--skip-install", "--ad-no-huggingface", "--custom-flag", "--custom-flag", "--nowebui"],
        skip_install=True,
        allow_nowebui=True,
    )

    assert len(flags) == len(set(flags))
    assert flags.count("--custom-flag") == 1
    assert flags.index("--api") < flags.index("--custom-flag")


def test_create_forge_launcher_bat_no_double_commandline_args(tmp_path):
    """При непустом %~1 лаунчер очищает COMMANDLINE_ARGS и передаёт флаги только через %*."""
    forge_dir = tmp_path / "custom_forge"
    (forge_dir / "webui").mkdir(parents=True)
    (forge_dir / "webui" / "launch.py").write_text("print('ok')", encoding="utf-8")

    bat = create_forge_launcher_bat(forge_dir)
    content = bat.read_text(encoding="utf-8")

    assert "set COMMANDLINE_ARGS=%*" not in content
    assert "set COMMANDLINE_ARGS=\r\n" in content or "set COMMANDLINE_ARGS=\n" in content
    assert "python.exe launch.py %*" in content


def test_empty_model_cold_start_stays_stopped_not_error(tmp_path, monkeypatch):
    """Пустая строка '' модели на холодном старте переводит ProcessManager в STOPPED без ERROR и без автоподбора."""
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    some_gguf = models_dir / "unselected.gguf"
    some_gguf.write_bytes(b"GGUF" + b"\x00" * 64)

    monkeypatch.setattr("config.LOCAL_MODELS_DIR", models_dir)
    monkeypatch.setattr(ServerConfigResolver, "load_ini", staticmethod(lambda: {"host": "127.0.0.1", "port": 1234, "default_model": ""}))
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: {"assistant_model_name": "", "active_model": ""})

    # resolve_model_path с allow_empty_fallback=False не подменяет "" первой попавшейся моделью
    assert ServerConfigResolver.resolve_model_path("", allow_empty_fallback=False) is None

    pm = ProcessManager()
    pm.has_headless_server = lambda: True
    pm.is_lm_studio_running = lambda: False

    ok = pm.start_llama_server_sync(model_identifier="")
    assert ok is False
    assert pm.server_state == ServerState.STOPPED

    pm._run_lms_start()
    assert pm.server_state == ServerState.STOPPED


def test_is_managed_forge_process_uses_configured_paths_not_neyrogpd(tmp_path, monkeypatch):
    """Проверка принадлежности процесса опирается на настроенный FORGE_ROOT_DIR, а не на жёсткий маркер neyrogpd."""
    import config

    custom_root = tmp_path / "CustomForgeDir"
    custom_root.mkdir()
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", custom_root)
    monkeypatch.setattr(config, "FORGE_LAUNCHER_PATH", custom_root / "forge_launcher.bat")

    assert ProcessManager._is_managed_forge_process(["python.exe", str(custom_root / "webui" / "launch.py"), "--api"]) is True
    assert ProcessManager._is_managed_forge_process(["python.exe", "C:\\neyroGPD\\webui\\launch.py", "--api"]) is False

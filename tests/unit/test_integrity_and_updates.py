"""
tests/unit/test_integrity_and_updates.py
========================================
Изолированные тесты для:
- генерации release_manifest.json без самохэширования и с детерминированным aggregate_hash;
- единого периметра целостности и исключений (config.json, server_config.ini, logs/, кэши);
- чтения hotfix.md без перезаписи;
- 3-way анализа обновлений (L==B, конфликт L!=B, B is None);
- выборочного применения обновлений из ZIP со снятием префикса NeonRoute_v{version}/,
  защитой от Zip Slip, созданием .bak и обработкой PermissionError / warn-only.
"""

import json
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from scripts.build_release import (
    assemble_release,
    prompt_interactive_versioning,
    read_hotfix_section,
)
from services.integrity_service import (
    FileUpdateStatus,
    MANIFEST_FILENAME,
    analyze_three_way_updates,
    apply_selective_update_from_zip,
    build_release_manifest,
    compute_aggregate_hash,
    compute_file_sha256,
    is_path_in_integrity_perimeter,
    load_local_manifest,
    save_local_manifest,
    verify_local_integrity,
)


def test_aggregate_hash_deterministic_and_excludes_manifest():
    files_a = {
        "ui\\main_window.py": {"sha256": "aaaa", "size": 10},
        "main.py": {"sha256": "bbbb", "size": 20},
        MANIFEST_FILENAME: {"sha256": "cccc", "size": 99},
    }
    files_b = {
        "main.py": {"sha256": "bbbb", "size": 20},
        "ui/main_window.py": {"sha256": "aaaa", "size": 10},
    }
    assert compute_aggregate_hash(files_a) == compute_aggregate_hash(files_b)


def test_perimeter_exclusions():
    assert is_path_in_integrity_perimeter("main.py") is True
    assert is_path_in_integrity_perimeter("services/integrity_service.py") is True
    assert is_path_in_integrity_perimeter("data/model_presets_catalog.json") is True

    # Исключения
    assert is_path_in_integrity_perimeter("config.json") is False
    assert is_path_in_integrity_perimeter("server_config.ini") is False
    assert is_path_in_integrity_perimeter("release_manifest.json") is False
    assert is_path_in_integrity_perimeter("logs/neonroute.log") is False
    assert is_path_in_integrity_perimeter("data/memory.db") is False
    assert is_path_in_integrity_perimeter("data/cache/thumb.png") is False
    assert is_path_in_integrity_perimeter("data/user_personas.json") is False
    assert is_path_in_integrity_perimeter("core/__pycache__/x.pyc") is False
    assert is_path_in_integrity_perimeter("hotfix_v098/apply.bat") is False
    assert is_path_in_integrity_perimeter("../secret.txt") is False


def test_build_release_manifest_no_self_hash(tmp_path):
    (tmp_path / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (tmp_path / "services").mkdir()
    (tmp_path / "services" / "a.py").write_text("x = 1\n", encoding="utf-8")
    # Пользовательские / исключённые файлы не должны попадать в манифест
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    (tmp_path / "server_config.ini").write_text("[PATHS]\n", encoding="utf-8")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "app.log").write_text("log", encoding="utf-8")
    (tmp_path / MANIFEST_FILENAME).write_text("{}", encoding="utf-8")

    manifest = build_release_manifest(tmp_path, app_version="0.9.8.9-beta")
    assert manifest["app_version"] == "0.9.8.9-beta"
    assert manifest["tag"] == "v0.9.8.9-beta"
    assert MANIFEST_FILENAME not in manifest["files"]
    assert "config.json" not in manifest["files"]
    assert "server_config.ini" not in manifest["files"]
    assert "logs/app.log" not in manifest["files"]
    assert "main.py" in manifest["files"]
    assert "services/a.py" in manifest["files"]


def test_hotfix_md_not_modified_and_section_read_only(tmp_path):
    cfg = tmp_path / "config.py"
    cfg.write_text('APP_VERSION = "0.9.8.8-beta"\n', encoding="utf-8")

    hotfix = tmp_path / "hotfix.md"
    original_hotfix = (
        "# История изменений\n\n"
        "## v0.9.8.9-beta (2026-11-25)\n\n- Добавлен контроль целостности\n- Исправлен баг\n\n"
        "## v0.9.8.8-beta (2026-11-20)\n\n- Старый релиз\n"
    )
    hotfix.write_text(original_hotfix, encoding="utf-8")

    with patch("sys.stdin.isatty", return_value=True), \
         patch("builtins.input", side_effect=["0.9.8.9-beta", "- test", ""]):
        new_ver, _ = prompt_interactive_versioning(tmp_path, non_interactive=False)

    assert new_ver == "0.9.8.9-beta"
    assert hotfix.read_text(encoding="utf-8") == original_hotfix

    section = read_hotfix_section(hotfix, "0.9.8.9-beta")
    assert "Добавлен контроль целостности" in section
    assert "Старый релиз" not in section
    assert read_hotfix_section(hotfix, "9.9.9") == ""
    assert read_hotfix_section(tmp_path / "missing.md", "0.9.8.9-beta") == ""


def test_warn_only_missing_manifest_and_mismatch(tmp_path, caplog):
    (tmp_path / "main.py").write_text("print(1)\n", encoding="utf-8")

    # 1. Отсутствующий манифест -> не падает
    report_missing = verify_local_integrity(tmp_path, log_warnings=True)
    assert report_missing.manifest_present is False
    assert report_missing.mismatches == []

    # 2. Несовпадение хэша -> WARNING в лог, но без исключений
    manifest = build_release_manifest(tmp_path, app_version="0.9.8.9-beta")
    (tmp_path / MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "main.py").write_text("print(2)\n", encoding="utf-8")

    with caplog.at_level("WARNING"):
        report_bad = verify_local_integrity(tmp_path, log_warnings=True)

    assert report_bad.manifest_present is True
    assert len(report_bad.mismatches) == 1
    assert report_bad.mismatches[0][0] == "main.py"
    assert "[HASH MISMATCH] main.py:" in caplog.text


def test_three_way_analysis_and_selective_apply(tmp_path):
    # Подготовка локальной базы (версия 0.9.8.8-beta)
    (tmp_path / "main.py").write_text("v1\n", encoding="utf-8")
    (tmp_path / "config.py").write_text('APP_VERSION = "0.9.8.8-beta"\n', encoding="utf-8")
    local_manifest = build_release_manifest(tmp_path, app_version="0.9.8.8-beta")
    (tmp_path / MANIFEST_FILENAME).write_text(json.dumps(local_manifest), encoding="utf-8")

    # Пользователь локально изменил config.py
    (tmp_path / "config.py").write_text('APP_VERSION = "0.9.8.8-beta"\nCUSTOM = 1\n', encoding="utf-8")

    # Удалённый релиз 0.9.8.9-beta изменил оба файла + добавил utils/new_mod.py
    remote_root = tmp_path / "_remote_src"
    remote_root.mkdir()
    (remote_root / "main.py").write_text("v2\n", encoding="utf-8")
    (remote_root / "config.py").write_text('APP_VERSION = "0.9.8.9-beta"\n', encoding="utf-8")
    (remote_root / "utils").mkdir()
    (remote_root / "utils" / "new_mod.py").write_text("new = True\n", encoding="utf-8")
    remote_manifest = build_release_manifest(remote_root, app_version="0.9.8.9-beta")

    report = analyze_three_way_updates(tmp_path, remote_manifest, local_manifest=local_manifest)
    by_path = {e.rel_path: e for e in report.entries}

    assert by_path["main.py"].status == FileUpdateStatus.UPDATE_SAFE
    assert by_path["main.py"].default_checked is True

    assert by_path["utils/new_mod.py"].status == FileUpdateStatus.UPDATE_SAFE
    assert by_path["utils/new_mod.py"].default_checked is True

    assert by_path["config.py"].status == FileUpdateStatus.CONFLICT_LOCAL
    assert by_path["config.py"].default_checked is False

    # Сценарий B is None
    report_no_base = analyze_three_way_updates(tmp_path, remote_manifest, local_manifest=None)
    # force B=None by passing a dir without manifest
    no_base_dir = tmp_path / "_no_base"
    no_base_dir.mkdir()
    (no_base_dir / "main.py").write_text("custom\n", encoding="utf-8")
    r_nb = analyze_three_way_updates(no_base_dir, remote_manifest)
    nb_map = {e.rel_path: e for e in r_nb.entries}
    assert nb_map["main.py"].status == FileUpdateStatus.NO_BASE_DIFF
    assert nb_map["main.py"].default_checked is False

    # Собираем ZIP с префиксом NeonRoute_v0.9.8.9-beta/ и Zip Slip записью
    zip_path = tmp_path / "NeonRoute_v0.9.8.9-beta.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("NeonRoute_v0.9.8.9-beta/main.py", "v2\n")
        zf.writestr("NeonRoute_v0.9.8.9-beta/config.py", 'APP_VERSION = "0.9.8.9-beta"\n')
        zf.writestr("NeonRoute_v0.9.8.9-beta/utils/new_mod.py", "new = True\n")
        zf.writestr("../../evil.txt", "pwned")

    # Применяем только main.py и config.py (явно выбранный конфликт -> должен создать .bak)
    res = apply_selective_update_from_zip(
        zip_path=zip_path,
        base_dir=tmp_path,
        selected_files=["main.py", "config.py"],
        remote_manifest=remote_manifest,
        entry_map=by_path,
    )
    assert sorted(res.applied_files) == ["config.py", "main.py"]
    assert len(res.backup_files) == 1
    assert not (tmp_path.parent / "evil.txt").exists()
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "v2\n"
    assert res.manifest_updated is True


def test_selective_apply_handles_permission_error(tmp_path):
    (tmp_path / "main.py").write_text("v1\n", encoding="utf-8")
    (tmp_path / "config.py").write_text("c1\n", encoding="utf-8")

    remote_root = tmp_path / "_r"
    remote_root.mkdir()
    (remote_root / "main.py").write_text("v2\n", encoding="utf-8")
    (remote_root / "config.py").write_text("c2\n", encoding="utf-8")
    remote_manifest = build_release_manifest(remote_root, app_version="0.9.8.9-beta")

    zip_path = tmp_path / "upd.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("NeonRoute_v0.9.8.9-beta/main.py", "v2\n")
        zf.writestr("NeonRoute_v0.9.8.9-beta/config.py", "c2\n")

    orig_replace = __import__("os").replace

    def fake_replace(src, dst):
        if Path(dst).name == "main.py":
            raise PermissionError("WinError 32 mock")
        return orig_replace(src, dst)

    with patch("services.integrity_service.os.replace", side_effect=fake_replace):
        res = apply_selective_update_from_zip(
            zip_path=zip_path,
            base_dir=tmp_path,
            selected_files=["main.py", "config.py"],
            remote_manifest=remote_manifest,
        )

    assert res.locked_files == ["main.py"]
    assert res.applied_files == ["config.py"]
    assert (tmp_path / "config.py").read_text(encoding="utf-8") == "c2\n"


def test_selective_apply_syncs_manifest_from_archive_and_prunes_removed_files(tmp_path):
    """После обновления локальный release_manifest.json синхронизируется с архивом/релизом."""
    (tmp_path / "main.py").write_bytes(b"v1\n")
    (tmp_path / "config.py").write_bytes(b"same\n")
    (tmp_path / "obsolete.py").write_bytes(b"old\n")
    old_manifest = build_release_manifest(tmp_path, app_version="0.9.8.0-beta")
    save_local_manifest(tmp_path, old_manifest)

    # Удаляем obsolete.py локально (или он удалён в новом релизе)
    (tmp_path / "obsolete.py").unlink()

    remote_root = tmp_path / "_remote_v2"
    remote_root.mkdir()
    (remote_root / "main.py").write_bytes(b"v2\n")
    (remote_root / "config.py").write_bytes(b"same\n")
    archive_manifest = build_release_manifest(remote_root, app_version="0.9.9.0-beta")

    zip_path = tmp_path / "NeonRoute_v0.9.9.0-beta.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("NeonRoute_v0.9.9.0-beta/main.py", "v2\n")
        zf.writestr("NeonRoute_v0.9.9.0-beta/config.py", "same\n")
        zf.writestr(
            "NeonRoute_v0.9.9.0-beta/release_manifest.json",
            __import__("json").dumps(archive_manifest, ensure_ascii=False, indent=2),
        )

    res = apply_selective_update_from_zip(
        zip_path=zip_path,
        base_dir=tmp_path,
        selected_files=["main.py"],
        remote_manifest=archive_manifest,
    )
    assert res.applied_files == ["main.py"]
    assert res.manifest_updated is True

    updated_local = load_local_manifest(tmp_path)
    assert updated_local is not None
    assert updated_local["app_version"] == "0.9.9.0-beta"
    assert updated_local["aggregate_hash"] == archive_manifest["aggregate_hash"]
    assert "obsolete.py" not in updated_local["files"]
    assert "config.py" in updated_local["files"]

    report = verify_local_integrity(tmp_path, log_warnings=False)
    assert report.mismatches == []


def test_resolve_effective_app_version_prefers_newer_manifest(tmp_path):
    """config.resolve_effective_app_version берёт версию из манифеста, только если она новее."""
    from config import resolve_effective_app_version

    save_local_manifest(tmp_path, {"app_version": "0.9.9.1-beta", "files": {}})
    assert resolve_effective_app_version(tmp_path, "0.9.9.0-beta") == "0.9.9.1-beta"

    # Старый манифест не должен откатывать более новую версию из config.py
    save_local_manifest(tmp_path, {"app_version": "0.9.8.0-beta", "files": {}})
    assert resolve_effective_app_version(tmp_path, "0.9.9.0-beta") == "0.9.9.0-beta"


def test_atomic_code_bundle_expands_all_py_files(tmp_path):
    """При atomic_code=True выбор одного .py-файла подтягивает все изменённые .py-файлы (включая config.py)."""
    (tmp_path / "main.py").write_text("v1\n", encoding="utf-8")
    (tmp_path / "config.py").write_text('APP_VERSION = "0.9.8.9-beta"\n', encoding="utf-8")
    (tmp_path / "services").mkdir()
    (tmp_path / "services" / "llama_downloader.py").write_text("old\n", encoding="utf-8")
    old_manifest = build_release_manifest(tmp_path, app_version="0.9.8.9-beta")
    save_local_manifest(tmp_path, old_manifest)

    # Локально изменён config.py (CONFLICT_LOCAL)
    (tmp_path / "config.py").write_text('APP_VERSION = "0.9.8.9-beta"\nCUSTOM = 1\n', encoding="utf-8")

    remote_root = tmp_path / "_remote"
    remote_root.mkdir()
    (remote_root / "main.py").write_text("v2\n", encoding="utf-8")
    (remote_root / "config.py").write_text('APP_VERSION = "0.9.9.0-beta"\nCUSTOM_BIN_PRISM_DIR = "bin/prismml"\n', encoding="utf-8")
    (remote_root / "services").mkdir()
    (remote_root / "services" / "llama_downloader.py").write_text("new\n", encoding="utf-8")
    remote_manifest = build_release_manifest(remote_root, app_version="0.9.9.0-beta")

    report = analyze_three_way_updates(tmp_path, remote_manifest, local_manifest=old_manifest)
    entry_map = {e.rel_path: e for e in report.entries}

    zip_path = tmp_path / "NeonRoute_v0.9.9.0-beta.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("NeonRoute_v0.9.9.0-beta/main.py", "v2\n")
        zf.writestr(
            "NeonRoute_v0.9.9.0-beta/config.py",
            'APP_VERSION = "0.9.9.0-beta"\nCUSTOM_BIN_PRISM_DIR = "bin/prismml"\n',
        )
        zf.writestr("NeonRoute_v0.9.9.0-beta/services/llama_downloader.py", "new\n")

    res = apply_selective_update_from_zip(
        zip_path=zip_path,
        base_dir=tmp_path,
        selected_files=["services/llama_downloader.py"],
        remote_manifest=remote_manifest,
        entry_map=entry_map,
        atomic_code=True,
        atomic_rollback=True,
    )

    assert sorted(res.applied_files) == ["config.py", "main.py", "services/llama_downloader.py"]
    assert sorted(res.auto_added_code_files) == ["config.py", "main.py"]
    assert res.rolled_back is False
    assert "CUSTOM_BIN_PRISM_DIR" in (tmp_path / "config.py").read_text(encoding="utf-8")
    assert len(res.backup_files) == 1


def test_atomic_rollback_on_permission_error_leaves_app_unchanged(tmp_path):
    """При atomic_rollback=True блокировка одного файла откатывает все уже применённые файлы и не трогает манифест."""
    (tmp_path / "config.py").write_text("old_cfg\n", encoding="utf-8")
    (tmp_path / "main.py").write_text("old_main\n", encoding="utf-8")
    old_manifest = build_release_manifest(tmp_path, app_version="0.9.8.9-beta")
    save_local_manifest(tmp_path, old_manifest)

    remote_root = tmp_path / "_r"
    remote_root.mkdir()
    (remote_root / "config.py").write_text("new_cfg\n", encoding="utf-8")
    (remote_root / "main.py").write_text("new_main\n", encoding="utf-8")
    (remote_root / "new_mod.py").write_text("brand_new\n", encoding="utf-8")
    remote_manifest = build_release_manifest(remote_root, app_version="0.9.9.0-beta")

    zip_path = tmp_path / "upd.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("NeonRoute_v0.9.9.0-beta/config.py", "new_cfg\n")
        zf.writestr("NeonRoute_v0.9.9.0-beta/main.py", "new_main\n")
        zf.writestr("NeonRoute_v0.9.9.0-beta/new_mod.py", "brand_new\n")

    orig_replace = __import__("os").replace

    def fake_replace(src, dst):
        if Path(dst).name == "main.py":
            raise PermissionError("WinError 32 mock")
        return orig_replace(src, dst)

    with patch("services.integrity_service.os.replace", side_effect=fake_replace):
        res = apply_selective_update_from_zip(
            zip_path=zip_path,
            base_dir=tmp_path,
            selected_files=["config.py", "main.py", "new_mod.py"],
            remote_manifest=remote_manifest,
            atomic_rollback=True,
        )

    assert res.rolled_back is True
    assert res.applied_files == []
    assert res.locked_files == ["main.py"]
    assert res.manifest_updated is False
    assert (tmp_path / "config.py").read_text(encoding="utf-8") == "old_cfg\n"
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "old_main\n"
    assert not (tmp_path / "new_mod.py").exists()
    assert load_local_manifest(tmp_path)["app_version"] == "0.9.8.9-beta"


def test_verify_local_integrity_detects_version_desync(tmp_path, caplog):
    """verify_local_integrity фиксирует рассинхрон версий между config.py и release_manifest.json."""
    (tmp_path / "main.py").write_text("print(1)\n", encoding="utf-8")
    manifest = build_release_manifest(tmp_path, app_version="0.9.9.0-beta")
    save_local_manifest(tmp_path, manifest)

    with caplog.at_level("WARNING"):
        rep = verify_local_integrity(tmp_path, log_warnings=True, code_version="0.9.8.9-beta")

    assert rep.manifest_present is True
    assert rep.mismatches == []
    assert rep.version_mismatch == ("0.9.8.9-beta", "0.9.9.0-beta")
    assert "Рассинхрон версий" in caplog.text


def test_llama_downloader_safe_fallback_without_custom_bin_prism_dir(monkeypatch):
    """Даже при отсутствии config.CUSTOM_BIN_PRISM_DIR модуль services.llama_downloader не падает."""
    import importlib
    import config as cfg
    import services.llama_downloader as ld

    monkeypatch.delattr(cfg, "CUSTOM_BIN_PRISM_DIR", raising=False)
    reloaded = importlib.reload(ld)
    try:
        assert reloaded.SERVER_PROFILES["prismml"]["target_dir"] == cfg.LOCAL_BIN_DIR / "prismml"
    finally:
        monkeypatch.undo()
        importlib.reload(ld)


def test_rollback_to_previous_version_restores_files_and_manifest(tmp_path):
    """Сохранение снимка при обновлении позволяет одной кнопкой откатиться к предыдущей версии."""
    from services.integrity_service import (
        get_rollback_snapshot_info,
        rollback_to_previous_version,
    )

    (tmp_path / "config.py").write_text('APP_VERSION = "0.9.8.9-beta"\n', encoding="utf-8")
    (tmp_path / "main.py").write_text("old_main\n", encoding="utf-8")
    old_manifest = build_release_manifest(tmp_path, app_version="0.9.8.9-beta")
    save_local_manifest(tmp_path, old_manifest)

    remote_root = tmp_path / "_remote"
    remote_root.mkdir()
    (remote_root / "config.py").write_text('APP_VERSION = "0.9.9.0-beta"\n', encoding="utf-8")
    (remote_root / "main.py").write_text("new_main\n", encoding="utf-8")
    (remote_root / "services").mkdir()
    (remote_root / "services" / "new_feature.py").write_text("x = 1\n", encoding="utf-8")
    remote_manifest = build_release_manifest(remote_root, app_version="0.9.9.0-beta")

    zip_path = tmp_path / "NeonRoute_v0.9.9.0-beta.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("NeonRoute_v0.9.9.0-beta/config.py", 'APP_VERSION = "0.9.9.0-beta"\n')
        zf.writestr("NeonRoute_v0.9.9.0-beta/main.py", "new_main\n")
        zf.writestr("NeonRoute_v0.9.9.0-beta/services/new_feature.py", "x = 1\n")
        zf.writestr(
            "NeonRoute_v0.9.9.0-beta/release_manifest.json",
            json.dumps(remote_manifest, ensure_ascii=False, indent=2),
        )

    res_upd = apply_selective_update_from_zip(
        zip_path=zip_path,
        base_dir=tmp_path,
        selected_files=["config.py", "main.py", "services/new_feature.py"],
        remote_manifest=remote_manifest,
        atomic_code=True,
        atomic_rollback=True,
        save_rollback_snapshot=True,
    )
    assert sorted(res_upd.applied_files) == ["config.py", "main.py", "services/new_feature.py"]
    assert (tmp_path / "services" / "new_feature.py").is_file()
    assert load_local_manifest(tmp_path)["app_version"] == "0.9.9.0-beta"

    snap_info = get_rollback_snapshot_info(tmp_path)
    assert snap_info is not None
    assert snap_info["previous_version"] == "0.9.8.9-beta"
    assert snap_info["target_version"] == "0.9.9.0-beta"

    res_rb = rollback_to_previous_version(tmp_path)
    assert res_rb.rolled_back is False
    assert sorted(res_rb.applied_files) == ["config.py", "main.py", "services/new_feature.py"]
    assert (tmp_path / "config.py").read_text(encoding="utf-8") == 'APP_VERSION = "0.9.8.9-beta"\n'
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "old_main\n"
    assert not (tmp_path / "services" / "new_feature.py").exists()
    assert load_local_manifest(tmp_path)["app_version"] == "0.9.8.9-beta"
    assert get_rollback_snapshot_info(tmp_path) is None


def test_staged_update_and_external_script_with_db_and_config_rollback(tmp_path):
    """
    Stage -> внешний scripts/apply_staged_update.py -> полный откат (код + config.json + memory.db).
    """
    import sqlite3
    from scripts.apply_staged_update import main as updater_main
    from services.integrity_service import (
        STAGING_DIR_REL,
        prepare_staged_update_from_zip,
    )

    # 1. Исходное состояние приложения (v0.9.8.9-beta)
    (tmp_path / "config.py").write_text('APP_VERSION = "0.9.8.9-beta"\n', encoding="utf-8")
    (tmp_path / "main.py").write_text("v1\n", encoding="utf-8")
    (tmp_path / "config.json").write_text('{"theme": "old"}', encoding="utf-8")
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "data" / "memory.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE t (x TEXT)")
        conn.execute("INSERT INTO t VALUES ('before_update')")
        conn.commit()
    finally:
        conn.close()
    (tmp_path / "data" / "models_cache.json").write_text('{"schema": 4}', encoding="utf-8")

    old_manifest = build_release_manifest(tmp_path, app_version="0.9.8.9-beta")
    save_local_manifest(tmp_path, old_manifest)

    # 2. Релиз v0.9.9.0-beta
    remote_root = tmp_path / "_remote"
    remote_root.mkdir()
    (remote_root / "config.py").write_text('APP_VERSION = "0.9.9.0-beta"\n', encoding="utf-8")
    (remote_root / "main.py").write_text("v2\n", encoding="utf-8")
    remote_manifest = build_release_manifest(remote_root, app_version="0.9.9.0-beta")

    zip_path = tmp_path / "NeonRoute_v0.9.9.0-beta.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("NeonRoute_v0.9.9.0-beta/config.py", 'APP_VERSION = "0.9.9.0-beta"\n')
        zf.writestr("NeonRoute_v0.9.9.0-beta/main.py", "v2\n")
        zf.writestr(
            "NeonRoute_v0.9.9.0-beta/release_manifest.json",
            json.dumps(remote_manifest, ensure_ascii=False, indent=2),
        )

    # 3. Stage не должен трогать живые файлы
    stage_res = prepare_staged_update_from_zip(
        zip_path=zip_path,
        base_dir=tmp_path,
        selected_files=["config.py", "main.py"],
        remote_manifest=remote_manifest,
        atomic_code=True,
    )
    assert stage_res.staged is True
    assert sorted(stage_res.applied_files) == ["config.py", "main.py"]
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "v1\n"
    assert (tmp_path / STAGING_DIR_REL / "staging_meta.json").is_file()

    # 4. Внешний скрипт применяет staged-обновление
    rc = updater_main(["--base-dir", str(tmp_path), "--mode", "update"])
    assert rc == 0
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "v2\n"
    assert load_local_manifest(tmp_path)["app_version"] == "0.9.9.0-beta"
    assert not (tmp_path / STAGING_DIR_REL).exists()

    # 5. Имитируем изменения в БД и конфиге уже в новой версии
    (tmp_path / "config.json").write_text('{"theme": "new_corrupted"}', encoding="utf-8")
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("INSERT INTO t VALUES ('after_update')")
        conn.commit()
    finally:
        conn.close()
    (tmp_path / "data" / "models_cache.json").write_text('{"schema": 5}', encoding="utf-8")

    # 6. Внешний скрипт откатывает всё назад (код + config.json + memory.db, models_cache сброшен)
    rc_rb = updater_main(["--base-dir", str(tmp_path), "--mode", "rollback"])
    assert rc_rb == 0
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "v1\n"
    assert (tmp_path / "config.json").read_text(encoding="utf-8") == '{"theme": "old"}'
    assert not (tmp_path / "data" / "models_cache.json").exists()
    conn = sqlite3.connect(str(db_path))
    try:
        rows = [r[0] for r in conn.execute("SELECT x FROM t").fetchall()]
    finally:
        conn.close()
    assert rows == ["before_update"]


def test_analyze_three_way_ignores_tag_mismatch_when_aggregate_hash_identical(tmp_path):
    """При совпадении aggregate_hash цикл обновлений не запускается даже при разном tag."""
    (tmp_path / "main.py").write_text("same\n", encoding="utf-8")
    local_m = build_release_manifest(tmp_path, app_version="0.9.9.0-beta")
    save_local_manifest(tmp_path, local_m)

    remote_m = dict(local_m)
    remote_m["app_version"] = "0.9.9.0-hotfix"
    remote_m["tag"] = "v0.9.9.0-hotfix"

    rep = analyze_three_way_updates(tmp_path, remote_m, local_manifest=local_m)
    assert rep.is_up_to_date is True
    assert rep.entries == []


def test_fetch_remote_manifest_falls_back_to_direct_github_on_api_timeout(monkeypatch):
    """При ReadTimeout на api.github.com проверка использует прямой fallback github.com."""
    import requests
    from services.integrity_service import fetch_remote_release_manifest

    manifest_payload = {
        "schema_version": 1,
        "app_version": "0.9.9.4-beta",
        "tag": "v0.9.9.4-beta",
        "files": {"main.py": {"sha256": "abc", "size": 10}},
    }

    class _FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    calls = []

    def _fake_get(url, headers=None, timeout=None, cancel_check=None):
        calls.append(url)
        if "api.github.com" in url:
            raise requests.exceptions.ReadTimeout("HTTPSConnectionPool: Read timed out.")
        return _FakeResp(200, manifest_payload)

    monkeypatch.setattr("services.integrity_service._http_get_with_retry", _fake_get)

    remote_m, meta, err = fetch_remote_release_manifest(repo="ZabotaOblizkih/NeonRoute")
    assert err is None
    assert remote_m == manifest_payload
    assert meta["tag_name"] == "v0.9.9.4-beta"
    assert meta["zip_name"] == "NeonRoute_v0.9.9.4-beta.zip"
    assert meta["zip_url"].endswith("/releases/download/v0.9.9.4-beta/NeonRoute_v0.9.9.4-beta.zip")
    assert any("github.com/ZabotaOblizkih/NeonRoute/releases/latest/download/release_manifest.json" in u for u in calls)


def test_fetch_remote_manifest_falls_back_on_api_rate_limit(monkeypatch):
    """При HTTP 403/429 от api.github.com проверка переходит на прямой fallback."""
    from services.integrity_service import fetch_remote_release_manifest

    manifest_payload = {
        "schema_version": 1,
        "app_version": "0.9.9.4-beta",
        "tag": "v0.9.9.4-beta",
        "files": {"main.py": {"sha256": "abc", "size": 10}},
    }

    class _FakeResp:
        def __init__(self, status_code, payload=None):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    def _fake_get(url, headers=None, timeout=None, cancel_check=None):
        if "api.github.com" in url:
            return _FakeResp(403, {"message": "API rate limit exceeded"})
        return _FakeResp(200, manifest_payload)

    monkeypatch.setattr("services.integrity_service._http_get_with_retry", _fake_get)

    remote_m, meta, err = fetch_remote_release_manifest(repo="ZabotaOblizkih/NeonRoute")
    assert err is None
    assert remote_m == manifest_payload
    assert meta["tag_name"] == "v0.9.9.4-beta"


def test_fetch_remote_manifest_reports_timeout_when_all_sources_fail(monkeypatch):
    """Если и API, и прямой fallback падают по таймауту, возвращается понятная ошибка."""
    import requests
    from services.integrity_service import fetch_remote_release_manifest

    def _always_timeout(url, headers=None, timeout=None, cancel_check=None):
        raise requests.exceptions.ReadTimeout("timed out")

    monkeypatch.setattr("services.integrity_service._http_get_with_retry", _always_timeout)

    remote_m, meta, err = fetch_remote_release_manifest(repo="ZabotaOblizkih/NeonRoute")
    assert remote_m is None
    assert meta is None
    assert "превышено время ожидания" in err


def test_http_get_with_retry_bypasses_broken_system_proxy(monkeypatch):
    """При ProxyError/Timeout и наличии системного прокси запрос повторяется с trust_env=False."""
    import requests
    from services.integrity_service import _http_get_with_retry

    seen_trust_env = []

    class _FakeSession:
        def __init__(self, trust_env):
            self.trust_env = trust_env

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None, timeout=None):
            seen_trust_env.append(self.trust_env)
            if self.trust_env:
                raise requests.exceptions.ProxyError("proxy down")
            return "ok_resp"

    monkeypatch.setattr("services.integrity_service._build_update_session", lambda trust_env=True: _FakeSession(trust_env))
    monkeypatch.setattr("urllib.request.getproxies", lambda: {"https": "http://127.0.0.1:8888"})

    res = _http_get_with_retry("https://example.com", headers={}, timeout=(8.0, 20.0))
    assert res == "ok_resp"
    assert seen_trust_env == [True, False]


def test_fetch_remote_manifest_respects_cancel_check():
    """При активном cancel_check сетевые запросы не выполняются."""
    from services.integrity_service import fetch_remote_release_manifest

    remote_m, meta, err = fetch_remote_release_manifest(
        repo="ZabotaOblizkih/NeonRoute",
        cancel_check=lambda: True,
    )
    assert remote_m is None
    assert meta is None
    assert "отменена" in err.lower()

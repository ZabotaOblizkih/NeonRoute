"""
tests/unit/test_civitai_catalog_sync.py
=======================================
Unit-тесты синхронизации каталога Civitai с SD Forge:
- Изоляция от бага Path('.') при вызове из ModelsManagerDialog
- Динамическое обновление путей скачивания при смене каталога Forge в рантайме
- Разрешение целевых подпапок по типу модели (Checkpoint, LORA, VAE, TextualInversion)
- Нормализация и очистка HTML-разметки, сущностей и Hangul filler (\u3164)
- Форматирование блоков параметров, имени файла и описания в UI
"""

from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest

from PyQt6.QtWidgets import QApplication

import config
from services.civitai_service import clean_civitai_description
from ui.dialogs.civitai_catalog_dialog import CivitaiCatalogDialog, resolve_civitai_target_dir
from ui.models_manager_dialog import ModelsManagerDialog


@pytest.fixture(scope="session")
def qapp():
    """Headless QApplication fixture."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_clean_civitai_description_html_and_special_chars():
    """Проверяет очистку сырых HTML-тегов, сущностей и невидимых символов."""
    raw_html = (
        "<p>This is a <strong>great</strong> model for <span style=\"color:#ff0000;\">anime</span> art.</p>"
        "<p>Visit <a href=\"https://civitai.com\">our site</a> for more.</p>"
        "<ul>"
        "  <li>Recommended CFG: <strong>6.5</strong></li>"
        "  <li>Steps: <code>25</code></li>"
        "</ul>"
        "ᅠ\n"  # Hangul Filler \u3164
        "<p>Enjoy &quot;special&quot; prompts &amp; &#39;tricks&#39;&nbsp;today!</p>"
    )

    cleaned = clean_civitai_description(raw_html)

    # 1. Отсутствие сырых тегов
    assert "<p>" not in cleaned
    assert "<strong>" not in cleaned
    assert "<span" not in cleaned
    assert "<a href" not in cleaned
    assert "<ul>" not in cleaned
    assert "<li>" not in cleaned
    assert "<code>" not in cleaned

    # 2. Превращение списков в маркеры
    assert "• Recommended CFG: 6.5" in cleaned
    assert "• Steps: 25" in cleaned

    # 3. Декодирование HTML-сущностей
    assert '"special"' in cleaned
    assert "'tricks'" in cleaned
    assert "&amp;" not in cleaned
    assert "&quot;" not in cleaned
    assert "&#39;" not in cleaned

    # 4. Удаление Hangul Filler (\u3164) и zero-width символов
    assert "\u3164" not in cleaned
    assert "\u200b" not in cleaned

    # 5. Пустой ввод
    assert clean_civitai_description(None) == ""
    assert clean_civitai_description("") == ""


def test_resolve_civitai_target_dir_by_model_type(tmp_path, monkeypatch):
    """Проверяет корректный выбор подпапки для разных типов моделей."""
    forge_root = tmp_path / "SD_Forge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    lora_dir = forge_root / "models" / "Lora"
    vae_dir = forge_root / "models" / "VAE"
    emb_dir = forge_root / "embeddings"

    for d in (sd_dir, lora_dir, vae_dir, emb_dir):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)
    monkeypatch.setattr(config, "DEFAULT_FORGE_LORA_DIR", lora_dir)

    # 1. Чекпоинты
    ckpt_res = resolve_civitai_target_dir("Checkpoint")
    assert ckpt_res == sd_dir.resolve()

    # 2. LoRA
    lora_res = resolve_civitai_target_dir("LORA")
    assert lora_res == lora_dir.resolve()

    # 3. VAE
    vae_res = resolve_civitai_target_dir("VAE")
    assert vae_res == vae_dir.resolve()

    # 4. TextualInversion / Embeddings
    emb_res = resolve_civitai_target_dir("TextualInversion")
    assert emb_res in (emb_dir.resolve(), (forge_root / "models" / "embeddings").resolve())


def test_runtime_forge_dir_change_updates_download_dir(tmp_path, monkeypatch):
    """Проверяет обновление директории скачивания при смене каталога Forge в рантайме."""
    forge_1 = tmp_path / "Forge_First"
    sd_1 = forge_1 / "models" / "Stable-diffusion"
    sd_1.mkdir(parents=True)

    forge_2 = tmp_path / "Forge_Second"
    sd_2 = forge_2 / "models" / "Stable-diffusion"
    sd_2.mkdir(parents=True)

    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_1)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_1)

    assert resolve_civitai_target_dir("Checkpoint") == sd_1.resolve()

    # Имитация смены каталога Forge пользователем
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_2)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_2)

    assert resolve_civitai_target_dir("Checkpoint") == sd_2.resolve()


def test_open_civitai_catalog_no_path_dot_bug(qapp, tmp_path, monkeypatch):
    """
    Проверяет, что вызов _open_civitai_catalog() из менеджера моделей
    не передает Path('.') и не разрешает целевой каталог в корень репозитория.
    """
    forge_root = tmp_path / "LiveForge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    sd_dir.mkdir(parents=True)

    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)

    with patch.object(ModelsManagerDialog, "_start_forge_scan"):
        manager = ModelsManagerDialog()

    manager.available_checkpoints = ["v1-5-pruned.safetensors"]
    manager.forge_client.get_installed_checkpoints = MagicMock(return_value=["v1-5-pruned.safetensors"])

    with patch("ui.dialogs.civitai_catalog_dialog.CivitaiCatalogDialog") as mock_dialog_cls:
        mock_dlg_inst = MagicMock()
        mock_dialog_cls.return_value = mock_dlg_inst

        manager._open_civitai_catalog()

        assert mock_dialog_cls.called
        # Проверяем, что передан target_dir=None (не Path('.'))
        called_target = mock_dialog_cls.call_args.kwargs.get("target_dir")
        assert called_target is None

    manager.reject()


def test_civitai_catalog_card_description_clean_render(qapp, tmp_path, monkeypatch):
    """Проверяет формирование блоков параметров, имени файла и чистого описания в превью."""
    forge_root = tmp_path / "CleanForge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    sd_dir.mkdir(parents=True)

    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)

    with patch.object(CivitaiCatalogDialog, "_on_search_clicked"):
        dialog = CivitaiCatalogDialog(target_dir=sd_dir)

    dialog.cards_data = [
        {
            "id": "12345",
            "name": "CyberRealistic Pro",
            "type": "Checkpoint",
            "version_name": "v3.0",
            "size_mb": 2048.0,
            "base_model": "SDXL",
            "trained_words": ["cyberpunk", "neon"],
            "filename": "cyberrealistic_v3.safetensors",
            "download_url": "https://civitai.com/api/download/models/12345",
            "meta": {
                "sampler": "Euler a",
                "steps": 30,
                "cfgScale": 7.0
            },
            "description": "<p>CyberRealistic <strong>v3</strong></p><p>Use <a href='#'>prompt</a></p>ᅠ"
        }
    ]

    dialog.list_results.addItem("CyberRealistic Pro")
    dialog.list_results.setCurrentRow(0)

    # Вызываем выбор карточки
    dialog._on_card_selected(dialog.list_results.item(0))

    preview_text = dialog.text_preview.toPlainText()

    # 1. Наличие обязательных блоков
    assert "⚙️ Рекомендованные автором параметры:" in preview_text
    assert "• Сэмплер: Euler a" in preview_text
    assert "• Шаги: 30" in preview_text
    assert "• CFG Scale: 7.0" in preview_text
    assert "📄 Имя файла: cyberrealistic_v3.safetensors" in preview_text
    assert "📖 Описание:" in preview_text

    # 2. Очистка от HTML и Hangul filler
    assert "<p>" not in preview_text
    assert "<strong>" not in preview_text
    assert "<a href" not in preview_text
    assert "\u3164" not in preview_text
    assert "CyberRealistic v3" in preview_text

    dialog.reject()


def test_civitai_download_allows_r2_cdn_redirect_and_blocks_untrusted(tmp_path):
    """
    Проверяет SSRF-валидацию CivitaiDownloadWorker:
    - разрешает редирект с *.civitai.com на *.r2.cloudflarestorage.com по HTTPS;
    - блокирует редирект на сторонний хост.
    """
    from ui.dialogs.civitai_catalog_dialog import CivitaiDownloadWorker

    dest_ok = tmp_path / "model_ok.safetensors"
    worker_ok = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/123",
        dest_path=dest_ok,
    )
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.url = "https://civitai-delivery-worker-prod.5ac0637cfd0766c97916cefa3764fbdf.r2.cloudflarestorage.com/file.safetensors"
    ok_resp.headers = {"content-length": "4"}
    ok_resp.iter_content.return_value = [b"data"]
    ok_resp.__enter__ = lambda s: s
    ok_resp.__exit__ = lambda s, *a: None

    finished = []
    errors = []
    worker_ok.finished_successfully.connect(lambda p: finished.append(p))
    worker_ok.error_occurred.connect(lambda e: errors.append(e))

    with patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", return_value=ok_resp):
        worker_ok.run()

    assert errors == []
    assert len(finished) == 1
    assert dest_ok.read_bytes() == b"data"

    dest_bad = tmp_path / "model_bad.safetensors"
    worker_bad = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/123",
        dest_path=dest_bad,
    )
    bad_resp = MagicMock()
    bad_resp.status_code = 200
    bad_resp.url = "https://127.0.0.1/evil.safetensors"
    bad_resp.headers = {"content-length": "4"}
    bad_resp.__enter__ = lambda s: s
    bad_resp.__exit__ = lambda s, *a: None

    bad_errors = []
    worker_bad.error_occurred.connect(lambda e: bad_errors.append(e))

    with patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", return_value=bad_resp):
        worker_bad.run()

    assert len(bad_errors) == 1
    assert "SSRF защита" in bad_errors[0]


def test_civitai_download_worker_http_range_resume_and_sha256(tmp_path):
    """Проверяет докачку по HTTP Range (206 Partial Content) и полную SHA-256 верификацию."""
    import hashlib
    from ui.dialogs.civitai_catalog_dialog import CivitaiDownloadWorker

    dest = tmp_path / "resume_model.safetensors"
    part = tmp_path / "resume_model.safetensors.part"
    part.write_bytes(b"hello_")
    full_data = b"hello_world"
    expected_sha = hashlib.sha256(full_data).hexdigest()

    worker = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/999",
        dest_path=dest,
        expected_sha256=expected_sha,
    )

    resp_206 = MagicMock()
    resp_206.status_code = 206
    resp_206.url = "https://cdn.r2.cloudflarestorage.com/resume_model.safetensors"
    resp_206.headers = {"content-length": "5", "content-range": "bytes 6-10/11"}
    resp_206.iter_content.return_value = [b"world"]
    resp_206.__enter__ = lambda s: s
    resp_206.__exit__ = lambda s, *a: None

    finished = []
    errors = []
    worker.finished_successfully.connect(lambda p: finished.append(p))
    worker.error_occurred.connect(lambda e: errors.append(e))

    captured_headers = {}

    def fake_get(self_sess, url, headers=None, **kwargs):
        captured_headers.update(headers or {})
        return resp_206

    with patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", new=fake_get):
        worker.run()

    assert errors == []
    assert captured_headers.get("Range") == "bytes=6-"
    assert len(finished) == 1
    assert dest.read_bytes() == full_data
    assert not part.exists()


def test_civitai_download_button_shows_resume_and_in_button_progress(qapp, tmp_path, monkeypatch):
    """Проверяет отображение 'Продолжить' при наличии .part и прогресса прямо внутри кнопки."""
    forge_root = tmp_path / "ResumeForge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    sd_dir.mkdir(parents=True)
    (sd_dir / "model_x.safetensors.part").write_bytes(b"0" * (10 * 1024 * 1024))

    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)

    with patch.object(CivitaiCatalogDialog, "_on_search_clicked"):
        dialog = CivitaiCatalogDialog(target_dir=sd_dir)

    dialog.cards_data = [
        {
            "id": "777",
            "name": "Model X",
            "type": "Checkpoint",
            "version_name": "v1",
            "size_mb": 100.0,
            "base_model": "SDXL 1.0",
            "trained_words": [],
            "filename": "model_x.safetensors",
            "download_url": "https://civitai.com/api/download/models/777",
            "meta": {},
            "description": "",
        }
    ]
    dialog.list_results.addItem("Model X")
    dialog.list_results.setCurrentRow(0)
    dialog._on_card_selected(dialog.list_results.item(0))

    assert "Продолжить" in dialog.btn_download.text()
    assert not dialog.btn_cancel_dl.isHidden()

    dialog._on_download_progress(45, 45.0, 12.5, 125)
    assert "45%" in dialog.btn_download.text()
    assert "qlineargradient" in dialog.btn_download.styleSheet()
    assert "Осталось ~2 мин 05 с" in dialog.dl_status_lbl.text()

    # Полная отмена должна удалить .part-кэш и вернуть кнопку в "Скачать"
    dialog._on_cancel_download_clicked()
    assert not (sd_dir / "model_x.safetensors.part").exists()
    assert "Скачать" in dialog.btn_download.text()
    assert dialog.btn_cancel_dl.isHidden()
    dialog.reject()
    qapp.processEvents()


def test_civitai_download_worker_auto_resumes_on_incomplete_read(tmp_path):
    """При ChunkedEncodingError / IncompleteRead воркер автоматически докачивает остаток по Range."""
    import requests
    from ui.dialogs.civitai_catalog_dialog import CivitaiDownloadWorker

    dest = tmp_path / "auto_resume.safetensors"
    worker = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/555",
        dest_path=dest,
    )

    def broken_iter(chunk_size=None):
        yield b"part1_"
        raise requests.exceptions.ChunkedEncodingError("IncompleteRead(6 bytes read, 5 more expected)")

    resp1 = MagicMock()
    resp1.status_code = 200
    resp1.url = "https://cdn.r2.cloudflarestorage.com/auto_resume.safetensors"
    resp1.headers = {"content-length": "11", "content-type": "application/octet-stream"}
    resp1.iter_content.side_effect = broken_iter
    resp1.__enter__ = lambda s: s
    resp1.__exit__ = lambda s, *a: None

    resp2 = MagicMock()
    resp2.status_code = 206
    resp2.url = "https://cdn.r2.cloudflarestorage.com/auto_resume.safetensors"
    resp2.headers = {"content-length": "5", "content-range": "bytes 6-10/11", "content-type": "application/octet-stream"}
    resp2.iter_content.return_value = [b"part2"]
    resp2.__enter__ = lambda s: s
    resp2.__exit__ = lambda s, *a: None

    finished = []
    errors = []
    worker.finished_successfully.connect(lambda p: finished.append(p))
    worker.error_occurred.connect(lambda e: errors.append(e))

    with (
        patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", side_effect=[resp1, resp2]),
        patch("ui.dialogs.civitai_catalog_dialog.time.sleep"),
    ):
        worker.run()

    assert errors == []
    assert len(finished) == 1
    assert dest.read_bytes() == b"part1_part2"


def test_background_download_survives_dialog_close_and_pauses_on_app_exit(qapp, tmp_path, monkeypatch):
    """Закрытие диалога не останавливает фоновую загрузку, а pause_active_civitai_download ставит её на паузу."""
    from ui.dialogs.civitai_catalog_dialog import (
        CivitaiDownloadManager,
        pause_active_civitai_download,
    )

    forge_root = tmp_path / "BgForge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    sd_dir.mkdir(parents=True)
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)

    mgr = CivitaiDownloadManager.get_instance()
    fake_worker = MagicMock()
    fake_worker.isRunning.return_value = True
    mgr.worker = fake_worker
    mgr.active_dest = sd_dir / "bg_model.safetensors"
    mgr.last_percent = 33
    mgr.last_downloaded_mb = 200.0
    mgr.last_speed_mbps = 1.2
    mgr.last_eta_sec = 90

    try:
        with patch.object(CivitaiCatalogDialog, "_on_search_clicked"):
            dialog = CivitaiCatalogDialog(target_dir=sd_dir)

        # При повторном открытии UI сразу восстанавливает прогресс фоновой загрузки
        assert "33%" in dialog.btn_download.text()
        assert not dialog.download_box.isHidden()

        # Закрытие диалога НЕ должно ставить фоновую загрузку на паузу
        dialog.reject()
        qapp.processEvents()
        fake_worker.pause.assert_not_called()

        # А при полном выходе из приложения вызывается pause_active_civitai_download()
        pause_active_civitai_download(wait_ms=100)
        fake_worker.pause.assert_called_once()
        fake_worker.wait.assert_called_once_with(100)
    finally:
        mgr.worker = None
        mgr.active_dest = None
        mgr.last_percent = 0


def test_background_ui_restores_card_separates_other_card_and_checks_disk_space(qapp, tmp_path, monkeypatch):
    """Проверяет восстановление правой карточки, блокировку чужой карточки и проверку места на диске."""
    from collections import namedtuple
    from ui.dialogs.civitai_catalog_dialog import CivitaiDownloadManager, CivitaiDownloadWorker

    forge_root = tmp_path / "SpaceForge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    sd_dir.mkdir(parents=True)
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)

    mgr = CivitaiDownloadManager.get_instance()
    fake_worker = MagicMock()
    fake_worker.isRunning.return_value = True
    mgr.worker = fake_worker
    mgr.active_card = {
        "name": "Active BG Model",
        "version_name": "v2",
        "type": "Checkpoint",
        "base_model": "SDXL Hyper",
        "size_mb": 4096.0,
        "filename": "active_bg.safetensors",
        "download_url": "https://civitai.com/api/download/models/1",
    }
    mgr.active_dest = sd_dir / "active_bg.safetensors"
    mgr.last_percent = 55
    mgr.last_downloaded_mb = 2250.0
    mgr.last_speed_mbps = 2.5

    try:
        with patch.object(CivitaiCatalogDialog, "_on_search_clicked"):
            dialog = CivitaiCatalogDialog(target_dir=sd_dir)

        # 1. Правая карточка восстановлена
        assert "Active BG Model" in dialog.lbl_title.text()

        # 2. При выборе ДРУГОЙ карточки кнопка не даёт отменить фоновую загрузку
        dialog.cards_data = [
            {
                "id": "2",
                "name": "Other Model",
                "type": "Checkpoint",
                "version_name": "v1",
                "size_mb": 100.0,
                "base_model": "SD 1.5",
                "trained_words": [],
                "filename": "other.safetensors",
                "download_url": "https://civitai.com/api/download/models/2",
                "meta": {},
                "description": "",
            }
        ]
        dialog.list_results.addItem("Other Model")
        dialog.list_results.setCurrentRow(0)
        dialog._on_card_selected(dialog.list_results.item(0))
        assert not dialog.btn_download.isEnabled()
        assert "Идёт загрузка: Active BG Model" in dialog.btn_download.text()
        assert dialog.btn_cancel_dl.isHidden()

        # 3. Завершение загрузки не закрывает диалог (accept не вызывается)
        with patch.object(dialog, "accept") as mock_acc:
            dialog._on_download_success(sd_dir / "active_bg.safetensors", mgr.active_card)
            mock_acc.assert_not_called()

        dialog.reject()
        qapp.processEvents()
    finally:
        mgr.worker = None
        mgr.active_card = None
        mgr.active_dest = None
        mgr.last_percent = 0

    # 4. Проверка свободного места в CivitaiDownloadWorker
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    worker = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/99",
        dest_path=sd_dir / "huge.safetensors",
    )
    resp = MagicMock()
    resp.status_code = 200
    resp.url = "https://cdn.r2.cloudflarestorage.com/huge.safetensors"
    resp.headers = {"content-length": str(10 * 1024 ** 3), "content-type": "application/octet-stream"}
    resp.__enter__ = lambda s: s
    resp.__exit__ = lambda s, *a: None

    errs = []
    worker.error_occurred.connect(lambda e: errs.append(e))
    with (
        patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", return_value=resp),
        patch("ui.dialogs.civitai_catalog_dialog.shutil.disk_usage", return_value=DiskUsage(100, 99, 500 * 1024 * 1024)),
    ):
        worker.run()
    assert len(errs) == 1
    assert "Недостаточно места на диске" in errs[0]

    # 5. Проверка start_download() на CivitaiDownloadManager (связывание всех сигналов без AttributeError)
    with patch("ui.dialogs.civitai_catalog_dialog.CivitaiDownloadWorker.start") as mock_start:
        mgr.start_download(
            card={"name": "StartTest", "filename": "s.safetensors"},
            download_url="https://civitai.com/api/download/models/1",
            dest_path=sd_dir / "s.safetensors",
        )
        mock_start.assert_called_once()
    mgr.worker = None
    mgr.active_card = None
    mgr.active_dest = None


def test_civitai_download_worker_preserves_part_on_truncated_stream(tmp_path):
    """При обрыве потока (actual_size < total_size) .part сохраняется для докачки без удаления."""
    from ui.dialogs.civitai_catalog_dialog import CivitaiDownloadWorker

    dest = tmp_path / "truncated.safetensors"
    part = tmp_path / "truncated.safetensors.part"

    worker = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/888",
        dest_path=dest,
        expected_sha256="0" * 64,
    )

    resp = MagicMock()
    resp.status_code = 200
    resp.url = "https://cdn.r2.cloudflarestorage.com/truncated.safetensors"
    resp.headers = {"content-length": "100", "content-type": "application/octet-stream"}
    resp.iter_content.return_value = [b"partial_data"]
    resp.__enter__ = lambda s: s
    resp.__exit__ = lambda s, *a: None

    errors = []
    worker.error_occurred.connect(lambda e: errors.append(e))

    with patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", return_value=resp), \
         patch("ui.dialogs.civitai_catalog_dialog.time.sleep"):
        worker.run()

    assert len(errors) == 1
    assert "Продолжить" in errors[0]
    assert part.exists()
    assert part.read_bytes() == b"partial_data"
    assert not dest.exists()


def test_civitai_api_key_save_load_and_button_state(qapp, tmp_path, monkeypatch):
    """Проверяет шифрование/расшифровку API-токена Civitai (DPAPI) и обновление кнопки в UI."""
    from ui.dialogs.civitai_catalog_dialog import decrypt_civitai_token, encrypt_civitai_token

    forge_root = tmp_path / "AuthForge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    sd_dir.mkdir(parents=True)
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)

    encrypted = encrypt_civitai_token("my_civitai_secret_123")
    assert encrypted.startswith("dpapi:")
    assert "my_civitai_secret_123" not in encrypted
    assert decrypt_civitai_token(encrypted) == "my_civitai_secret_123"

    with (
        patch("utils.config_manager.ConfigManager.load_config", return_value={"civitai_api_key": encrypted}),
        patch("utils.config_manager.ConfigManager.update_setting") as mock_upd,
        patch.object(CivitaiCatalogDialog, "_on_search_clicked"),
    ):
        dialog = CivitaiCatalogDialog(target_dir=sd_dir)
        assert dialog._civitai_api_token == "my_civitai_secret_123"
        assert dialog.btn_api_key.text() == "🔑 Подключён"

        dialog._save_civitai_api_token("another_secret_456")
        saved_key, saved_val = mock_upd.call_args[0]
        assert saved_key == "civitai_api_key"
        assert saved_val.startswith("dpapi:")
        assert decrypt_civitai_token(saved_val) == "another_secret_456"

        # Проверяем синхронизацию с app_config родительского окна (защита от перезаписи в ShutdownWorker)
        from PyQt6.QtWidgets import QWidget
        fake_main = QWidget()
        fake_main.app_config = {}
        with patch.object(dialog, "parent", return_value=fake_main):
            dialog._save_civitai_api_token("sync_secret_789")
        assert fake_main.app_config["civitai_api_key"].startswith("dpapi:")
        assert decrypt_civitai_token(fake_main.app_config["civitai_api_key"]) == "sync_secret_789"

        dialog._save_civitai_api_token("")
        assert dialog.btn_api_key.text() == "🔑 Войти"

        dialog.reject()
        qapp.processEvents()


def test_recent_downloads_tab_scans_forge_and_filters(qapp, tmp_path, monkeypatch):
    """Проверяет вкладку 'Последние загрузки': реальную проверку папки Forge и фильтрацию."""
    from ui.dialogs.civitai_catalog_dialog import (
        collect_recent_civitai_downloads,
        record_civitai_download_entry,
    )

    forge_root = tmp_path / "RecentForge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    lora_dir = forge_root / "models" / "Lora"
    sd_dir.mkdir(parents=True)
    lora_dir.mkdir(parents=True)

    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)
    monkeypatch.setattr(config, "DEFAULT_FORGE_LORA_DIR", lora_dir)

    hist_path = tmp_path / "civitai_downloads.json"
    monkeypatch.setattr("ui.dialogs.civitai_catalog_dialog.CIVITAI_DOWNLOADS_HISTORY_PATH", hist_path)

    done_file = sd_dir / "ready_model.safetensors"
    done_file.write_bytes(b"done_bytes")
    part_file = lora_dir / "partial_lora.safetensors.part"
    part_file.write_bytes(b"part_bytes")

    record_civitai_download_entry(
        {
            "id": "10",
            "name": "Partial LoRA",
            "type": "LORA",
            "size_mb": 50.0,
            "download_url": "https://civitai.com/api/download/models/10",
        },
        lora_dir / "partial_lora.safetensors",
        history_path=hist_path,
    )

    entries = collect_recent_civitai_downloads(custom_target_dir=sd_dir, history_path=hist_path)
    by_name = {e["filename"]: e for e in entries}
    assert by_name["ready_model.safetensors"]["status"] == "downloaded"
    assert by_name["partial_lora.safetensors"]["status"] == "incomplete"
    assert by_name["partial_lora.safetensors"]["download_url"] == "https://civitai.com/api/download/models/10"

    with patch.object(CivitaiCatalogDialog, "_on_search_clicked"):
        dialog = CivitaiCatalogDialog(target_dir=sd_dir)

    dialog._switch_left_tab(1)
    assert dialog.list_downloads.count() == 2

    # Фильтр "Скачано"
    idx_done = dialog.combo_dl_filter.findData("downloaded")
    dialog.combo_dl_filter.setCurrentIndex(idx_done)
    assert dialog.list_downloads.count() == 1
    assert "ready_model.safetensors" in dialog.list_downloads.item(0).text()

    # Фильтр "Скачивается / Недокачано"
    idx_inc = dialog.combo_dl_filter.findData("incomplete")
    dialog.combo_dl_filter.setCurrentIndex(idx_inc)
    assert dialog.list_downloads.count() == 1
    assert "partial_lora.safetensors" in dialog.list_downloads.item(0).text()

    dialog.reject()
    qapp.processEvents()


def test_civitai_download_worker_auto_resumes_on_incomplete_read(tmp_path):
    """При ChunkedEncodingError / IncompleteRead воркер автоматически докачивает остаток по Range."""
    import requests
    from ui.dialogs.civitai_catalog_dialog import CivitaiDownloadWorker

    dest = tmp_path / "auto_resume.safetensors"
    worker = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/555",
        dest_path=dest,
    )

    def broken_iter(chunk_size=None):
        yield b"part1_"
        raise requests.exceptions.ChunkedEncodingError("IncompleteRead(6 bytes read, 5 more expected)")

    resp1 = MagicMock()
    resp1.status_code = 200
    resp1.url = "https://cdn.r2.cloudflarestorage.com/auto_resume.safetensors"
    resp1.headers = {"content-length": "11", "content-type": "application/octet-stream"}
    resp1.iter_content.side_effect = broken_iter
    resp1.__enter__ = lambda s: s
    resp1.__exit__ = lambda s, *a: None

    resp2 = MagicMock()
    resp2.status_code = 206
    resp2.url = "https://cdn.r2.cloudflarestorage.com/auto_resume.safetensors"
    resp2.headers = {"content-length": "5", "content-range": "bytes 6-10/11", "content-type": "application/octet-stream"}
    resp2.iter_content.return_value = [b"part2"]
    resp2.__enter__ = lambda s: s
    resp2.__exit__ = lambda s, *a: None

    finished = []
    errors = []
    worker.finished_successfully.connect(lambda p: finished.append(p))
    worker.error_occurred.connect(lambda e: errors.append(e))

    with (
        patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", side_effect=[resp1, resp2]),
        patch("ui.dialogs.civitai_catalog_dialog.time.sleep"),
    ):
        worker.run()

    assert errors == []
    assert len(finished) == 1
    assert dest.read_bytes() == b"part1_part2"


def test_background_download_survives_dialog_close_and_pauses_on_app_exit(qapp, tmp_path, monkeypatch):
    """Закрытие диалога не останавливает фоновую загрузку, а pause_active_civitai_download ставит её на паузу."""
    from ui.dialogs.civitai_catalog_dialog import (
        CivitaiDownloadManager,
        pause_active_civitai_download,
    )

    forge_root = tmp_path / "BgForge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    sd_dir.mkdir(parents=True)
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)

    mgr = CivitaiDownloadManager.get_instance()
    fake_worker = MagicMock()
    fake_worker.isRunning.return_value = True
    mgr.worker = fake_worker
    mgr.active_dest = sd_dir / "bg_model.safetensors"
    mgr.last_percent = 33
    mgr.last_downloaded_mb = 200.0
    mgr.last_speed_mbps = 1.2
    mgr.last_eta_sec = 90

    try:
        with patch.object(CivitaiCatalogDialog, "_on_search_clicked"):
            dialog = CivitaiCatalogDialog(target_dir=sd_dir)

        # При повторном открытии UI сразу восстанавливает прогресс фоновой загрузки
        assert "33%" in dialog.btn_download.text()
        assert not dialog.download_box.isHidden()

        # Закрытие диалога НЕ должно ставить фоновую загрузку на паузу
        dialog.reject()
        qapp.processEvents()
        fake_worker.pause.assert_not_called()

        # А при полном выходе из приложения вызывается pause_active_civitai_download()
        pause_active_civitai_download(wait_ms=100)
        fake_worker.pause.assert_called_once()
        fake_worker.wait.assert_called_once_with(100)
    finally:
        mgr.worker = None
        mgr.active_dest = None
        mgr.last_percent = 0


def test_background_ui_restores_card_separates_other_card_and_checks_disk_space(qapp, tmp_path, monkeypatch):
    """Проверяет восстановление правой карточки, блокировку чужой карточки и проверку места на диске."""
    from collections import namedtuple
    from ui.dialogs.civitai_catalog_dialog import CivitaiDownloadManager, CivitaiDownloadWorker

    forge_root = tmp_path / "SpaceForge"
    sd_dir = forge_root / "models" / "Stable-diffusion"
    sd_dir.mkdir(parents=True)
    monkeypatch.setattr(config, "FORGE_ROOT_DIR", forge_root)
    monkeypatch.setattr(config, "get_forge_models_dir", lambda: sd_dir)

    mgr = CivitaiDownloadManager.get_instance()
    fake_worker = MagicMock()
    fake_worker.isRunning.return_value = True
    mgr.worker = fake_worker
    mgr.active_card = {
        "name": "Active BG Model",
        "version_name": "v2",
        "type": "Checkpoint",
        "base_model": "SDXL Hyper",
        "size_mb": 4096.0,
        "filename": "active_bg.safetensors",
        "download_url": "https://civitai.com/api/download/models/1",
    }
    mgr.active_dest = sd_dir / "active_bg.safetensors"
    mgr.last_percent = 55
    mgr.last_downloaded_mb = 2250.0
    mgr.last_speed_mbps = 2.5

    try:
        with patch.object(CivitaiCatalogDialog, "_on_search_clicked"):
            dialog = CivitaiCatalogDialog(target_dir=sd_dir)

        # 1. Правая карточка восстановлена
        assert "Active BG Model" in dialog.lbl_title.text()

        # 2. При выборе ДРУГОЙ карточки кнопка не даёт отменить фоновую загрузку
        dialog.cards_data = [
            {
                "id": "2",
                "name": "Other Model",
                "type": "Checkpoint",
                "version_name": "v1",
                "size_mb": 100.0,
                "base_model": "SD 1.5",
                "trained_words": [],
                "filename": "other.safetensors",
                "download_url": "https://civitai.com/api/download/models/2",
                "meta": {},
                "description": "",
            }
        ]
        dialog.list_results.addItem("Other Model")
        dialog.list_results.setCurrentRow(0)
        dialog._on_card_selected(dialog.list_results.item(0))
        assert not dialog.btn_download.isEnabled()
        assert "Идёт загрузка: Active BG Model" in dialog.btn_download.text()
        assert dialog.btn_cancel_dl.isHidden()

        # 3. Завершение загрузки не закрывает диалог (accept не вызывается)
        with patch.object(dialog, "accept") as mock_acc:
            dialog._on_download_success(sd_dir / "active_bg.safetensors", mgr.active_card)
            mock_acc.assert_not_called()

        dialog.reject()
        qapp.processEvents()
    finally:
        mgr.worker = None
        mgr.active_card = None
        mgr.active_dest = None
        mgr.last_percent = 0

    # 4. Проверка свободного места в CivitaiDownloadWorker
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    worker = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/99",
        dest_path=sd_dir / "huge.safetensors",
    )
    resp = MagicMock()
    resp.status_code = 200
    resp.url = "https://cdn.r2.cloudflarestorage.com/huge.safetensors"
    resp.headers = {"content-length": str(10 * 1024 ** 3), "content-type": "application/octet-stream"}
    resp.__enter__ = lambda s: s
    resp.__exit__ = lambda s, *a: None

    errs = []
    worker.error_occurred.connect(lambda e: errs.append(e))
    with (
        patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", return_value=resp),
        patch("ui.dialogs.civitai_catalog_dialog.shutil.disk_usage", return_value=DiskUsage(100, 99, 500 * 1024 * 1024)),
    ):
        worker.run()
    assert len(errs) == 1
    assert "Недостаточно места на диске" in errs[0]

    # 5. Проверка start_download() на CivitaiDownloadManager (связывание всех сигналов без AttributeError)
    with patch("ui.dialogs.civitai_catalog_dialog.CivitaiDownloadWorker.start") as mock_start:
        mgr.start_download(
            card={"name": "StartTest", "filename": "s.safetensors"},
            download_url="https://civitai.com/api/download/models/1",
            dest_path=sd_dir / "s.safetensors",
        )
        mock_start.assert_called_once()
    mgr.worker = None
    mgr.active_card = None
    mgr.active_dest = None


def test_civitai_download_worker_multipart_pause_resume_and_logging(tmp_path, caplog):
    """
    Проверяет умную многопоточную загрузку CivitaiDownloadWorker:
    - Range-проба и параллельное скачивание чанков через Cloudflare R2 CDN с SHA-256 и логами;
    - Пауза сохраняет .part и .part.meta.json (completed_chunks), докачка скачивает только остаток;
    - Токен API не утекает в логи.
    """
    import hashlib
    import json
    import logging
    import threading
    from ui.dialogs.civitai_catalog_dialog import CivitaiDownloadWorker

    payload = b"SAFETENSORS_" + (b"C" * (128 * 1024 - 12))  # 128 KB
    valid_sha = hashlib.sha256(payload).hexdigest()
    requested_ranges = []
    req_lock = threading.Lock()
    pause_on_second_chunk = {"worker": None}

    class _FakeResp:
        def __init__(self, status_code: int, url: str, headers: dict, data: bytes):
            self.status_code = status_code
            self.url = url
            self.headers = headers
            self._data = data

        def iter_content(self, chunk_size=65536):
            for off in range(0, len(self._data), chunk_size):
                yield self._data[off : off + chunk_size]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    def fake_get(self_sess, url, headers=None, **kwargs):
        range_hdr = (headers or {}).get("Range", "")
        if range_hdr.startswith("bytes="):
            spec = range_hdr.split("=", 1)[1]
            start_s, end_s = spec.split("-", 1)
            start = int(start_s)
            end = int(end_s) if end_s else (len(payload) - 1)
            end = min(end, len(payload) - 1)
            part = payload[start : end + 1]
            with req_lock:
                if not (start == 0 and end == 0):
                    requested_ranges.append((start, end))
                    if pause_on_second_chunk["worker"] is not None and start >= 64 * 1024:
                        pause_on_second_chunk["worker"].pause()
            return _FakeResp(
                206,
                "https://cdn.r2.cloudflarestorage.com/model.safetensors",
                {
                    "content-length": str(len(part)),
                    "content-range": f"bytes {start}-{end}/{len(payload)}",
                    "etag": f'"{valid_sha}"',
                    "content-type": "application/octet-stream",
                },
                part,
            )
        return _FakeResp(
            200,
            "https://cdn.r2.cloudflarestorage.com/model.safetensors",
            {"content-length": str(len(payload)), "content-type": "application/octet-stream"},
            payload,
        )

    caplog.set_level(logging.INFO, logger="NeonRoute.CivitaiCatalog")

    # 1. Полная многопоточная загрузка с проверкой SHA-256 и логов
    dest1 = tmp_path / "mp_civitai.safetensors"
    w1 = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/777",
        dest_path=dest1,
        api_token="secret_civitai_token_123",
        expected_sha256=valid_sha,
        adaptive_multipart=True,
        max_connections=4,
        multipart_threshold_bytes=1024,
        chunk_size_bytes=32 * 1024,
    )
    fin1, err1 = [], []
    w1.finished_successfully.connect(lambda p: fin1.append(p))
    w1.error_occurred.connect(lambda e: err1.append(e))
    with patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", new=fake_get):
        w1.run()

    assert err1 == []
    assert len(fin1) == 1
    assert dest1.read_bytes() == payload
    assert not dest1.with_name(f"{dest1.name}.part").exists()
    assert not dest1.with_name(f"{dest1.name}.part.meta.json").exists()

    log_txt = caplog.text
    assert "Режим: многопоточный" in log_txt
    assert "SHA-256 подтверждён" in log_txt
    assert "secret_civitai_token_123" not in log_txt

    # 2. Пауза и докачка оставшихся чанков
    requested_ranges.clear()
    dest2 = tmp_path / "mp_civitai_resume.safetensors"
    w2 = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/778",
        dest_path=dest2,
        expected_sha256=valid_sha,
        adaptive_multipart=True,
        max_connections=2,
        multipart_threshold_bytes=1024,
        chunk_size_bytes=32 * 1024,
    )
    pause_on_second_chunk["worker"] = w2
    paused_evts = []
    w2.paused.connect(lambda pct, mb: paused_evts.append((pct, mb)))
    with patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", new=fake_get):
        w2.run()

    part2 = dest2.with_name(f"{dest2.name}.part")
    meta2 = dest2.with_name(f"{dest2.name}.part.meta.json")
    assert paused_evts
    assert part2.is_file() and meta2.is_file()
    assert len(json.loads(meta2.read_text(encoding="utf-8"))["completed_chunks"]) >= 1

    pause_on_second_chunk["worker"] = None
    requested_ranges.clear()
    w3 = CivitaiDownloadWorker(
        download_url="https://civitai.com/api/download/models/778",
        dest_path=dest2,
        expected_sha256=valid_sha,
        adaptive_multipart=True,
        max_connections=4,
        multipart_threshold_bytes=1024,
        chunk_size_bytes=32 * 1024,
    )
    fin3, err3 = [], []
    w3.finished_successfully.connect(lambda p: fin3.append(p))
    w3.error_occurred.connect(lambda e: err3.append(e))
    with patch("ui.dialogs.civitai_catalog_dialog.requests.Session.get", new=fake_get):
        w3.run()

    assert err3 == []
    assert len(fin3) == 1
    assert dest2.read_bytes() == payload
    assert len(requested_ranges) < 4


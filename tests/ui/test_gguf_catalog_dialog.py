"""
Unit & Integration tests for GGUFCatalogDialog and ModeModelSettingsDialog integration.
Covers hardware profile ranking (CPU, 4GB, 8GB, 16GB), strict ideal-fit filter,
HuggingFace search quantization selection, background download persistence across dialog close,
and cancel_event interruption.
"""

import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_app = QApplication.instance() or QApplication([])

from ui.dialogs import GGUFCatalogDialog, ModeModelSettingsDialog
import ui.dialogs.gguf_catalog_dialog as cat_mod
from ui.dialogs.gguf_catalog_dialog import (
    _GGUFDownloadWorker,
    _HFSearchWorker,
    evaluate_model_for_hardware,
)


def test_hardware_evaluation_matrix():
    # 1. CPU / iGPU (0 MB VRAM, 8 GB RAM): 3B (~2010 MB) -> tier 0, 7B (4470 MB) -> tier 2
    t_3b, _, badge_3b, _ = evaluate_model_for_hardware(2010.0, 0, 8192.0, "intel")
    t_7b, _, badge_7b, _ = evaluate_model_for_hardware(4470.0, 0, 8192.0, "intel")
    assert t_3b == 0 and "Оптимально" in badge_3b
    assert t_7b == 2 and "тяжёлая" in badge_7b

    # 2. 4 GB VRAM (GTX 1650, 16 GB RAM): 3B -> tier 0 (100% VRAM), 7B -> tier 1 (partial RAM)
    t4_3b, _, _, _ = evaluate_model_for_hardware(2010.0, 4096, 16384.0, "nvidia")
    t4_7b, _, _, _ = evaluate_model_for_hardware(4470.0, 4096, 16384.0, "nvidia")
    assert t4_3b == 0
    assert t4_7b == 1

    # 3. 8 GB VRAM (RTX 4060/5050, 16 GB RAM): 8B (4800 MB) -> tier 0, 12B (6960 MB) -> tier 1
    t8_8b, score_8b, _, _ = evaluate_model_for_hardware(4800.0, 8151, 16065.0, "nvidia")
    t8_3b, score_3b, _, _ = evaluate_model_for_hardware(2010.0, 8151, 16065.0, "nvidia")
    t8_12b, _, _, _ = evaluate_model_for_hardware(6960.0, 8151, 16065.0, "nvidia")
    assert t8_8b == 0
    assert t8_3b == 0
    assert score_8b < score_3b  # На 8 ГБ карте 8B модель ранжируется выше, чем 3B
    assert t8_12b == 1

    # 4. 16 GB VRAM: 12B (6960 MB) -> tier 0 и стоит выше 8B
    t16_12b, score16_12b, _, _ = evaluate_model_for_hardware(6960.0, 16384, 32768.0, "nvidia")
    t16_8b, score16_8b, _, _ = evaluate_model_for_hardware(4800.0, 16384, 32768.0, "nvidia")
    assert t16_12b == 0 and t16_8b == 0
    assert score16_12b < score16_8b


def test_catalog_strict_ideal_filter_and_mode_switching(tmp_path):
    fake_downloaded = tmp_path / "Qwen3-8B-Q4_K_M.gguf"
    fake_downloaded.write_bytes(b"GGUF" + b"\x00" * 1024)
    fake_part = tmp_path / "Llama-3.2-3B-Instruct-Q4_K_M.gguf.part"
    fake_part.write_bytes(b"GGUF" + b"\x00" * 512)

    with patch("ui.dialogs.gguf_catalog_dialog.get_system_config_snapshot") as mock_hw, \
         patch("ui.dialogs.gguf_catalog_dialog.resolve_target_models_dir", return_value=tmp_path), \
         patch(
             "services.server_config.ServerConfigResolver.discover_gguf_models",
             return_value={"Qwen3-8B-Q4_K_M": fake_downloaded},
         ):
        mock_hw.return_value = {
            "gpu_name": "RTX 5050 Laptop GPU",
            "vendor": "nvidia",
            "vram_total_mb": 8151,
            "ram_total_mb": 16065.0,
            "is_pure_compute": False,
            "os_reserve_mb": 600,
            "kv_cache_type": "q8_0",
            "kv_cache_mb": 602,
            "usable_vram_mb": 6479.0,
        }
        dlg = GGUFCatalogDialog()
        try:
            # 1. Вкладка "Модели" (по умолчанию): строгий фильтр скрывает 12B, и не предлагает уже скачанную Qwen3-8B
            assert dlg.sw_only_ideal.isChecked() is True
            shown = list(dlg._cards_by_filename.keys())
            assert "qwen2.5-coder-7b-instruct-q4_k_m.gguf" in shown
            assert "Qwen3-8B-Q4_K_M.gguf" not in shown
            assert "google_gemma-3-12b-it-Q4_K_M.gguf" not in shown

            # Отключение строгого фильтра 'Оптимизированные' возвращает 12B модель
            dlg.sw_only_ideal.setChecked(False)
            all_shown = list(dlg._cards_by_filename.keys())
            assert "google_gemma-3-12b-it-Q4_K_M.gguf" in all_shown

            # 2. Вкладка "Скачанные": синхронизирована с ServerConfigResolver.discover_gguf_models()
            dlg._on_mode_filter_changed("downloaded")
            dl_shown = list(dlg._cards_by_filename.keys())
            assert dl_shown == ["Qwen3-8B-Q4_K_M.gguf"]
            assert dlg._cards_by_filename["Qwen3-8B-Q4_K_M.gguf"].btn_download.text() == "Установлена"

            # 3. Вкладка "Скачивание": отображает недокачанный .part файл
            dlg._on_mode_filter_changed("downloading")
            ing_shown = list(dlg._cards_by_filename.keys())
            assert ing_shown == ["Llama-3.2-3B-Instruct-Q4_K_M.gguf"]
            assert "Докачать" in dlg._cards_by_filename["Llama-3.2-3B-Instruct-Q4_K_M.gguf"].btn_download.text()
        finally:
            dlg.close()


def test_hf_search_worker_picks_best_fitting_quant():
    fake_models = [SimpleNamespace(id="test-org/Test-Coder-8B-GGUF", downloads=12500, gated=False, private=False)]
    fake_info = SimpleNamespace(
        siblings=[
            SimpleNamespace(rfilename="mmproj-model-f16.gguf", size=600 * 1024 * 1024),
            SimpleNamespace(rfilename="Test-Coder-8B-Q8_0.gguf", size=8500 * 1024 * 1024),
            SimpleNamespace(rfilename="Test-Coder-8B-Q4_K_M.gguf", size=4650 * 1024 * 1024),
            SimpleNamespace(rfilename="Test-Coder-8B-Q2_K.gguf", size=2900 * 1024 * 1024),
        ]
    )
    hw_8gb = {
        "vram_total_mb": 8151,
        "ram_total_mb": 16065.0,
        "vendor": "nvidia",
        "is_pure_compute": False,
        "kv_cache_type": "q8_0",
    }
    captured = {}

    with patch("huggingface_hub.HfApi") as MockApi:
        inst = MockApi.return_value
        inst.list_models.return_value = fake_models
        inst.model_info.return_value = fake_info

        worker = _HFSearchWorker("test coder", hw_8gb)
        worker.results_ready.connect(lambda q, items, err: captured.update({"q": q, "items": items, "err": err}))
        worker.run()

    assert captured["err"] == ""
    assert len(captured["items"]) == 1
    best_item = captured["items"][0]
    # Должен автоматически выбрать Q4_K_M (tier 0 для 8 ГБ), отсечь mmproj и поставить Q8_0 (tier 1) ниже
    assert best_item["filename"] == "Test-Coder-8B-Q4_K_M.gguf"
    assert best_item["tier"] == 0
    assert all("mmproj" not in v["filename"] for v in best_item["variants"])


def test_background_download_survives_dialog_close_and_supports_cancel(tmp_path):
    payload = b"GGUF" + (b"X" * (256 * 1024))
    allow_finish_event = threading.Event()
    first_chunk_sent = threading.Event()

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            # Отправляем первый чанк и ждём сигнала от теста
            self.wfile.write(payload[:65536])
            self.wfile.flush()
            first_chunk_sent.set()
            allow_finish_event.wait(timeout=3.0)
            try:
                self.wfile.write(payload[65536:])
                self.wfile.flush()
            except Exception:
                pass
        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        dest = tmp_path / "sample-model.gguf"
        worker = _GGUFDownloadWorker(
            url=f"http://127.0.0.1:{srv.server_port}/sample-model.gguf",
            dest_path=dest,
            model_title="Sample Model",
        )
        cat_mod._ACTIVE_DOWNLOAD_WORKER = worker
        worker.start()
        assert first_chunk_sent.wait(timeout=2.0)

        with patch("ui.dialogs.gguf_catalog_dialog.resolve_target_models_dir", return_value=tmp_path):
            dlg = GGUFCatalogDialog()
            assert not dlg.active_dl_banner.isHidden()
            # Закрываем окно во время скачивания — воркер продолжает качать в фоне
            dlg.reject()
            assert worker.isRunning()

        allow_finish_event.set()
        worker.wait(3000)
        assert dest.is_file() and dest.stat().st_size == len(payload)
    finally:
        allow_finish_event.set()
        cat_mod._ACTIVE_DOWNLOAD_WORKER = None
        srv.shutdown()


def test_catalog_card_layout_and_optimized_filter_label():
    dlg = GGUFCatalogDialog()
    try:
        dlg.show()
        _app.processEvents()

        # 1. Проверяем наличие компактной подписи 'Оптимизированные:'
        found_label = False
        for ch in dlg.body_widget.findChildren(cat_mod.CaptionLabel):
            if ch.text().startswith("Оптимизированные"):
                found_label = True
                assert "Оптимизированные" in ch.text()
                break
        assert found_label, "Лейбл 'Оптимизированные:' должен присутствовать в интерфейсе"

        # 2. Проверяем карточки: они должны компактно вписываться в viewport с видимой кнопкой 'Скачать'
        assert len(dlg._cards_by_filename) > 0
        for fn, card in dlg._cards_by_filename.items():
            assert card.minimumSizeHint().width() < 620, f"Card minSizeHint {card.minimumSizeHint()} too wide!"
            cw = card.width()
            btn_g = card.btn_download.geometry()
            badge_g = card.lbl_hw_badge.geometry()
            assert btn_g.x() + btn_g.width() <= cw + 2, "Кнопка Скачать не должна вылезать за правый край карточки"
            assert badge_g.x() + badge_g.width() <= cw + 2, "Бейдж совместимости не должен вылезать за карточку"
            assert card.btn_download.isVisible(), "Кнопка Скачать должна быть видимой"
            break
    finally:
        dlg.close()


def test_orphaned_search_worker_lifecycle_on_retrigger_and_close():
    cat_mod._ORPHANED_SEARCH_WORKERS.clear()
    hw_snap = {"vram_total_mb": 8151, "ram_total_mb": 16065.0, "vendor": "nvidia"}

    class MockWorker(cat_mod._HFSearchWorker):
        def __init__(self, query, hw):
            super().__init__(query, hw, parent=None)
            self.started_event = threading.Event()
            self.block_event = threading.Event()

        def run(self):
            self.started_event.set()
            self.block_event.wait(timeout=2.0)

    dlg = GGUFCatalogDialog()
    try:
        w1 = MockWorker("query1", hw_snap)
        dlg._search_worker = w1
        w1.start()
        assert w1.started_event.wait(timeout=1.0)

        # 1. Повторный поиск при бегущем предыдущем воркере
        w2 = MockWorker("query2", hw_snap)
        with patch("ui.dialogs.gguf_catalog_dialog._HFSearchWorker", return_value=w2):
            dlg.search_input.setText("query2")
            dlg._trigger_search()

        # w1 должен быть перенесён в _ORPHANED_SEARCH_WORKERS, и у него вызван abort()
        assert w1 in cat_mod._ORPHANED_SEARCH_WORKERS
        assert w1._aborted is True
        assert dlg._search_worker is w2

        # 2. Разблокируем w1 и ждём его завершения
        w1.block_event.set()
        w1.wait(2000)
        _app.processEvents()

        # w1 должен быть автоматически удалён из _ORPHANED_SEARCH_WORKERS по сигналу finished
        assert w1 not in cat_mod._ORPHANED_SEARCH_WORKERS

        # 3. Закрытие окна при бегущем w2
        w2.start()
        assert w2.started_event.wait(timeout=1.0)
        dlg.reject()

        assert w2 in cat_mod._ORPHANED_SEARCH_WORKERS
        assert w2._aborted is True
        assert dlg._search_worker is None

        # Разблокируем w2
        w2.block_event.set()
        w2.wait(2000)
        _app.processEvents()
        assert w2 not in cat_mod._ORPHANED_SEARCH_WORKERS
    finally:
        dlg.close()
        cat_mod._ORPHANED_SEARCH_WORKERS.clear()


def test_active_download_worker_cleared_on_thread_finished(tmp_path):
    class MockDownloadWorker(cat_mod._GGUFDownloadWorker):
        def __init__(self):
            super().__init__(url="http://fake", dest_path=tmp_path / "dummy.gguf", model_title="Dummy")
            self.run_finished = threading.Event()

        def run(self):
            self.run_finished.wait(timeout=2.0)

    w = MockDownloadWorker()
    cat_mod._ACTIVE_DOWNLOAD_WORKER = w
    w.finished.connect(lambda: cat_mod._on_global_download_worker_finished(w))
    w.start()

    assert cat_mod.get_active_download_worker() is w
    w.run_finished.set()
    w.wait(2000)
    _app.processEvents()

    assert cat_mod._ACTIVE_DOWNLOAD_WORKER is None
    assert cat_mod.get_active_download_worker() is None


def test_gguf_download_worker_verifies_etag_sha256_and_cleans_corrupt_part(tmp_path):
    import hashlib

    payload = b"GGUF" + (b"M" * 4096)
    valid_sha = hashlib.sha256(payload).hexdigest()
    header_sha = {"value": valid_sha}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Linked-ETag", f'"{header_sha["value"]}"')
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        # 1. Валидный X-Linked-ETag -> успех
        dest_ok = tmp_path / "good.gguf"
        results_ok = []
        w_ok = _GGUFDownloadWorker(
            url=f"http://127.0.0.1:{srv.server_port}/good.gguf",
            dest_path=dest_ok,
            model_title="Good Model",
        )
        w_ok.finished_signal.connect(lambda *args: results_ok.append(args))
        w_ok.start()
        w_ok.wait(3000)
        _app.processEvents()
        assert results_ok and results_ok[0][0] is True
        assert dest_ok.read_bytes() == payload

        # 2. Несовпадающий X-Linked-ETag -> ошибка и удаление битого .part
        header_sha["value"] = "f" * 64
        dest_bad = tmp_path / "bad.gguf"
        results_bad = []
        w_bad = _GGUFDownloadWorker(
            url=f"http://127.0.0.1:{srv.server_port}/bad.gguf",
            dest_path=dest_bad,
            model_title="Bad Model",
        )
        w_bad.finished_signal.connect(lambda *args: results_bad.append(args))
        w_bad.start()
        w_bad.wait(3000)
        _app.processEvents()
        assert results_bad and results_bad[0][0] is False
        assert "SHA256" in results_bad[0][3]
        assert not dest_bad.exists()
        assert not dest_bad.with_suffix(".gguf.part").exists()
    finally:
        srv.shutdown()


def test_gguf_download_pause_preserves_part_and_allows_resume(tmp_path):
    """Пауза сохраняет .part и .part.meta.json, а повторный запуск докачивает модель через 206."""
    import hashlib

    payload = b"GGUF" + (b"R" * (256 * 1024))
    valid_sha = hashlib.sha256(payload).hexdigest()
    first_chunk_sent = threading.Event()
    allow_more = threading.Event()

    class _RangeHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            range_hdr = self.headers.get("Range")
            if range_hdr and range_hdr.startswith("bytes="):
                start = int(range_hdr.split("=", 1)[1].split("-", 1)[0])
                part = payload[start:]
                self.send_response(206)
                self.send_header("Content-Length", str(len(part)))
                self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                self.send_header("ETag", f'"{valid_sha}"')
                self.send_header("X-Linked-ETag", f'"{valid_sha}"')
                self.end_headers()
                self.wfile.write(part)
                self.wfile.flush()
                return

            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("ETag", f'"{valid_sha}"')
            self.send_header("X-Linked-ETag", f'"{valid_sha}"')
            self.end_headers()
            self.wfile.write(payload[:65536])
            self.wfile.flush()
            first_chunk_sent.set()
            allow_more.wait(timeout=2.0)

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _RangeHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        dest = tmp_path / "pausable.gguf"
        part = dest.with_suffix(".gguf.part")
        meta = part.with_name(part.name + ".meta.json")

        # 1. Старт и пауза после записи первого чанка
        res1 = []
        first_progress = threading.Event()
        w1 = _GGUFDownloadWorker(
            url=f"http://127.0.0.1:{srv.server_port}/pausable.gguf",
            dest_path=dest,
            model_title="Pausable",
            expected_sha256=valid_sha,
        )
        w1.progress_signal.connect(lambda *args: first_progress.set())
        w1.finished_signal.connect(lambda *args: res1.append(args))
        w1.start()
        assert first_chunk_sent.wait(timeout=2.0)
        deadline = time.monotonic() + 2.0
        while not first_progress.is_set() and time.monotonic() < deadline:
            _app.processEvents()
            time.sleep(0.01)
        assert first_progress.is_set()
        w1.pause()
        allow_more.set()
        w1.wait(3000)
        _app.processEvents()

        assert res1 and res1[0][0] is False
        assert res1[0][3].startswith("PAUSED:")
        assert part.is_file() and part.stat().st_size > 0
        assert meta.is_file()

        # 2. Повторный запуск докачивает остаток
        res2 = []
        w2 = _GGUFDownloadWorker(
            url=f"http://127.0.0.1:{srv.server_port}/pausable.gguf",
            dest_path=dest,
            model_title="Pausable",
            expected_sha256=valid_sha,
        )
        w2.finished_signal.connect(lambda *args: res2.append(args))
        w2.start()
        w2.wait(3000)
        _app.processEvents()

        assert res2 and res2[0][0] is True
        assert dest.read_bytes() == payload
        assert not part.exists()
        assert not meta.exists()
    finally:
        allow_more.set()
        srv.shutdown()


def test_gguf_stop_confirmation_dialog_and_cache_cleanup(tmp_path):
    """Кнопка 'Остановить' показывает диалог подтверждения и очищает .part/.meta.json только при согласии."""
    dlg = GGUFCatalogDialog()
    try:
        dlg.models_dir = tmp_path
        fname = "stopped_model.gguf"
        part = tmp_path / f"{fname}.part"
        meta = tmp_path / f"{fname}.part.meta.json"
        part.write_bytes(b"GGUF" + b"A" * 1024)
        meta.write_text('{"etag": "\\"abc\\"", "total_bytes": 4096}', encoding="utf-8")

        # 1. Проверка текста и кнопок модального окна подтверждения
        confirm_dlg = cat_mod._ConfirmStopDownloadDialog(dlg._current_palette, fname, parent=dlg)
        try:
            assert "Вы точно хотите прервать скачивание?" in confirm_dlg.findChild(
                cat_mod.QLabel, "confirmTitle"
            ).text()
            assert confirm_dlg.btn_keep.text() == "Продолжить скачивание"
            assert confirm_dlg.btn_confirm.text() == "Да, остановить"
        finally:
            confirm_dlg.close()

        # 2. Отказ в диалоге -> кэш сохраняется
        with patch.object(cat_mod._ConfirmStopDownloadDialog, "exec", return_value=cat_mod.FramelessDialog.DialogCode.Rejected):
            dlg._stop_download_with_confirm(fname)
        assert part.is_file()
        assert meta.is_file()

        # 3. Подтверждение в диалоге -> кэш .part и .meta.json удаляется
        with patch.object(cat_mod._ConfirmStopDownloadDialog, "exec", return_value=cat_mod.FramelessDialog.DialogCode.Accepted):
            dlg._stop_download_with_confirm(fname)
        assert not part.exists()
        assert not meta.exists()

        # 4. Проверка кнопок Пауза / Остановить на карточке
        card = next(iter(dlg._cards_by_filename.values()))
        card.set_downloading_state(512 * 1024, 1024 * 1024, 5.0)
        assert not card.btn_pause_dl.isHidden()
        assert not card.btn_cancel_dl.isHidden()
        assert card.btn_cancel_dl.text() == "Остановить"
    finally:
        dlg.close()


def test_downloading_tab_restores_repo_id_and_url_from_part_meta(tmp_path):
    """Модель не из CURATED_GGUF_MODELS восстанавливает repo_id, url, title и sha256 из .part.meta.json."""
    import json
    from unittest.mock import MagicMock

    fname = "Granite-4.0-H-1B-BE-Q4_K_M.gguf"
    part = tmp_path / f"{fname}.part"
    meta = tmp_path / f"{fname}.part.meta.json"
    part.write_bytes(b"GGUF" + b"X" * 2048)
    meta.write_text(
        json.dumps(
            {
                "url": f"https://huggingface.co/taronaeo/Granite-4.0-H-1B-BE-GGUF/resolve/main/{fname}",
                "repo_id": "taronaeo/Granite-4.0-H-1B-BE-GGUF",
                "model_title": "Granite-4.0-H-1B-BE-GGUF",
                "etag": '"abc"',
                "total_bytes": 10485760,
                "sha256": "b" * 64,
            }
        ),
        encoding="utf-8",
    )

    with patch("ui.dialogs.gguf_catalog_dialog.resolve_target_models_dir", return_value=tmp_path):
        dlg = GGUFCatalogDialog()
        try:
            dlg._on_mode_filter_changed("downloading")
            assert fname in dlg._cards_by_filename
            card = dlg._cards_by_filename[fname]
            assert card.model_data["repo_id"] == "taronaeo/Granite-4.0-H-1B-BE-GGUF"
            assert card.model_data["sha256"] == "b" * 64
            assert card.model_data["title"] == "Granite-4.0-H-1B-BE-GGUF"

            captured = {}

            class _FakeWorker:
                def __init__(self, url, dest_path, model_title, expected_sha256="", repo_id="", extra_downloads=None):
                    captured["url"] = url
                    captured["repo_id"] = repo_id
                    captured["sha256"] = expected_sha256
                    captured["extra_downloads"] = extra_downloads
                    self.finished_signal = MagicMock()
                    self.finished = MagicMock()
                    self.progress_signal = MagicMock()
                    self.last_downloaded = 0
                    self.last_total = 0
                    self.last_speed_mb = 0.0
                    self.filename = dest_path.name
                    self.step_index = 1
                    self.step_count = 1 + len(extra_downloads or [])
                    self.active_label = ""

                def start(self):
                    pass

                def isRunning(self):
                    return False

            with patch("ui.dialogs.gguf_catalog_dialog._GGUFDownloadWorker", side_effect=_FakeWorker):
                dlg._start_model_download(card.model_data)

            assert captured["repo_id"] == "taronaeo/Granite-4.0-H-1B-BE-GGUF"
            assert captured["url"] == f"https://huggingface.co/taronaeo/Granite-4.0-H-1B-BE-GGUF/resolve/main/{fname}"
            assert captured["sha256"] == "b" * 64
        finally:
            cat_mod._ACTIVE_DOWNLOAD_WORKER = None
            dlg.close()


def test_vision_and_mtp_capabilities_and_filter(tmp_path):
    from services.server_config import ServerConfigResolver

    # 1. detect_model_capabilities covers thinking, vision, tools, mtp
    caps_qwen_vl = cat_mod.detect_model_capabilities(
        {
            "title": "Qwen 2.5 VL 7B Instruct",
            "filename": "Qwen_Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf",
            "mmproj_filename": "mmproj-Qwen_Qwen2.5-VL-7B-Instruct-f16.gguf",
        }
    )
    assert "vision" in caps_qwen_vl
    assert "tools" in caps_qwen_vl

    caps_mtp = cat_mod.detect_model_capabilities(
        {"title": "DeepSeek R1 Distill", "filename": "deepseek-r1-mtp-q4_k_m.gguf"}
    )
    assert "thinking" in caps_mtp
    assert "mtp" in caps_mtp

    # 2. ServerConfigResolver resolves mmproj for gemma-3 models
    resolver_dir = tmp_path / "resolver_check"
    resolver_dir.mkdir()
    gemma_model = resolver_dir / "google_gemma-3-12b-it-Q4_K_M.gguf"
    gemma_mmproj = resolver_dir / "mmproj-google_gemma-3-12b-it-f16.gguf"
    gemma_model.write_bytes(b"GGUF")
    gemma_mmproj.write_bytes(b"GGUF")
    assert ServerConfigResolver.resolve_mmproj_for_model(gemma_model) == gemma_mmproj.resolve()

    # 3. Vision filter chip shows only vision models
    with patch("ui.dialogs.gguf_catalog_dialog.get_system_config_snapshot") as mock_hw, \
         patch("ui.dialogs.gguf_catalog_dialog.resolve_target_models_dir", return_value=tmp_path), \
         patch("services.server_config.ServerConfigResolver.discover_gguf_models", return_value={}):
        mock_hw.return_value = {
            "gpu_name": "RTX 5050 Laptop GPU",
            "vendor": "nvidia",
            "vram_total_mb": 8151,
            "ram_total_mb": 16065.0,
            "is_pure_compute": False,
            "os_reserve_mb": 600,
            "kv_cache_type": "q8_0",
            "kv_cache_mb": 602,
            "usable_vram_mb": 6479.0,
        }
        dlg = GGUFCatalogDialog()
        try:
            dlg.sw_only_ideal.setChecked(False)
            dlg.btn_filter_vision.setChecked(True)
            shown = list(dlg._cards_by_filename.keys())
            assert "Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf" in shown
            assert "Qwen_Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf" in shown
            assert "google_gemma-3-12b-it-Q4_K_M.gguf" in shown
            assert "Llama-3.2-3B-Instruct-Q4_K_M.gguf" not in shown
        finally:
            dlg.close()


def test_hf_search_worker_attaches_mmproj_for_vision_model():
    fake_models = [SimpleNamespace(id="org/Qwen2.5-VL-7B-Instruct-GGUF", downloads=5000, gated=False, private=False)]
    fake_info = SimpleNamespace(
        siblings=[
            SimpleNamespace(rfilename="mmproj-Qwen2.5-VL-7B-f16.gguf", size=1200 * 1024 * 1024),
            SimpleNamespace(rfilename="mmproj-Qwen2.5-VL-7B-Q8_0.gguf", size=800 * 1024 * 1024),
            SimpleNamespace(rfilename="Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf", size=4400 * 1024 * 1024),
        ]
    )
    hw_8gb = {
        "vram_total_mb": 8151,
        "ram_total_mb": 16065.0,
        "vendor": "nvidia",
        "is_pure_compute": False,
        "kv_cache_type": "q8_0",
    }
    captured = {}

    with patch("huggingface_hub.HfApi") as MockApi:
        inst = MockApi.return_value
        inst.list_models.return_value = fake_models
        inst.model_info.return_value = fake_info

        worker = _HFSearchWorker("qwen2.5 vl", hw_8gb)
        worker.results_ready.connect(lambda q, items, err: captured.update({"q": q, "items": items, "err": err}))
        worker.run()

    assert captured["err"] == ""
    assert len(captured["items"]) == 1
    item = captured["items"][0]
    assert item["mmproj_filename"] == "mmproj-Qwen2.5-VL-7B-Q8_0.gguf"
    assert "vision" in item["capabilities"]
    assert all("mmproj" not in v["filename"] for v in item["variants"])


def test_curated_sorting_prefers_newer_models_within_same_tier(tmp_path):
    with patch("ui.dialogs.gguf_catalog_dialog.get_system_config_snapshot") as mock_hw, \
         patch("ui.dialogs.gguf_catalog_dialog.resolve_target_models_dir", return_value=tmp_path), \
         patch("services.server_config.ServerConfigResolver.discover_gguf_models", return_value={}):
        mock_hw.return_value = {
            "gpu_name": "RTX 5050 Laptop GPU",
            "vendor": "nvidia",
            "vram_total_mb": 8151,
            "ram_total_mb": 16065.0,
            "is_pure_compute": False,
            "os_reserve_mb": 600,
            "kv_cache_type": "q8_0",
            "kv_cache_mb": 602,
            "usable_vram_mb": 6479.0,
        }
        dlg = GGUFCatalogDialog()
        try:
            shown = list(dlg._cards_by_filename.keys())
            assert shown[0] == "Qwen3-8B-Q4_K_M.gguf"
            assert shown.index("Qwen_Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf") < shown.index(
                "qwen2.5-coder-7b-instruct-q4_k_m.gguf"
            )
            assert shown.index("qwen2.5-coder-7b-instruct-q4_k_m.gguf") < shown.index(
                "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
            )
        finally:
            dlg.close()


def test_hf_fresh_worker_and_tab_filtering(tmp_path):
    from datetime import datetime, timezone

    fake_old = SimpleNamespace(
        id="bartowski/Old-Model-8B-GGUF",
        downloads=100,
        likes=5,
        gated=False,
        private=False,
        last_modified=datetime(2024, 1, 10, tzinfo=timezone.utc),
    )
    fake_new_vl = SimpleNamespace(
        id="Qwen/Qwen3-VL-8B-Instruct-GGUF",
        downloads=50000,
        likes=800,
        gated=False,
        private=False,
        last_modified=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )

    def _model_info(repo_id, files_metadata=True):
        if "Old-Model" in repo_id:
            return SimpleNamespace(
                last_modified=fake_old.last_modified,
                downloads=100,
                likes=5,
                siblings=[SimpleNamespace(rfilename="Old-Model-8B-Q4_K_M.gguf", size=4500 * 1024 * 1024)],
            )
        return SimpleNamespace(
            last_modified=fake_new_vl.last_modified,
            downloads=50000,
            likes=800,
            siblings=[
                SimpleNamespace(rfilename="Qwen3-VL-8B-Q4_K_M.gguf", size=4500 * 1024 * 1024),
                SimpleNamespace(rfilename="mmproj-Qwen3-VL-8B-Q8_0.gguf", size=800 * 1024 * 1024),
            ],
        )

    def _list_models(author=None, filter=None, sort=None, limit=None):
        if author == "bartowski":
            return [fake_old]
        if author == "Qwen":
            return [fake_new_vl]
        return []

    hw_8gb = {
        "vram_total_mb": 8151,
        "ram_total_mb": 16065.0,
        "vendor": "nvidia",
        "is_pure_compute": False,
        "kv_cache_type": "q8_0",
    }
    captured = {}

    with patch("huggingface_hub.HfApi") as MockApi:
        inst = MockApi.return_value
        inst.list_models.side_effect = _list_models
        inst.model_info.side_effect = _model_info

        worker = cat_mod._HFFreshWorker(hw_snap=hw_8gb)
        worker.results_ready.connect(lambda items, err: captured.update({"items": items, "err": err}))
        worker.run()

    assert captured["err"] == ""
    items = captured["items"]
    assert len(items) == 2
    assert items[0]["repo_id"] == "Qwen/Qwen3-VL-8B-Instruct-GGUF"
    assert items[0]["mmproj_filename"] == "mmproj-Qwen3-VL-8B-Q8_0.gguf"
    assert "vision" in items[0]["capabilities"]
    assert "thinking" in items[0]["capabilities"]

    # Fresh tab respects Vision filter using preloaded results without spawning network threads
    with patch("ui.dialogs.gguf_catalog_dialog.get_system_config_snapshot") as mock_hw, \
         patch("ui.dialogs.gguf_catalog_dialog.resolve_target_models_dir", return_value=tmp_path), \
         patch("services.server_config.ServerConfigResolver.discover_gguf_models", return_value={}):
        mock_hw.return_value = {
            **hw_8gb,
            "gpu_name": "RTX 5050 Laptop GPU",
            "is_pure_compute": False,
            "os_reserve_mb": 600,
            "kv_cache_mb": 602,
            "usable_vram_mb": 6479.0,
        }
        dlg = GGUFCatalogDialog()
        try:
            dlg._fresh_results = items
            dlg._on_mode_filter_changed("fresh")
            assert list(dlg._cards_by_filename.keys()) == ["Qwen3-VL-8B-Q4_K_M.gguf", "Old-Model-8B-Q4_K_M.gguf"]
            dlg.btn_filter_vision.setChecked(True)
            assert list(dlg._cards_by_filename.keys()) == ["Qwen3-VL-8B-Q4_K_M.gguf"]
        finally:
            dlg.close()


def test_hf_workers_exclude_mtp_dflash_and_vision_sidecars():
    from datetime import datetime, timezone

    fake_repo = SimpleNamespace(
        id="unsloth/Qwen4-35B-A3B-GGUF",
        downloads=100000,
        likes=500,
        gated=False,
        private=False,
        last_modified=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    fake_info = SimpleNamespace(
        last_modified=fake_repo.last_modified,
        downloads=100000,
        likes=500,
        siblings=[
            SimpleNamespace(rfilename="MTP/dflash-Qwen4-35B-A3B-Q4_K_M.gguf", size=220 * 1024 * 1024),
            SimpleNamespace(rfilename="dflash-Qwen4-35B-A3B-Q4_K_M.gguf", size=1750 * 1024 * 1024),
            SimpleNamespace(rfilename="vision/encoder-Qwen4-Q8_0.gguf", size=900 * 1024 * 1024),
            SimpleNamespace(rfilename="Qwen4-35B-A3B-Q4_K_M.gguf", size=20000 * 1024 * 1024),
        ],
    )
    hw_8gb = {
        "vram_total_mb": 8151,
        "ram_total_mb": 16065.0,
        "vendor": "nvidia",
        "is_pure_compute": False,
        "kv_cache_type": "q8_0",
    }
    captured_fresh = {}
    captured_search = {}

    with patch("huggingface_hub.HfApi") as MockApi:
        inst = MockApi.return_value
        inst.list_models.return_value = [fake_repo]
        inst.model_info.return_value = fake_info

        fw = cat_mod._HFFreshWorker(hw_snap=hw_8gb, authors=("unsloth",))
        fw.results_ready.connect(lambda items, err: captured_fresh.update({"items": items, "err": err}))
        fw.run()

        sw = _HFSearchWorker("qwen4", hw_8gb)
        sw.results_ready.connect(lambda q, items, err: captured_search.update({"items": items, "err": err}))
        sw.run()

    for res in (captured_fresh, captured_search):
        assert res["err"] == ""
        assert len(res["items"]) == 1
        item = res["items"][0]
        assert item["filename"] == "Qwen4-35B-A3B-Q4_K_M.gguf"
        assert item["tier"] == 2  # Не должна маскироваться под tier 0 за счёт мелкого MTP/dflash
        assert "mtp" in item["capabilities"]
        assert all("dflash" not in v["filename"].lower() for v in item["variants"])
        assert all("mtp/" not in v["filename"].lower() for v in item["variants"])
        assert all("vision/" not in v["filename"].lower() for v in item["variants"])

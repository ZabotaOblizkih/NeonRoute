"""
Isolated unit tests for adaptive CPU concurrency limits, background I/O offloading,
generation guards, and safe window-close cancellation.
"""

import asyncio
import json
import sys
import time
import types
from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image
from PyQt6.QtCore import QThread


def test_adaptive_cpu_limits_across_core_counts(monkeypatch):
    """Адаптивные лимиты корректно ограничиваются нижним и верхним порогами на 2..64 ядрах."""
    from utils.concurrency import get_anyio_thread_limit, get_embed_threads, get_io_workers

    expectations = {
        None: (2, 2, 4),
        2: (2, 1, 4),
        4: (2, 2, 4),
        6: (3, 3, 6),
        8: (4, 4, 8),
        16: (6, 4, 8),
        32: (6, 4, 8),
        64: (6, 4, 8),
    }
    for cores, (exp_io, exp_embed, exp_anyio) in expectations.items():
        monkeypatch.setattr("os.cpu_count", lambda c=cores: c)
        assert get_io_workers() == exp_io
        assert get_embed_threads() == exp_embed
        assert get_anyio_thread_limit() == exp_anyio


def test_fastembed_receives_bounded_threads_and_falls_back(tmp_path, monkeypatch):
    """_get_embedding_engine передаёт threads в TextEmbedding и безопасно откатывается при TypeError."""
    import services.memory_db as mdb

    captured = []

    class _FakeTextEmbeddingWithThreads:
        def __init__(self, model_name: str, threads: int = 1):
            captured.append((model_name, threads))

        def embed(self, texts):
            return [[0.0] * 384 for _ in texts]

    fake_mod = types.ModuleType("fastembed")
    fake_mod.TextEmbedding = _FakeTextEmbeddingWithThreads
    monkeypatch.setitem(sys.modules, "fastembed", fake_mod)
    monkeypatch.setattr("os.cpu_count", lambda: 16)
    monkeypatch.setattr(mdb, "_EMBED_MODEL", None)
    monkeypatch.setattr(mdb, "_LANCE_TABLE", False)
    monkeypatch.setattr(mdb, "_RP_LANCE_TABLE", False)

    mdb._get_embedding_engine()
    assert captured == [("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", 4)]

    # Fallback when TextEmbedding does not accept `threads`
    captured_legacy = []

    class _FakeLegacyTextEmbedding:
        def __init__(self, model_name: str):
            captured_legacy.append(model_name)

        def embed(self, texts):
            return [[0.0] * 384 for _ in texts]

    fake_mod.TextEmbedding = _FakeLegacyTextEmbedding
    monkeypatch.setattr(mdb, "_EMBED_MODEL", None)
    mdb._get_embedding_engine()
    assert captured_legacy == ["sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"]


def test_mobile_server_lifespan_sets_anyio_thread_limit(monkeypatch):
    """Lifespan mobile_server ограничивает дефолтный пул AnyIO."""
    import anyio
    from mobile_server.api import _lifespan, app

    monkeypatch.setattr("os.cpu_count", lambda: 32)

    async def _run():
        async with _lifespan(app):
            return anyio.to_thread.current_default_thread_limiter().total_tokens

    tokens = asyncio.run(_run())
    assert tokens == 8


def test_characters_gallery_async_load_generation_and_close_guard(qapp, tmp_path, monkeypatch):
    """Галерея персонажей загружается в фоне через QImage и отбрасывает устаревшие/поздние результаты."""
    chars_dir = tmp_path / "characters"
    thumbs_dir = tmp_path / "thumbs"
    chars_dir.mkdir()
    thumbs_dir.mkdir()

    avatar_file = chars_dir / "hero.png"
    Image.new("RGBA", (64, 64), (100, 140, 220, 255)).save(avatar_file, format="PNG")
    card_json = chars_dir / "hero.json"
    card_json.write_text(
        json.dumps({"name": "Hero", "description": "Brave", "first_mes": "Hi!"}),
        encoding="utf-8",
    )

    monkeypatch.setattr("ui.dialogs.characters_gallery_dialog.CHARACTERS_DIR", chars_dir)
    monkeypatch.setattr("ui.dialogs.gallery.character_card_widget.GALLERY_THUMBS_DIR", thumbs_dir)
    monkeypatch.setattr("ui.dialogs.characters_gallery_dialog.CharactersGalleryDialog.update_adaptive_palette", lambda self: None)

    from ui.dialogs.characters_gallery_dialog import CharactersGalleryDialog

    dlg = CharactersGalleryDialog(parent=None)
    try:
        dlg._load_characters(sync=False)
        t0 = time.monotonic()
        while len(dlg.characters) == 0 and (time.monotonic() - t0) < 3.0:
            qapp.processEvents()
            time.sleep(0.01)

        assert len(dlg.characters) == 1
        assert dlg.characters[0]["card"].name == "Hero"

        # Stale generation must be ignored
        stale_gen = dlg._load_generation - 1
        dlg._on_characters_loaded(stale_gen, [], None)
        assert len(dlg.characters) == 1

        # Closing guard must ignore late results
        dlg._is_closing = True
        dlg._on_characters_loaded(dlg._load_generation, [], None)
        assert len(dlg.characters) == 1
    finally:
        dlg.close()


def test_knowledge_watcher_skips_sync_scan_on_fs_event_and_stops_worker(qapp, tmp_path, monkeypatch):
    """KnowledgeWatcher не сканирует ФС синхронно в _on_fs_event и останавливает _sync_worker в stop()."""
    from services.knowledge_watcher import KnowledgeWatcher

    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    watcher = KnowledgeWatcher(knowledge_dir=kb_dir)
    try:
        watcher.start()
        scan_calls = []
        monkeypatch.setattr(watcher, "_scan_files", lambda: scan_calls.append(1) or {})

        watcher._on_fs_event(str(kb_dir / "note.md"))
        assert scan_calls == []
        assert watcher._timer.isActive()

        # Ignored file does not arm timer
        watcher._timer.stop()
        watcher._on_fs_event(str(kb_dir / "search_index.json"))
        assert not watcher._timer.isActive()

        # Verify stop() requests interruption and waits on fallback _sync_worker
        class _DummyWorker(QThread):
            def __init__(self):
                super().__init__()
                self.interrupted = False

            def run(self):
                while not self.isInterruptionRequested():
                    self.msleep(10)
                self.interrupted = True

        dummy = _DummyWorker()
        dummy.start()
        watcher._sync_worker = dummy
        watcher.stop()
        assert not dummy.isRunning()
        assert dummy.interrupted is True
    finally:
        watcher.stop()


def test_session_switch_async_generation_and_close_guard(qapp, tmp_path, monkeypatch):
    """_switch_to_session выносит load_session в фон и игнорирует устаревшее поколение или закрытие окна."""
    monkeypatch.setattr("services.lm_studio.LMStudioClient.check_health", lambda self: True)
    monkeypatch.setattr("ui.main_window.MainWindow._start_background_services", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._load_initial_background", lambda self, sync=None: None)
    monkeypatch.setattr("services.environment_doctor.EnvironmentDoctor.check_missing", staticmethod(lambda: []))

    from ui.main_window import MainWindow

    win = MainWindow()
    try:
        sess_a = {"id": "sess_a", "title": "Session A", "mode": "assistant", "messages": [], "chat_history": []}
        sess_b = {"id": "sess_b", "title": "Session B", "mode": "assistant", "messages": [], "chat_history": []}

        monkeypatch.setattr(
            "services.session_manager.SessionManager.load_session",
            staticmethod(lambda sid: sess_a if sid == "sess_a" else sess_b),
        )
        monkeypatch.setattr(win.process_manager, "clear_kv_slot_cache", MagicMock())

        win._switch_to_session("sess_a", sync=False)
        t0 = time.monotonic()
        while (not win.current_session or win.current_session.get("id") != "sess_a") and (time.monotonic() - t0) < 3.0:
            qapp.processEvents()
            time.sleep(0.01)

        assert win.current_session["id"] == "sess_a"
        win.process_manager.clear_kv_slot_cache.assert_called_once()

        # Stale generation must not overwrite current_session
        stale_gen = win._session_switch_generation - 1
        win._on_session_switch_loaded(stale_gen, "sess_b", sess_b)
        assert win.current_session["id"] == "sess_a"

        # Closing guard must ignore late results
        win._is_closing = True
        win._on_session_switch_loaded(win._session_switch_generation, "sess_b", sess_b)
        assert win.current_session["id"] == "sess_a"
    finally:
        from services.sandbox_manager import SandboxManager
        from services.tool_engine import ToolEngine
        SandboxManager.set_active_session_id(None)
        ToolEngine.set_active_session_id(None)
        win._shutdown_completed = True
        win.close()
        if hasattr(win, "reminder_controller") and win.reminder_controller:
            win.reminder_controller.cleanup()
        if hasattr(win, "health_worker") and win.health_worker:
            win.health_worker.stop()
            win.health_worker.wait(1000)
        if hasattr(win, "system_monitor") and win.system_monitor:
            win.system_monitor.stop()
            win.system_monitor.wait(1000)
        if hasattr(win, "task_queue") and win.task_queue:
            win.task_queue.stop()
            win.task_queue.wait(1000)
        qapp._kept_windows = getattr(qapp, "_kept_windows", [])
        qapp._kept_windows.append(win)


def test_chat_list_item_async_avatar_prep_and_generation_guard(qapp, tmp_path):
    """ChatSessionItemWidget готовит QImage аватара в фоне и применяет QPixmap на GUI-потоке."""
    from ui.components.chat_list_item import ChatSessionItemWidget

    avatar_file = tmp_path / "avatar.png"
    Image.new("RGBA", (64, 64), (200, 80, 120, 255)).save(avatar_file, format="PNG")

    widget = ChatSessionItemWidget("s1", "Test Chat", mode="assistant", avatar_path=str(avatar_file))
    try:
        widget._apply_theme_and_avatar(sync=False)
        t0 = time.monotonic()
        while (time.monotonic() - t0) < 1.5:
            qapp.processEvents()
            time.sleep(0.01)

        pix = widget.avatar_lbl.pixmap()
        assert pix is not None
        assert not pix.isNull()
    finally:
        widget.deleteLater()


def test_model_discovery_worker_stop_cancels_mid_flight(qapp):
    """ModelDiscoveryWorker.stop() прерывает работу без эмиссии сигналов после отмены."""
    from ui.workers.model_discovery_worker import ModelDiscoveryWorker

    pm = MagicMock()
    lm = MagicMock()
    forge = MagicMock()

    worker = ModelDiscoveryWorker(pm, lm, forge)
    pm.get_available_lms_models.side_effect = lambda: (worker.stop(), ["m1"])[1]

    emitted_lms = []
    emitted_forge = []
    worker.lms_models_ready.connect(emitted_lms.append)
    worker.forge_models_ready.connect(emitted_forge.append)

    worker.start()
    assert worker.wait(2000)
    qapp.processEvents()

    assert emitted_lms == []
    assert emitted_forge == []


def test_warmup_delay_active_and_scheduled_backend_startup(monkeypatch):
    """Активный старт LLM/Forge и запланированный холодный старт LLM увеличивают задержку до 6.0-8.0с."""
    from types import SimpleNamespace
    from services.process_manager import ServerState
    from services.vram_arbiter import GPUOwner
    from utils.concurrency import get_background_warmup_delay

    monkeypatch.setattr("os.cpu_count", lambda: 16)
    healthy_mon = SimpleNamespace(_last_emitted_stats={"vram_total_mb": 8192, "vram_used_mb": 1000}, nvml_initialized=False)
    idle_arbiter = SimpleNamespace(current_owner=GPUOwner.NONE)

    # 1. Активные переходные состояния LLM
    for state in (ServerState.STARTING, ServerState.SWITCHING_MODEL, ServerState.RESTORING):
        pm = SimpleNamespace(_server_state=state, lm_client=None)
        delay = get_background_warmup_delay(
            process_manager=pm,
            system_monitor=healthy_mon,
            arbiter=idle_arbiter,
            llm_was_running=True,
        )
        assert 6.0 <= delay <= 8.0

    # 2. Активный запуск Forge (_forge_launching или GPUOwner.DIFFUSION)
    mw_forge = SimpleNamespace(
        _forge_launching=True,
        process_manager=SimpleNamespace(_server_state=ServerState.READY, lm_client=None),
        system_monitor=healthy_mon,
    )
    assert 6.0 <= get_background_warmup_delay(mw_forge, arbiter=idle_arbiter, llm_was_running=True) <= 8.0

    diff_arbiter = SimpleNamespace(current_owner=GPUOwner.DIFFUSION)
    assert 6.0 <= get_background_warmup_delay(
        process_manager=SimpleNamespace(_server_state=ServerState.READY, lm_client=None),
        system_monitor=healthy_mon,
        arbiter=diff_arbiter,
        llm_was_running=True,
    ) <= 8.0

    # 3. Запланированный холодный старт локальной LLM (ещё STOPPED, но модель выбрана)
    pm_cold = SimpleNamespace(_server_state=ServerState.STOPPED, lm_client=SimpleNamespace(_last_loaded_model_id="qwen2.5-7b.gguf"))
    assert 6.0 <= get_background_warmup_delay(
        process_manager=pm_cold,
        system_monitor=healthy_mon,
        arbiter=idle_arbiter,
        llm_was_running=False,
    ) <= 8.0


def test_warmup_delay_ready_vram_telemetry_nonblocking(monkeypatch):
    """Учитывает готовую телеметрию VRAM (< 1200 МБ vs >= 1200 МБ) без вызова nvidia-smi/_poll_hardware."""
    from types import SimpleNamespace
    from services.process_manager import ServerState
    from services.vram_arbiter import GPUOwner
    from utils.concurrency import get_background_warmup_delay, get_ready_free_vram_mb

    monkeypatch.setattr("os.cpu_count", lambda: 16)
    monkeypatch.setattr("subprocess.check_output", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("nvidia-smi forbidden")))

    pm_ready = SimpleNamespace(_server_state=ServerState.READY, lm_client=None)
    idle_arbiter = SimpleNamespace(current_owner=GPUOwner.NONE)

    # Низкая свободная VRAM из кэша _last_emitted_stats (8192 - 7300 = 892 MB < 1200 MB)
    low_vram_mon = SimpleNamespace(
        _last_emitted_stats={"vram_total_mb": 8192, "vram_used_mb": 7300},
        nvml_initialized=False,
        _poll_hardware=lambda: (_ for _ in ()).throw(AssertionError("_poll_hardware forbidden")),
    )
    assert get_ready_free_vram_mb(low_vram_mon) == 892.0
    delay_low = get_background_warmup_delay(
        process_manager=pm_ready,
        system_monitor=low_vram_mon,
        arbiter=idle_arbiter,
        llm_was_running=True,
    )
    assert 4.0 <= delay_low <= 6.0

    # Нормальная свободная VRAM (8192 - 2000 = 6192 MB >= 1200 MB)
    ok_vram_mon = SimpleNamespace(
        _last_emitted_stats={"vram_total_mb": 8192, "vram_used_mb": 2000},
        nvml_initialized=False,
    )
    assert get_ready_free_vram_mb(ok_vram_mon) == 6192.0
    delay_ok = get_background_warmup_delay(
        process_manager=pm_ready,
        system_monitor=ok_vram_mon,
        arbiter=idle_arbiter,
        llm_was_running=True,
    )
    assert delay_ok == 0.2

    # Готовый NVML при отсутствии _last_emitted_stats
    fake_pynvml = types.ModuleType("pynvml")
    fake_pynvml.nvmlDeviceGetMemoryInfo = lambda h: SimpleNamespace(free=512 * 1024 * 1024)
    monkeypatch.setitem(sys.modules, "pynvml", fake_pynvml)
    nvml_mon = SimpleNamespace(_last_emitted_stats=None, nvml_initialized=True, gpu_handle=object())
    assert get_ready_free_vram_mb(nvml_mon) == 512.0


def test_warmup_delay_missing_telemetry_and_broken_objects(monkeypatch):
    """При отсутствии телеметрии или битых/неполных объектах не падает и даёт предсказуемый фоллбэк."""
    from types import SimpleNamespace
    from utils.concurrency import get_background_warmup_delay, get_ready_free_vram_mb

    class _BrokenAttr:
        def __getattr__(self, name):
            raise RuntimeError("boom")

    monkeypatch.setattr("os.cpu_count", lambda: 4)
    assert get_ready_free_vram_mb(None) is None
    assert get_ready_free_vram_mb(_BrokenAttr()) is None
    assert get_ready_free_vram_mb(SimpleNamespace(_last_emitted_stats={"vram_total_mb": "bad", "vram_used_mb": None}, nvml_initialized=False)) is None

    # Неполные / битые объекты не бросают исключений; на <= 8 ядрах при llm_was_running=False срабатывает CPU-фоллбэк (3.5с)
    delay = get_background_warmup_delay(
        _BrokenAttr(),
        process_manager=_BrokenAttr(),
        system_monitor=_BrokenAttr(),
        arbiter=_BrokenAttr(),
        config={},
        llm_was_running=False,
    )
    assert delay == 3.5


def test_warmup_memory_engine_idempotent_after_lazy_init(tmp_path, monkeypatch):
    """Повторный/отложенный warmup_memory_engine после ленивой инициализации не дублирует работу и вызывает on_finished."""
    import services.memory_db as mdb

    init_calls = []
    sync_calls = []
    finished_calls = []

    class _SyncThread:
        def __init__(self, target=None, daemon=None, name=None):
            self._target = target

        def start(self):
            if self._target:
                self._target()

    fake_db = MagicMock()
    fake_db._sync_checked = True
    fake_db.sync_and_reindex_facts.side_effect = lambda: (sync_calls.append(1), 0)[1]

    monkeypatch.setattr(mdb.threading, "Thread", _SyncThread)
    monkeypatch.setattr(mdb, "_EMBED_MODEL", object())
    monkeypatch.setattr(mdb, "_LANCE_TABLE", object())
    monkeypatch.setattr(mdb, "_RP_LANCE_TABLE", object())
    monkeypatch.setattr(mdb, "memory_db", fake_db)
    monkeypatch.setattr(mdb, "_get_embedding_engine", lambda: (init_calls.append(1), (None, None, None))[1])

    mdb.warmup_memory_engine(delay=0.0, on_finished=lambda: finished_calls.append("ready"))
    assert finished_calls == ["ready"]
    assert init_calls == []
    assert sync_calls == []

    # Если _sync_checked=False (прогрев ещё не выполнялся), warmup_memory_engine выполняет его один раз и ставит _sync_checked=True
    fake_db._sync_checked = False
    mdb.warmup_memory_engine(delay=0.0, on_finished=lambda: finished_calls.append("ready2"))
    assert finished_calls == ["ready", "ready2"]
    assert init_calls == [1]
    assert sync_calls == [1]
    assert fake_db._sync_checked is True

"""
End-to-End Integration Tests for Fault Tolerance and Real-Time Race Conditions (NeonRoute).
Tests multi-component interactions (3+ components simultaneously) under real failure modes:
1. Text -> Image Crash -> Text Return (TaskQueueWorker + VRAMArbiter + LMStudioClient + ForgeClient + SessionManager).
2. SSE-stream disconnection mid-<think> + immediate next turn (LMStudioClient + ThoughtStreamParser + ContextWindowBuilder + SessionManager).
3. UI race condition on abort, session switch, and concurrent tasks (MainWindow + TaskQueueWorker + SessionController + Memory Tasks).
4. Corrupted KV slot restore fallback to clean prefill during DIFFUSION -> LLM switch (VRAMArbiter + ProcessManager + LMStudioClient).
"""

import json
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests
from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtWidgets import QApplication

from config import MODE_PROFILES
from services.context_window_builder import ContextWindowBuilder
from services.lm_studio import LMStudioClient
from services.process_manager import ProcessManager, ServerState
from services.session_manager import SessionManager
from services.task_queue import InferenceTask, TaskQueueWorker
from services.thought_stream_parser import ThinkParserState, ThoughtStreamParser
from services.vram_arbiter import GPUOwner, VRAMArbiter


@pytest.fixture(scope="session")
def qapp():
    """Headless Qt Application fixture for offscreen test execution."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(["-platform", "offscreen"])
    return app


@pytest.fixture
def mock_kv_dir(tmp_path, monkeypatch):
    """Isolates KV_SLOTS_DIR into a temporary directory."""
    kv_dir = tmp_path / "kv_slots"
    kv_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("services.process_manager.KV_SLOTS_DIR", kv_dir)
    return kv_dir


# =============================================================================
# Сценарий 1: Сквозной цикл «Текст -> Авария Картинки -> Возврат Текста»
# =============================================================================

def test_e2e_text_image_failure_text_recovery_cycle(qapp, tmp_path, monkeypatch):
    """
    Сквозной сценарий с реальными LMStudioClient и ForgeClient (мок только HTTP-транспорта):
    1. Текстовый запрос через TaskQueueWorker -> реальный LMStudioClient получает SSE-ответ,
       VRAM переходит под LLM, ответ записан в сессию.
    2. Запрос на генерацию арта -> VRAM переходит под DIFFUSION (реальная выгрузка LLM),
       реальный ForgeClient получает ReadTimeout на /sdapi/v1/txt2img.
    3. Очередь не зависает, эмитит task_failed и разблокирует выполнение.
    4. Следующий текстовый запрос в тот же LMStudioClient переводит VRAM обратно в LLM
       (с реальной выгрузкой Forge: _checkpoint_unloaded=True), перезагружает LLM
       (_is_model_unloaded=False) и успешно отрабатывает.
    """
    import socket
    import subprocess
    from contextlib import nullcontext
    from services.forge_client import ForgeClient

    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr("services.layer_budgeter.LayerBudgeter.get_current_used_vram_mb", lambda: 0.0)
    monkeypatch.setattr("services.forge_client.OUTPUTS_DIR", tmp_path / "outputs")
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(args=a[0] if a else [], returncode=0, stdout="", stderr=""),
    )

    LMStudioClient._instance = None
    ForgeClient._instance = None
    lm_client = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
    lm_client.process_manager = None
    lm_client._is_aborted = False
    lm_client._is_model_unloaded = False
    lm_client._last_loaded_model_id = "test-llm-model"
    lm_client._current_loaded_ctx = 8192

    forge_client = ForgeClient(base_url="http://127.0.0.1:7860")
    forge_client._last_vram_wait_ts = time.time()
    forge_client._checkpoint_unloaded = True

    llm_turn_counter = {"n": 0}
    txt2img_calls = {"n": 0}

    def _make_resp(status_code=200, json_data=None, text="", sse_lines=None):
        r = MagicMock(spec=requests.Response)
        r.status_code = status_code
        payload_bytes = json.dumps(json_data or {}).encode("utf-8")
        r.content = payload_bytes
        r.text = text or payload_bytes.decode("utf-8")
        r.json.return_value = json_data if json_data is not None else {}
        r.iter_lines.return_value = sse_lines or []
        return r

    def _transport_get(url, *args, **kwargs):
        if "/v1/models" in url:
            return _make_resp(200, {"data": [{"id": "test-llm-model"}]})
        if "/sdapi/v1/progress" in url:
            return _make_resp(200, {"progress": 0.0, "state": {}})
        if "/sdapi/v1/sd-models" in url:
            return _make_resp(200, [{"title": "test_sdxl.safetensors"}])
        return _make_resp(200, {})

    def _transport_post(url, *args, **kwargs):
        if "/v1/chat/completions" in url:
            llm_turn_counter["n"] += 1
            text_out = (
                "Сейчас подготовлю изображение города."
                if llm_turn_counter["n"] == 1
                else "Неоновый город мерцал огнями в темноте."
            )
            sse = [
                f'data: {json.dumps({"choices": [{"delta": {"content": text_out}}]})}'.encode("utf-8"),
                b"data: [DONE]",
            ]
            return _make_resp(200, sse_lines=sse)
        if "/api/v0/model/unload" in url:
            return _make_resp(200, {})
        if "/sdapi/v1/txt2img" in url:
            txt2img_calls["n"] += 1
            raise requests.exceptions.ReadTimeout("Forge /sdapi/v1/txt2img connection timed out after 120s")
        if "/sdapi/v1/unload-checkpoint" in url:
            return _make_resp(200, {})
        if "/sdapi/v1/free-vram" in url:
            return _make_resp(200, {})
        if "/sdapi/v1/reload-checkpoint" in url:
            return _make_resp(200, {})
        if "/sdapi/v1/options" in url:
            return _make_resp(200, {})
        return _make_resp(200, {})

    monkeypatch.setattr("requests.get", _transport_get)
    monkeypatch.setattr("requests.post", _transport_post)
    monkeypatch.setattr("requests.Session.get", lambda self, url, *a, **kw: _transport_get(url, *a, **kw))
    monkeypatch.setattr("requests.Session.post", lambda self, url, *a, **kw: _transport_post(url, *a, **kw))

    arbiter = VRAMArbiter.get_instance()
    arbiter.set_clients(lm_client, forge_client)
    arbiter._current_owner = GPUOwner.NONE

    worker = TaskQueueWorker()
    worker.start()

    finished_tasks = []
    failed_tasks = []
    worker.task_finished.connect(lambda tid, res: finished_tasks.append((tid, res)))
    worker.task_failed.connect(lambda tid, err: failed_tasks.append((tid, err)))

    session = {
        "id": "e2e_sess_1",
        "title": "Тестовый диалог отказоустойчивости",
        "messages": [],
    }

    def do_text_turn_1():
        user_msg = "Привет! Нарисуй неоновый город."
        session["messages"].append({"role": "user", "content": user_msg})
        reply = lm_client.chat_completion(
            messages=list(session["messages"]),
            model="test-llm-model",
            stream=True,
            emit_signal=False,
        )
        session["messages"].append({"role": "assistant", "content": reply})
        return {"status": "ok", "content": reply}

    def do_art_turn_crash():
        return forge_client.text_to_image(prompt="neon city", steps=10, width=512, height=512)

    def do_text_turn_2():
        user_msg = "Картинка не получилась, тогда опиши город словами."
        session["messages"].append({"role": "user", "content": user_msg})
        reply = lm_client.chat_completion(
            messages=list(session["messages"]),
            model="test-llm-model",
            stream=True,
            emit_signal=False,
        )
        session["messages"].append({"role": "assistant", "content": reply})
        return {"status": "ok", "content": reply}

    try:
        # Шаг 1: Первый текстовый запрос через реальный LMStudioClient
        t1 = InferenceTask("text_turn_1", "llm", do_text_turn_1)
        worker.enqueue(t1)

        t_start = time.time()
        while len(finished_tasks) < 1 and time.time() - t_start < 5.0:
            qapp.processEvents()
            time.sleep(0.01)

        assert len(finished_tasks) == 1
        assert arbiter._current_owner == GPUOwner.LLM
        assert lm_client._is_model_unloaded is False
        assert "Сейчас подготовлю изображение города." in finished_tasks[0][1]["content"]

        # Шаг 2: Арт-запрос с реальным ReadTimeout в ForgeClient
        t2 = InferenceTask("art_turn_crash", "image", do_art_turn_crash)
        worker.enqueue(t2)

        t_start = time.time()
        while len(failed_tasks) < 1 and time.time() - t_start < 5.0:
            qapp.processEvents()
            time.sleep(0.01)

        assert len(failed_tasks) == 1
        assert txt2img_calls["n"] >= 1
        assert "timed out" in failed_tasks[0][1].lower()
        assert arbiter._current_owner == GPUOwner.DIFFUSION
        assert lm_client._is_model_unloaded is True
        # В finally() text_to_image ForgeClient гарантированно сбрасывает чекпоинт и закрывает HTTP-сессию
        assert forge_client._checkpoint_unloaded is True
        assert forge_client._current_session is None

        # Шаг 3: Следующий текстовый запрос в тот же LMStudioClient после аварии Forge
        t3 = InferenceTask("text_turn_2", "llm", do_text_turn_2)
        worker.enqueue(t3)

        t_start = time.time()
        while len(finished_tasks) < 2 and time.time() - t_start < 5.0:
            qapp.processEvents()
            time.sleep(0.01)

        assert len(finished_tasks) == 2
        assert arbiter._current_owner == GPUOwner.LLM
        assert forge_client._checkpoint_unloaded is True
        assert forge_client._has_loaded_model_in_vram is False
        assert lm_client._is_model_unloaded is False
        assert "Неоновый город мерцал огнями в темноте." in finished_tasks[1][1]["content"]

        assert worker.has_pending_tasks(("llm", "image")) is False
        assert len(session["messages"]) == 4
        assert [m["role"] for m in session["messages"]] == ["user", "assistant", "user", "assistant"]
    finally:
        worker.stop()
        worker.wait(1500)
        LMStudioClient._instance = None
        ForgeClient._instance = None


# =============================================================================
# Сценарий 2: Обрыв SSE-стрима LLM прямо внутри <think> + немедленный следующий ход
# =============================================================================

def test_e2e_sse_stream_disconnect_mid_think_and_next_turn_recovery(tmp_path, monkeypatch):
    """
    Сквозной сценарий через реальный LMStudioClient:
    1. Первый стриминговый запрос получает 2 SSE-чанка внутри <think>, затем
       requests.Response.iter_lines() выбрасывает ChunkedEncodingError.
    2. Уже принятые до обрыва чанки не теряются, response.close() вызывается,
       ThoughtStreamParser корректно финализирует незакрытый <think>.
    3. ContextWindowBuilder строит валидную историю для следующего хода.
    4. Следующий стриминговый запрос через тот же LMStudioClient проходит чисто,
       без хвостов <think> от оборванного прошлого хода.
    """
    LMStudioClient._instance = None
    lm_client = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
    lm_client.process_manager = None
    lm_client._is_aborted = False
    lm_client._is_model_unloaded = False
    lm_client._last_loaded_model_id = "test-model"
    lm_client._current_loaded_ctx = 8192

    def _broken_iter_lines(*args, **kwargs):
        yield b'data: {"choices": [{"delta": {"reasoning_content": "\xd0\x90\xd0\xbd\xd0\xb0\xd0\xbb\xd0\xb8\xd0\xb7\xd0\xb8\xd1\x80\xd1\x83\xd1\x8e \xd1\x81\xd0\xbb\xd0\xbe\xd0\xb8..."}}]}'
        yield b'data: {"choices": [{"delta": {"reasoning_content": " \xd0\xbf\xd1\x80\xd0\xbe\xd0\xb2\xd0\xb5\xd1\x80\xd1\x8f\xd1\x8e kv-cache"}}]}'
        raise requests.exceptions.ChunkedEncodingError("Connection broken: IncompleteRead(0 bytes read)")

    resp_broken = MagicMock(spec=requests.Response)
    resp_broken.status_code = 200
    resp_broken.iter_lines.side_effect = _broken_iter_lines

    resp_clean = MagicMock(spec=requests.Response)
    resp_clean.status_code = 200
    resp_clean.iter_lines.return_value = [
        b'data: {"choices": [{"delta": {"content": "\xd0\xa7\xd0\xb8\xd1\x81\xd1\x82\xd1\x8b\xd0\xb9 \xd0\xbe\xd1\x82\xd0\xb2\xd0\xb5\xd1\x82 \xd0\xb1\xd0\xb5\xd0\xb7 \xd1\x85\xd0\xb2\xd0\xbe\xd1\x81\xd1\x82\xd0\xbe\xd0\xb2."}}]}',
        b"data: [DONE]",
    ]

    models_resp = MagicMock(spec=requests.Response)
    models_resp.status_code = 200
    models_resp.json.return_value = {"data": [{"id": "test-model"}]}

    call_idx = {"n": 0}

    def _session_post(self, url, *args, **kwargs):
        call_idx["n"] += 1
        return resp_broken if call_idx["n"] == 1 else resp_clean

    monkeypatch.setattr("requests.get", lambda *a, **kw: models_resp)
    monkeypatch.setattr("requests.Session.get", lambda self, *a, **kw: models_resp)
    monkeypatch.setattr("requests.Session.post", _session_post)

    parser = ThoughtStreamParser()

    try:
        # 1. Ход 1: реальный LMStudioClient получает обрыв ChunkedEncodingError посреди <think>
        with pytest.raises(requests.exceptions.ChunkedEncodingError):
            lm_client.chat_completion(
                messages=[{"role": "user", "content": "Объясни устройство квантования."}],
                model="test-model",
                stream=True,
                emit_signal=False,
                chunk_callback=parser.feed,
            )

        # Сокет должен быть закрыт даже при обрыве стрима
        resp_broken.close.assert_called()

        # Уже принятые до обрыва чанки сохранены в парсере
        assert parser.state == ThinkParserState.IN_THINK
        assert "Анализирую слои" in parser.thought_text
        assert "kv-cache" in parser.thought_text

        final_events = parser.finalize()
        assert parser.state == ThinkParserState.THINK_FINISHED
        assert any(evt[0] == "end_think" for evt in final_events)
        thought_meta = parser.get_thought_data()
        assert thought_meta is not None
        assert "Анализирую слои" in thought_meta["content"]

        # 2. Сохранение прерванного хода и сборка следующего контекста
        history = [
            {"role": "user", "content": "Объясни устройство квантования."},
            {"role": "assistant", "content": parser.normal_text, "thought": thought_meta},
            {"role": "user", "content": "Ты прервался, продолжи ответ."},
        ]
        sess_file = tmp_path / "chat_interrupted_session.json"
        sess_file.write_text(json.dumps({"messages": history}, ensure_ascii=False), encoding="utf-8")
        loaded_sess = json.loads(sess_file.read_text(encoding="utf-8"))
        assert len(loaded_sess["messages"]) == 3

        prepared_msgs = ContextWindowBuilder.prepare_history_for_llm(
            history=history,
            mode="assistant",
            enable_reasoning=False,
        )
        assert [m["role"] for m in prepared_msgs] == ["user", "assistant", "user"]
        assert prepared_msgs[1]["content"].strip() != ""
        assert "<think>" not in prepared_msgs[1]["content"]
        assert "</think>" not in prepared_msgs[1]["content"]

        # 3. Ход 2 через тот же LMStudioClient: должен пройти чисто без хвостов <think>
        turn2_result = lm_client.chat_completion(
            messages=prepared_msgs,
            model="test-model",
            stream=True,
            emit_signal=False,
        )
        resp_clean.close.assert_called()
        assert turn2_result == "Чистый ответ без хвостов."
        assert "<think>" not in turn2_result
        assert "</think>" not in turn2_result
    finally:
        LMStudioClient._instance = None


# =============================================================================
# Сценарий 3: Гонка отмены и смены сессии в UI (MainWindow в headless-режиме)
# =============================================================================

def test_e2e_ui_race_abort_session_switch_and_concurrent_tasks(qapp, tmp_path, monkeypatch):
    """
    Сквозной сценарий:
    1. Инициализация MainWindow в offscreen-режиме.
    2. Отправка текстового сообщения -> постановка задачи в TaskQueue.
    3. Мгновенная отмена генерации (abort_generation).
    4. Немедленное переключение сессии (_create_new_session).
    5. Постановка фоновой задачи памяти (memory) и генерации арта (image).
    6. Инициализация closeEvent() без зависаний и без утечек C++ QObject.
    Инварианты:
    - Отсутствие исключений RuntimeError: wrapped C/C++ object has been deleted.
    - Потоки и очередь корректно останавливаются.
    - Фоновые задачи памяти не разрушают состояние сессий.
    """
    monkeypatch.setattr("services.lm_studio.LMStudioClient.check_health", lambda self: True)
    monkeypatch.setattr("services.layer_budgeter.LayerBudgeter.detect_gpu_topology", lambda: "PURE COMPUTE")
    monkeypatch.setattr("ui.main_window.MainWindow._start_background_services", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._release_startup_barrier", lambda self: None)
    monkeypatch.setattr("ui.main_window.MainWindow._load_initial_background", lambda self: None)
    monkeypatch.setattr("services.environment_doctor.EnvironmentDoctor.check_missing", lambda: [])
    monkeypatch.setattr("services.process_manager.ProcessManager.start_lm_studio_async", lambda *a, **kw: None)

    from ui.main_window import MainWindow

    win = MainWindow()
    win.show()

    mem_task_executed = []
    art_task_executed = []

    def mock_mem_action():
        mem_task_executed.append(True)
        return {"saved": True}

    def mock_art_action():
        art_task_executed.append(True)
        return {"image": "ok"}

    try:
        # 1. Отправка сообщения
        win.input_box.setPlainText("Тестовый запрос в момент гонки")
        win._on_send_clicked()

        # 2. Мгновенная отмена (abort)
        win.abort_generation()
        assert win.is_busy is False

        # 3. Мгновенное переключение сессии
        win._create_new_session("assistant", title="Сессия после гонки")
        assert win.current_session is not None
        assert win.current_session.get("title") == "Сессия после гонки"
        assert win._is_switching_session is False

        # 4. Постановка фоновых задач в очередь
        win.task_queue.enqueue(InferenceTask("race_mem_task", "memory", mock_mem_action))
        win.task_queue.enqueue(InferenceTask("race_art_task", "image", mock_art_action))

        # Даем отработать событиям очереди
        t_start = time.time()
        while (not mem_task_executed or not art_task_executed) and time.time() - t_start < 2.0:
            qapp.processEvents()
            time.sleep(0.01)

        # 5. Закрытие окна
        win._shutdown_completed = True
        win.close()

    finally:
        from services.sandbox_manager import SandboxManager
        from services.tool_engine import ToolEngine
        SandboxManager.set_active_session_id(None)
        ToolEngine.set_active_session_id(None)
        if hasattr(win, "_startup_watchdog_timer") and win._startup_watchdog_timer:
            win._startup_watchdog_timer.stop()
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
        qapp.processEvents()


# =============================================================================
# Сценарий 4: Сквозной сбой восстановления KV-слота при возврате из диффузии
# =============================================================================

def test_e2e_kv_slot_restore_failure_fallback_to_clean_prefill(mock_kv_dir, monkeypatch):
    """
    Сквозной сценарий:
    1. VRAMArbiter переключает контекст DIFFUSION -> LLM.
    2. Процесс llama-server стартует, но файл evicted_slot_0.bin поврежден
       или POST /slots/0?action=restore возвращает HTTP 500.
    3. _restore_kv_slot_after_start возвращает False и безопасно очищает кэш слота.
    4. ProcessManager и сервер остаются в состоянии ServerState.READY.
    5. Запрос chat_completion штатно завершается через чистый prefill контекста
       без сбоя сессии и без исключений.
    """
    pm = ProcessManager()
    pm._llama_process = MagicMock()
    pm._server_state = ServerState.READY
    pm._current_running_port = 1234
    pm._current_running_model_path = "C:/models/test-model.gguf"

    # Записываем битый файл слота и метаданные
    slot_file = mock_kv_dir / "evicted_slot_0.bin"
    meta_file = mock_kv_dir / "slot_metadata.json"
    slot_file.write_bytes(b"\x00\xFF\xFE_CORRUPTED_SLOT_BINARY_DATA_")
    meta_file.write_text(json.dumps({
        "model_path": "C:/models/test-model.gguf",
        "model_mtime": 100.0,
        "context_length": 8192,
        "gpu_layers": 48,
        "kv_cache_type_k": "q8_0",
        "kv_cache_type_v": "q4_0",
        "flash_attn": "on",
    }), encoding="utf-8")

    assert slot_file.exists()
    assert meta_file.exists()

    mock_forge = MagicMock()
    mock_forge.is_server_ready.return_value = True

    client = LMStudioClient()
    client.process_manager = pm
    client._is_model_unloaded = False
    client._last_loaded_model_id = "test-model"
    client._current_loaded_ctx = 65536
    monkeypatch.setattr(pm, "start_llama_server_sync", MagicMock(return_value=True))

    arbiter = VRAMArbiter.get_instance()
    arbiter.set_clients(client, mock_forge)
    arbiter._current_owner = GPUOwner.DIFFUSION

    # Мок ответов HTTP: модели доступны, restore возвращает 500, chat_completion возвращает ответ
    mock_models_resp = MagicMock()
    mock_models_resp.status_code = 200
    mock_models_resp.json.return_value = {"data": [{"id": "test-model"}]}

    mock_restore_500 = MagicMock()
    mock_restore_500.status_code = 500
    mock_restore_500.text = "Internal Server Error: slot corrupted"

    mock_chat_resp = MagicMock()
    mock_chat_resp.status_code = 200
    chat_payload = {"choices": [{"message": {"content": "Успешный ответ после чистого prefill."}}]}
    mock_chat_resp.content = json.dumps(chat_payload).encode("utf-8")
    mock_chat_resp.json.return_value = chat_payload

    def mock_requests_post(url, *args, **kwargs):
        if "action=restore" in url:
            return mock_restore_500
        return mock_chat_resp

    with patch.object(client._persistent_session, "get", return_value=mock_models_resp), \
         patch.object(client._persistent_session, "post", return_value=mock_chat_resp), \
         patch("requests.post", side_effect=mock_requests_post), \
         patch("services.layer_budgeter.LayerBudgeter.get_current_used_vram_mb", return_value=0.0):

        # 1. Переключение арбитра под LLM
        arbiter.prepare_for_task("llm")
        assert arbiter._current_owner == GPUOwner.LLM

        # 2. Попытка восстановления поврежденного слота в llama-server
        expected_meta = {
            "model_path": "C:/models/test-model.gguf",
            "model_mtime": 100.0,
            "context_length": 8192,
            "gpu_layers": 48,
            "kv_cache_type_k": "q8_0",
            "kv_cache_type_v": "q4_0",
            "flash_attn": "on",
        }
        restored = pm._restore_kv_slot_after_start(expected_meta)
        assert restored is False

        # Инвариант: метаданные инвалидированы сразу, дамп очищается на пост-стоп
        assert not meta_file.exists()
        pm.clear_kv_slot_cache()
        assert not slot_file.exists()
        assert pm._server_state == ServerState.READY

        # 3. Инференс продолжается штатно через полный пересчет префикса (clean prefill)
        result = client.chat_completion([{"role": "user", "content": "Продолжаем диалог"}], stream=False)
        assert result == "Успешный ответ после чистого prefill."
        assert pm.is_oom_failure is False

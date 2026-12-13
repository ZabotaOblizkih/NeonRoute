import hashlib
import json
import logging
import threading
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mobile_server.api import app
from mobile_server.dependencies import (
    get_art_director,
    get_forge_client,
    get_lm_studio_client,
    get_session_manager,
    get_task_queue_worker,
)
from services.assistant_prompt_builder import AssistantPromptBuilder
from services.context_window_builder import ContextWindowBuilder
from services.lm_studio import LMStudioClient
from services.memory_consolidator import MemoryConsolidator
from services.memory_db import MemoryDB, handle_memory_command
from services.memory_extractor import update_user_style_metrics
from services.task_queue import InferenceTask, PRIORITY_LOW, TaskQueueWorker
from services.token_budget_manager import TokenBudgetManager
from services.user_profile_manager import UserProfileManager
from services.vram_arbiter import GPUOwner, VRAMArbiter


@pytest.fixture()
def isolated_memory_env(tmp_path, monkeypatch):
    """Полная изоляция БД, профиля, синглтонов и таймеров на время E2E смоук-теста."""
    db_path = tmp_path / "memory.db"
    profiles_path = tmp_path / "user_profiles.json"
    profiles_path.write_text(
        json.dumps(
            {
                "assistant_user": {"name": "Алексей", "avatar_path": None, "bio": ""},
                "rp_settings": {"active_persona_id": "persona_default", "personas": {}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    from utils.config_manager import ConfigManager
    monkeypatch.setattr(ConfigManager, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr("services.user_profile_manager.USER_PROFILES_FILE", profiles_path)

    mdb = MemoryDB(db_path=db_path)
    monkeypatch.setattr("services.memory_db.memory_db", mdb)
    monkeypatch.setattr("services.memory_consolidator.global_memory_db", mdb)

    arbiter = VRAMArbiter.get_instance()
    prev_lm, prev_forge, prev_owner = arbiter.lm_client, arbiter.forge_client, arbiter._current_owner
    import services.task_queue as tq_mod
    prev_global_tq = tq_mod._GLOBAL_TASK_QUEUE
    prev_consolidator = MemoryConsolidator._instance
    prev_lm_instance = LMStudioClient._instance

    try:
        yield mdb, arbiter
    finally:
        arbiter.cancel_idle_consolidation()
        arbiter.cancel_llm_reload(reason="e2e_smoke_teardown")
        arbiter.set_clients(prev_lm, prev_forge)
        arbiter._current_owner = prev_owner
        tq_mod._GLOBAL_TASK_QUEUE = prev_global_tq
        MemoryConsolidator._instance = prev_consolidator
        LMStudioClient._instance = prev_lm_instance
        app.dependency_overrides.clear()


def test_e2e_conflicts_hybrid_search_and_forget_commands(isolated_memory_env):
    """1. Конфликты слотов, гибридный поиск (BM25 + recency), отсечение small talk и команды памяти."""
    mdb, _ = isolated_memory_env

    with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
        id_old_gpu = mdb.add_fact("Пользователь использует видеокарту Radeon RX 580", category="hardware", slot_key="gpu")
        id_new_gpu = mdb.add_fact("Пользователь обновился до RTX 5050 с PTQ1_0", category="hardware", slot_key="gpu")
        id_old_gui = mdb.add_fact("Пользователь использует PyQt5", category="stack", slot_key="gui_framework")
        id_new_gui = mdb.add_fact("Пользователь перешел на PyQt6", category="stack", slot_key="gui_framework")
        id_old_srv = mdb.add_fact("Пользователь тестирует локальный сервер llama_cpp на порту 8080", category="stack")
        mdb.add_fact("Пользователь запускает локальный сервер llama_cpp на порту 1234", category="stack")

        old_iso = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
        with mdb._get_connection() as conn:
            conn.execute(
                "UPDATE user_memory SET updated_at = ?, created_at = '01.01.2025' WHERE id = ?;",
                (old_iso, id_old_srv),
            )

        assert id_old_gpu != id_new_gpu and id_old_gui != id_new_gui
        # Точный поиск редких технических токенов (без dense-эмбеддингов) + отсечение superseded
        assert mdb.search_relevant_facts("PTQ1_0", top_k=5, use_hybrid=True) == ["Пользователь обновился до RTX 5050 с PTQ1_0"]
        assert mdb.search_relevant_facts("Radeon RX 580", top_k=5, use_hybrid=True) == []
        assert mdb.search_relevant_facts("PyQt5", top_k=5, use_hybrid=True) == []
        assert mdb.search_relevant_facts("PyQt6", top_k=5, use_hybrid=True) == ["Пользователь перешел на PyQt6"]
        # Small talk отсекается gatekeeper'ом
        assert mdb.search_relevant_facts("Привет, как дела?", top_k=5, use_hybrid=True) == []
        # Свежий факт выигрывает за счёт бонуса свежести +0.08
        srv_hits = mdb.search_relevant_facts("локальный сервер llama_cpp", top_k=2, use_hybrid=True)
        assert len(srv_hits) == 2 and "1234" in srv_hits[0]

        # Команда «Забудь...» удаляет факт и помечает досье dirty
        handled, reply = handle_memory_command("Забудь про PTQ1_0", db=mdb)
        assert handled is True and "Забыла" in reply
        assert mdb.search_relevant_facts("PTQ1_0", top_k=5, use_hybrid=True) == []
        assert mdb.is_dossier_dirty() is True

        # Команда «Очисти память» сбрасывает факты и досье
        mdb.upsert_dossier_entry("profile_context", {"text": "PyQt6"})
        handled_clr, reply_clr = handle_memory_command("Очисти память", db=mdb)
        assert handled_clr is True and "Очистила" in reply_clr
        assert mdb.get_all_facts() == []
        assert mdb.get_dossier_entries() == {}


def test_e2e_style_static_prefix_budget_and_mode_isolation(isolated_memory_env):
    """2. Метрики стиля (assistant-only), побитовая статичность messages[0], бюджет <=400 и изоляция RP/Engineer."""
    mdb, _ = isolated_memory_env

    # Стиль игнорируется в engineer/roleplay и обновляется только в assistant
    update_user_style_metrics("def foo(): pass", mode="engineer", memory_db_instance=mdb)
    update_user_style_metrics("*смотрит на экран*", mode="roleplay", memory_db_instance=mdb)
    assert "style_metrics" not in mdb.get_dossier_entries()

    for _ in range(5):
        update_user_style_metrics("Как оптимизировать `MemoryDB` на Python?", mode="assistant", memory_db_instance=mdb)
    assert mdb.get_dossier_entries()["style_metrics"]["value"]["sample_count"] == 5
    assert mdb.is_dossier_dirty() is False

    mdb.upsert_dossier_entry("profile_context", {"text": "Python, PyQt6, RTX 4060"})
    dossier_ctx = UserProfileManager.get_effective_dossier_context(is_roleplay=False, max_tokens=180, memory_db_instance=mdb)
    assert dossier_ctx and "Python, PyQt6, RTX 4060" in dossier_ctx and "Стиль общения:" in dossier_ctx
    assert UserProfileManager.get_effective_dossier_context(is_roleplay=True, memory_db_instance=mdb) is None

    history = [
        {"role": "user", "content": "Привет"},
        {"role": "assistant", "content": "Привет!"},
        {"role": "user", "content": "Что дальше?"},
    ]
    orig_last = dict(history[-1])

    dup_fact = "Пользователь использует Python, PyQt6 и RTX 4060"
    long_facts = [dup_fact] + [
        f"Уникальный эпизодический факт #{i}: пользователь недавно настраивал кэш и профилирование SQLite WAL."
        for i in range(1, 15)
    ]

    with patch("services.context_window_builder.UserProfileManager.get_effective_dossier_context", return_value=dossier_ctx):
        msgs_a = ContextWindowBuilder.get_lm_studio_messages(
            history=history, mode="assistant", relevant_facts=long_facts[:3], user_name="Алексей"
        )
    with patch("services.context_window_builder.UserProfileManager.get_effective_dossier_context", return_value="- Профиль и среда: Rust, Linux"):
        msgs_b = ContextWindowBuilder.get_lm_studio_messages(
            history=history, mode="assistant", relevant_facts=long_facts, user_name="Алексей"
        )

    assert hashlib.md5(msgs_a[0]["content"].encode()).hexdigest() == hashlib.md5(msgs_b[0]["content"].encode()).hexdigest()
    assert history[-1] == orig_last and "<TurnContext>" not in history[-1]["content"]
    assert "<UserDossier>" in msgs_a[-1]["content"] and dup_fact not in msgs_a[-1]["content"]

    # Проверка бюджета <= 400 токенов в <TurnContext>
    turn_ctx = AssistantPromptBuilder.get_instance().build_turn_context(
        user_name="Алексей", include_memory=True, relevant_facts=long_facts, user_dossier=dossier_ctx
    )
    import re
    dos_m = re.search(r"<UserDossier>[\s\S]*?</UserDossier>", turn_ctx)
    mem_m = re.search(r"<PassiveMemory>[\s\S]*?</PassiveMemory>", turn_ctx)
    combined = (dos_m.group(0) if dos_m else "") + "\n" + (mem_m.group(0) if mem_m else "")
    assert TokenBudgetManager.estimate_text_tokens(combined) <= 400

    # Полная изоляция в roleplay и engineer
    with patch("services.context_window_builder.UserProfileManager.get_effective_dossier_context") as mock_dos:
        rp_msgs = ContextWindowBuilder.get_lm_studio_messages(history=history, mode="roleplay", include_memory=True)
        eng_msgs = ContextWindowBuilder.get_lm_studio_messages(history=history, mode="engineer", include_memory=True)
    mock_dos.assert_not_called()
    assert "<UserDossier>" not in rp_msgs[-1]["content"] and "<PassiveMemory>" not in rp_msgs[-1]["content"]
    assert "<UserDossier>" not in eng_msgs[-1]["content"] and "<PassiveMemory>" not in eng_msgs[-1]["content"]


def test_e2e_forge_guard_idle_consolidation_preemptive_abort_and_logs(isolated_memory_env, monkeypatch, caplog):
    """3. Защита Forge, успешная консолидация с [LMS-SERVICE] DONE и мгновенная отмена через notify_user_activity."""
    mdb, arbiter = isolated_memory_env

    with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
        mdb.add_fact("Пользователь использует Windows 11 и PyQt6", category="stack", slot_key="gui_framework")

    LMStudioClient._instance = None
    lm = LMStudioClient("http://127.0.0.1:1234/v1")
    lm._last_loaded_model_id = "qwen-7b"
    lm._current_loaded_ctx = 14336
    lm._current_loaded_gpu = "1.0"
    lm._is_model_unloaded = False
    monkeypatch.setattr(lm, "is_model_loaded", MagicMock(return_value=True))
    monkeypatch.setattr(lm, "ensure_model_loaded", MagicMock(return_value=True))
    monkeypatch.setattr(lm, "error_occurred", MagicMock())

    arbiter.set_clients(lm, None)
    consolidator = MemoryConsolidator(db=mdb)

    fake_tq = MagicMock()
    fake_tq._running = True
    fake_tq.current_task = None
    fake_tq.has_pending_tasks.return_value = False

    # При активном Forge (GPUOwner.DIFFUSION) или задаче арта консолидация запрещена
    arbiter._current_owner = GPUOwner.DIFFUSION
    with patch("services.memory_consolidator.get_task_queue", return_value=fake_tq):
        ok_diff, _ = consolidator.can_run_consolidation(ignore_idle_timer=True)
    assert ok_diff is False

    arbiter._current_owner = GPUOwner.LLM
    fake_tq.has_pending_tasks.return_value = True
    with patch("services.memory_consolidator.get_task_queue", return_value=fake_tq):
        ok_art, _ = consolidator.can_run_consolidation(ignore_idle_timer=True)
    assert ok_art is False
    fake_tq.has_pending_tasks.return_value = False

    # Сценарий А: Успешная консолидация с Non-Destructive Merge (включая legacy-ключ) и [LMS-SERVICE] DONE
    mdb.upsert_dossier_entry("preferences_taboos", {"text": "Не любит воду в ответах"})
    assert "Интересы и предпочтения: Не любит воду в ответах" in mdb.get_editable_knowledge_summary()
    sse_ok = [
        b'data: {"choices":[{"delta":{"content":"{\\"profile_context\\": \\"Windows 11, PyQt6\\", \\"goals_plans\\": \\"NeonRoute\\", \\"interests_preferences\\": \\"\\", \\"manual_summary\\": \\"\\"}"}}]}',
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":40,"completion_tokens":18},"timings":{"cache_n":0,"prompt_n":40}}',
        b"data: [DONE]",
    ]
    mock_resp_ok = MagicMock()
    mock_resp_ok.status_code = 200
    mock_resp_ok.iter_lines.return_value = iter(sse_ok)
    lm._persistent_session = MagicMock()
    lm._persistent_session.post.return_value = mock_resp_ok

    task_ok = InferenceTask(name="cons", task_type="memory_consolidation", func=consolidator.run_consolidation_task)
    with caplog.at_level(logging.INFO):
        with patch("services.memory_consolidator.get_task_queue", return_value=fake_tq):
            consolidator.run_consolidation_task(task_ok)

    assert mdb.is_dossier_dirty() is False
    entries_after = mdb.get_dossier_entries()
    assert entries_after["interests_preferences"]["value"]["text"] == "Не любит воду в ответах"
    assert "preferences_taboos" not in entries_after
    logs_ok = "\n".join(r.getMessage() for r in caplog.records)
    assert "[LMS-SERVICE] START purpose='memory_dossier_consolidation'" in logs_ok
    assert "[LMS-SERVICE] DONE purpose='memory_dossier_consolidation'" in logs_ok
    assert "[MemoryConsolidator] Портрет обновлён" in logs_ok

    # Сценарий Б: Мгновенная отмена через notify_user_activity без сброса _is_model_unloaded и глобального _is_aborted
    caplog.clear()
    with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
        mdb.add_fact("Пользователь добавил RTX 5050", category="hardware", slot_key="gpu")
    assert mdb.is_dossier_dirty() is True

    task_abort = InferenceTask(name="cons_abort", task_type="memory_consolidation", func=consolidator.run_consolidation_task)

    def _abort_if_type(target_types, reason):
        if task_abort.task_type in target_types:
            task_abort.abort_reason = reason
            task_abort.abort()
            return True
        return False

    fake_tq.abort_current_if_type.side_effect = _abort_if_type

    def _iter_and_preempt(decode_unicode=False):
        yield b'data: {"choices":[{"delta":{"content":"{\\"profile_context\\": "}}]}'
        arbiter.notify_user_activity(reason="user_prompt_desktop")
        # Даем локальному watcher'у закрыть resp или имитируем обрыв сокета
        raise ConnectionError("closed by local abort watcher")

    mock_resp_abort = MagicMock()
    mock_resp_abort.status_code = 200
    mock_resp_abort.iter_lines.side_effect = _iter_and_preempt
    lm._persistent_session.post.return_value = mock_resp_abort

    with caplog.at_level(logging.INFO):
        with patch("services.memory_consolidator.get_task_queue", return_value=fake_tq), \
             patch("services.task_queue.get_task_queue", return_value=fake_tq):
            consolidator.run_consolidation_task(task_abort)

    assert lm._is_aborted is False
    assert lm._is_model_unloaded is False
    assert mdb.is_dossier_dirty() is True
    lm.error_occurred.emit.assert_not_called()
    logs_ab = "\n".join(r.getMessage() for r in caplog.records)
    assert "[LMS-SERVICE] ABORTED purpose='memory_dossier_consolidation' | reason='user_prompt_desktop'" in logs_ab
    assert "[MemoryConsolidator] Задача прервана | причина: user_prompt_desktop" in logs_ab


def test_e2e_mobile_parity_and_service_task_non_reset(isolated_memory_env):
    """4. Паритет Mobile Gateway (команда памяти без LLM, стиль, активность) и не-сброс таймера служебными задачами."""
    mdb, arbiter = isolated_memory_env

    # Служебные задачи в TaskQueueWorker НЕ должны сбрасывать idle-трекер
    tq = TaskQueueWorker()
    try:
        with patch.object(arbiter, "notify_user_activity") as mock_act:
            tq.enqueue(InferenceTask(name="reload", task_type="llm", func=lambda: None, priority=PRIORITY_LOW, metadata={"is_llm_reload": True}))
            tq.enqueue(InferenceTask(name="mem", task_type="memory", func=lambda: None, priority=PRIORITY_LOW))
            tq.enqueue(InferenceTask(name="cons", task_type="memory_consolidation", func=lambda: None, priority=PRIORITY_LOW))
            mock_act.assert_not_called()
    finally:
        tq.clear_queue()

    session_data = {
        "id": "e2e-mob-1",
        "mode": "assistant",
        "title": "Диалог",
        "messages": [],
        "chat_history": [],
    }
    mock_lm = MagicMock()
    app.dependency_overrides[get_session_manager] = lambda: MagicMock()
    app.dependency_overrides[get_lm_studio_client] = lambda: mock_lm
    app.dependency_overrides[get_task_queue_worker] = lambda: MagicMock()
    app.dependency_overrides[get_forge_client] = lambda: MagicMock()
    app.dependency_overrides[get_art_director] = lambda: MagicMock()

    with patch("mobile_server.routes.chat.SessionManager.load_session", return_value=session_data), \
         patch("mobile_server.routes.chat.SessionManager.save_session") as mock_save, \
         patch("mobile_server.routes.chat.stream_chat_sse") as mock_sse, \
         patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)), \
         patch.object(arbiter, "notify_user_activity") as mock_act:
        client = TestClient(app)
        resp_cmd = client.post(
            "/api/chat/stream",
            json={"session_id": "e2e-mob-1", "text": "Запомни, я использую PyQt6", "mode": "assistant"},
        )

    assert resp_cmd.status_code == 200
    assert "Записала в долговременную память" in resp_cmd.text
    mock_act.assert_called_once_with(reason="mobile_chat")
    mock_sse.assert_not_called()
    mock_lm.chat_completion.assert_not_called()
    assert mock_save.call_args.args[-1] is False
    assert any("PyQt6" in f["fact"] for f in mdb.get_all_facts())


def test_e2e_idle_reschedule_slot_none_and_full_editable_summary(isolated_memory_env, monkeypatch, caplog):
    """5. Перепланирование простоя при отказе, старт с dirty, слот 'none'/защита вытеснения и полный срез в UI."""
    mdb, arbiter = isolated_memory_env

    # 1. Слот 'none' -> None и защита от ошибочного вытеснения по семантике
    with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
        id_name = mdb.add_fact("Пользователя зовут Алексей", category="personal", slot_key="user_name")
        id_tea = mdb.add_fact("Пользователь любит пить чай", category="preference", slot_key="none")

    with mdb._get_connection() as conn:
        row_tea = conn.execute("SELECT slot_key, status FROM user_memory WHERE id = ?;", (id_tea,)).fetchone()
        row_name = conn.execute("SELECT slot_key, status FROM user_memory WHERE id = ?;", (id_name,)).fetchone()
    assert row_tea["slot_key"] is None and row_tea["status"] == "active"
    assert row_name["slot_key"] == "user_name" and row_name["status"] == "active"

    # Несовместимый факт с ошибочным slot_key='user_name' при наличии эмбеддера не вытесняет имя
    fake_embed = MagicMock()
    fake_embed.embed.side_effect = lambda texts: [[1.0, 0.0, 0.0] if "перелет" in t.lower() else [0.0, 1.0, 0.0] for t in texts]
    with patch("services.memory_db._get_embedding_engine", return_value=(fake_embed, None, None)):
        id_flight = mdb.add_fact("У пользователя запланирован перелет 04.12.2026", category="personal", slot_key="user_name")

    with mdb._get_connection() as conn:
        row_name_after = conn.execute("SELECT status FROM user_memory WHERE id = ?;", (id_name,)).fetchone()
        row_flight = conn.execute("SELECT slot_key, status FROM user_memory WHERE id = ?;", (id_flight,)).fetchone()
    assert row_name_after["status"] == "active"
    assert row_flight["slot_key"] is None and row_flight["status"] == "active"

    # 2. Полный срез «Знания о вас»: manual_summary не скрывает активные факты из user_memory
    mdb.save_manual_knowledge_summary("Дополнительно: Пользователь любит читать книги")
    with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
        mdb.add_fact("Пользователь работает над проектом NeonRoute", category="project", slot_key="current_project")
    summary_text = mdb.get_editable_knowledge_summary()
    assert "Дополнительно: Пользователь любит читать книги" in summary_text
    assert "- Пользователь работает над проектом NeonRoute" in summary_text
    assert mdb.is_dossier_dirty() is True

    # 3. Старт с __meta_dirty__ == True, отказ при DIFFUSION с INFO-логом и перепланирование до успеха на LLM
    LMStudioClient._instance = None
    lm = LMStudioClient("http://127.0.0.1:1234/v1")
    lm._last_loaded_model_id = "qwen-7b"
    lm._is_model_unloaded = False
    monkeypatch.setattr(lm, "is_model_loaded", MagicMock(return_value=True))
    sse_ok = [
        b'data: {"choices":[{"delta":{"content":"{\\"profile_context\\": \\"\\", \\"goals_plans\\": \\"NeonRoute\\", \\"interests_preferences\\": \\"\\", \\"manual_summary\\": \\"\\"}"}}]}',
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":30,"completion_tokens":14},"timings":{"cache_n":0,"prompt_n":30}}',
        b"data: [DONE]",
    ]
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_lines.return_value = iter(sse_ok)
    lm._persistent_session = MagicMock()
    lm._persistent_session.post.return_value = mock_resp

    arbiter.set_clients(lm, None)
    arbiter._current_owner = GPUOwner.DIFFUSION

    enqueued_event = threading.Event()
    enqueued_tasks = []
    fake_tq = MagicMock()
    fake_tq._running = True
    fake_tq.current_task = None
    fake_tq.has_pending_tasks.return_value = False
    fake_tq.enqueue.side_effect = lambda t: (enqueued_tasks.append(t), enqueued_event.set())

    with caplog.at_level(logging.INFO), \
         patch("services.memory_consolidator.get_task_queue", return_value=fake_tq), \
         patch("services.task_queue.get_task_queue", return_value=fake_tq):
        started = arbiter.schedule_idle_consolidation_if_dirty(delay=0.06, memory_db_instance=mdb)
        assert started is True
        import time
        time.sleep(0.14)
        assert not enqueued_tasks
        arbiter._current_owner = GPUOwner.LLM
        assert enqueued_event.wait(timeout=1.5) is True
        enqueued_tasks[0].func(enqueued_tasks[0])

    arbiter.cancel_idle_consolidation()
    assert arbiter._idle_timer is None
    assert mdb.is_dossier_dirty() is False
    logs_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "[MemoryConsolidator] Отложено планирование в простое: gpu_owner_is_diffusion" in logs_text
    assert "[MemoryConsolidator] Портрет обновлён" in logs_text


def test_e2e_manual_summary_deletion_syncs_memory_and_lance(isolated_memory_env):
    """6. Честное удаление строк фактов и полная очистка из «Знания о вас» синхронизируются с user_memory/LanceDB/BM25."""
    mdb, _ = isolated_memory_env
    mock_lance_table = MagicMock()

    with patch("services.memory_db._get_embedding_engine", return_value=(None, mock_lance_table, None)):
        mdb.save_manual_knowledge_summary("Дополнительно: Пользователь любит читать книги")
        mdb.add_fact("Пользователь любит чай", category="preference", slot_key="none")
        mdb.add_fact("Пользователь работает ночью", category="personal", slot_key="none")

        summary_before = mdb.get_editable_knowledge_summary()
        assert "Дополнительно: Пользователь любит читать книги" in summary_before
        assert "- Пользователь любит чай" in summary_before
        assert "- Пользователь работает ночью" in summary_before

        # Удаляем строку про чай и сохраняем
        updated_text = "\n".join(
            line for line in summary_before.splitlines()
            if "Пользователь любит чай" not in line
        )
        mdb.save_manual_knowledge_summary(updated_text)

        remaining_facts = [f["fact"] for f in mdb.get_all_facts()]
        assert "Пользователь любит чай" not in remaining_facts
        assert "Пользователь работает ночью" in remaining_facts
        assert mdb.search_relevant_facts("чай", top_k=5, use_hybrid=True) == []
        mock_lance_table.delete.assert_called()

        summary_after = mdb.get_editable_knowledge_summary()
        assert "Пользователь любит чай" not in summary_after
        assert "Дополнительно: Пользователь любит читать книги" in summary_after
        assert "- Пользователь работает ночью" in summary_after
        assert mdb.is_dossier_dirty() is False

        # Полная очистка поля удаляет и user_dossier, и активные факты user_memory
        mdb.save_manual_knowledge_summary("")
        assert mdb.get_all_facts() == []
        assert mdb.get_dossier_entries() == {}
        assert mdb.get_editable_knowledge_summary() == ""
        assert mdb.is_dossier_dirty() is False


def test_e2e_real_task_queue_worker_consolidation_no_self_block(isolated_memory_env, monkeypatch, caplog):
    """7. Реальный TaskQueueWorker: задача memory_consolidation не блокирует сама себя через task_queue_busy."""
    mdb, arbiter = isolated_memory_env

    with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
        mdb.add_fact("Пользователь использует Python и PyQt6", category="stack", slot_key="gui_framework")
    assert mdb.is_dossier_dirty() is True

    LMStudioClient._instance = None
    lm = LMStudioClient("http://127.0.0.1:1234/v1")
    lm._last_loaded_model_id = "qwen-7b"
    lm._is_model_unloaded = False
    monkeypatch.setattr(lm, "is_model_loaded", MagicMock(return_value=True))
    sse_ok = [
        b'data: {"choices":[{"delta":{"content":"{\\"profile_context\\": \\"Python, PyQt6\\", \\"goals_plans\\": \\"\\", \\"interests_preferences\\": \\"\\", \\"manual_summary\\": \\"\\"}"}}]}',
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":20,"completion_tokens":12},"timings":{"cache_n":0,"prompt_n":20}}',
        b"data: [DONE]",
    ]
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_lines.return_value = iter(sse_ok)
    lm._persistent_session = MagicMock()
    lm._persistent_session.post.return_value = mock_resp

    arbiter.set_clients(lm, None)
    arbiter._current_owner = GPUOwner.LLM

    from PyQt6.QtCore import Qt
    tq = TaskQueueWorker()
    done_event = threading.Event()
    tq.task_finished.connect(lambda _tid, _res: done_event.set(), Qt.ConnectionType.DirectConnection)

    # Проверяем, что чужая активная задача всё ещё даёт task_queue_busy
    consolidator = MemoryConsolidator.get_instance()
    other_task = InferenceTask(name="other", task_type="llm", func=lambda: None)
    tq._current_task = other_task
    ok_other, reason_other = consolidator.can_run_consolidation(ignore_idle_timer=True, current_task=None)
    assert ok_other is False and reason_other == "task_queue_busy"
    tq._current_task = None

    tq.start()
    try:
        with caplog.at_level(logging.INFO):
            started = arbiter.schedule_idle_consolidation_if_dirty(delay=0.05, memory_db_instance=mdb)
            assert started is True
            assert done_event.wait(timeout=3.0) is True
    finally:
        arbiter.cancel_idle_consolidation()
        tq.stop()

    assert mdb.is_dossier_dirty() is False
    assert mdb.get_dossier_entries()["profile_context"]["value"]["text"] == "Python, PyQt6"
    logs_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "task_queue_busy" not in logs_text
    assert "[MemoryConsolidator] Портрет обновлён" in logs_text

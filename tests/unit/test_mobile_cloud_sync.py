"""
Unit tests for Mobile Cloud Sync, Offline Session Merge, and Desktop Cloud SSOT fixes.
"""
import base64
import copy
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mobile_server.api import app
from mobile_server.config import settings
from mobile_server.dependencies import get_lm_studio_client
from services.art_director.contracts import VisualIntent
from services.art_director.director import ArtDirector
from services.memory_db import memory_db
from services.memory_extractor import MemoryExtractor
from services.session_manager import SessionManager
from services.voice_session_coordinator import VoiceSessionCoordinator
from utils.config_manager import (
    ConfigManager,
    dpapi_encrypt,
    get_mode_model_from_config,
)


@pytest.fixture
def isolated_mobile_env(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    hist_dir = tmp_path / "history"
    out_dir = tmp_path / "outputs"
    db_path = tmp_path / "memory.db"
    hist_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(ConfigManager, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr("services.session_manager.HISTORY_DIR", hist_dir)
    monkeypatch.setattr("services.session_manager.OUTPUTS_DIR", out_dir)
    monkeypatch.setattr("mobile_server.routes.sessions.HISTORY_DIR", hist_dir)
    monkeypatch.setattr("mobile_server.routes.sessions.OUTPUTS_DIR", out_dir)
    monkeypatch.setattr("mobile_server.services.art_service.OUTPUTS_DIR", out_dir)
    monkeypatch.setattr(memory_db, "db_path", db_path)
    monkeypatch.setattr(SessionManager, "_sessions_cache", {})
    monkeypatch.setattr(SessionManager, "_current_session", None)
    VoiceSessionCoordinator.reset_instance_for_tests()
    MemoryExtractor._processed_signatures.clear()
    MemoryExtractor._last_enqueue_time = 0.0

    # Инициализируем таблицы memory_db во временном db_path
    memory_db._init_db()
    yield SimpleNamespace(
        tmp_path=tmp_path,
        cfg_path=cfg_path,
        hist_dir=hist_dir,
        out_dir=out_dir,
        db_path=db_path,
    )
    VoiceSessionCoordinator.reset_instance_for_tests()
    app.dependency_overrides.clear()


def test_get_cloud_sync_requires_auth_and_returns_decrypted_keys_and_memory(
    isolated_mobile_env, monkeypatch
):
    monkeypatch.setenv("NEONROUTE_MOBILE_TOKEN", "sync-token-secret")
    monkeypatch.setattr(settings, "AUTH_TOKEN", None)
    monkeypatch.setattr(settings, "ALLOW_LOCALHOST_BYPASS", False)

    cfg = ConfigManager.load_config()
    cfg["cloud_api"] = {
        "enabled": True,
        "preset": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key": dpapi_encrypt("gsk_test_groq_key_123456"),
        "api_keys_by_preset": {
            "groq": dpapi_encrypt("gsk_test_groq_key_123456"),
            "openrouter": dpapi_encrypt("sk-or-v1-abcdef1234567890"),
        },
        "model_id": "qwen/qwen3-32b",
        "active_model": "cloud::groq::qwen/qwen3-32b",
        "model_display_name": "Qwen3 32B",
        "context_length": 131072,
        "saved_models": [
            {
                "ref": "cloud::groq::qwen/qwen3-32b",
                "model_id": "qwen/qwen3-32b",
                "display_name": "Qwen3 32B",
                "preset": "groq",
                "base_url": "https://api.groq.com/openai/v1",
                "context_length": 131072,
            }
        ],
    }
    cfg["cloud_image_api"] = {
        "enabled": True,
        "preset": "cloudflare",
        "protocol": "cloudflare_workers_ai",
        "base_url": "https://api.cloudflare.com/client/v4/accounts/c3ec61974ee61d0882377dcf9c0f8cef/ai/run",
        "api_key": dpapi_encrypt("cf_workers_token_987654"),
        "api_keys_by_preset": {
            "cloudflare": dpapi_encrypt("cf_workers_token_987654"),
        },
        "model_id": "@cf/leonardo/lucid-origin",
        "model_display_name": "Cloudflare: Leonardo Lucid Origin",
        "default_aspect_ratio": "3:4",
        "saved_models": [],
    }
    ConfigManager.save_config(cfg)

    memory_db.upsert_dossier_entry("identity", {"summary": "Пользователь: Алекс, разработчик Python/Kotlin"})
    memory_db.add_fact("Пользователь предпочитает тёмную тему интерфейса")
    memory_db.add_fact("Пользователь работает над проектом NeonRoute")

    client = TestClient(app)

    # Без токена — 401
    unauth = client.get("/api/system/cloud-sync")
    assert unauth.status_code == 401

    # С валидным Bearer-токеном
    resp = client.get(
        "/api/system/cloud-sync",
        headers={"Authorization": "Bearer sync-token-secret"},
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["cloud_api"]["enabled"] is True
    assert data["cloud_api"]["preset"] == "groq"
    assert data["cloud_api"]["active_model"] == "cloud::groq::qwen/qwen3-32b"
    assert data["cloud_api"]["api_keys_by_preset"]["groq"] == "gsk_test_groq_key_123456"
    assert data["cloud_api"]["api_keys_by_preset"]["openrouter"] == "sk-or-v1-abcdef1234567890"

    assert data["cloud_image_api"]["enabled"] is True
    assert data["cloud_image_api"]["preset"] == "cloudflare"
    assert data["cloud_image_api"]["account_id"] == "c3ec61974ee61d0882377dcf9c0f8cef"
    assert data["cloud_image_api"]["api_keys_by_preset"]["cloudflare"] == "cf_workers_token_987654"
    assert data["cloud_image_api"]["model_id"] == "@cf/leonardo/lucid-origin"
    assert data["cloud_image_api"]["default_aspect_ratio"] == "3:4"

    assert "Алекс" in data["memory_summary"] or "NeonRoute" in data["memory_summary"]
    assert "тёмную тему" in data["memory_summary"]


def test_post_session_sync_deduplicates_merges_images_and_extracts_memory_batch(
    isolated_mobile_env, monkeypatch
):
    monkeypatch.setenv("NEONROUTE_MOBILE_TOKEN", "sync-token-secret")
    monkeypatch.setattr(settings, "AUTH_TOKEN", None)
    monkeypatch.setattr(settings, "ALLOW_LOCALHOST_BYPASS", False)

    mock_lm = MagicMock()
    app.dependency_overrides[get_lm_studio_client] = lambda: mock_lm

    # 1) Создаём на сервере существующую сессию с 1 парой сообщений (t=1000, t=1001)
    srv_sess = SessionManager.create_session(mode="assistant", title="Новый диалог")
    sid = srv_sess["id"]
    srv_sess["messages"] = [
        {
            "id": "m-srv-u1",
            "role": "user",
            "content": "Привет, Элария!",
            "timestamp": "2026-12-13T10:00:00",
            "request_id": "req-1",
        },
        {
            "id": "m-srv-a1",
            "role": "assistant",
            "content": "Привет! Чем помочь?",
            "timestamp": "2026-12-13T10:00:02",
            "request_id": "req-1",
        },
    ]
    srv_sess["chat_history"] = [
        {"role": "user", "content": "Привет, Элария!"},
        {"role": "assistant", "content": "Привет! Чем помочь?"},
    ]
    SessionManager.save_session(srv_sess)

    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode("ascii")

    # Имитируем батч из APK:
    # - дубликат серверной пары (id / request_id)
    # - 2 новых оффлайн-раунда (включая слегка отстающие часы телефона 09:59:59 после совпавшего m-srv-a1!)
    # - прикреплённую картинку от Cloudflare в image_base64
    sync_payload = {
        "title": "Оффлайн беседа",
        "mode": "assistant",
        "model_id": "cloud::groq::qwen/qwen3-32b",
        "messages": [
            {
                "id": "m-srv-u1",
                "role": "user",
                "content": "Привет, Элария!",
                "timestamp": "2026-12-13T10:00:00",
                "request_id": "req-1",
            },
            {
                "id": "m-srv-a1-dup-req",
                "role": "assistant",
                "content": "Привет! Чем помочь?",
                "timestamp": "2026-12-13T10:00:02",
                "request_id": "req-1",
            },
            {
                "id": "m-off-u2",
                "role": "user",
                "content": "Я живу в Казани и разрабатываю мобильный клиент на Kotlin",
                "timestamp": "2026-12-13T09:59:59",
                "request_id": "req-2",
            },
            {
                "id": "m-off-a2",
                "role": "assistant",
                "content": "Отлично, зафиксировала!",
                "timestamp": "2026-12-13T09:59:58",
                "request_id": "req-2",
            },
            {
                "id": "m-off-u3",
                "role": "user",
                "content": "Я люблю киберпанк и сгенерировал арт в оффлайне",
                "timestamp": "2026-12-13T10:05:00",
                "request_id": "req-3",
            },
            {
                "id": "m-off-a3",
                "role": "assistant",
                "content": "Вот сгенерированная сцена",
                "timestamp": "2026-12-13T10:05:03",
                "request_id": "req-3",
                "image_base64": f"data:image/png;base64,{png_b64}",
                "image_filename": "cf_offline_art.png",
            },
        ],
    }

    extracted_batches = []

    def _capture_batch(turns, lm_client=None):
        extracted_batches.append(turns)
        return len(turns)

    client = TestClient(app)
    headers = {"Authorization": "Bearer sync-token-secret"}

    with patch.object(MemoryExtractor, "extract_facts_batch_async", side_effect=_capture_batch):
        resp = client.post(f"/api/sessions/{sid}/sync", json=sync_payload, headers=headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["session_id"] == sid
    assert body["added_count"] == 4
    assert body["merged_count"] == 6

    ids_order = [m["id"] for m in body["messages"]]
    assert ids_order == ["m-srv-u1", "m-srv-a1", "m-off-u2", "m-off-a2", "m-off-u3", "m-off-a3"]

    saved_sess = SessionManager.load_session(sid)
    assert saved_sess is not None
    assert len(saved_sess["messages"]) == 6
    assert len(saved_sess["chat_history"]) == 6
    assert [m["role"] for m in saved_sess["chat_history"]] == [
        "user", "assistant", "user", "assistant", "user", "assistant"
    ]

    # Проверяем сохранение оффлайн-картинки
    last_msg = saved_sess["messages"][-1]
    assert last_msg["image_path"]
    assert last_msg["image_url"].startswith("/media/image")
    assert (isolated_mobile_env.out_dir / "sessions" / sid / "images" / "cf_offline_art.png").is_file()

    # Проверяем пакетный вызов MemoryExtractor (обе новые пользовательские реплики переданы в обход 8с дебаунса)
    assert len(extracted_batches) == 1
    assert len(extracted_batches[0]) == 2
    assert extracted_batches[0][0][0]["id"] == "m-off-u2"
    assert extracted_batches[0][1][0]["id"] == "m-off-u3"

    # 2) Синхронизация совершенно новой оффлайн-сессии сохраняет UUID клиента
    new_offline_sid = "offline-uuid-9999-aaaa"
    with patch.object(MemoryExtractor, "extract_facts_batch_async", side_effect=_capture_batch):
        resp2 = client.post(
            f"/api/sessions/{new_offline_sid}/sync",
            json={
                "title": "Создан без ПК",
                "mode": "assistant",
                "messages": [
                    {
                        "id": "off-1",
                        "role": "user",
                        "content": "Меня зовут Денис и я тестирую оффлайн-синк",
                        "timestamp": "2026-12-13T11:00:00",
                    },
                    {
                        "id": "off-2",
                        "role": "assistant",
                        "content": "Принято, Денис!",
                        "timestamp": "2026-12-13T11:00:02",
                    },
                ],
            },
            headers=headers,
        )
    assert resp2.status_code == 200
    assert resp2.json()["session_id"] == new_offline_sid
    loaded_new = SessionManager.load_session(new_offline_sid)
    assert loaded_new is not None
    assert loaded_new["id"] == new_offline_sid
    assert loaded_new["title"] == "Создан без ПК"


def test_desktop_ssot_cloud_model_sync_and_art_director_metadata(isolated_mobile_env):
    # 1) SessionManager.create_session при cloud_api.enabled = True без active_model собирает cloud::<preset>::<model_id>
    #    и очищает локальный model_id если облачная модель вообще не задана
    cfg = ConfigManager.load_config()
    cfg["cloud_api"] = {
        "enabled": True,
        "preset": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": dpapi_encrypt("sk-or-v1-test123456"),
        "api_keys_by_preset": {"openrouter": dpapi_encrypt("sk-or-v1-test123456")},
        "model_id": "",
        "active_model": "",
        "context_length": 65536,
    }
    ConfigManager.save_config(cfg)

    empty_cloud_sess = SessionManager.create_session(mode="assistant", model_id="Local-GGUF.gguf")
    assert empty_cloud_sess["model_id"] == ""

    cfg["cloud_api"]["model_id"] = "openai/gpt-4o-mini"
    ConfigManager.save_config(cfg)
    filled_cloud_sess = SessionManager.create_session(mode="assistant", model_id="Local-GGUF.gguf")
    assert filled_cloud_sess["model_id"] == "cloud::openrouter::openai/gpt-4o-mini"

    # 2) HardwareEngine._on_lm_model_changed синхронизирует cloud_api.active_model и режимы
    from ui.controllers.hardware_engine import HardwareEngineMixin
    from ui.controllers.session_controller import SessionControllerMixin

    cfg["cloud_api"]["api_keys_by_preset"]["groq"] = dpapi_encrypt("gsk_test_999999")
    cfg["cloud_api"]["saved_models"] = [
        {
            "ref": "cloud::groq::qwen/qwen3-32b",
            "model_id": "qwen/qwen3-32b",
            "display_name": "Qwen3 32B",
            "preset": "groq",
            "base_url": "https://api.groq.com/openai/v1",
            "context_length": 131072,
        }
    ]
    ConfigManager.save_config(cfg)

    class _DummyEngineHost(HardwareEngineMixin, SessionControllerMixin):
        def __init__(self, app_cfg):
            self.app_config = copy.deepcopy(app_cfg)
            self._is_refreshing_models = False
            self.current_session = None
            self.active_lms_model = ""
            self.lm_combo = MagicMock()
            self.lm_combo.currentData.return_value = "cloud::groq::qwen/qwen3-32b"
            self.lm_combo.currentText.return_value = "Qwen3 32B"
            self.btn_send = MagicMock()
            self.process_manager = MagicMock()
            self._sb = MagicMock()
            self.chat_history = []
            self.chat_list_widget = MagicMock()
            self._session_items = {}
            self.mode_coordinator = MagicMock()
            self._workspace_inspector = None

        def statusBar(self):
            return self._sb

        def _save_current_session(self):
            pass

        def _clear_chat_widgets(self):
            pass

        def _add_assistant_welcome(self):
            pass

    host = _DummyEngineHost(cfg)
    host._on_lms_model_activated(0)

    reloaded_cfg = ConfigManager.load_config()
    assert reloaded_cfg["cloud_api"]["active_model"] == "cloud::groq::qwen/qwen3-32b"
    assert get_mode_model_from_config(reloaded_cfg, "assistant") == "cloud::groq::qwen/qwen3-32b"
    assert get_mode_model_from_config(reloaded_cfg, "roleplay") == "cloud::groq::qwen/qwen3-32b"
    assert get_mode_model_from_config(reloaded_cfg, "engineer") == "cloud::groq::qwen/qwen3-32b"

    # Даже если self.app_config на экземпляре устарел, _create_new_session читает свежий ConfigManager
    host.app_config["cloud_api"]["model_id"] = "stale/model"
    host.app_config["cloud_api"]["active_model"] = "cloud::openrouter::stale/model"
    created = SessionManager.create_session(mode="roleplay")
    assert created["model_id"] == "cloud::groq::qwen/qwen3-32b"

    # 3) ArtDirector при cloud_image_api.enabled = True:
    #    - не вызывает self.router.match_prompt()
    #    - выставляет облачный model_title и style_badge
    #    - сохраняет приоритет явного --ar над default_aspect_ratio
    reloaded_cfg["cloud_image_api"] = {
        "enabled": True,
        "preset": "cloudflare",
        "protocol": "cloudflare_workers_ai",
        "base_url": "https://api.cloudflare.com/client/v4/accounts/c3ec61974ee61d0882377dcf9c0f8cef/ai/run",
        "api_key": dpapi_encrypt("cf_test_token_123456"),
        "model_id": "@cf/leonardo/lucid-origin",
        "model_display_name": "Cloudflare: Leonardo Lucid Origin",
        "default_aspect_ratio": "16:9",
    }
    ConfigManager.save_config(reloaded_cfg)

    director = ArtDirector()
    with patch.object(director.router, "match_prompt", side_effect=AssertionError("Must not call router.match_prompt in cloud mode")):
        plan_explicit_ar = director.plan_generation(raw_prompt="cyberpunk neon rain --ar portrait")
        assert plan_explicit_ar.target_checkpoint == "cloud::cloudflare::@cf/leonardo/lucid-origin"
        assert plan_explicit_ar.model_title == "Cloudflare: Leonardo Lucid Origin"
        assert "Cloudflare: Leonardo Lucid Origin" in plan_explicit_ar.style_badge
        assert (plan_explicit_ar.width, plan_explicit_ar.height) == (896, 1152)

        plan_default_ar = director.plan_from_visual_intent(
            VisualIntent(prompt="cyberpunk neon rain", aspect_ratio=None)
        )
        assert plan_default_ar.model_title == "Cloudflare: Leonardo Lucid Origin"
        assert (plan_default_ar.width, plan_default_ar.height) == (1344, 768)

        plan_direct = director.build_direct_plan(raw_prompt="!art neon alley --ar 1:1")
        assert plan_direct.model_title == "Cloudflare: Leonardo Lucid Origin"
        assert (plan_direct.width, plan_direct.height) == (1024, 1024)


def test_memory_extractor_batch_bypasses_cooldown(isolated_mobile_env):
    mock_lm = MagicMock()
    MemoryExtractor._last_enqueue_time = time.time()  # Имитируем недавний вызов (внутри 8s cooldown)

    ran_turns = []
    with patch.object(MemoryExtractor, "_run_extraction", side_effect=lambda msgs, lm, abort_event=None: ran_turns.append(msgs)), \
         patch("services.task_queue.get_task_queue", return_value=None):
        count = MemoryExtractor.extract_facts_batch_async(
            turns=[
                [
                    {"id": "u1", "role": "user", "content": "Я живу в Москве и работаю инженером"},
                    {"id": "a1", "role": "assistant", "content": "Запомнила!"},
                ],
                [
                    {"id": "u2", "role": "user", "content": "У меня есть ноутбук с RTX 4060"},
                    {"id": "a2", "role": "assistant", "content": "Отличная видеокарта!"},
                ],
                [
                    {"id": "u3", "role": "user", "content": "привет"},
                    {"id": "a3", "role": "assistant", "content": "Привет!"},
                ],
            ],
            lm_client=mock_lm,
        )

    assert count == 2
    # Дождёмся завершения фонового daemon-потока при get_task_queue() == None
    deadline = time.time() + 2.0
    while len(ran_turns) < 2 and time.time() < deadline:
        time.sleep(0.02)
    assert len(ran_turns) == 2

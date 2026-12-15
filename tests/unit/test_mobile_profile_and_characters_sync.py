"""
Unit tests for Stage 1: Profile & User Knowledge Sync, RP Characters Bidirectional Sync,
and Extended Read-Only Session Cast for Mobile Gateway.
"""

import base64
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mobile_server.api import app
from mobile_server.config import settings
from services.memory_db import memory_db
from services.session_manager import SessionManager
from services.tavern_parser import TavernParser
from services.user_profile_manager import DEFAULT_USER_PROFILES, UserProfileManager
from utils.config_manager import ConfigManager


@pytest.fixture
def isolated_sync_env(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    data_dir = tmp_path / "data"
    chars_dir = tmp_path / "characters"
    hist_dir = tmp_path / "history"
    out_dir = tmp_path / "outputs"
    avatars_dir = tmp_path / "avatars"
    for d in (data_dir, chars_dir, hist_dir, out_dir, avatars_dir):
        d.mkdir(parents=True, exist_ok=True)

    profiles_path = data_dir / "user_profiles.json"
    tombstones_path = data_dir / "characters_sync_tombstones.json"
    db_path = data_dir / "memory.db"

    monkeypatch.setattr(ConfigManager, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr("services.user_profile_manager.USER_PROFILES_FILE", profiles_path)
    monkeypatch.setattr("services.user_profile_manager.CHARACTERS_DIR", chars_dir)
    monkeypatch.setattr("services.tavern_parser.CHARACTERS_DIR", chars_dir)
    monkeypatch.setattr("services.tavern_parser.CHARACTERS_TOMBSTONES_FILE", tombstones_path)
    monkeypatch.setattr("services.session_manager.HISTORY_DIR", hist_dir)
    monkeypatch.setattr("services.session_manager.CHARACTERS_DIR", chars_dir)
    monkeypatch.setattr("services.rp_cast_manager.HISTORY_DIR", hist_dir)
    monkeypatch.setattr("mobile_server.routes.characters.CHARACTERS_DIR", chars_dir)
    monkeypatch.setattr("mobile_server.routes.sessions.HISTORY_DIR", hist_dir)
    monkeypatch.setattr("mobile_server.routes.media.CHARACTERS_DIR", chars_dir)
    monkeypatch.setattr("mobile_server.routes.media.DATA_DIR", data_dir)
    monkeypatch.setattr("mobile_server.routes.media.AVATARS_DIR", avatars_dir)
    monkeypatch.setattr(memory_db, "db_path", db_path)
    monkeypatch.setattr(SessionManager, "_sessions_cache", {})
    monkeypatch.setattr(SessionManager, "_current_session", None)
    memory_db._init_db()

    monkeypatch.setenv("NEONROUTE_MOBILE_TOKEN", "stage1-secret")
    monkeypatch.setattr(settings, "AUTH_TOKEN", None)
    monkeypatch.setattr(settings, "ALLOW_LOCALHOST_BYPASS", False)

    yield SimpleNamespace(
        tmp_path=tmp_path,
        cfg_path=cfg_path,
        data_dir=data_dir,
        chars_dir=chars_dir,
        hist_dir=hist_dir,
        profiles_path=profiles_path,
        tombstones_path=tombstones_path,
    )
    app.dependency_overrides.clear()


def _auth_headers():
    return {"Authorization": "Bearer stage1-secret"}


def test_get_profile_returns_user_personas_and_memory_knowledge(isolated_sync_env):
    memory_db.upsert_dossier_entry("profile_context", {"text": "Разработчик Kotlin и Python"})
    memory_db.add_fact("Предпочитает локальные модели на 8 ГБ VRAM")

    client = TestClient(app)
    assert client.get("/api/profile").status_code == 401

    resp = client.get("/api/profile", headers=_auth_headers())
    assert resp.status_code == 200
    body = resp.json()

    assert body["assistant_name"] == "Элария"
    assert body["assistant_user"]["name"] == "Пользователь"
    assert len(body["rp_settings"]["personas"]) == 1
    assert body["rp_settings"]["personas"][0]["id"] == "persona_default"
    assert "Kotlin" in body["user_knowledge"]["editable_summary"]
    assert "8 ГБ VRAM" in body["user_knowledge"]["editable_summary"]
    assert any("8 ГБ VRAM" in f["fact"] for f in body["user_knowledge"]["facts"])


def test_profile_sync_adds_new_persona_fills_defaults_and_detects_name_conflict(isolated_sync_env):
    client = TestClient(app)

    # 1) На чистом ПК мобильный клиент заполняет дефолтное имя/bio, загружает аватар и добавляет новую персону
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"A" * 64).decode("ascii")
    sync1 = {
        "assistant_user": {
            "name": "Алексей",
            "bio": "Люблю локальный ИИ",
            "avatar_base64": f"data:image/png;base64,{png_b64}",
            "avatar_filename": "alex.png",
            "updated_at": "2026-12-15T05:00:00+00:00",
        },
        "rp_settings": {
            "active_persona_id": "persona_mob_1",
            "personas": [
                {
                    "id": "persona_mob_1",
                    "name": "Дэниэл",
                    "gender": "male",
                    "personality": "Наблюдательный",
                    "backstory": "Следопыт",
                    "inventory": "компас, фонарь",
                    "visual_dna": "1man, dark hair",
                    "outfit": "leather jacket",
                    "updated_at": "2026-12-15T05:00:00+00:00",
                }
            ],
        },
    }
    r1 = client.post("/api/profile/sync", json=sync1, headers=_auth_headers())
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["success"] is True
    assert d1["conflicts"] == []
    assert d1["profile"]["assistant_name"] == "Элария"
    assert d1["profile"]["assistant_user"]["name"] == "Алексей"
    assert d1["profile"]["assistant_user"]["avatar_url"] == "/media/user-avatar/assistant"
    assert ConfigManager.load_config().get("user_name") == "Алексей"

    persona_ids = {p["id"] for p in d1["profile"]["rp_settings"]["personas"]}
    assert {"persona_default", "persona_mob_1"} <= persona_ids

    av_resp = client.get("/media/user-avatar/assistant", headers=_auth_headers())
    assert av_resp.status_code == 200
    assert av_resp.content.startswith(b"\x89PNG")

    # 2) Имитируем независимую правку на ПК + старую базу с телефона -> должен вернуться явный конфликт без затирания
    profiles = UserProfileManager.load_user_profiles()
    profiles["assistant_user"]["name"] = "Шеф"
    profiles["assistant_user"]["updated_at"] = "2026-12-15T05:10:00+00:00"
    UserProfileManager.save_user_profiles(profiles)

    sync_conflict = {
        "assistant_user": {
            "name": "Макс",
            "updated_at": "2026-12-15T05:12:00+00:00",
            "base_updated_at": "2026-12-15T05:00:00+00:00",
        }
    }
    r2 = client.post("/api/profile/sync", json=sync_conflict, headers=_auth_headers())
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["success"] is False
    assert len(d2["conflicts"]) == 1
    c = d2["conflicts"][0]
    assert c["entity_type"] == "assistant_user"
    assert c["field"] == "name"
    assert c["old_value"] == "Шеф"
    assert c["new_value"] == "Макс"
    assert d2["profile"]["assistant_user"]["name"] == "Шеф"

    # 3) Разрешение конфликта выбором «заменить на ПК» (force_overwrite=True)
    sync_force = {
        "assistant_user": {
            "name": "Макс",
            "updated_at": "2026-12-15T05:12:00+00:00",
            "force_overwrite": True,
        }
    }
    r3 = client.put("/api/profile", json=sync_force, headers=_auth_headers())
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["success"] is True
    assert d3["conflicts"] == []
    assert d3["profile"]["assistant_user"]["name"] == "Макс"
    assert ConfigManager.load_config().get("user_name") == "Макс"


def test_characters_crud_preserves_desktop_card_fields_and_detects_sync_conflicts(isolated_sync_env):
    # Подготавливаем на ПК богатую карточку chara_card_v2 с lorebook, companions и английским оригиналом
    pc_card_path = isolated_sync_env.chars_dir / "aria_pc.json"
    pc_raw = {
        "spec": "chara_card_v2",
        "spec_version": "2.0",
        "data": {
            "id": "aria_pc",
            "name": "Ария",
            "description": "Original English description",
            "description_ru": "Исходное русское описание",
            "personality": "Brave",
            "personality_ru": "Смелая",
            "scenario": "Tavern",
            "first_mes": "Hello",
            "visual_dna": "1girl, silver hair",
            "scenery_dna": "medieval tavern",
            "character_book": {"entries": [{"keys": ["tavern"], "content": "Old inn", "enabled": True}]},
            "extensions": {
                "neonroute": {
                    "companions": [{"name": "Ария", "visual_dna": "1girl, silver hair"}],
                    "updated_at": "2026-12-15T05:00:00+00:00",
                }
            },
        },
    }
    pc_card_path.write_text(json.dumps(pc_raw, ensure_ascii=False, indent=2), encoding="utf-8")

    client = TestClient(app)

    # 1) Создание персонажа с телефона (POST /api/characters)
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"B" * 64).decode("ascii")
    create_resp = client.post(
        "/api/characters",
        json={
            "id": "mob_kael",
            "name": "Каэль",
            "description": "Киберпанк-хакер из Неон-Сити",
            "personality": "Скрытный",
            "visual_dna": "1man, neon visor",
            "is_male": True,
            "tags": ["cyberpunk", "male"],
            "avatar_base64": png_b64,
        },
        headers=_auth_headers(),
    )
    assert create_resp.status_code == 200
    created = create_resp.json()
    assert created["success"] is True
    assert created["character"]["id"] == "mob_kael"
    assert created["character"]["is_male"] is True
    assert (isolated_sync_env.chars_dir / "mob_kael.json").exists()

    # 2) Обновление ПК-карточки с телефона с актуальным base_updated_at сохраняет lorebook, companions и EN-оригинал
    upd_resp = client.put(
        "/api/characters/aria_pc",
        json={
            "description": "Обновлённое русское описание с телефона",
            "base_updated_at": "2026-12-15T05:00:00+00:00",
        },
        headers=_auth_headers(),
    )
    assert upd_resp.status_code == 200
    upd_data = upd_resp.json()
    assert upd_data["success"] is True
    new_aria_ts = upd_data["character"]["updated_at"]

    saved_raw = json.loads(pc_card_path.read_text(encoding="utf-8"))
    assert saved_raw["data"]["description"] == "Original English description"
    assert saved_raw["data"]["description_ru"] == "Обновлённое русское описание с телефона"
    assert len(saved_raw["data"]["character_book"]["entries"]) == 1
    assert saved_raw["data"]["extensions"]["neonroute"]["companions"][0]["name"] == "Ария"

    # 3) Одновременное изменение в sync (устаревший base_updated_at + коллизия имени новой карточки) -> конфликты
    sync_resp = client.post(
        "/api/characters/sync",
        json={
            "characters": [
                {
                    "id": "aria_pc",
                    "name": "Ария (телефон)",
                    "base_updated_at": "2026-12-15T05:00:00+00:00",
                    "updated_at": "2026-12-15T05:20:00+00:00",
                },
                {
                    "id": "mob_dup_kael",
                    "name": "Каэль",
                    "description": "Дубликат имени",
                    "updated_at": "2026-12-15T05:20:00+00:00",
                },
            ]
        },
        headers=_auth_headers(),
    )
    assert sync_resp.status_code == 200
    sync_data = sync_resp.json()
    assert sync_data["success"] is False
    assert len(sync_data["conflicts"]) == 2
    conflict_ids = {c["entity_id"]: c for c in sync_data["conflicts"]}
    assert conflict_ids["aria_pc"]["old_value"] == "Ария"
    assert conflict_ids["aria_pc"]["new_value"] == "Ария (телефон)"
    assert conflict_ids["mob_dup_kael"]["field"] == "name"

    # 4) Удаление карточки с корректным updated_at фиксирует tombstone
    kael_ts = created["character"]["updated_at"]
    del_resp = client.delete(
        "/api/characters/mob_kael",
        params={"base_updated_at": kael_ts},
        headers=_auth_headers(),
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["success"] is True
    assert not (isolated_sync_env.chars_dir / "mob_kael.json").exists()

    list_after = client.get("/api/characters", headers=_auth_headers()).json()
    assert [c["id"] for c in list_after] == ["aria_pc"]
    assert new_aria_ts


def test_session_cast_exposes_generation_model_scene_and_player_state(isolated_sync_env):
    profiles = json.loads(json.dumps(DEFAULT_USER_PROFILES))
    profiles["rp_settings"]["personas"]["persona_default"].update({
        "name": "Рейн",
        "gender": "male",
        "visual_dna": "1man, silver eyes",
        "outfit": "dark coat",
    })
    UserProfileManager.save_user_profiles(profiles)

    sess = SessionManager.create_session(mode="roleplay", title="Таверна")
    sid = sess["id"]
    sess["character_data"] = {
        "name": "Лира",
        "visual_dna": "1girl, red hair",
        "scenery_dna": "cozy tavern, fireplace",
    }
    SessionManager.save_session(sess)

    cast_path = isolated_sync_env.hist_dir / f"cast_{sid}.json"
    cast_payload = {
        "current_location": "Таверна «Золотой якорь»",
        "active_quest": "Найти проводника",
        "focus_companion": "Лира",
        "relationship_state": "Доверие",
        "inventory": ["фонарь", "карта"],
        "stats": {"HP": "100/100"},
        "world_state": ["В городе идёт дождь"],
        "environment": {
            "location_dna": "wooden tavern interior, warm candlelight",
            "scene_ambience": "треск камина и дождь за окном",
            "is_enclosed": True,
        },
        "companion_state": {
            "vital_status": "alive",
            "visual_dna": "1girl, red hair, emerald eyes",
            "current_outfit": "travel cloak, boots",
            "mutations": ["мокрой от дождя плащ"],
        },
        "player_state": {
            "vital_status": "alive",
            "mutations": ["царапина на запястье"],
        },
        "entities": {
            "лира": {
                "role": "companion",
                "canonical_name": "Лира",
                "vital_status": "alive",
                "presence": "physical",
                "visual_dna": "1girl, red hair, emerald eyes",
                "companion_state": {
                    "current_outfit": "travel cloak, boots",
                    "mutations": ["мокрой от дождя плащ"],
                },
                "facts": ["Знает тайные тропы"],
            }
        },
    }
    cast_path.write_text(json.dumps(cast_payload, ensure_ascii=False), encoding="utf-8")

    client = TestClient(app)
    resp = client.get(f"/api/sessions/{sid}/cast", headers=_auth_headers())
    assert resp.status_code == 200
    data = resp.json()

    assert data["location"] == "Таверна «Золотой якорь»"
    assert data["companion"] == "Лира"
    assert data["visual_dna"] == "1girl, red hair, emerald eyes"
    assert data["current_outfit"] == "travel cloak, boots"
    assert data["location_dna"] == "wooden tavern interior, warm candlelight"
    assert data["is_enclosed"] is True
    assert data["player_state"]["name"] == "Рейн"
    assert data["player_state"]["visual_dna"] == "1man, silver eyes"
    assert data["player_state"]["outfit"] == "dark coat"
    assert "мокрой от дождя плащ" in data["mutations"]
    assert "царапина на запястье" in data["mutations"]
    assert len(data["entities"]) == 1
    assert data["entities"][0]["name"] == "Лира"

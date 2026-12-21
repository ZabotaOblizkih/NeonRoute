"""
Unit tests for ConfigManager resilience to corrupted JSON files and atomic writes.
Strictly isolated in tmp_path.
"""

import json
import pytest

from utils.config_manager import ConfigManager, DEFAULT_SETTINGS


@pytest.fixture
def isolated_config_path(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(ConfigManager, "CONFIG_PATH", cfg_file)
    return cfg_file


@pytest.mark.parametrize(
    "raw_bytes",
    [
        b'{"theme": "light", ',           # Обрезанный JSON (JSONDecodeError)
        b"",                               # Файл нулевого размера (0 байт)
        b"   \n\t  \r\n",                  # Только пробельные символы
        b"\xff\xfe\x00\x00invalid_bytes",  # Мусорные бинарные байты
        b"null",                           # Валидный JSON, но не dict
        b'["not", "a", "dict"]',           # Список вместо словаря
    ],
)
def test_config_manager_load_falls_back_to_defaults_on_corrupted_file(isolated_config_path, raw_bytes):
    """При повреждённом/пустом config.json ConfigManager безопасно откатывается к DEFAULT_SETTINGS."""
    isolated_config_path.write_bytes(raw_bytes)

    loaded = ConfigManager.load_config()
    assert isinstance(loaded, dict)
    assert loaded["theme"] == DEFAULT_SETTINGS["theme"]
    assert loaded["chat_font_size"] == DEFAULT_SETTINGS["chat_font_size"]
    assert loaded["default_sampling_assistant"] == DEFAULT_SETTINGS["default_sampling_assistant"]


def test_config_manager_atomic_save_leaves_no_tmp_and_preserves_valid_on_error(isolated_config_path, tmp_path):
    """
    Проверяет:
    1. Штатное save_config записывает валидный JSON и не оставляет .tmp файлов.
    2. При ошибке сериализации (TypeError) старый валидный config.json не затирается нулями и .tmp удаляется.
    """
    valid_cfg = {"theme": "light", "chat_font_size": 16}
    ConfigManager.save_config(valid_cfg)

    assert isolated_config_path.is_file()
    assert json.loads(isolated_config_path.read_text(encoding="utf-8"))["chat_font_size"] == 16
    assert list(tmp_path.glob("*.tmp")) == []

    # Пытаемся сохранить несериализуемый объект (set) -> atomic_write_json перехватывает TypeError
    ConfigManager.save_config({"theme": "dark", "bad_obj": {1, 2, 3}})

    # Старый валидный файл остался нетронутым, зависших .tmp нет
    preserved = json.loads(isolated_config_path.read_text(encoding="utf-8"))
    assert preserved == valid_cfg
    assert list(tmp_path.glob("*.tmp")) == []


def test_config_manager_update_setting_recovers_from_corrupted_file(isolated_config_path):
    """update_setting поверх битого config.json восстанавливает структуру из DEFAULT_SETTINGS."""
    isolated_config_path.write_text('{"theme": "dark", ', encoding="utf-8")

    updated = ConfigManager.update_setting("chat_font_size", 18)
    assert updated["chat_font_size"] == 18
    assert updated["theme"] == DEFAULT_SETTINGS["theme"]

    on_disk = json.loads(isolated_config_path.read_text(encoding="utf-8"))
    assert on_disk["chat_font_size"] == 18


def test_config_manager_migrates_assistant_tools_enabled_once(isolated_config_path):
    """Старый config.json с assistant_tools_enabled=False однократно мигрирует в True."""
    isolated_config_path.write_text(
        json.dumps({"theme": "dark", "assistant_tools_enabled": False}),
        encoding="utf-8",
    )

    loaded = ConfigManager.load_config()
    assert loaded["assistant_tools_enabled"] is True
    assert loaded["assistant_tools_default_on_migrated"] is True

    on_disk = json.loads(isolated_config_path.read_text(encoding="utf-8"))
    assert on_disk == {
        "theme": "dark",
        "assistant_tools_enabled": True,
        "assistant_tools_default_on_migrated": True,
    }

    # Повторное явное отключение пользователем после миграции должно сохраняться
    ConfigManager.update_setting("assistant_tools_enabled", False)
    reloaded = ConfigManager.load_config()
    assert reloaded["assistant_tools_enabled"] is False
    assert reloaded["assistant_tools_default_on_migrated"] is True


def test_config_manager_marks_migration_when_tools_already_enabled(isolated_config_path):
    """Если assistant_tools_enabled уже True, выставляется только маркер миграции."""
    isolated_config_path.write_text(
        json.dumps({"theme": "dark", "assistant_tools_enabled": True}),
        encoding="utf-8",
    )

    loaded = ConfigManager.load_config()
    assert loaded["assistant_tools_enabled"] is True
    assert loaded["assistant_tools_default_on_migrated"] is True

    on_disk = json.loads(isolated_config_path.read_text(encoding="utf-8"))
    assert on_disk == {
        "theme": "dark",
        "assistant_tools_enabled": True,
        "assistant_tools_default_on_migrated": True,
    }

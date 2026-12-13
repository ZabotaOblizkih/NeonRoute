"""
Изолированные тесты поддержки облачных OpenAI-compatible API в NeonRoute:
- DPAPI шифрование и хранение cloud_api в ConfigManager (tmp_path);
- единый транспорт LMStudioClient (обход ensure_model_loaded, очистка llama.cpp-полей,
  per-request Authorization, стриминг, purpose='memory_fact_extraction', ошибки 401);
- сохранение контекста в LayerBudgeter;
- отвязка VRAMArbiter от выгрузки Forge и возврата LLM при cloud_api.enabled=True;
- маскирование облачных ключей и dpapi:... в bug_report_service.sanitize_text();
- UI-вкладка «Настройка облачных моделей» в SettingsDialog (offscreen Qt + мок requests).
"""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from utils.config_manager import (
    ConfigManager,
    dpapi_decrypt,
    dpapi_encrypt,
    get_active_cloud_config,
    is_cloud_api_enabled,
    is_cloud_model_ref,
)


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(ConfigManager, "CONFIG_PATH", cfg_path)
    return cfg_path


def _reset_lm_client_singleton():
    from services.lm_studio import LMStudioClient
    with LMStudioClient._singleton_lock:
        LMStudioClient._instance = None


def _reset_vram_arbiter_singleton():
    from services.vram_arbiter import VRAMArbiter
    VRAMArbiter._instance = None


# =============================================================================
# 1. DPAPI и ConfigManager
# =============================================================================

def test_dpapi_roundtrip_and_fail_closed_on_windows(monkeypatch):
    secret = "sk-or-v1-testsecret1234567890"
    enc = dpapi_encrypt(secret, allow_plaintext_fallback=False)
    if sys.platform == "win32":
        assert enc.startswith("dpapi:")
        assert secret not in enc
    assert dpapi_decrypt(enc) == secret

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("utils.config_manager._dpapi_protect", lambda _b: None)
    with pytest.raises(RuntimeError):
        dpapi_encrypt(secret, allow_plaintext_fallback=False)


def test_cloud_api_config_helpers_and_sampling_overrides(isolated_config):
    cfg = ConfigManager.load_config()
    assert cfg["cloud_api"]["enabled"] is False
    assert is_cloud_api_enabled(cfg) is False
    assert get_active_cloud_config(cfg) is None
    assert is_cloud_model_ref("cloud::anthropic/claude-3.5-sonnet") is True
    assert is_cloud_model_ref("Qwen2.5-7B.gguf") is False

    enc_key = dpapi_encrypt("sk-or-v1-validkey1234567890")
    ConfigManager.update_setting(
        "cloud_api",
        {
            "enabled": True,
            "preset": "openrouter",
            "base_url": "https://openrouter.ai/api/v1/",
            "api_key": enc_key,
            "model_id": "anthropic/claude-3.5-sonnet",
            "context_length": 131072,
            "cached_models": ["anthropic/claude-3.5-sonnet"],
        },
    )

    loaded = ConfigManager.load_config()
    assert is_cloud_api_enabled(loaded) is True
    active = get_active_cloud_config(loaded)
    assert active is not None
    assert active["base_url"] == "https://openrouter.ai/api/v1"
    assert active["api_key"] == "sk-or-v1-validkey1234567890"
    assert active["model_id"] == "anthropic/claude-3.5-sonnet"
    assert active["context_length"] == 131072

    # Строка с 'cloud::' не должна ломать Path()-операции в sampling overrides на Windows
    ConfigManager.set_model_sampling_override(
        "assistant",
        "cloud::anthropic/claude-3.5-sonnet",
        {"temperature": 0.55},
    )
    ovr = ConfigManager.get_model_sampling_override("assistant", "cloud::anthropic/claude-3.5-sonnet")
    assert ovr == {"temperature": 0.55}


# =============================================================================
# 2. LMStudioClient (Cloud API) и LayerBudgeter
# =============================================================================

def test_lm_client_cloud_chat_completion_strips_llama_fields_and_skips_vram_load(isolated_config):
    from services.layer_budgeter import LayerBudgeter
    from services.lm_studio import LMStudioClient

    _reset_lm_client_singleton()
    try:
        enc_key = dpapi_encrypt("sk-or-v1-secretkey9876543210")
        ConfigManager.update_setting(
            "cloud_api",
            {
                "enabled": True,
                "preset": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "api_key": enc_key,
                "model_id": "openai/gpt-4o-mini",
                "context_length": 131072,
                "cached_models": [],
            },
        )

        assert LayerBudgeter.get_effective_model_context("openai/gpt-4o-mini") == 131072

        client = LMStudioClient()
        client.ensure_model_loaded = MagicMock(side_effect=AssertionError("Must not load local model"))
        client.is_model_loaded = MagicMock(side_effect=AssertionError("Must not probe local model"))

        sse_lines = [
            b'data: {"choices":[{"delta":{"reasoning_content":"step 1"}}]}',
            b'data: {"choices":[{"delta":{"content":"Hello cloud!"}}]}',
            b'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":4}}',
            b"data: [DONE]",
        ]
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.iter_lines.return_value = iter(sse_lines)

        captured = {}

        def _fake_post(url, json=None, headers=None, stream=None, timeout=None):
            captured["url"] = url
            captured["payload"] = json
            captured["headers"] = headers
            captured["stream"] = stream
            return mock_resp

        with patch.object(client._persistent_session, "post", side_effect=_fake_post):
            result = client.chat_completion(
                messages=[{"role": "system", "content": "Sys"}, {"role": "user", "content": "Hi"}],
                temperature=0.6,
                max_tokens=512,
                stream=True,
                emit_signal=False,
                enable_thinking=False,
                id_slot=0,
                min_p=0.05,
                repeat_penalty=1.1,
                dry_multiplier=0.8,
                xtc_probability=0.3,
                purpose="memory_fact_extraction",
                response_format={"type": "json_schema", "json_schema": {"name": "t", "schema": {}}},
            )

        assert "<think>step 1</think>Hello cloud!" == result
        assert captured["url"] == "https://openrouter.ai/api/v1/chat/completions"
        assert captured["headers"]["Authorization"] == "Bearer sk-or-v1-secretkey9876543210"
        # Ключ не утекает в persistent session headers
        assert "Authorization" not in client._persistent_session.headers

        payload = captured["payload"]
        assert payload["model"] == "openai/gpt-4o-mini"
        assert "response_format" in payload
        for forbidden in (
            "id_slot",
            "cache_prompt",
            "chat_template_kwargs",
            "min_p",
            "repeat_penalty",
            "repetition_penalty",
            "dry_multiplier",
            "xtc_probability",
        ):
            assert forbidden not in payload
    finally:
        _reset_lm_client_singleton()


def test_lm_client_cloud_missing_config_and_401_do_not_fallback_to_local(isolated_config):
    from services.lm_studio import CloudAPIError, LMStudioClient, ModelNotFoundError

    _reset_lm_client_singleton()
    try:
        ConfigManager.update_setting(
            "cloud_api",
            {
                "enabled": True,
                "preset": "openai",
                "base_url": "https://api.openai.com/v1",
                "api_key": "",
                "model_id": "",
                "context_length": 65536,
                "cached_models": [],
            },
        )
        client = LMStudioClient()
        client.ensure_model_loaded = MagicMock(side_effect=AssertionError("Must not fallback to local"))
        with pytest.raises(CloudAPIError):
            client.chat_completion(messages=[{"role": "user", "content": "Hi"}], stream=False, emit_signal=False)

        ConfigManager.update_setting(
            "cloud_api",
            {
                "enabled": True,
                "preset": "openai",
                "base_url": "https://api.openai.com/v1",
                "api_key": dpapi_encrypt("sk-proj-badsecretkey12345"),
                "model_id": "gpt-4o-mini",
                "context_length": 65536,
                "cached_models": [],
            },
        )
        mock_401 = MagicMock()
        mock_401.status_code = 401
        mock_401.text = "Invalid API key sk-proj-badsecretkey12345"
        with patch.object(client._persistent_session, "post", return_value=mock_401):
            with pytest.raises(CloudAPIError) as exc_info:
                client.chat_completion(messages=[{"role": "user", "content": "Hi"}], stream=False, emit_signal=False)
            assert not isinstance(exc_info.value, ModelNotFoundError)
            assert "sk-proj-badsecretkey12345" not in str(exc_info.value)

        mock_404 = MagicMock()
        mock_404.status_code = 404
        mock_404.json.return_value = [{"error": {"code": 404, "message": "This model models/gemini-2.5-flash is no longer available to new users."}}]
        mock_404.text = "not found"
        with patch.object(client._persistent_session, "post", return_value=mock_404):
            with pytest.raises(CloudAPIError) as exc_404:
                client.chat_completion(messages=[{"role": "user", "content": "Hi"}], stream=False, emit_signal=False)
            assert "no longer available to new users" in str(exc_404.value)
    finally:
        _reset_lm_client_singleton()


# =============================================================================
# 3. VRAMArbiter развязка
# =============================================================================

def test_vram_arbiter_skips_forge_eviction_and_llm_reload_in_cloud_mode(isolated_config):
    from services.vram_arbiter import GPUOwner, VRAMArbiter, resolve_active_llm_target

    _reset_vram_arbiter_singleton()
    try:
        ConfigManager.update_setting(
            "cloud_api",
            {
                "enabled": True,
                "preset": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": dpapi_encrypt("sk-deepseek-key123456789"),
                "model_id": "deepseek-chat",
                "context_length": 65536,
                "cached_models": [],
            },
        )

        lm_mock = MagicMock()
        forge_mock = MagicMock()
        arbiter = VRAMArbiter.get_instance()
        arbiter.set_clients(lm_mock, forge_mock)
        arbiter._current_owner = GPUOwner.DIFFUSION
        arbiter._release_forge_vram = MagicMock(side_effect=AssertionError("Must not evict Forge in cloud mode"))

        arbiter.prepare_for_task("llm", metadata={})
        assert arbiter.current_owner == GPUOwner.DIFFUSION
        assert arbiter.schedule_llm_reload(delay=0.1) is False

        target_model, ctx_len, _, _ = resolve_active_llm_target(mode="assistant")
        assert target_model == "cloud::deepseek-chat"
        assert ctx_len == 65536
    finally:
        _reset_vram_arbiter_singleton()


# =============================================================================
# 4. Маскирование секретов в bug_report_service
# =============================================================================

def test_bug_report_sanitize_masks_cloud_keys_and_dpapi(isolated_config):
    from services.bug_report_service import collect_environment_summary, sanitize_text

    ConfigManager.update_setting(
        "cloud_api",
        {
            "enabled": True,
            "preset": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key": "dpapi:SECRETBLOB1234567890==",
            "model_id": "openai/gpt-4o",
            "context_length": 65536,
            "cached_models": [],
        },
    )

    sample = (
        "gemini=AIzaSyDummyKey1234567890abcdefg "
        "gemini_new=AQ.Ab8RN6DummyKey1234567890abcdefg1234567890 "
        "groq=gsk_DummyGroqSecret1234567890 "
        "xai=xai-DummyXaiSecret1234567890 "
        "nv=nvapi-DummyNvSecret1234567890 "
        "pplx=pplx-DummyPplxSecret1234567890 "
        "or=sk-or-v1-abcdef0123456789abcdef "
        'cloud_api_key="my_custom_key_value" '
        "stored=dpapi:AQAAANCMnd8BFdERjHoAwE/Cl+sBAAAA=="
    )
    cleaned = sanitize_text(sample)
    for secret in (
        "AIzaSyDummyKey1234567890abcdefg",
        "AQ.Ab8RN6DummyKey1234567890abcdefg1234567890",
        "gsk_DummyGroqSecret1234567890",
        "xai-DummyXaiSecret1234567890",
        "nvapi-DummyNvSecret1234567890",
        "pplx-DummyPplxSecret1234567890",
        "sk-or-v1-abcdef0123456789abcdef",
        "my_custom_key_value",
        "AQAAANCMnd8BFdERjHoAwE/Cl+sBAAAA==",
    ):
        assert secret not in cleaned

    summary = collect_environment_summary()
    rp = summary.get("runtime_profile", {})
    assert rp.get("cloud_api_enabled") is True
    assert rp.get("cloud_base_url") == "https://openrouter.ai/api/v1"
    assert "SECRETBLOB" not in json.dumps(summary)


# =============================================================================
# 5. UI: SettingsDialog «Настройка облачных моделей»
# =============================================================================

def test_settings_dialog_cloud_page_save_and_fetch_models(isolated_config, qapp):
    from PyQt6.QtWidgets import QMainWindow
    from ui.dialogs.settings_dialog import SettingsDialog

    win = QMainWindow()
    win.app_config = {}
    win.statusBar = MagicMock(return_value=MagicMock())

    dialog = SettingsDialog(win)
    try:
        assert dialog.stacked_widget.count() >= 5
        dialog.card_cloud_models.clicked.emit()
        assert dialog.stacked_widget.currentIndex() == 4

        # Смена пресета обновляет Base URL
        openai_idx = dialog.combo_cloud_preset.findData("openai")
        dialog.combo_cloud_preset.setCurrentIndex(openai_idx)
        assert dialog.edit_cloud_url.text() == "https://api.openai.com/v1"

        dialog.edit_cloud_api_key.setText("sk-proj-ui-test-key-1234567890")
        mock_models_resp = MagicMock()
        mock_models_resp.status_code = 200
        mock_models_resp.json.return_value = {"data": [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"}]}

        with patch("requests.get", return_value=mock_models_resp):
            dialog._on_cloud_test_clicked()
            worker = dialog._cloud_fetch_worker
            assert worker is not None
            worker.wait(3000)
            qapp.processEvents()

        assert dialog.combo_cloud_model.count() >= 2
        assert dialog.combo_cloud_model.currentText() == "gpt-4o"

        dialog.switch_cloud_enabled.setChecked(True)
        dialog._on_cloud_save_clicked()

        saved = ConfigManager.load_config()["cloud_api"]
        assert saved["enabled"] is True
        assert saved["base_url"] == "https://api.openai.com/v1"
        assert saved["model_id"] == "gpt-4o"
        assert dpapi_decrypt(saved["api_key"]) == "sk-proj-ui-test-key-1234567890"
        assert win.app_config["cloud_api"]["model_id"] == "gpt-4o"
    finally:
        dialog.reject()
        win.close()


# =============================================================================
# 6. Хелперы cloud::<preset>::<model_id>, каталог бесплатных моделей и ModeModelSettingsDialog
# =============================================================================

def test_cloud_model_ref_helpers_and_display_name(isolated_config):
    from utils.config_manager import (
        get_cloud_model_display_name,
        make_cloud_model_ref,
        parse_cloud_model_ref,
        resolve_cloud_config_for_ref,
        upsert_saved_cloud_model,
    )

    ref = make_cloud_model_ref("OpenRouter", "google/gemma-3-27b-it:free")
    assert ref == "cloud::openrouter::google/gemma-3-27b-it:free"
    assert parse_cloud_model_ref(ref) == ("openrouter", "google/gemma-3-27b-it:free")
    assert parse_cloud_model_ref("Qwen2.5-7B.gguf") is None

    cloud_cfg = dict(ConfigManager.load_config()["cloud_api"])
    cloud_cfg["api_key"] = dpapi_encrypt("sk-or-v1-permode1234567890")
    upsert_saved_cloud_model(
        cloud_cfg,
        {
            "ref": ref,
            "model_id": "google/gemma-3-27b-it:free",
            "display_name": "Google: Gemma 3 27B (free)",
            "preset": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "context_length": 131072,
            "is_free": True,
        },
    )
    ConfigManager.update_setting("cloud_api", cloud_cfg)

    assert get_cloud_model_display_name(ref) == "Google: Gemma 3 27B (free)"
    resolved = resolve_cloud_config_for_ref(ref)
    assert resolved is not None
    assert resolved["model_id"] == "google/gemma-3-27b-it:free"
    assert resolved["model_display_name"] == "Google: Gemma 3 27B (free)"
    assert resolved["context_length"] == 131072
    assert resolved["base_url"] == "https://openrouter.ai/api/v1"


def test_parse_openrouter_free_models_and_worker(isolated_config):
    from ui.dialogs.settings_dialog import FreeCloudModelsWorker, parse_openrouter_free_models

    sample_payload = {
        "data": [
            {
                "id": "google/gemma-3-27b-it:free",
                "name": "Google: Gemma 3 27B (free)",
                "context_length": 131072,
                "pricing": {"prompt": "0", "completion": "0"},
            },
            {
                "id": "meta-llama/llama-3.3-70b-instruct",
                "name": "Meta: Llama 3.3 70B Instruct (Zero Price)",
                "context_length": 65536,
                "pricing": {"prompt": "0", "completion": "0"},
            },
            {
                "id": "openai/gpt-4o",
                "name": "OpenAI: GPT-4o (Paid)",
                "context_length": 128000,
                "pricing": {"prompt": "0.0000025", "completion": "0.00001"},
            },
        ]
    }
    parsed = parse_openrouter_free_models(sample_payload)
    ids = [m["model_id"] for m in parsed]
    assert ids == ["google/gemma-3-27b-it:free", "meta-llama/llama-3.3-70b-instruct"]
    assert parsed[0]["display_name"] == "Google: Gemma 3 27B (free)"
    assert parsed[0]["context_length"] == 131072
    assert parsed[1]["display_name"] == "Meta: Llama 3.3 70B Instruct (Zero Price)"

    or_resp = MagicMock()
    or_resp.status_code = 200
    or_resp.json.return_value = sample_payload

    results = []
    worker = FreeCloudModelsWorker(preset="openrouter", base_url="https://openrouter.ai/api/v1")
    worker.finished_sig.connect(lambda ok, models, msg: results.append((ok, models, msg)))
    try:
        with patch("requests.get", return_value=or_resp):
            worker.run()
    finally:
        if worker.isRunning():
            worker.quit()
            worker.wait(1000)

    assert len(results) == 1
    ok, all_free, _msg = results[0]
    assert ok is True
    free_ids = [m["model_id"] for m in all_free]
    assert "google/gemma-3-27b-it:free" in free_ids
    # Курируемые бесплатные модели (Gemini AI Studio / Groq) также присутствуют
    assert "gemini-3.5-flash-lite" in free_ids
    assert "gemini-flash-latest" in free_ids
    assert "llama-3.3-70b-versatile" in free_ids


def test_cloud_key_provider_mismatch_and_models_prefix_strip(qapp):
    from ui.dialogs.settings_dialog import _CloudModelsFetchWorker, _detect_cloud_key_provider_mismatch

    assert _detect_cloud_key_provider_mismatch(
        "https://openrouter.ai/api/v1",
        "AQ.DummyGoogleKey12345678901234567890",
    ) is not None
    assert _detect_cloud_key_provider_mismatch(
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "AQ.DummyGoogleKey12345678901234567890",
    ) is None
    assert _detect_cloud_key_provider_mismatch(
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "sk-or-v1-dummy1234567890123456",
    ) is not None

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": [
            {"id": "models/gemini-3.5-flash-lite", "display_name": "Gemini 3.5 Flash Lite"},
            {"id": "models/gemini-flash-latest", "display_name": "Gemini Flash Latest"},
        ]
    }
    res = []
    worker = _CloudModelsFetchWorker(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        api_key="AQ.DummyGoogleKey12345678901234567890",
    )
    worker.finished_sig.connect(lambda ok, models, msg: res.append((ok, models, msg)))
    try:
        with patch("requests.get", return_value=mock_resp):
            worker.run()
    finally:
        if worker.isRunning():
            worker.quit()
            worker.wait(1000)

    assert len(res) == 1
    assert res[0][0] is True
    assert res[0][1] == ["gemini-3.5-flash-lite", "gemini-flash-latest"]


def test_free_model_selection_syncs_with_mode_model_settings_dialog(isolated_config, qapp):
    from PyQt6.QtWidgets import QMainWindow
    from ui.dialogs.engineer_settings_dialog import ModeModelSettingsDialog
    from ui.dialogs.settings_dialog import SettingsDialog

    win = QMainWindow()
    win.app_config = {}
    win.active_lms_model = ""
    win.current_session = {"mode": "assistant", "model_id": ""}
    win._save_current_session = MagicMock()
    win.lm_client = MagicMock()
    win.lm_client.get_models.return_value = []
    win.lm_client._last_loaded_model_id = None
    win.statusBar = MagicMock(return_value=MagicMock())

    # 1. Выбор бесплатной модели в SettingsDialog -> запись в cloud_api.saved_models
    settings_dlg = SettingsDialog(win)
    try:
        settings_dlg._select_free_cloud_model(
            {
                "model_id": "google/gemma-3-27b-it:free",
                "display_name": "Google: Gemma 3 27B (free)",
                "context_length": 131072,
                "provider_label": "OpenRouter",
                "preset": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "is_free": True,
            }
        )
        settings_dlg._select_free_cloud_model(
            {
                "model_id": "deepseek/deepseek-r1:free",
                "display_name": "DeepSeek: R1 (free)",
                "context_length": 65536,
                "provider_label": "OpenRouter",
                "preset": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "is_free": True,
            }
        )
        assert "Google: Gemma 3 27B (free)" in settings_dlg.lbl_active_cloud_model.text() or "DeepSeek: R1 (free)" in settings_dlg.lbl_active_cloud_model.text()
    finally:
        settings_dlg.reject()

    # 2. Открытие ModeModelSettingsDialog при cloud_api.enabled=False -> модели видны с префиксом ☁️ [Cloud]
    mode_dlg_off = ModeModelSettingsDialog(parent=win)
    try:
        labels = [mode_dlg_off.combo_engineer.itemText(i) for i in range(mode_dlg_off.combo_engineer.count())]
        refs = [mode_dlg_off.combo_engineer.itemData(i) for i in range(mode_dlg_off.combo_engineer.count())]
        assert "☁️ [Cloud] Google: Gemma 3 27B (free)" in labels
        assert "cloud::openrouter::google/gemma-3-27b-it:free" in refs
        assert mode_dlg_off.lbl_cloud_banner.isHidden() is True
    finally:
        mode_dlg_off.reject()

    # 3. Включаем глобальный режим API -> ModeModelSettingsDialog выделяет активную облачную модель и синхронизирует выбор обратно
    cfg = ConfigManager.load_config()
    cfg["cloud_api"]["enabled"] = True
    cfg["cloud_api"]["api_key"] = dpapi_encrypt("sk-or-v1-sync-key-123456")
    ConfigManager.save_config(cfg)

    mode_dlg_on = ModeModelSettingsDialog(parent=win)
    try:
        assert mode_dlg_on.lbl_cloud_banner.isHidden() is False
        assert mode_dlg_on.combo_assistant.currentData() == "cloud::openrouter::deepseek/deepseek-r1:free"

        # Переключаем в выпадающем списке на Gemma 3 27B (free) и сохраняем
        gemma_idx = mode_dlg_on.combo_assistant.findData("cloud::openrouter::google/gemma-3-27b-it:free")
        assert gemma_idx >= 0
        mode_dlg_on.combo_assistant.setCurrentIndex(gemma_idx)
        mode_dlg_on._on_save_clicked()

        updated_cfg = ConfigManager.load_config()
        assert updated_cfg["cloud_api"]["model_id"] == "google/gemma-3-27b-it:free"
        assert updated_cfg["cloud_api"]["model_display_name"] == "Google: Gemma 3 27B (free)"
        assert updated_cfg["cloud_api"]["context_length"] == 131072
        assert updated_cfg["assistant_model_name"] == "cloud::openrouter::google/gemma-3-27b-it:free"
        assert not win.lm_client.ensure_model_loaded.called
    finally:
        mode_dlg_on.reject()
        win.close()


def test_per_mode_cloud_ref_works_when_global_api_disabled(isolated_config):
    from services.layer_budgeter import LayerBudgeter
    from services.lm_studio import LMStudioClient
    from services.vram_arbiter import GPUOwner, VRAMArbiter
    from utils.config_manager import make_cloud_model_ref, upsert_saved_cloud_model

    _reset_lm_client_singleton()
    _reset_vram_arbiter_singleton()
    try:
        cloud_cfg = dict(ConfigManager.load_config()["cloud_api"])
        cloud_cfg["enabled"] = False
        cloud_cfg["api_key"] = dpapi_encrypt("sk-or-v1-per-mode-secret-999")
        ref = make_cloud_model_ref("openrouter", "deepseek/deepseek-r1:free")
        upsert_saved_cloud_model(
            cloud_cfg,
            {
                "ref": ref,
                "model_id": "deepseek/deepseek-r1:free",
                "display_name": "DeepSeek: R1 (free)",
                "preset": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "context_length": 98304,
                "is_free": True,
            },
        )
        ConfigManager.update_setting("cloud_api", cloud_cfg)

        assert LayerBudgeter.get_effective_model_context(ref) == 98304

        arbiter = VRAMArbiter.get_instance()
        arbiter.set_clients(MagicMock(), MagicMock())
        arbiter._current_owner = GPUOwner.DIFFUSION
        arbiter._release_forge_vram = MagicMock(side_effect=AssertionError("Must not evict Forge for per-mode cloud ref"))
        arbiter.prepare_for_task("file", metadata={"is_ephemeral_doc": True, "model": ref})
        assert arbiter.current_owner == GPUOwner.DIFFUSION

        client = LMStudioClient()
        client.ensure_model_loaded = MagicMock(side_effect=AssertionError("Must not load local model"))

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = json.dumps(
            {"choices": [{"message": {"content": "Per-mode OK"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
        ).encode("utf-8")

        captured = {}

        def _fake_post(url, json=None, headers=None, stream=None, timeout=None):
            captured["url"] = url
            captured["payload"] = json
            captured["headers"] = headers
            return mock_resp

        with patch.object(client._persistent_session, "post", side_effect=_fake_post):
            out = client.chat_completion(
                messages=[{"role": "user", "content": "Hello"}],
                model=ref,
                stream=False,
                emit_signal=False,
            )

        assert out == "Per-mode OK"
        assert captured["url"] == "https://openrouter.ai/api/v1/chat/completions"
        assert captured["payload"]["model"] == "deepseek/deepseek-r1:free"
        assert captured["headers"]["Authorization"] == "Bearer sk-or-v1-per-mode-secret-999"
    finally:
        _reset_lm_client_singleton()
        _reset_vram_arbiter_singleton()


def test_memory_consolidator_runs_in_cloud_mode_and_90s_idle_delay(isolated_config, tmp_path, monkeypatch):
    from services.lm_studio import LMStudioClient
    from services.memory_consolidator import MemoryConsolidator
    from services.memory_db import MemoryDB
    from services.task_queue import InferenceTask
    from services.vram_arbiter import GPUOwner, VRAMArbiter
    from utils.config_manager import make_cloud_model_ref, upsert_saved_cloud_model

    _reset_lm_client_singleton()
    _reset_vram_arbiter_singleton()
    prev_consolidator = MemoryConsolidator._instance
    MemoryConsolidator._instance = None

    try:
        mdb = MemoryDB(db_path=tmp_path / "mem_cloud.db")
        monkeypatch.setattr("services.memory_db.memory_db", mdb)
        monkeypatch.setattr("services.memory_consolidator.global_memory_db", mdb)
        with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
            mdb.add_fact("Пользователь программирует на Python", category="stack", slot_key="primary_language")
        assert mdb.is_dossier_dirty() is True

        arbiter = VRAMArbiter.get_instance()
        lm = LMStudioClient("http://127.0.0.1:1234/v1")
        lm._last_loaded_model_id = None
        lm._is_model_unloaded = True
        lm.ensure_model_loaded = MagicMock(side_effect=AssertionError("Must not load local LLM for cloud consolidation"))
        arbiter.set_clients(lm, None)
        arbiter._current_owner = GPUOwner.DIFFUSION

        fake_tq = MagicMock()
        fake_tq._running = True
        fake_tq.current_task = None
        fake_tq.has_pending_tasks.return_value = False

        consolidator = MemoryConsolidator(db=mdb)
        assert consolidator.IDLE_CONSOLIDATION_DELAY_SEC == 90.0

        # 1. Глобальный облачный режим без ключа/модели -> cloud_config_incomplete
        ConfigManager.update_setting(
            "cloud_api",
            {
                "enabled": True,
                "preset": "gemini",
                "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                "api_key": "",
                "model_id": "",
                "context_length": 65536,
            },
        )
        with patch("services.memory_consolidator.get_task_queue", return_value=fake_tq):
            ok_inc, reason_inc = consolidator.can_run_consolidation(ignore_idle_timer=True)
        assert ok_inc is False
        assert reason_inc == "cloud_config_incomplete"

        # 2. Валидный глобальный облачный конфиг + проверка 90-секундного порога простоя
        ConfigManager.update_setting(
            "cloud_api",
            {
                "enabled": True,
                "preset": "gemini",
                "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                "api_key": dpapi_encrypt("AQ.CloudConsolidationKey123456789012345"),
                "model_id": "gemini-3.5-flash-lite",
                "context_length": 1048576,
            },
        )
        t_val = [1000.0]
        monkeypatch.setattr("services.memory_consolidator.time.monotonic", lambda: t_val[0])
        arbiter._last_user_activity_ts = 950.0  # прошло 50с (< 90с)
        with patch("services.memory_consolidator.get_task_queue", return_value=fake_tq):
            ok_early, reason_early = consolidator.can_run_consolidation(ignore_idle_timer=False)
            assert ok_early is False
            assert reason_early.startswith("idle_too_short_")

            t_val[0] = 1041.0  # прошло 91с (>= 90с)
            ok_ready, reason_ready = consolidator.can_run_consolidation(ignore_idle_timer=False)
            assert ok_ready is True
            assert reason_ready == "ok"

        # 3. Точечная облачная модель режима Ассистент при cloud_api.enabled=False
        # + проверка fallback без response_format при ошибке json_schema
        cloud_cfg = dict(ConfigManager.load_config()["cloud_api"])
        cloud_cfg["enabled"] = False
        ref = make_cloud_model_ref("openrouter", "google/gemma-3-27b-it:free")
        upsert_saved_cloud_model(
            cloud_cfg,
            {
                "ref": ref,
                "model_id": "google/gemma-3-27b-it:free",
                "display_name": "Google: Gemma 3 27B (free)",
                "preset": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "context_length": 131072,
                "is_free": True,
            },
        )
        cfg = ConfigManager.load_config()
        cfg["cloud_api"] = cloud_cfg
        cfg["assistant_model_name"] = ref
        ConfigManager.save_config(cfg)

        calls = []
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.iter_lines.return_value = iter(
            [
                b'data: {"choices":[{"delta":{"content":"{\\"profile_context\\": \\"Python\\", \\"goals_plans\\": \\"\\", \\"interests_preferences\\": \\"\\", \\"manual_summary\\": \\"\\"}"}}]}',
                b"data: [DONE]",
            ]
        )

        def _fake_post(url, json=None, headers=None, stream=None, timeout=None):
            calls.append((url, json, headers))
            if "response_format" in (json or {}):
                bad = MagicMock()
                bad.status_code = 400
                bad.text = "response_format json_schema unsupported"
                return bad
            return ok_resp

        task = InferenceTask(name="cons_cloud", task_type="memory_consolidation", func=consolidator.run_consolidation_task)
        with patch("services.memory_consolidator.get_task_queue", return_value=fake_tq):
            ok_per_mode, _ = consolidator.can_run_consolidation(ignore_idle_timer=True)
            assert ok_per_mode is True
            with patch.object(lm._persistent_session, "post", side_effect=_fake_post):
                consolidator.run_consolidation_task(task)

        assert len(calls) == 2
        assert calls[0][0] == "https://openrouter.ai/api/v1/chat/completions"
        assert calls[1][1]["model"] == "google/gemma-3-27b-it:free"
        assert "response_format" not in calls[1][1]
        assert mdb.is_dossier_dirty() is False
        assert mdb.get_dossier_entries()["profile_context"]["value"]["text"] == "Python"
    finally:
        MemoryConsolidator._instance = prev_consolidator
        _reset_lm_client_singleton()
        _reset_vram_arbiter_singleton()

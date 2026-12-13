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
    assert "openai/gpt-oss-120b" in free_ids
    assert "qwen/qwen3.8-27b" in free_ids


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


def test_per_preset_keys_chat_filtering_and_context_inference(isolated_config):
    from utils.config_manager import (
        get_cloud_key_for_preset,
        infer_cloud_model_context,
        is_likely_chat_cloud_model,
        make_cloud_model_ref,
        resolve_cloud_config_for_ref,
        set_cloud_key_for_preset,
    )

    assert is_likely_chat_cloud_model("gemini-3.5-flash-lite") is True
    assert is_likely_chat_cloud_model("gemma-4-26b-a4b-it") is True
    assert is_likely_chat_cloud_model("openai/gpt-oss-120b") is True
    assert is_likely_chat_cloud_model("qwen/qwen3.8-27b") is True
    assert is_likely_chat_cloud_model("gemini-2.5-flash-preview-tts") is False
    assert is_likely_chat_cloud_model("gemini-embedding-001") is False
    assert is_likely_chat_cloud_model("nano-banana-pro-preview") is False
    assert is_likely_chat_cloud_model("lyria-3.5") is False
    assert is_likely_chat_cloud_model("canopylabs/orpheus-arabic-saudi") is False
    assert is_likely_chat_cloud_model("meta-llama/llama-prompt-guard-2-86m") is False
    assert is_likely_chat_cloud_model("openai/gpt-oss-safeguard-20b") is False

    assert infer_cloud_model_context("gemini-3.5-flash-lite") == 1048576
    assert infer_cloud_model_context("gemma-4-26b-a4b-it") == 262144
    assert infer_cloud_model_context("gpt-4o-mini") == 131072

    cloud_cfg = dict(ConfigManager.load_config()["cloud_api"])
    set_cloud_key_for_preset(cloud_cfg, "gemini", "AQ.GeminiPerPresetSecret1234567890")
    set_cloud_key_for_preset(cloud_cfg, "groq", "gsk_GroqPerPresetSecret1234567890")
    cloud_cfg["models_by_preset"] = {
        "groq": [
            {
                "model_id": "llama-3.3-70b-versatile",
                "display_name": "Llama 3.3 70B Versatile",
                "context_length": 131072,
                "preset": "groq",
                "base_url": "https://api.groq.com/openai/v1",
            }
        ]
    }
    ConfigManager.update_setting("cloud_api", cloud_cfg)

    loaded = ConfigManager.load_config()["cloud_api"]
    assert get_cloud_key_for_preset(loaded, "gemini") == "AQ.GeminiPerPresetSecret1234567890"
    assert get_cloud_key_for_preset(loaded, "groq") == "gsk_GroqPerPresetSecret1234567890"
    assert get_cloud_key_for_preset(loaded, "cerebras") == ""

    groq_ref = make_cloud_model_ref("groq", "llama-3.3-70b-versatile")
    resolved = resolve_cloud_config_for_ref(groq_ref)
    assert resolved is not None
    assert resolved["api_key"] == "gsk_GroqPerPresetSecret1234567890"
    assert resolved["base_url"] == "https://api.groq.com/openai/v1"
    assert resolved["context_length"] == 131072
    assert resolved["model_display_name"] == "Llama 3.3 70B Versatile"


def test_settings_dialog_auto_context_chat_filter_quick_key_and_mode_propagation(isolated_config, qapp):
    from PyQt6.QtWidgets import QMainWindow
    from ui.dialogs.engineer_settings_dialog import ModeModelSettingsDialog
    from ui.dialogs.model_sampling_dialog import ModelSamplingDialog
    from ui.dialogs.settings_dialog import SettingsDialog

    win = QMainWindow()
    win.app_config = {}
    win.active_lms_model = ""
    win.current_session = {"mode": "assistant", "model_id": ""}
    win._save_current_session = MagicMock()
    win.lm_client = MagicMock()
    win.lm_client.get_models.return_value = []
    win.statusBar = MagicMock(return_value=MagicMock())

    dialog = SettingsDialog(win)
    try:
        # 1. Быстрая вставка ключа во вкладке «Бесплатные модели» (без карты)
        groq_edit = dialog._quick_key_rows["groq"]["edit"]
        groq_edit.setText("gsk_QuickFreeGroqKey1234567890")
        dialog._on_quick_free_key_apply("groq", groq_edit)
        assert dialog._quick_key_rows["groq"]["label_state"].text() == "✅ Ключ сохранён"

        # 2. Переключение на Gemini AI Studio, загрузка /models с фильтрацией TTS/Embedding и автоконтекстом
        gem_idx = dialog.combo_cloud_preset.findData("gemini")
        dialog.combo_cloud_preset.setCurrentIndex(gem_idx)
        assert dialog.btn_cloud_get_key.isHidden() is False
        assert dialog._current_cloud_key_url == "https://aistudio.google.com/api-keys"
        dialog.edit_cloud_api_key.setText("AQ.GeminiKeyForFetchTest1234567890")

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [
                {"id": "models/gemini-2.5-flash-preview-tts", "display_name": "Gemini 2.5 Flash TTS"},
                {"id": "models/gemini-embedding-001", "display_name": "Gemini Embedding 001"},
                {"id": "models/gemini-3.5-flash-lite", "display_name": "Gemini 3.5 Flash Lite"},
                {"id": "models/gemma-4-26b-a4b-it", "display_name": "Gemma 4 26B A4B IT"},
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            dialog._on_cloud_test_clicked()
            dialog._cloud_fetch_worker.wait(3000)
            qapp.processEvents()

        items = [dialog.combo_cloud_model.itemText(i) for i in range(dialog.combo_cloud_model.count())]
        assert items == ["gemini-3.5-flash-lite", "gemma-4-26b-a4b-it"]
        # Контекст для gemini-3.5-flash-lite выставлен автоматически на 1M
        assert dialog.combo_cloud_ctx.currentData() == 1048576

        dialog.switch_cloud_enabled.setChecked(True)
        dialog._on_cloud_save_clicked()

        # 3. Загруженные по ключу модели автоматически доступны в ModeModelSettingsDialog
        mode_dlg = ModeModelSettingsDialog(parent=win)
        try:
            avail = mode_dlg._get_available_models()
            assert "cloud::gemini::gemini-3.5-flash-lite" in avail
            assert "cloud::gemini::gemma-4-26b-a4b-it" in avail
        finally:
            mode_dlg.reject()

        # 4. ModelSamplingDialog блокирует локальные llama.cpp-сэмплеры в облачном режиме и расширяет контекст
        sampling_dlg = ModelSamplingDialog(
            parent=win,
            mode="assistant",
            model_name="cloud::gemini::gemini-3.5-flash-lite",
            current_params={"temperature": 0.7},
        )
        try:
            assert sampling_dlg._max_ctx_limit == 1048576
            assert sampling_dlg.spin_min_p.isEnabled() is False
            assert sampling_dlg.spin_dry.isEnabled() is False
            assert sampling_dlg.spin_xtc_prob.isEnabled() is False
            assert sampling_dlg.spin_temp.isEnabled() is True
            assert sampling_dlg.spin_top_p.isEnabled() is True
        finally:
            sampling_dlg.reject()
    finally:
        dialog.reject()
        win.close()


def test_legacy_cloud_key_preserved_when_switching_to_another_provider(isolated_config, qapp):
    from PyQt6.QtWidgets import QMainWindow
    from ui.dialogs.settings_dialog import SettingsDialog
    from utils.config_manager import get_cloud_key_for_preset

    # Имитируем старый config.json до появления api_keys_by_preset (ключ был только в cloud_api.api_key)
    raw_legacy = {
        "cloud_api": {
            "enabled": True,
            "preset": "gemini",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "api_key": dpapi_encrypt("AQ.LegacyGeminiKey1234567890123456"),
            "model_id": "gemini-3.5-flash-lite",
            "context_length": 1048576,
        }
    }
    ConfigManager.save_config(raw_legacy)

    win = QMainWindow()
    win.app_config = {}
    win.statusBar = MagicMock(return_value=MagicMock())

    dlg = SettingsDialog(win)
    try:
        groq_idx = dlg.combo_cloud_preset.findData("groq")
        dlg.combo_cloud_preset.setCurrentIndex(groq_idx)
        dlg.edit_cloud_api_key.setText("gsk_NewGroqKey1234567890123456")
        dlg.combo_cloud_model.setText("openai/gpt-oss-120b")
        dlg._on_cloud_save_clicked()

        loaded = ConfigManager.load_config()["cloud_api"]
        assert get_cloud_key_for_preset(loaded, "groq") == "gsk_NewGroqKey1234567890123456"
        assert get_cloud_key_for_preset(loaded, "gemini") == "AQ.LegacyGeminiKey1234567890123456"
    finally:
        dlg.reject()
        win.close()


# =============================================================================
# 7. Облачные модели генерации изображений (ForgeClient Cloud API + UI)
# =============================================================================

def _reset_forge_client_singleton():
    from services.forge_client import ForgeClient
    ForgeClient._instance = None


def _make_valid_png_bytes(color=(12, 34, 56)) -> bytes:
    from io import BytesIO
    from PIL import Image
    # 64x64 градиент гарантирует размер PNG > 100 байт (валидация реального изображения в ForgeClient)
    img = Image.new("RGB", (64, 64), color=color)
    px = img.load()
    for x in range(64):
        for y in range(64):
            px[x, y] = ((color[0] + x * 3) % 256, (color[1] + y * 3) % 256, (color[2] + x + y) % 256)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_cloud_image_config_helpers_and_legacy_key_migration(isolated_config):
    from utils.config_manager import (
        get_active_cloud_image_config,
        get_cloud_image_key_for_preset,
        is_cloud_image_enabled,
        set_cloud_image_key_for_preset,
    )

    cfg = ConfigManager.load_config()
    assert is_cloud_image_enabled(cfg) is False
    assert get_active_cloud_image_config(cfg) is None

    # Имитируем legacy cloud_image_api только с api_key (без api_keys_by_preset)
    cfg["cloud_image_api"] = {
        "enabled": True,
        "preset": "huggingface",
        "base_url": "https://router.huggingface.co/hf-inference/models",
        "api_key": dpapi_encrypt("hf_LegacyImageToken123456789012345"),
        "model_id": "black-forest-labs/FLUX.1-schnell",
        "default_aspect_ratio": "16:9",
    }
    ConfigManager.save_config(cfg)

    loaded = ConfigManager.load_config()
    assert is_cloud_image_enabled(loaded) is True
    assert get_cloud_image_key_for_preset(loaded["cloud_image_api"], "huggingface") == "hf_LegacyImageToken123456789012345"

    active = get_active_cloud_image_config(loaded)
    assert active is not None
    assert active["protocol"] == "hf_inference"
    assert active["api_key"] == "hf_LegacyImageToken123456789012345"
    assert active["default_aspect_ratio"] == "16:9"

    # Добавляем ключ другого пресета — старый ключ huggingface должен сохраниться
    set_cloud_image_key_for_preset(loaded["cloud_image_api"], "openai", "sk-ImgOpenAIKey123456789012345")
    assert get_cloud_image_key_for_preset(loaded["cloud_image_api"], "openai") == "sk-ImgOpenAIKey123456789012345"
    assert get_cloud_image_key_for_preset(loaded["cloud_image_api"], "huggingface") == "hf_LegacyImageToken123456789012345"


def test_forge_client_cloud_openrouter_and_no_local_7860(isolated_config, tmp_path):
    import base64
    from PIL import Image
    from services.forge_client import ForgeClient

    _reset_forge_client_singleton()
    out_dir = tmp_path / "outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    png_bytes = _make_valid_png_bytes((200, 100, 50))
    data_uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")

    cfg = ConfigManager.load_config()
    cfg["cloud_image_api"] = {
        "enabled": True,
        "preset": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": dpapi_encrypt("sk-or-v1-imgtestsecret1234567890"),
        "model_id": "black-forest-labs/flux.2-klein-4b",
        "default_aspect_ratio": "16:9",
    }
    ConfigManager.save_config(cfg)

    captured_calls = []

    def _fake_post(url, headers=None, json=None, data=None, files=None, timeout=None):
        captured_calls.append({"url": url, "headers": headers or {}, "json": json, "timeout": timeout})
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [{
                "message": {
                    "content": "",
                    "images": [{"type": "image_url", "image_url": {"url": data_uri}}],
                }
            }]
        }
        return resp

    def _forbid_local_get(*args, **kwargs):
        raise AssertionError("Локальный Forge 127.0.0.1:7860 не должен вызываться в облачном режиме")

    client = ForgeClient()
    saved_signals = []
    progress_signals = []
    callback_paths = []
    client.image_saved.connect(lambda p: saved_signals.append(p))
    client.generation_progress.connect(lambda msg, pct: progress_signals.append((msg, pct)))

    try:
        with patch("services.forge_client.requests.get", side_effect=_forbid_local_get), \
             patch("services.forge_client.requests.post", side_effect=_fake_post):
            assert client.is_server_ready() is True
            ok, label = client.check_health()
            assert ok is True and "Cloud Art" in label or "Cloud" in label
            models = client.get_models()
            assert len(models) == 1 and models[0]["model_name"] == "black-forest-labs/flux.2-klein-4b"
            assert client.unload_checkpoint() is True
            assert client.free_vram() is True

            result_path = client.text_to_image(
                prompt="score_9, masterpiece, <lora:test_lora:0.8>, neon cyberpunk city at night",
                cloud_prompt="Neon cyberpunk city at night, rain reflections",
                seed=12345,
                output_dir=out_dir,
                on_image_saved=lambda p: callback_paths.append(p),
            )

        assert result_path.exists()
        assert result_path.suffix == ".png"
        with Image.open(result_path) as im:
            assert im.format == "PNG"
            assert im.size == (64, 64)

        assert len(captured_calls) == 1
        call = captured_calls[0]
        assert call["url"] == "https://openrouter.ai/api/v1/chat/completions"
        assert call["headers"].get("Authorization") == "Bearer sk-or-v1-imgtestsecret1234567890"
        assert call["json"]["model"] == "black-forest-labs/flux.2-klein-4b"
        assert call["json"]["modalities"] == ["image", "text"]
        assert call["json"]["image_config"] == {"aspect_ratio": "16:9"}
        assert "Neon cyberpunk city at night" in call["json"]["messages"][0]["content"]
        assert "<lora:" not in call["json"]["messages"][0]["content"]
        assert len(saved_signals) == 1 and str(result_path) == saved_signals[0]
        assert len(callback_paths) == 1 and result_path == callback_paths[0]
        assert any(pct == 100 for _, pct in progress_signals)
    finally:
        _reset_forge_client_singleton()


def test_forge_client_cloud_protocols_gemini_hf_openai_and_errors(isolated_config, tmp_path):
    import base64
    from services.forge_client import CloudImageAPIError, ForgeClient

    _reset_forge_client_singleton()
    out_dir = tmp_path / "outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    png_bytes = _make_valid_png_bytes((20, 180, 90))
    b64_png = base64.b64encode(png_bytes).decode("ascii")

    init_img = tmp_path / "init.png"
    init_img.write_bytes(png_bytes)

    client = ForgeClient()
    client.output_dir = out_dir

    try:
        # 1) Gemini native img2img (AQ./AIza через x-goog-api-key)
        cfg = ConfigManager.load_config()
        cfg["cloud_image_api"] = {
            "enabled": True,
            "preset": "gemini",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "api_key": dpapi_encrypt("AQ.GeminiImageKey1234567890123456"),
            "model_id": "gemini-2.5-flash-image",
            "aspect_ratio": "1:1",
        }
        ConfigManager.save_config(cfg)

        gemini_calls = []

        def _fake_gemini_post(url, headers=None, json=None, timeout=None, **kwargs):
            gemini_calls.append({"url": url, "headers": headers or {}, "json": json})
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {
                "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64_png}}]}}]
            }
            return resp

        with patch("services.forge_client.requests.post", side_effect=_fake_gemini_post):
            p = client.image_to_image(init_img, "Add soft golden sunset lighting")
        assert p.exists()
        assert gemini_calls[0]["url"].endswith("/models/gemini-2.5-flash-image:generateContent")
        assert gemini_calls[0]["headers"].get("x-goog-api-key") == "AQ.GeminiImageKey1234567890123456"
        parts = gemini_calls[0]["json"]["contents"][0]["parts"]
        assert any("inline_data" in item for item in parts)

        # 2) HuggingFace Inference binary PNG + явный запрет img2img
        cfg["cloud_image_api"] = {
            "enabled": True,
            "preset": "huggingface",
            "base_url": "https://router.huggingface.co/hf-inference/models",
            "api_key": dpapi_encrypt("hf_TestImgKey123456789012345678"),
            "model_id": "black-forest-labs/FLUX.1-schnell",
            "aspect_ratio": "1:1",
        }
        ConfigManager.save_config(cfg)

        def _fake_hf_post(url, headers=None, json=None, timeout=None, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.headers = {"Content-Type": "image/png"}
            resp.content = png_bytes
            return resp

        with patch("services.forge_client.requests.post", side_effect=_fake_hf_post):
            p_hf = client.text_to_image("Minimalist cabin in snowy pines")
        assert p_hf.exists()

        with pytest.raises(CloudImageAPIError):
            client.image_to_image(init_img, "Edit")

        # 3) OpenAI Images generations + retry без response_format + 401 без утечки ключа
        cfg["cloud_image_api"] = {
            "enabled": True,
            "preset": "openai",
            "base_url": "https://api.openai.com/v1",
            "api_key": dpapi_encrypt("sk-SecretOpenAIImageKey999999"),
            "model_id": "gpt-image-1",
            "default_aspect_ratio": "3:4",
        }
        ConfigManager.save_config(cfg)

        oai_payloads = []

        def _fake_oai_post(url, headers=None, json=None, timeout=None, **kwargs):
            oai_payloads.append(dict(json or {}))
            resp = MagicMock()
            if len(oai_payloads) == 1:
                resp.status_code = 400
                resp.text = "Unknown parameter: response_format"
                resp.json.return_value = {"error": {"message": "Unknown parameter: response_format"}}
                return resp
            resp.status_code = 200
            resp.json.return_value = {"data": [{"b64_json": b64_png}]}
            return resp

        with patch("services.forge_client.requests.post", side_effect=_fake_oai_post):
            p_oai = client.text_to_image("Warm film portrait")
        assert p_oai.exists()
        assert len(oai_payloads) == 2
        assert "response_format" in oai_payloads[0]
        assert "response_format" not in oai_payloads[1]
        assert oai_payloads[1]["size"] == "1024x1536"

        def _fake_401(url, headers=None, json=None, timeout=None, **kwargs):
            resp = MagicMock()
            resp.status_code = 401
            resp.text = "Unauthorized"
            resp.json.return_value = {"error": {"message": "Bad key sk-SecretOpenAIImageKey999999"}}
            return resp

        with patch("services.forge_client.requests.post", side_effect=_fake_401):
            with pytest.raises(CloudImageAPIError) as exc_info:
                client.text_to_image("Test 401")
        assert "401" in str(exc_info.value)
        assert "sk-SecretOpenAIImageKey999999" not in str(exc_info.value)
    finally:
        _reset_forge_client_singleton()


def test_vram_arbiter_skips_local_llm_eviction_when_cloud_image_enabled(isolated_config):
    from services.vram_arbiter import GPUOwner, VRAMArbiter

    _reset_vram_arbiter_singleton()
    cfg = ConfigManager.load_config()
    cfg["cloud_api"]["enabled"] = False
    cfg["cloud_image_api"] = {
        "enabled": True,
        "preset": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": dpapi_encrypt("sk-or-v1-imgtestsecret1234567890"),
        "model_id": "black-forest-labs/flux.2-klein-4b",
        "aspect_ratio": "1:1",
    }
    ConfigManager.save_config(cfg)

    mock_lm = MagicMock()
    mock_lm._last_loaded_model_id = "local-llm.gguf"
    mock_forge = MagicMock()
    arbiter = VRAMArbiter(lm_client=mock_lm, forge_client=mock_forge)
    arbiter._current_owner = GPUOwner.LLM

    try:
        arbiter.prepare_for_task("image", metadata={})
        assert arbiter.current_owner == GPUOwner.LLM
        mock_lm.unload_models_cli.assert_not_called()

        assert arbiter.release_llm_for_diffusion() is True
        mock_lm.unload_models_cli.assert_not_called()

        assert arbiter.release_diffusion_for_llm() is True
        mock_forge.unload_checkpoint.assert_not_called()
        mock_forge.free_vram.assert_not_called()

        assert arbiter.schedule_llm_reload(delay=0.1) is False
    finally:
        _reset_vram_arbiter_singleton()


def test_bug_report_masks_cloud_image_prefixes_and_hides_keys(isolated_config):
    from services.bug_report_service import collect_environment_summary, sanitize_text

    raw = "tokens r8_AbCdEfGhIjKlMnOpQrStUvWx and plln_SecretToken1234567890"
    sanitized = sanitize_text(raw)
    assert "r8_AbCdEfGhIjKlMnOpQrStUvWx" not in sanitized
    assert "plln_SecretToken1234567890" not in sanitized

    cfg = ConfigManager.load_config()
    cfg["cloud_image_api"] = {
        "enabled": True,
        "preset": "huggingface",
        "base_url": "https://router.huggingface.co/hf-inference/models",
        "api_key": dpapi_encrypt("hf_VerySecretImageToken123456"),
        "model_id": "black-forest-labs/FLUX.1-schnell",
    }
    ConfigManager.save_config(cfg)

    summary = collect_environment_summary()
    assert summary["runtime_profile"]["cloud_image_enabled"] is True
    assert summary["runtime_profile"]["cloud_image_base_url"] == "https://router.huggingface.co/hf-inference/models"
    assert "hf_VerySecretImageToken123456" not in json.dumps(summary)


def test_parse_openrouter_image_models_and_cloud_image_settings_page(isolated_config, qapp):
    from PyQt6.QtWidgets import QMainWindow
    from ui.builders.menu_builder import MenuBuilder
    from ui.components.status_bar_widget import MainStatusBar
    from ui.controllers.dialog_controller import DialogControllerMixin
    from ui.dialogs.settings_dialog import SettingsDialog, parse_openrouter_image_models
    from utils.config_manager import get_cloud_image_key_for_preset

    sample_payload = {
        "data": [
            {
                "id": "black-forest-labs/flux.2-klein-4b",
                "name": "Black Forest Labs: FLUX.2 Klein 4B",
                "architecture": {"output_modalities": ["image"]},
                "pricing": {"prompt": "0.00001", "completion": "0.00001"},
            },
            {
                "id": "google/gemini-2.5-flash-image:free",
                "name": "Google: Nano Banana (free)",
                "architecture": {"output_modalities": ["image", "text"]},
                "pricing": {"prompt": "0", "completion": "0"},
            },
            {
                "id": "meta-llama/llama-3.3-70b-instruct:free",
                "name": "Meta Llama 3.3 70B",
                "architecture": {"output_modalities": ["text"]},
                "pricing": {"prompt": "0", "completion": "0"},
            },
        ]
    }
    all_imgs = parse_openrouter_image_models(sample_payload, only_free=False)
    assert {m["model_id"] for m in all_imgs} == {
        "google/gemini-2.5-flash-image:free",
        "black-forest-labs/flux.2-klein-4b",
    }
    free_imgs = parse_openrouter_image_models(sample_payload, only_free=True)
    assert [m["model_id"] for m in free_imgs] == ["google/gemini-2.5-flash-image:free"]

    # Сохраняем ключ Gemini в Cloud LLM, чтобы проверить копирование ключа в Cloud Image
    cfg = ConfigManager.load_config()
    cfg["cloud_api"]["preset"] = "gemini"
    cfg["cloud_api"]["api_key"] = dpapi_encrypt("AIzaSyCloudImageCopyTestKey1234567890")
    cfg["cloud_api"]["api_keys_by_preset"] = {
        "gemini": cfg["cloud_api"]["api_key"],
    }
    ConfigManager.save_config(cfg)

    class _HostWin(QMainWindow, DialogControllerMixin):
        pass

    win = _HostWin()
    win.app_config = ConfigManager.load_config()
    status = MainStatusBar(win)
    win.statusBar = MagicMock(return_value=status)

    # Проверяем пункт меню шестерёнки (внутри подменю «Система»)
    from qfluentwidgets import RoundMenu
    menu = MenuBuilder.create_settings_menu(win)
    all_actions = []
    for sub in [menu] + menu.findChildren(RoundMenu):
        act_list = sub.menuActions() if hasattr(sub, "menuActions") else sub.actions()
        all_actions.extend(act.text() for act in act_list if not act.isSeparator())
    assert any("облачные модели генерации изображения" in t.lower() for t in all_actions)

    dlg = SettingsDialog(win)
    try:
        # Должно быть 6 вкладок, индекс 5 = ROUTE_CLOUD_IMAGE
        assert dlg.stacked_widget.count() == 6
        assert SettingsDialog.ROUTE_CLOUD_IMAGE == "cloud_image"

        # Переход по карточке из раздела «Система»
        dlg.card_cloud_image_models.clicked.emit()
        assert dlg.stacked_widget.currentIndex() == 5

        # Быстрый ввод HF-ключа из секции бесплатных моделей (блокируем реальную сеть для воркеров)
        hf_row = dlg._quick_image_key_rows["huggingface"]
        hf_row["edit"].setText("hf_QuickApplyToken1234567890123456")
        with patch("ui.dialogs.settings_dialog.show_toast"), \
             patch("requests.get", side_effect=OSError("no-net-in-test")):
            dlg._on_quick_free_image_key_apply("huggingface", hf_row["edit"])
        assert get_cloud_image_key_for_preset(ConfigManager.load_config()["cloud_image_api"], "huggingface") == "hf_QuickApplyToken1234567890123456"

        # Выбор бесплатной модели и копирование ключа из Cloud LLM для Gemini
        dlg._select_free_cloud_image_model({
            "model_id": "gemini-2.5-flash-image",
            "display_name": "Nano Banana (Gemini 2.5 Flash Image)",
            "preset": "gemini",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "is_free": True,
        })
        with patch("ui.dialogs.settings_dialog.show_toast"), \
             patch("requests.get", side_effect=OSError("no-net-in-test")):
            dlg._on_copy_cloud_llm_key_for_image()
        assert dlg.edit_cloud_image_api_key.text() == "AIzaSyCloudImageCopyTestKey1234567890"

        dlg.switch_cloud_image_enabled.setChecked(True)
        with patch("ui.dialogs.settings_dialog.show_toast"):
            dlg._on_cloud_image_save_clicked()

        saved = ConfigManager.load_config()
        assert saved["cloud_image_api"]["enabled"] is True
        assert saved["cloud_image_api"]["preset"] == "gemini"
        assert saved["cloud_image_api"]["model_id"] == "gemini-2.5-flash-image"
        assert get_cloud_image_key_for_preset(saved["cloud_image_api"], "gemini") == "AIzaSyCloudImageCopyTestKey1234567890"

        # Проверяем MainStatusBar в облачном режиме изображений
        assert status.refresh_forge_cloud_status(saved) is True
        assert "Cloud Art" in status.pill_forge.label.text()
    finally:
        dlg._stop_cloud_worker()
        dlg.reject()
        win.close()


def test_forge_client_cloud_429_preserves_sanitized_provider_detail(isolated_config):
    from services.forge_client import CloudImageAPIError, ForgeClient

    _reset_forge_client_singleton()
    cfg = ConfigManager.load_config()
    cfg["cloud_image_api"] = {
        "enabled": True,
        "preset": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_key": dpapi_encrypt("AQ.SecretGeminiKey1234567890123456"),
        "model_id": "nano-banana-pro-preview",
    }
    ConfigManager.save_config(cfg)

    def _fake_429(url, headers=None, json=None, timeout=None, **kwargs):
        resp = MagicMock()
        resp.status_code = 429
        resp.text = "Quota exceeded"
        resp.json.return_value = {
            "error": {
                "message": (
                    "Quota exceeded for metric: generate_content_free_tier_requests, limit: 0 "
                    "(key AQ.SecretGeminiKey1234567890123456)"
                )
            }
        }
        return resp

    client = ForgeClient()
    try:
        with patch("services.forge_client.requests.post", side_effect=_fake_429):
            with pytest.raises(CloudImageAPIError) as exc_info:
                client.text_to_image("Cute cat portrait")
        err_msg = str(exc_info.value)
        assert "429" in err_msg
        assert "limit: 0" in err_msg
        assert "AQ.SecretGeminiKey1234567890123456" not in err_msg
    finally:
        _reset_forge_client_singleton()


def test_huggingface_live_image_fetch_replaces_deprecated_hardcodes(isolated_config, qapp):
    from ui.dialogs.settings_dialog import (
        CURATED_FREE_CLOUD_IMAGE_MODELS,
        _CloudImageModelsFetchWorker,
        fetch_huggingface_live_image_models,
    )

    # В CURATED_FREE_CLOUD_IMAGE_MODELS больше нет устаревших hf-inference ID
    hf_curated_ids = {
        m.get("model_id")
        for m in CURATED_FREE_CLOUD_IMAGE_MODELS
        if m.get("preset") == "huggingface"
    }
    assert hf_curated_ids == set()

    def _fake_hf_get(url, headers=None, timeout=None, **kwargs):
        resp = MagicMock()
        if "whoami-v2" in url:
            resp.status_code = 200
            resp.json.return_value = {"name": "tester"}
            return resp
        if "inference_provider=hf-inference" in url:
            resp.status_code = 200
            resp.json.return_value = [
                {"id": "stabilityai/stable-diffusion-3-medium-diffusers", "gated": "auto"}
            ]
            return resp
        resp.status_code = 404
        return resp

    with patch("requests.get", side_effect=_fake_hf_get):
        live_entries, err = fetch_huggingface_live_image_models(api_key="hf_LiveTestToken1234567890")
        assert err is None
        assert len(live_entries) == 1
        assert live_entries[0]["model_id"] == "stabilityai/stable-diffusion-3-medium-diffusers"
        assert live_entries[0]["gated"] is True

        worker = _CloudImageModelsFetchWorker(
            base_url="https://router.huggingface.co/hf-inference/models",
            api_key="hf_LiveTestToken1234567890",
            preset="huggingface",
        )
        results = []
        worker.finished_sig.connect(lambda ok, models, msg: results.append((ok, list(models), msg)))
        worker.run()
        assert len(results) == 1
        ok, models, msg = results[0]
        assert ok is True
        assert models == ["stabilityai/stable-diffusion-3-medium-diffusers"]
        assert "black-forest-labs/FLUX.1-schnell" not in models
        assert "hf-inference" in msg


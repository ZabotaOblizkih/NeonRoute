"""
tests/unit/test_adaptive_context.py
Изолированные юнит-тесты ядра адаптивного контекста LLM (Этап 1).
Не затрагивают боевые data/ и config.json.
"""

import json
import logging
import struct
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from services.layer_budgeter import LayerBudgeter
from services.session_manager import get_mode_profile
from services.token_budget_manager import TokenBudgetManager
from services.context_window_builder import ContextWindowBuilder
from services.lm_studio import LMStudioClient


def _build_minimal_gguf(
    path: Path,
    arch: str = "llama",
    block_count: int = 32,
    context_length: int = 32768,
    head_count_kv: int = 8,
    key_length: int = 128,
    value_length: int = 128,
    vocab_size: int = 32000,
    size_label: str = "",
    sliding_window: int = 0,
    total_size_mb: int = 10,
) -> Path:
    """Создает валидный минимальный GGUF v3 файл заданного размера для тестов."""
    kv_items = [
        ("general.architecture", 8, arch),
        (f"{arch}.block_count", 4, block_count),
        (f"{arch}.context_length", 4, context_length),
        (f"{arch}.attention.head_count_kv", 4, head_count_kv),
        (f"{arch}.attention.key_length", 4, key_length),
        (f"{arch}.attention.value_length", 4, value_length),
        (f"{arch}.vocab_size", 4, vocab_size),
    ]
    if size_label:
        kv_items.append(("general.size_label", 8, size_label))
    if sliding_window > 0:
        kv_items.append((f"{arch}.attention.sliding_window", 4, sliding_window))

    buf = bytearray()
    buf.extend(b"GGUF")
    buf.extend(struct.pack("<I", 3))          # version 3
    buf.extend(struct.pack("<Q", 0))          # tensor_count = 0
    buf.extend(struct.pack("<Q", len(kv_items)))

    for k, vtype, val in kv_items:
        kb = k.encode("utf-8")
        buf.extend(struct.pack("<Q", len(kb)))
        buf.extend(kb)
        buf.extend(struct.pack("<I", vtype))
        if vtype == 8:
            vb = str(val).encode("utf-8")
            buf.extend(struct.pack("<Q", len(vb)))
            buf.extend(vb)
        elif vtype == 4:
            buf.extend(struct.pack("<I", int(val)))

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(buf)
    return path


def _patch_model_size_mb(monkeypatch, size_map: dict):
    """Подменяет model_size_mb после реального парсинга GGUF-заголовка, не создавая многогигабайтных файлов на диске."""
    orig_parse = LayerBudgeter.parse_gguf_metadata.__func__

    def _wrapped(cls, model_path):
        res = orig_parse(cls, model_path)
        name = Path(model_path).name
        if name in size_map:
            res["model_size_mb"] = float(size_map[name])
        return res

    monkeypatch.setattr(LayerBudgeter, "parse_gguf_metadata", classmethod(_wrapped))


@pytest.fixture(autouse=True)
def isolate_cache_and_config(tmp_path, monkeypatch):
    """Изолирует data/models_cache.json и ConfigManager во временную директорию."""
    fake_cache = tmp_path / "models_cache.json"
    monkeypatch.setattr("services.layer_budgeter.MODELS_CACHE_PATH", fake_cache)

    fake_cfg = {
        "kv_cache_type": "q8_0",
        "flash_attention_enabled": True,
        "model_context_overrides": {},
    }
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", classmethod(lambda cls: dict(fake_cfg)))
    return {"cache_path": fake_cache, "cfg": fake_cfg}


def test_silent_dry_run_identical_math_no_logs(tmp_path, monkeypatch, caplog):
    """calculate_layer_offload(..., silent=True) дает ту же математику без записи в лог."""
    model = _build_minimal_gguf(tmp_path / "test-8b.gguf", block_count=32, size_label="8B")
    _patch_model_size_mb(monkeypatch, {"test-8b.gguf": 4600})
    with patch.object(LayerBudgeter, "detect_gpu_topology", return_value=(True, 150)):
        ngl_v, run_v, _, audit_v = LayerBudgeter.calculate_layer_offload(
            model, target_context=14336, total_vram_mb=8192, available_ram_mb=16384.0,
            cache_type="q8_0", is_arbiter_managed=True, current_used_vram_mb=0.0, silent=False,
        )
        with caplog.at_level(logging.INFO, logger="NeonRoute.LayerBudgeter"):
            caplog.clear()
            ngl_s, run_s, _, audit_s = LayerBudgeter.calculate_layer_offload(
                model, target_context=14336, total_vram_mb=8192, available_ram_mb=16384.0,
                cache_type="q8_0", is_arbiter_managed=True, current_used_vram_mb=0.0, silent=True,
            )
    assert ngl_s == ngl_v
    assert run_s == run_v
    audit_v_math = {k: v for k, v in audit_v.items() if k != "host_mem_diag"}
    audit_s_math = {k: v for k, v in audit_s.items() if k != "host_mem_diag"}
    assert audit_s_math == audit_v_math
    lb_records = [r for r in caplog.records if r.name == "NeonRoute.LayerBudgeter"]
    assert len(lb_records) == 0


def test_tier_cap_limits_by_params_billions(tmp_path, monkeypatch):
    """9B модель не получает > 20480 даже на 24 ГБ VRAM; 14B получает до 28672."""
    m_9b = _build_minimal_gguf(
        tmp_path / "gemma-2-9b-it.gguf", block_count=42, context_length=32768,
        size_label="9B",
    )
    m_14b = _build_minimal_gguf(
        tmp_path / "qwen2.5-14b-instruct.gguf", block_count=48, context_length=32768,
        size_label="14B",
    )
    _patch_model_size_mb(monkeypatch, {"gemma-2-9b-it.gguf": 5400, "qwen2.5-14b-instruct.gguf": 8500})

    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: 24576)
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (True, 150)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: 32768.0))

    res_9b = LayerBudgeter.resolve_model_adaptive_context(m_9b, cache_type="q8_0")
    res_14b = LayerBudgeter.resolve_model_adaptive_context(m_14b, cache_type="q8_0")

    assert res_9b["params_billions"] == 9.0
    assert res_9b["recommended_ctx"] == 20480

    assert res_14b["params_billions"] == 14.0
    assert res_14b["recommended_ctx"] == 28672


def test_recommended_ctx_ram_tolerance_swa_and_asymmetric_kv(tmp_path, monkeypatch):
    """Подбор recommended_ctx с допуском <= 2 слоев в RAM, учетом SWA и q8_0_q4_0."""
    # Модель 12B (~7.0 ГБ) на 8 ГБ VRAM с SWA: с f16 KV не влезет, с q8_0_q4_0 + SWA подберет оптимальный ctx
    m_gemma = _build_minimal_gguf(
        tmp_path / "gemma-4-12b-it.gguf",
        arch="gemma4",
        block_count=40,
        context_length=32768,
        head_count_kv=4,
        key_length=256,
        value_length=256,
        vocab_size=262144,
        size_label="12B",
        sliding_window=1024,
    )
    _patch_model_size_mb(monkeypatch, {"gemma-4-12b-it.gguf": 6200})

    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: 8192)
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (True, 150)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: 16384.0))

    res_asym = LayerBudgeter.resolve_model_adaptive_context(m_gemma, cache_type="q8_0_q4_0")
    rec_ctx = res_asym["recommended_ctx"]
    assert 4096 <= rec_ctx <= 28672
    assert rec_ctx % 512 == 0

    ngl, can_run, _, _ = LayerBudgeter.calculate_layer_offload(
        m_gemma,
        target_context=rec_ctx,
        total_vram_mb=8192,
        available_ram_mb=16384.0,
        cache_type="q8_0_q4_0",
        is_arbiter_managed=True,
        current_used_vram_mb=0.0,
        silent=True,
    )
    assert can_run is True
    eff_ngl = 40 if ngl >= 40 else ngl
    assert (40 - eff_ngl) <= 2


def test_models_cache_hit_and_invalidation_on_hw_change(tmp_path, monkeypatch, isolate_cache_and_config):
    """Кэширование в models_cache.json и автоматический пересчет при смене VRAM или kv_cache_type."""
    m = _build_minimal_gguf(
        tmp_path / "qwen-8b.gguf", block_count=32, context_length=32768, size_label="8B"
    )
    _patch_model_size_mb(monkeypatch, {"qwen-8b.gguf": 4600})

    vram_state = {"vram": 8192}
    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: vram_state["vram"])
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (True, 150)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: 16384.0))

    first = LayerBudgeter.resolve_model_adaptive_context(m, cache_type="q8_0")
    assert first["cached"] is False
    assert isolate_cache_and_config["cache_path"].exists()

    second = LayerBudgeter.resolve_model_adaptive_context(m, cache_type="q8_0")
    assert second["cached"] is True
    assert second["recommended_ctx"] == first["recommended_ctx"]

    # Смена kv_cache_type -> инвалидация
    third = LayerBudgeter.resolve_model_adaptive_context(m, cache_type="f16")
    assert third["cached"] is False

    # Смена VRAM -> инвалидация
    vram_state["vram"] = 16384
    fourth = LayerBudgeter.resolve_model_adaptive_context(m, cache_type="f16")
    assert fourth["cached"] is False
    assert fourth["hardware_fingerprint"]["vram_total_mb"] == 16384


def test_manual_override_priority_and_native_cap(tmp_path, monkeypatch, isolate_cache_and_config):
    """Приоритет ручного оверрайда model_context_overrides над авторасчетом и ограничение native_ctx."""
    m = _build_minimal_gguf(
        tmp_path / "llama-8b.gguf", block_count=32, context_length=16384, size_label="8B"
    )
    _patch_model_size_mb(monkeypatch, {"llama-8b.gguf": 4500})
    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: 8192)
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (True, 150)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: 16384.0))

    isolate_cache_and_config["cfg"]["model_context_overrides"] = {"llama-8b.gguf": 10240}
    assert LayerBudgeter.get_effective_model_context(m) == 10240

    # Ограничение сверху по native_ctx (16384)
    isolate_cache_and_config["cfg"]["model_context_overrides"] = {"llama-8b.gguf": 24576}
    assert LayerBudgeter.get_effective_model_context(m) == 16384


def test_logical_context_scaling_and_no_server_restart(tmp_path, monkeypatch, isolate_cache_and_config):
    """
    Логическое сжатие active_ctx и history_tokens (когда модель 20480, а Инженер просит 28672)
    и отсутствие перезапуска llama-server при переключении режимов в рамках выделенного буфера.
    """
    m = _build_minimal_gguf(
        tmp_path / "qwen3-9b.gguf", block_count=36, context_length=32768, size_label="9B"
    )
    _patch_model_size_mb(monkeypatch, {"qwen3-9b.gguf": 4800})
    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: 24576)
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (True, 150)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: 32768.0))

    isolate_cache_and_config["cfg"]["engineer_model_name"] = str(m)
    isolate_cache_and_config["cfg"]["assistant_model_name"] = str(m)

    # 1. В режиме Engineer (mode_target=28672, model_effective=20480) -> active_ctx=20480, history_tokens масштабирован
    eng_profile = get_mode_profile("engineer", model_name=str(m))
    assert eng_profile["model_effective_context"] == 20480
    assert eng_profile["context_length"] == 20480
    assert eng_profile["history_tokens"] < 22000
    assert eng_profile["history_tokens"] <= 20480 - 2560

    # Без явного context_length_assistant действует model_default (20480),
    # а не встроенный fallback 14336.
    asst_profile = get_mode_profile("assistant", model_name=str(m))
    assert asst_profile["context_length"] == 20480
    assert asst_profile["history_tokens"] == 11000

    # TokenBudgetManager учитывает сжатый active_ctx
    assert TokenBudgetManager.get_target_context_window("engineer", model_name=str(m)) == 20480

    # ContextWindowBuilder использует сжатый history_tokens
    long_history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "word " * 150}
        for i in range(60)
    ]
    built = ContextWindowBuilder.get_lm_studio_messages(
        history=long_history,
        is_engineer=True,
        is_roleplay=False,
        model=str(m),
    )
    total_tok = TokenBudgetManager.estimate_messages_tokens(built)
    assert total_tok < 20480

    # 2. LMStudioClient не перезапускает сервер, если _current_loaded_ctx (20480) >= target_ctx (14336)
    mock_pm = MagicMock()
    mock_pm.has_headless_server.return_value = True
    client = LMStudioClient()
    client.process_manager = mock_pm
    client._is_model_unloaded = False
    client._last_loaded_model_id = str(m)
    client._current_loaded_ctx = 20480
    client._current_loaded_gpu = "1.0"
    monkeypatch.setattr(client, "check_health", lambda: (True, "OK"))
    monkeypatch.setattr(client, "is_model_loaded", lambda name: True)

    ok = client.ensure_model_loaded(preferred_model=str(m), context_length=14336)
    assert ok is True
    mock_pm.start_llama_server_sync.assert_not_called()


def test_adaptive_ctx_diagnostic_logging(tmp_path, monkeypatch, isolate_cache_and_config, caplog):
    """Проверка структурированного логирования [AdaptiveCtx] без спама при чтении из кэша."""
    m = _build_minimal_gguf(
        tmp_path / "diag-9b.gguf", block_count=36, context_length=32768, size_label="9B"
    )
    _patch_model_size_mb(monkeypatch, {"diag-9b.gguf": 4800})
    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: 24576)
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (True, 150)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: 32768.0))

    with caplog.at_level(logging.INFO, logger="NeonRoute.LayerBudgeter"):
        caplog.clear()
        LayerBudgeter.resolve_model_adaptive_context(m, cache_type="q8_0")
        assert any("[AdaptiveCtx] diag-9b.gguf:" in r.message and "recommended=20480" in r.message for r in caplog.records)

        # Повторный вызов из кэша не спамит [AdaptiveCtx]
        caplog.clear()
        LayerBudgeter.resolve_model_adaptive_context(m, cache_type="q8_0")
        assert not any("[AdaptiveCtx]" in r.message for r in caplog.records)

        # Лог ручного оверрайда
        isolate_cache_and_config["cfg"]["model_context_overrides"] = {"diag-9b.gguf": 12288}
        caplog.clear()
        LayerBudgeter.get_effective_model_context(m)
        assert any("source=manual_override" in r.message and "active_ctx=12288" in r.message for r in caplog.records)

    # Лог сжатия режима в ContextWindowBuilder
    isolate_cache_and_config["cfg"]["model_context_overrides"] = {}
    with caplog.at_level(logging.INFO, logger="NeonRoute.ContextWindowBuilder"):
        caplog.clear()
        ContextWindowBuilder.get_lm_studio_messages(
            history=[{"role": "user", "content": "hello"}],
            is_engineer=True,
            is_roleplay=False,
            model=str(m),
        )
        assert any("[AdaptiveCtx] Mode 'engineer' clamped by model budget: 28672 -> 20480" in r.message for r in caplog.records)


def test_model_sampling_dialog_context_slider_global_and_session(tmp_path, monkeypatch, isolate_cache_and_config):
    """Проверка ползунка контекста и живого прогноза в ModelSamplingDialog для глобального и сессионного режимов."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from ui.dialogs.model_sampling_dialog import ModelSamplingDialog

    app = QApplication.instance() or QApplication([])

    m = _build_minimal_gguf(
        tmp_path / "ui-test-8b.gguf", block_count=32, context_length=32768, size_label="8B"
    )
    _patch_model_size_mb(monkeypatch, {"ui-test-8b.gguf": 4600})
    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: 8192)
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (True, 150)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: 16384.0))

    # 1. Глобальный режим (is_global_defaults=True)
    dlg_global = ModelSamplingDialog(
        current_params={"temperature": 0.7, "min_p": 0.05, "repeat_penalty": 1.05, "max_tokens": 1024},
        mode="assistant",
        is_global_defaults=True,
        model_name=str(m),
    )
    assert dlg_global.is_context_auto is True
    assert dlg_global.get_context_override() is None
    assert "GPU:" in dlg_global.lbl_ctx_forecast.text()

    # Движение ползунка с шагом 512 (округление 10000 -> 10240)
    dlg_global._on_ctx_slider_changed(10000)
    assert dlg_global.is_context_auto is False
    assert dlg_global.spin_ctx.value() == 10240
    assert dlg_global.get_context_override() == 10240
    assert dlg_global.context_changed is True
    assert "Ручной" in dlg_global.lbl_ctx_forecast.text()

    # Кнопка "Авто" возвращает recommended_ctx
    dlg_global._on_ctx_auto_clicked()
    assert dlg_global.is_context_auto is True
    assert dlg_global.get_context_override() is None
    assert "Авто" in dlg_global.lbl_ctx_forecast.text()
    dlg_global.close()

    # 2. Сессионный режим (is_global_defaults=False): сохраняет context_length в sampling_params только при ручном выборе
    dlg_sess = ModelSamplingDialog(
        current_params={"temperature": 1.1, "min_p": 0.05, "repeat_penalty": 1.02, "max_tokens": 2048, "context_length": 12288},
        mode="roleplay",
        is_global_defaults=False,
        model_name=str(m),
    )
    assert dlg_sess.is_context_auto is False
    assert dlg_sess.spin_ctx.value() == 12288
    assert dlg_sess.get_sampling_params().get("context_length") == 12288

    dlg_sess._on_ctx_auto_clicked()
    assert "context_length" not in dlg_sess.get_sampling_params()
    assert dlg_sess.context_changed is True
    dlg_sess.close()


def test_sampling_override_priority_cascade(isolate_cache_and_config, monkeypatch):
    """Проверяет цепочку приоритетов: session(custom) > model_sampling_overrides > default_sampling > MODE_PROFILES."""
    from utils.config_manager import ConfigManager
    from services.session_manager import get_effective_sampling_params

    fake_cfg = isolate_cache_and_config["cfg"]
    monkeypatch.setattr(
        ConfigManager,
        "save_config",
        classmethod(lambda cls, data: fake_cfg.clear() or fake_cfg.update(data)),
    )

    # 1. Базовый MODE_PROFILES + default_sampling
    ConfigManager.update_setting("default_sampling_assistant", {"temperature": 0.65, "max_tokens": 1024})
    p1 = get_effective_sampling_params("assistant", model_name="my-model.gguf")
    assert p1["temperature"] == 0.65

    # 2. model_sampling_overrides перекрывает default_sampling
    ConfigManager.set_model_sampling_override("assistant", "C:\\models\\my-model.gguf", {"temperature": 0.45})
    p2 = get_effective_sampling_params("assistant", model_name="my-model.gguf")
    assert p2["temperature"] == 0.45

    # 3. Сессия с is_custom_sampling=False НЕ перекрывает model_sampling_overrides
    p3 = get_effective_sampling_params(
        "assistant",
        model_name="my-model.gguf",
        session={"is_custom_sampling": False, "sampling_params": {"temperature": 1.30}},
    )
    assert p3["temperature"] == 0.45

    # 4. Сессия с is_custom_sampling=True перекрывает model_sampling_overrides
    p4 = get_effective_sampling_params(
        "assistant",
        model_name="my-model.gguf",
        session={"is_custom_sampling": True, "sampling_params": {"temperature": 1.30}},
    )
    assert p4["temperature"] == 1.30

    # 5. request_overrides перекрывает всё
    p5 = get_effective_sampling_params(
        "assistant",
        model_name="my-model.gguf",
        session={"is_custom_sampling": True, "sampling_params": {"temperature": 1.30}},
        request_overrides={"temperature": 0.40},
    )
    assert p5["temperature"] == 0.40

    # 6. Сброс удаляет model_sampling_overrides и возвращает к default_sampling
    ConfigManager.remove_model_sampling_override("assistant", "my-model.gguf")
    p6 = get_effective_sampling_params("assistant", model_name="my-model.gguf")
    assert p6["temperature"] == 0.65


def test_post_forge_resident_vram_keeps_zero_cpu_layers(tmp_path, monkeypatch):
    """Калибровка учитывает резидентный CUDA-контекст Forge (~550 МБ) и не допускает уезда слоев на CPU."""
    m = _build_minimal_gguf(
        tmp_path / "gemma-4-12b-it-uncensored-Q4_K_S.gguf",
        arch="gemma4",
        block_count=48,
        context_length=32768,
        head_count_kv=4,
        key_length=256,
        value_length=256,
        vocab_size=262144,
        size_label="12B",
        sliding_window=1024,
    )
    _patch_model_size_mb(monkeypatch, {"gemma-4-12b-it-uncensored-Q4_K_S.gguf": 6698.65})
    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: 8151)
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (True, 150)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: 4854.0))
    # Имитируем уже запущенный llama-server, занимающий 6800 МБ VRAM
    monkeypatch.setattr(LayerBudgeter, "get_current_used_vram_mb", classmethod(lambda cls: 6800.0))

    res = LayerBudgeter.resolve_model_adaptive_context(m, cache_type="q8_0_q4_0")
    rec_ctx = res["recommended_ctx"]

    # Проверяем реальный запуск ПОСЛЕ Forge (used_vram = 526.5 MB)
    ngl, can_run, _, audit = LayerBudgeter.calculate_layer_offload(
        m,
        target_context=rec_ctx,
        total_vram_mb=8151,
        available_ram_mb=4854.0,
        cache_type="q8_0_q4_0",
        is_arbiter_managed=True,
        current_used_vram_mb=526.5,
        silent=True,
    )
    assert can_run is True
    assert ngl == 99  # Все 48/48 слоев на GPU, 0 на CPU!


def test_eval_margin_protects_27b_peak_vram(tmp_path, monkeypatch):
    """Для 27B модели (64 слоя) eval_margin_mb=250 снижает recommended_ctx ниже 28672, оставляя запас под пик eval."""
    m = _build_minimal_gguf(
        tmp_path / "Ternary-Bonsai-2.5-27B-Uncensored-PTQ1_0.gguf",
        arch="qwen35",
        block_count=64,
        context_length=32768,
        head_count_kv=8,
        key_length=128,
        value_length=128,
        vocab_size=248320,
        size_label="27B",
    )
    orig_parse = LayerBudgeter.parse_gguf_metadata.__func__

    def _wrapped_parse(cls, model_path):
        res = orig_parse(cls, model_path)
        if Path(model_path).name == "Ternary-Bonsai-2.5-27B-Uncensored-PTQ1_0.gguf":
            res["model_size_mb"] = 5716.17
            res["base_overhead_mb"] = 530.49
            res["blocks_weight_mb"] = 5175.04
            res["full_attention_interval"] = 4
        return res

    monkeypatch.setattr(LayerBudgeter, "parse_gguf_metadata", classmethod(_wrapped_parse))
    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: 8151)
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (True, 150)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: 5171.0))

    assert LayerBudgeter._get_eval_margin_mb(27.0) == 450
    res = LayerBudgeter.resolve_model_adaptive_context(m, cache_type="q8_0")
    rec_ctx = res["recommended_ctx"]
    assert 20480 <= rec_ctx <= 24576


@pytest.mark.parametrize(
    "pc_name,vendor,vram_mb,ram_mb,kv_type",
    [
        ("RTX_2GB_16RAM", "nvidia", 2048, 16384.0, "q8_0"),
        ("RTX_4GB_16RAM", "nvidia", 4096, 16384.0, "q8_0"),
        ("RTX_8GB_16RAM", "nvidia", 8192, 16384.0, "q8_0"),
        ("AMD_2GB_16RAM", "amd", 2048, 16384.0, "f16"),
        ("AMD_4GB_16RAM", "amd", 4096, 16384.0, "f16"),
        ("AMD_8GB_16RAM", "amd", 8192, 16384.0, "f16"),
    ],
)
def test_adaptive_context_matrix_six_pcs_three_models(tmp_path, monkeypatch, pc_name, vendor, vram_mb, ram_mb, kv_type):
    """
    Реальный расчёт адаптивного контекста на 3 моделях (3B, 8B, 12B SWA)
    для 6 конфигураций ПК (RTX 2/4/8 ГБ + 16 ГБ RAM и AMD 2/4/8 ГБ + 16 ГБ RAM).
    """
    models_spec = [
        {
            "filename": "qwen2.5-3b-instruct-q4_k_m.gguf",
            "arch": "qwen2",
            "block_count": 36,
            "context_length": 32768,
            "head_count_kv": 2,
            "key_length": 128,
            "value_length": 128,
            "vocab_size": 151936,
            "size_label": "3B",
            "sliding_window": 0,
            "size_mb": 2010.0,
            "tier_cap": 12288,
        },
        {
            "filename": "llama-3.1-8b-instruct-q4_k_m.gguf",
            "arch": "llama",
            "block_count": 32,
            "context_length": 131072,
            "head_count_kv": 8,
            "key_length": 128,
            "value_length": 128,
            "vocab_size": 128256,
            "size_label": "8B",
            "sliding_window": 0,
            "size_mb": 4690.0,
            "tier_cap": 20480,
        },
        {
            "filename": "gemma-4-12b-it-q4_k_s.gguf",
            "arch": "gemma4",
            "block_count": 48,
            "context_length": 32768,
            "head_count_kv": 4,
            "key_length": 256,
            "value_length": 256,
            "vocab_size": 262144,
            "size_label": "12B",
            "sliding_window": 1024,
            "size_mb": 6698.65,
            "tier_cap": 28672,
        },
    ]

    size_map = {spec["filename"]: spec["size_mb"] for spec in models_spec}
    built_paths = {
        spec["filename"]: _build_minimal_gguf(
            tmp_path / pc_name / spec["filename"],
            arch=spec["arch"],
            block_count=spec["block_count"],
            context_length=spec["context_length"],
            head_count_kv=spec["head_count_kv"],
            key_length=spec["key_length"],
            value_length=spec["value_length"],
            vocab_size=spec["vocab_size"],
            size_label=spec["size_label"],
            sliding_window=spec["sliding_window"],
        )
        for spec in models_spec
    }
    _patch_model_size_mb(monkeypatch, size_map)

    monkeypatch.setattr("utils.system_monitor.SystemMonitor.get_total_vram_mb", lambda self: vram_mb)
    monkeypatch.setattr(LayerBudgeter, "detect_gpu_topology", classmethod(lambda cls, silent=False: (False, 700)))
    monkeypatch.setattr(LayerBudgeter, "get_available_host_memory_mb", classmethod(lambda cls: ram_mb))
    monkeypatch.setattr("psutil.virtual_memory", lambda: MagicMock(total=int(ram_mb * 1024 * 1024), available=int(ram_mb * 1024 * 1024)))

    results = {}
    for spec in models_spec:
        fname = spec["filename"]
        res = LayerBudgeter.resolve_model_adaptive_context(built_paths[fname], cache_type=kv_type, force_recalc=True)
        rec_ctx = res["recommended_ctx"]

        # Базовые инварианты для любой конфигурации
        assert 4096 <= rec_ctx <= spec["tier_cap"]
        assert rec_ctx % 512 == 0
        assert res["hardware_fingerprint"]["vram_total_mb"] == vram_mb
        assert res["hardware_fingerprint"]["kv_cache_type"] == kv_type

        ngl, can_run, _, audit = LayerBudgeter.calculate_layer_offload(
            built_paths[fname],
            target_context=rec_ctx,
            total_vram_mb=vram_mb,
            available_ram_mb=ram_mb,
            cache_type=kv_type,
            is_arbiter_managed=True,
            current_used_vram_mb=float(LayerBudgeter.FORGE_RESIDENT_CUDA_MB),
            fragmentation_margin_mb=LayerBudgeter._get_eval_margin_mb(res["params_billions"]),
            silent=True,
        )
        assert can_run is True
        results[fname] = (rec_ctx, ngl, audit)

    # Проверяем физическую адекватность для конкретного ПК:
    # На 8 ГБ RTX (q8_0) 3B полностью влезает в GPU с максимальным tier_cap=12288
    if vendor == "nvidia" and vram_mb == 8192:
        ctx_3b, ngl_3b, _ = results["qwen2.5-3b-instruct-q4_k_m.gguf"]
        assert ctx_3b == 12288
        assert ngl_3b == 99

    # На 2 ГБ VRAM (и RTX, и AMD) тяжёлая 12B модель частично уходит в RAM при достаточных 16 ГБ RAM
    if vram_mb == 2048:
        _, ngl_12b, audit_12b = results["gemma-4-12b-it-q4_k_s.gguf"]
        assert ngl_12b < 48
        assert audit_12b["cpu_weights_mb"] > 0

    # На 8 ГБ AMD (f16 KV тяжелее вдвое) 8B модель получает меньший или равный контекст по сравнению с q8_0
    if vendor == "amd" and vram_mb == 8192:
        ctx_8b_amd, _, _ = results["llama-3.1-8b-instruct-q4_k_m.gguf"]
        ctx_8b_rtx = LayerBudgeter.resolve_model_adaptive_context(
            built_paths["llama-3.1-8b-instruct-q4_k_m.gguf"], cache_type="q8_0", force_recalc=True
        )["recommended_ctx"]
        assert ctx_8b_amd <= ctx_8b_rtx

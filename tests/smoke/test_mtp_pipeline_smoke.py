"""
tests/smoke/test_mtp_pipeline_smoke.py
======================================
Изолированный сквозной смок-тест подсистемы Multi-Token Prediction (MTP):
- Парсинг GGUF с nextn-тензорами и изоляция их от трансформерных блоков
- Учёт MTP в LayerBudgeter (VRAM, KV-кэш, логиты, fingerprint адаптивного контекста)
- Зондирование CLI-флагов llama-server в ServerConfigResolver
- Сборка команды запуска, предупреждение для гибридных моделей и инвалидация KV-слотов в ProcessManager
- Детекция ошибок MTP, приоритетный fallback без урезания NGL и телеметрия timings в LMStudioClient
"""

import json
import struct
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from services.layer_budgeter import LayerBudgeter
from services.process_manager import ProcessManager
from services.server_config import ServerConfigResolver, _MTP_SUPPORT_CACHE
from utils.config_manager import ConfigManager


def _pack_gguf_str(s: str) -> bytes:
    encoded = s.encode("utf-8")
    return struct.pack("<Q", len(encoded)) + encoded


def _build_mtp_gguf(kv_items: list, tensors: list, data_size: int) -> bytes:
    """Генерирует минимальный валидный GGUF v3 с таблицей tensor_info."""
    buf = bytearray()
    buf += b"GGUF"
    buf += struct.pack("<I", 3)
    buf += struct.pack("<Q", len(tensors))
    buf += struct.pack("<Q", len(kv_items))
    for key, vtype, val in kv_items:
        buf += _pack_gguf_str(key)
        buf += struct.pack("<I", vtype)
        if vtype == 4:
            buf += struct.pack("<I", int(val))
        elif vtype == 8:
            buf += _pack_gguf_str(str(val))
    for t_name, t_type, t_offset in tensors:
        buf += _pack_gguf_str(t_name)
        buf += struct.pack("<I", 1)
        buf += struct.pack("<Q", 64)
        buf += struct.pack("<I", t_type)
        buf += struct.pack("<Q", t_offset)
    pad = (32 - (len(buf) % 32)) % 32
    buf += b"\x00" * pad
    buf += b"\x00" * data_size
    return bytes(buf)


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Полная изоляция конфигов, кэшей, логов и KV-слотов от рабочего окружения."""
    cfg_path = tmp_path / "config.json"
    cache_path = tmp_path / "models_cache.json"
    logs_dir = tmp_path / "logs"
    slots_dir = tmp_path / "kv_slots"
    logs_dir.mkdir(parents=True, exist_ok=True)
    slots_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(ConfigManager, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr("services.layer_budgeter.MODELS_CACHE_PATH", cache_path)
    monkeypatch.setattr("services.process_manager.LOGS_DIR", logs_dir)
    monkeypatch.setattr("services.process_manager.KV_SLOTS_DIR", slots_dir)
    monkeypatch.setattr("services.process_manager._GLOBAL_PROCESS_MANAGER", None)
    return tmp_path


class TestMTPPipelineSmoke:
    """Сквозная проверка поддержки MTP с изоляцией от реальных процессов и сети."""

    def test_gguf_mtp_parsing_budget_and_fingerprint(self, isolated_env, caplog):
        mb = 1024 * 1024
        model_file = isolated_env / "qwen35_mtp.gguf"
        model_file.write_bytes(_build_mtp_gguf(
            kv_items=[
                ("general.architecture", 8, "qwen35"),
                ("qwen35.block_count", 4, 32),
                ("qwen35.nextn_predict_layers", 4, 1),
                ("qwen35.full_attention_interval", 4, 4),
                ("qwen35.attention.head_count_kv", 4, 4),
                ("qwen35.attention.key_length", 4, 128),
                ("qwen35.attention.value_length", 4, 128),
                ("qwen35.vocab_size", 4, 152064),
            ],
            tensors=[
                ("token_embd.weight", 0, 0),
                ("blk.0.attn_q.weight", 0, 10 * mb),
                ("blk.0.nextn.eh_proj", 0, 50 * mb),
                ("nextn.shared_head_head", 0, 54 * mb),
            ],
            data_size=60 * mb,
        ))

        with caplog.at_level("INFO", logger="NeonRoute.LayerBudgeter"):
            meta = LayerBudgeter.parse_gguf_metadata(model_file)

        assert meta["has_mtp"] is True
        assert meta["nextn_predict_layers"] == 1
        assert meta["base_overhead_mb"] == 10.0
        assert meta["blocks_weight_mb"] == 40.0
        assert meta["mtp_weight_mb"] == 10.0
        assert "[MTP] Обнаружена MTP-модель" in caplog.text

        kv_off = LayerBudgeter.estimate_kv_cache_mb(8192, cache_type="q8_0", gguf_meta=meta, mtp_enabled=False)
        kv_on = LayerBudgeter.estimate_kv_cache_mb(8192, cache_type="q8_0", gguf_meta=meta, mtp_enabled=True)
        assert kv_on > kv_off

        with patch.object(LayerBudgeter, "detect_gpu_topology", return_value=(True, 150)):
            _, _, _, audit_off = LayerBudgeter.calculate_layer_offload(
                model_path=model_file, target_context=8192, total_vram_mb=8192,
                is_arbiter_managed=True, current_used_vram_mb=200.0,
                available_ram_mb=16384.0, mtp_enabled=False,
            )
            _, _, _, audit_on = LayerBudgeter.calculate_layer_offload(
                model_path=model_file, target_context=8192, total_vram_mb=8192,
                is_arbiter_managed=True, current_used_vram_mb=200.0,
                available_ram_mb=16384.0, mtp_enabled=True, mtp_draft_max=3,
            )

        assert audit_off["mtp_active"] is False
        assert audit_on["mtp_active"] is True
        assert audit_on["base_overhead_mb"] == audit_off["base_overhead_mb"] + 10.0
        assert audit_on["logits_buffer_mb"] > audit_off["logits_buffer_mb"]

        # Изменение mtp_enabled меняет hardware fingerprint (инвалидация adaptive_ctx_hw)
        ConfigManager.update_setting("mtp_enabled", True)
        fp_on, _ = LayerBudgeter._get_hardware_fingerprint()
        ConfigManager.update_setting("mtp_enabled", False)
        fp_off, _ = LayerBudgeter._get_hardware_fingerprint()
        assert fp_on != fp_off
        assert fp_on["mtp_enabled"] is True and fp_off["mtp_enabled"] is False

    def test_server_config_mtp_probe_and_clamping(self, isolated_env, monkeypatch, caplog):
        fake_exe = isolated_env / "llama-server.exe"
        fake_exe.write_text("exe")
        norm_key = str(fake_exe.resolve()).lower()

        _MTP_SUPPORT_CACHE.pop(norm_key, None)
        monkeypatch.setattr(
            ServerConfigResolver, "_probe_server_help",
            staticmethod(lambda exe, cuda=None: (norm_key, "--spec-type TYPE\n  draft-mtp\n--spec-draft-n-max N")),
        )
        assert ServerConfigResolver.resolve_mtp_args(fake_exe, draft_max=0) == [
            "--spec-type", "draft-mtp", "--spec-draft-n-max", "3"
        ]
        assert ServerConfigResolver.resolve_mtp_args(fake_exe, draft_max=-5) == [
            "--spec-type", "draft-mtp", "--spec-draft-n-max", "1"
        ]
        assert ServerConfigResolver.resolve_mtp_args(fake_exe, draft_max=99) == [
            "--spec-type", "draft-mtp", "--spec-draft-n-max", "8"
        ]

        _MTP_SUPPORT_CACHE.pop(norm_key, None)
        monkeypatch.setattr(
            ServerConfigResolver, "_probe_server_help",
            staticmethod(lambda exe, cuda=None: (norm_key, "--port PORT\n--host HOST")),
        )
        with caplog.at_level("WARNING", logger="NeonRoute.ServerConfig"):
            assert ServerConfigResolver.resolve_mtp_args(fake_exe, draft_max=3) == []
        assert "[MTP]" in caplog.text

    def test_process_manager_cmd_hybrid_warning_and_slot_invalidation(self, isolated_env, monkeypatch, caplog):
        model_file = isolated_env / "qwen35_hybrid_mtp.gguf"
        model_file.write_bytes(b"GGUF" + b"\x00" * 64)
        fake_exe = isolated_env / "llama-server.exe"
        fake_exe.write_text("exe")

        ConfigManager.save_config({
            "kv_cache_type": "q4_0",
            "flash_attention_enabled": True,
            "mtp_enabled": True,
            "mtp_draft_max": 3,
        })

        monkeypatch.setattr(ServerConfigResolver, "resolve_model_path", staticmethod(lambda _: model_file))
        monkeypatch.setattr(ServerConfigResolver, "resolve_server_profile_for_model", staticmethod(lambda _: "standard"))
        monkeypatch.setattr(ServerConfigResolver, "resolve_server_exe", staticmethod(lambda **kw: fake_exe))
        monkeypatch.setattr(ServerConfigResolver, "resolve_cuda_dir", staticmethod(lambda _: None))
        monkeypatch.setattr(ServerConfigResolver, "resolve_mmproj_for_model", staticmethod(lambda _: None))
        monkeypatch.setattr(ServerConfigResolver, "resolve_mmap_disable_args", staticmethod(lambda *a, **kw: ["--load-mode", "none"]))
        monkeypatch.setattr(ServerConfigResolver, "resolve_mtp_args", staticmethod(lambda *a, **kw: ["--spec-type", "draft-mtp", "--spec-draft-n-max", "3"]))

        hybrid_meta = {
            "total_layers": 32,
            "model_size_mb": 4000.0,
            "has_mtp": True,
            "nextn_predict_layers": 1,
            "mtp_weight_mb": 120.0,
            "full_attention_interval": 4,
        }
        monkeypatch.setattr(LayerBudgeter, "parse_gguf_metadata", classmethod(lambda cls, p: dict(hybrid_meta)))
        monkeypatch.setattr(
            LayerBudgeter, "calculate_layer_offload",
            classmethod(lambda cls, *a, **kw: (99, True, "OK", {"total_layers": 32})),
        )

        captured_cmds = []
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_proc.stdout = iter([])
        mock_proc.pid = 12345

        def fake_popen(cmd, **kw):
            captured_cmds.append(list(cmd))
            return mock_proc

        pm = ProcessManager()
        monkeypatch.setattr(pm, "inspect_port_occupant", lambda port: (False, None, None))
        monkeypatch.setattr(pm, "_wait_for_server_ready", lambda **kw: True)
        monkeypatch.setattr(pm, "_kill_llama_server_instance", lambda: None)
        monkeypatch.setattr("services.process_manager.subprocess.Popen", fake_popen)

        with caplog.at_level("INFO", logger="NeonRoute.ProcessManager"):
            ok = pm.start_llama_server_sync(model_identifier=str(model_file), context_length=8192)

        assert ok is True
        assert len(captured_cmds) == 1
        assert "--spec-type" in captured_cmds[0]
        assert "draft-mtp" in captured_cmds[0]
        assert "--spec-draft-n-max" in captured_cmds[0]
        assert "MTP=on(n=3)" in caplog.text
        assert "Гибридная архитектура" in caplog.text

        # Проверка инвалидации KV-слота при изменении mtp_enabled
        slots_dir = isolated_env / "kv_slots"
        slot_bin = slots_dir / "evicted_slot_0_test.bin"
        slot_bin.write_bytes(b"slotdata")
        meta_file = slots_dir / "slot_metadata.json"
        meta_file.write_text(json.dumps({
            "filename": slot_bin.name,
            "model_path": str(model_file.resolve()),
            "model_mtime": model_file.stat().st_mtime,
            "context_length": 8192,
            "gpu_layers": 32,
            "kv_cache_type_k": "q4_0",
            "kv_cache_type_v": "q4_0",
            "flash_attn": "on",
            "mtp_enabled": True,
            "mtp_draft_max": 3,
        }), encoding="utf-8")

        restored = pm._restore_kv_slot_after_start({
            "model_path": str(model_file.resolve()),
            "model_mtime": model_file.stat().st_mtime,
            "context_length": 8192,
            "gpu_layers": 32,
            "kv_cache_type_k": "q4_0",
            "kv_cache_type_v": "q4_0",
            "flash_attn": "on",
            "mtp_enabled": False,
            "mtp_draft_max": 0,
        })
        assert restored is False
        assert not meta_file.exists()

    def test_startup_error_detection_fallback_and_telemetry(self, isolated_env, monkeypatch, caplog):
        from services.lm_studio import LMStudioClient

        # 1. Детекция ошибки MTP в логе llama_server.log
        fake_log = isolated_env / "logs" / "llama_server.log"
        fake_log.write_text(
            "error: invalid argument: --spec-type draft-mtp is not supported for this model\n",
            encoding="utf-8",
        )
        pm = ProcessManager()
        msg, is_oom = pm._extract_llama_startup_error()
        assert is_oom is False
        assert pm.is_mtp_startup_error is True
        assert "draft-mtp" in msg

        # 2. Приоритетный fallback: отключение MTP без урезания NGL
        dummy_model = isolated_env / "mtp_model.gguf"
        dummy_model.write_text("gguf")
        monkeypatch.setattr(ServerConfigResolver, "resolve_model_path", lambda m: dummy_model)
        monkeypatch.setattr(LayerBudgeter, "parse_gguf_metadata", lambda p: {"total_layers": 32, "has_mtp": True})

        client = LMStudioClient()
        monkeypatch.setattr(client._persistent_session, "get", lambda *a, **kw: MagicMock(status_code=404))
        mock_pm = MagicMock()
        mock_pm.has_headless_server.return_value = True
        calls = []

        def fake_start(model_identifier, context_length, gpu_layers):
            calls.append((gpu_layers, getattr(mock_pm, "_mtp_disabled_fallback_model", None)))
            if len(calls) == 1:
                mock_pm._last_attempted_mtp = True
                mock_pm.is_mtp_startup_error = True
                mock_pm.is_vram_oom_failure = False
                mock_pm.is_host_ram_oom_failure = False
                mock_pm.is_oom_failure = False
                return False
            mock_pm.is_mtp_startup_error = False
            return True

        mock_pm.start_llama_server_sync.side_effect = fake_start
        client.set_process_manager(mock_pm)
        client._is_model_unloaded = True

        with caplog.at_level("WARNING", logger="NeonRoute.LMStudio"):
            assert client.ensure_model_loaded(preferred_model="mtp_model", context_length=8192) is True
        assert len(calls) == 2
        assert calls[0][0] == calls[1][0]
        assert calls[1][1] == str(dummy_model)
        assert "[MTP] Ошибка старта" in caplog.text

        # 3. Телеметрия draft_n / draft_n_accepted в chat_completion (non-stream)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = json.dumps({
            "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            "timings": {"cache_n": 15, "prompt_n": 5, "draft_n": 10, "draft_n_accepted": 7},
        }).encode("utf-8")
        monkeypatch.setattr("requests.Session.post", lambda *a, **kw: mock_resp)
        monkeypatch.setattr(client, "get_active_model_id", lambda *a, **kw: "mtp_model")
        monkeypatch.setattr(client, "ensure_model_loaded", lambda *a, **kw: True)

        with caplog.at_level("INFO", logger="NeonRoute.LMStudio"):
            out = client.chat_completion([{"role": "user", "content": "hi"}], stream=False, emit_signal=False)
        assert out == "OK"
        assert "MTP: 7/10 (70%)" in caplog.text

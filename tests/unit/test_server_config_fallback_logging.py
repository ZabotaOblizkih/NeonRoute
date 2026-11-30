import logging
from pathlib import Path
from unittest.mock import patch

from services.server_config import ServerConfigResolver


def test_resolve_model_path_logs_warning_on_fallback_to_first_discovered(tmp_path, caplog):
    fallback_gguf = tmp_path / "gemma-4-12b-it-uncensored-Q3_K_M.gguf"
    fallback_gguf.write_bytes(b"GGUF")

    caplog.set_level(logging.WARNING, logger="NeonRoute.ServerConfig")
    with patch.object(ServerConfigResolver, "discover_gguf_models", return_value={"gemma": fallback_gguf}), \
         patch.object(ServerConfigResolver, "load_ini", return_value={}):
        resolved = ServerConfigResolver.resolve_model_path("Ternary-Bonsai-2.5-27B-Uncensored-PTQ1_0")

    assert resolved == fallback_gguf
    assert any(
        "[ServerConfig] Модель 'Ternary-Bonsai-2.5-27B-Uncensored-PTQ1_0' не найдена на диске." in r.message
        and "gemma-4-12b-it-uncensored-Q3_K_M.gguf" in r.message
        for r in caplog.records
    )


def test_resolve_model_path_logs_warning_on_fallback_to_default_model(tmp_path, caplog):
    default_gguf = tmp_path / "default-model.gguf"
    default_gguf.write_bytes(b"GGUF")

    caplog.set_level(logging.WARNING, logger="NeonRoute.ServerConfig")
    with patch.object(ServerConfigResolver, "discover_gguf_models", return_value={"default-model": default_gguf}), \
         patch.object(ServerConfigResolver, "load_ini", return_value={"default_model": "default-model"}):
        resolved = ServerConfigResolver.resolve_model_path("Missing-Model")

    assert resolved == default_gguf
    assert any(
        "[ServerConfig] Модель 'Missing-Model' не найдена на диске." in r.message
        and "default_model из server_config.ini" in r.message
        and "default-model.gguf" in r.message
        for r in caplog.records
    )

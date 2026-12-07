"""
Unit & integration tests for optional HTTPS in NeonRoute Mobile Server:
- Default HTTP mode when SSL is not configured
- HTTPS mode when both ssl_certfile and ssl_keyfile exist
- https:// URL generation in get_mobile_server_urls()
- Warning + safe HTTP fallback on partial or missing SSL paths
- Loopback https:// health check in start_mobile_server_thread()
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mobile_server import api as mobile_api
from mobile_server import config as mobile_cfg


def test_default_http_when_ssl_unset(monkeypatch):
    monkeypatch.setattr(mobile_cfg.settings, "SSL_CERTFILE", None)
    monkeypatch.setattr(mobile_cfg.settings, "SSL_KEYFILE", None)
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: {})

    cert, key, warn = mobile_cfg.resolve_ssl_files()
    assert cert is None and key is None and warn is None
    assert mobile_cfg.is_https_enabled() is False

    urls = mobile_api.get_mobile_server_urls(8000)
    assert urls and all(u.startswith("http://") for u in urls)


def test_https_enabled_with_valid_files_and_urls(tmp_path: Path, monkeypatch):
    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    cert_file.write_text("DUMMY CERT", encoding="utf-8")
    key_file.write_text("DUMMY KEY", encoding="utf-8")

    monkeypatch.setattr(mobile_cfg.settings, "SSL_CERTFILE", str(cert_file))
    monkeypatch.setattr(mobile_cfg.settings, "SSL_KEYFILE", str(key_file))

    cert, key, warn = mobile_cfg.resolve_ssl_files()
    assert cert == str(cert_file.resolve())
    assert key == str(key_file.resolve())
    assert warn is None
    assert mobile_cfg.is_https_enabled() is True

    urls = mobile_api.get_mobile_server_urls(8443)
    assert urls and all(u.startswith("https://") for u in urls)


def test_partial_or_missing_ssl_logs_warning_and_falls_back_to_http(tmp_path: Path, monkeypatch):
    cert_file = tmp_path / "cert.pem"
    cert_file.write_text("DUMMY CERT", encoding="utf-8")

    # Only cert without key
    monkeypatch.setattr(mobile_cfg.settings, "SSL_CERTFILE", str(cert_file))
    monkeypatch.setattr(mobile_cfg.settings, "SSL_KEYFILE", None)
    cert, key, warn = mobile_cfg.resolve_ssl_files()
    assert cert is None and key is None
    assert warn and "один из файлов" in warn

    # Both specified, but key does not exist
    monkeypatch.setattr(mobile_cfg.settings, "SSL_KEYFILE", str(tmp_path / "missing.pem"))
    cert2, key2, warn2 = mobile_cfg.resolve_ssl_files()
    assert cert2 is None and key2 is None
    assert warn2 and "не найден" in warn2


def test_start_mobile_server_thread_passes_ssl_to_uvicorn(tmp_path: Path, monkeypatch):
    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    cert_file.write_text("DUMMY CERT", encoding="utf-8")
    key_file.write_text("DUMMY KEY", encoding="utf-8")

    monkeypatch.setattr(mobile_cfg.settings, "SSL_CERTFILE", str(cert_file))
    monkeypatch.setattr(mobile_cfg.settings, "SSL_KEYFILE", str(key_file))
    monkeypatch.setattr(mobile_api, "_server_thread", None)
    monkeypatch.setattr(mobile_api, "_uvicorn_server", None)

    port_calls = []

    def _fake_port_listening(port, host="127.0.0.1", timeout=0.25):
        port_calls.append(1)
        return len(port_calls) > 1

    monkeypatch.setattr(mobile_api, "_is_port_listening", _fake_port_listening)

    captured_cfg = {}

    class _FakeConfig:
        def __init__(self, app_obj, **kwargs):
            captured_cfg.update(kwargs)

    class _FakeServer:
        def __init__(self, cfg):
            self.started = True
            self.should_exit = False

        def run(self):
            pass

    import uvicorn
    monkeypatch.setattr(uvicorn, "Config", _FakeConfig)
    monkeypatch.setattr(uvicorn, "Server", _FakeServer)

    ok, _msg = mobile_api.start_mobile_server_thread(timeout=0.5)
    assert ok is True
    assert captured_cfg.get("ssl_certfile") == str(cert_file.resolve())
    assert captured_cfg.get("ssl_keyfile") == str(key_file.resolve())


def test_start_mobile_server_thread_loopback_https_probe(tmp_path: Path, monkeypatch):
    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    cert_file.write_text("DUMMY CERT", encoding="utf-8")
    key_file.write_text("DUMMY KEY", encoding="utf-8")

    monkeypatch.setattr(mobile_cfg.settings, "SSL_CERTFILE", str(cert_file))
    monkeypatch.setattr(mobile_cfg.settings, "SSL_KEYFILE", str(key_file))
    monkeypatch.setattr(mobile_api, "_server_thread", None)
    monkeypatch.setattr(mobile_api, "_is_port_listening", lambda *a, **kw: True)

    seen_urls = []

    class _FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_urlopen(req, timeout=0.3, context=None):
        seen_urls.append((req.full_url, context is not None))
        return _FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    ok, msg = mobile_api.start_mobile_server_thread(timeout=0.2)
    assert ok is True
    assert seen_urls and seen_urls[0][0].startswith("https://127.0.0.1:")
    assert seen_urls[0][1] is True


def test_run_mobile_server_passes_ssl_to_uvicorn_run(tmp_path: Path, monkeypatch):
    import run_mobile_server

    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    cert_file.write_text("DUMMY CERT", encoding="utf-8")
    key_file.write_text("DUMMY KEY", encoding="utf-8")

    monkeypatch.setattr(mobile_cfg.settings, "SSL_CERTFILE", str(cert_file))
    monkeypatch.setattr(mobile_cfg.settings, "SSL_KEYFILE", str(key_file))
    monkeypatch.setattr(run_mobile_server, "setup_logging", lambda: None)

    captured = {}
    monkeypatch.setattr(run_mobile_server.uvicorn, "run", lambda app_str, **kw: captured.update(kw))

    run_mobile_server.main()
    assert captured.get("ssl_certfile") == str(cert_file.resolve())
    assert captured.get("ssl_keyfile") == str(key_file.resolve())

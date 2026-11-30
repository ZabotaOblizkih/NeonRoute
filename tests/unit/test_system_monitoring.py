"""
Unit tests for utils/health_checker.py and utils/system_monitor.py.
Mocks only external OS/hardware/network boundaries (socket, urllib, psutil, pynvml),
while exercising real polling, metric aggregation, status deduplication, and fallbacks.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest

from utils.health_checker import HealthCheckWorker
from utils.system_monitor import SystemMonitor


def test_health_checker_snapshot_and_deduplication(monkeypatch):
    """Проверка реального _perform_health_checks и дедупликации сигналов health_updated."""
    # Порт 1234 (LM Studio) открыт, 7860 (Forge) открыт, 5010 (TTS) закрыт
    open_ports = {1234, 7860}

    class FakeSocket:
        def settimeout(self, t):
            pass

        def connect_ex(self, addr):
            return 0 if addr[1] in open_ports else 10061

        def close(self):
            pass

    fake_http_resp = MagicMock()
    fake_http_resp.status = 200
    fake_http_resp.__enter__ = lambda s: fake_http_resp
    fake_http_resp.__exit__ = lambda s, *a: False

    monkeypatch.setattr("utils.health_checker.socket.socket", lambda *a, **kw: FakeSocket())
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=0.3: fake_http_resp)

    hc = HealthCheckWorker(interval_ms=4000)
    emitted = []
    hc.health_updated.connect(lambda d: emitted.append(d))

    snap1 = hc.get_health_snapshot()
    assert snap1["lm_ok"] is True
    assert snap1["lm_msg"] == "LM Studio Online"
    assert snap1["forge_ok"] is True
    assert snap1["forge_msg"] == "SD Forge Online"
    assert snap1["tts_ok"] is False
    assert "Offline" in snap1["tts_msg"]

    # Первый вызов _emit_if_changed эмитит, повторный с теми же статусами — подавляется
    hc._emit_if_changed(snap1)
    hc._emit_if_changed(dict(snap1))
    assert len(emitted) == 1

    # Закрытие порта 1234 вызывает смену статуса и новый сигнал
    open_ports.remove(1234)
    snap2 = hc.get_health_snapshot()
    assert snap2["lm_ok"] is False
    hc._emit_if_changed(snap2)
    assert len(emitted) == 2


def test_health_checker_forge_http_failure_marks_offline(monkeypatch):
    """Если TCP-порт Forge открыт, но HTTP /progress падает — forge_ok=False."""
    class AlwaysOpenSocket:
        def settimeout(self, t):
            pass

        def connect_ex(self, addr):
            return 0

        def close(self):
            pass

    monkeypatch.setattr("utils.health_checker.socket.socket", lambda *a, **kw: AlwaysOpenSocket())
    monkeypatch.setattr("urllib.request.urlopen", MagicMock(side_effect=OSError("HTTP timeout")))

    hc = HealthCheckWorker()
    snap = hc.get_health_snapshot()
    assert snap["lm_ok"] is True
    assert snap["forge_ok"] is False
    assert snap["forge_msg"] == "SD Forge Offline"


def test_system_monitor_nvml_and_psutil_aggregation(monkeypatch):
    """Проверка реального _poll_hardware() с моками только pynvml и psutil."""
    fake_pynvml = MagicMock()
    fake_pynvml.NVML_TEMPERATURE_GPU = 0
    fake_pynvml.nvmlDeviceGetMemoryInfo.return_value = SimpleNamespace(
        used=4096 * 1024 * 1024,
        total=8192 * 1024 * 1024,
        free=4096 * 1024 * 1024,
    )
    fake_pynvml.nvmlDeviceGetTemperature.return_value = 67

    fake_mem = SimpleNamespace(
        used=8 * (1024 ** 3),
        total=16 * (1024 ** 3),
        percent=50.0,
    )

    monkeypatch.setattr("utils.system_monitor.pynvml", fake_pynvml, raising=False)
    monkeypatch.setattr("psutil.virtual_memory", lambda: fake_mem)

    sm = SystemMonitor(interval_ms=3500)
    sm.nvml_initialized = True
    sm.gpu_handle = object()
    sm.gpu_name = "NVIDIA GeForce RTX 4060"

    snap = sm.get_hardware_snapshot()
    assert snap["vram_used_mb"] == 4096
    assert snap["vram_total_mb"] == 8192
    assert snap["vram_percent"] == 50.0
    assert snap["gpu_temp_c"] == 67
    assert snap["ram_used_gb"] == 8.0
    assert snap["ram_total_gb"] == 16.0
    assert snap["ram_percent"] == 50.0
    assert sm.get_free_vram_mb() == 4096


def test_system_monitor_fallback_and_deduplication(monkeypatch):
    """При недоступном NVML SystemMonitor использует _poll_vram_fallback и дедуплицирует сигналы."""
    fake_mem = SimpleNamespace(used=4 * (1024 ** 3), total=16 * (1024 ** 3), percent=25.0)
    monkeypatch.setattr("psutil.virtual_memory", lambda: fake_mem)
    monkeypatch.setattr("subprocess.check_output", MagicMock(side_effect=FileNotFoundError("nvidia-smi not found")))
    monkeypatch.setattr("subprocess.run", MagicMock(side_effect=FileNotFoundError("nvidia-smi not found")))
    monkeypatch.setattr(
        "utils.system_monitor._detect_windows_gpu_via_registry",
        lambda: {"gpu_name": "AMD Radeon RX 7600", "vram_total_mb": 8192, "vendor": "amd"},
    )

    sm = SystemMonitor()
    sm.nvml_initialized = False
    sm.gpu_handle = None

    emitted = []
    sm.stats_updated.connect(lambda d: emitted.append(d))

    snap = sm.get_hardware_snapshot()
    assert snap["ram_percent"] == 25.0
    assert snap["gpu_temp_c"] is None

    sm._emit_if_changed(snap)
    sm._emit_if_changed(dict(snap))
    assert len(emitted) == 1

    # Заметный скачок VRAM (>30 MB) должен пробить дедупликацию
    snap2 = dict(snap)
    snap2["vram_used_mb"] = snap["vram_used_mb"] + 128
    sm._emit_if_changed(snap2)
    assert len(emitted) == 2

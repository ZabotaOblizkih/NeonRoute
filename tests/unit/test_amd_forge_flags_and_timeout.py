"""Isolated regression tests for AMD/DirectML Forge startup flags, VRAM fallback, and HTTP timeout."""

import base64
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from services.art_director.vram_policy import (
    format_forge_startup_flags_summary,
    resolve_forge_startup_flags,
    resolve_hardware_vram_budget,
    should_enable_pin_shared_memory,
)
from services.forge_client import ForgeClient
from services.forge_downloader import create_forge_launcher_bat


def _make_mock_forge_dir(root: Path) -> Path:
    webui = root / "webui"
    (webui / "modules").mkdir(parents=True, exist_ok=True)
    (webui / "launch.py").write_text("print('launch')", encoding="utf-8")
    (webui / "modules" / "cmd_args.py").write_text("--api --nowebui", encoding="utf-8")
    (root / "forge_launcher.bat").write_text("@echo off\npython.exe launch.py %*\n", encoding="utf-8")
    return root


def test_resolve_hardware_vram_budget_falls_back_to_registry_without_nvml(monkeypatch):
    """When NVML is unavailable (AMD GPU), VRAM must come from Windows registry instead of defaulting to 8.0 GB."""
    fake_pynvml = MagicMock()
    fake_pynvml.nvmlInit.side_effect = RuntimeError("NVML Shared Library Not Found")
    monkeypatch.setitem(__import__("sys").modules, "pynvml", fake_pynvml)

    fake_reg = {"gpu_name": "Radeon RX 560 Series", "vram_total_mb": 4096, "vendor": "amd"}
    with patch("utils.system_monitor._detect_windows_gpu_via_registry", return_value=fake_reg), \
         patch("services.layer_budgeter.LayerBudgeter.detect_gpu_topology", return_value=(False, 700)):
        total_vram_gb, os_reserve_mb = resolve_hardware_vram_budget(system_monitor=None, use_cache=False)

    assert total_vram_gb == 4.0
    assert os_reserve_mb == 700


def test_pin_shared_memory_disabled_for_amd_even_with_ample_ram():
    ok, reason = should_enable_pin_shared_memory(
        llm_active=False,
        sdxl_fp8_enabled=True,
        total_ram_gb=32.0,
        avail_ram_mb=20000,
        vendor="amd",
    )
    assert ok is False
    assert "amd" in reason.lower()


def test_resolve_forge_startup_flags_amd_rx560_4gb(tmp_path, monkeypatch):
    """AMD RX 560 (4 GB, no NVML) must omit CUDA/pin flags and enable --always-offload-from-vram."""
    forge_dir = _make_mock_forge_dir(tmp_path / "webui-amdgpu-forge")
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: {"forge_ad_no_huggingface": False})

    fake_pynvml = MagicMock()
    fake_pynvml.nvmlInit.side_effect = RuntimeError("NVML Shared Library Not Found")
    monkeypatch.setitem(__import__("sys").modules, "pynvml", fake_pynvml)

    fake_reg = {"gpu_name": "Radeon RX 560 Series", "vram_total_mb": 4096, "vendor": "amd"}
    hw_amd = {"vendor": "amd", "compute_cap": "N/A", "vram_total_mb": 4096}

    with patch("utils.system_monitor._detect_windows_gpu_via_registry", return_value=fake_reg), \
         patch("services.layer_budgeter.LayerBudgeter.detect_gpu_topology", return_value=(False, 700)), \
         patch("services.layer_budgeter.LayerBudgeter.detect_hardware_kv_profile", return_value=hw_amd), \
         patch("services.art_director.vram_policy._hardware_budget_cache", None):
        flags, meta = resolve_forge_startup_flags(
            llm_active=False,
            total_ram_gb=15.9,
            avail_ram_mb=11586,
            forge_root=forge_dir,
            launcher_path=forge_dir / "forge_launcher.bat",
            skip_install=True,
            skip_torch_cuda_test=False,
            allow_nowebui=False,
        )

    assert "--cuda-malloc" not in flags
    assert "--opt-sdp-attention" not in flags
    assert "--pin-shared-memory" not in flags
    assert "--always-offload-from-vram" in flags
    assert "--no-half-vae" in flags
    assert "--vae-in-fp32" in flags
    assert "--vae-in-bf16" not in flags
    assert meta["total_vram_gb"] == 4.0
    assert meta["amd_directml"] is True
    assert meta["gpu_vendor"] == "amd"
    assert meta["startup_always_offload"] is True
    assert meta["pin_shared_memory"] is False

    summary = format_forge_startup_flags_summary(
        meta, startup_flags=flags, forge_root=forge_dir, launcher_path=forge_dir / "forge_launcher.bat"
    )
    assert "VRAM=4.0GB" in summary
    assert "backend=amd_directml" in summary


def test_resolve_forge_startup_flags_amd_path_hint_even_if_vendor_unknown(tmp_path, monkeypatch):
    """webui-amdgpu-forge path alone must trigger AMD/DirectML safe flags."""
    forge_dir = _make_mock_forge_dir(tmp_path / "webui-amdgpu-forge")
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: {"forge_ad_no_huggingface": False})
    hw_unknown = {"vendor": "unknown", "compute_cap": "N/A", "vram_total_mb": 0}

    with patch("services.layer_budgeter.LayerBudgeter.detect_hardware_kv_profile", return_value=hw_unknown), \
         patch("services.art_director.vram_policy.resolve_hardware_vram_budget", return_value=(4.0, 700)):
        flags, meta = resolve_forge_startup_flags(
            total_ram_gb=32.0,
            avail_ram_mb=20000,
            forge_root=forge_dir,
            launcher_path=forge_dir / "forge_launcher.bat",
            skip_install=True,
            skip_torch_cuda_test=False,
            allow_nowebui=False,
        )

    assert "--cuda-malloc" not in flags
    assert "--opt-sdp-attention" not in flags
    assert "--pin-shared-memory" not in flags
    assert meta["amd_directml"] is True


def test_resolve_forge_startup_flags_nvidia_keeps_cuda_flags(tmp_path, monkeypatch):
    """NVIDIA CUDA GPUs must keep --cuda-malloc, --opt-sdp-attention, --pin-shared-memory, and --vae-in-bf16."""
    forge_dir = _make_mock_forge_dir(tmp_path / "webui_forge_cu121")
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: {"forge_ad_no_huggingface": False})
    hw_nvidia = {"vendor": "nvidia", "compute_cap": (8, 9), "vram_total_mb": 8192}

    with patch("services.layer_budgeter.LayerBudgeter.detect_hardware_kv_profile", return_value=hw_nvidia), \
         patch("services.art_director.vram_policy.resolve_hardware_vram_budget", return_value=(8.0, 700)):
        flags, meta = resolve_forge_startup_flags(
            total_ram_gb=32.0,
            avail_ram_mb=20000,
            forge_root=forge_dir,
            launcher_path=forge_dir / "forge_launcher.bat",
            skip_install=True,
            skip_torch_cuda_test=False,
            allow_nowebui=False,
        )

    assert "--cuda-malloc" in flags
    assert "--opt-sdp-attention" in flags
    assert "--pin-shared-memory" in flags
    assert "--vae-in-bf16" in flags
    assert "--always-offload-from-vram" not in flags
    assert meta["amd_directml"] is False
    assert meta["gpu_vendor"] == "nvidia"


def test_create_forge_launcher_bat_fallback_args_by_backend(tmp_path):
    amd_dir = tmp_path / "webui-amdgpu-forge"
    (amd_dir / "webui").mkdir(parents=True)
    (amd_dir / "webui" / "launch.py").write_text("print('ok')", encoding="utf-8")
    amd_bat = create_forge_launcher_bat(amd_dir).read_text(encoding="utf-8")
    assert "--cuda-malloc" not in amd_bat
    assert "--opt-sdp-attention" not in amd_bat

    nv_dir = tmp_path / "webui_forge_cu121"
    (nv_dir / "webui").mkdir(parents=True)
    (nv_dir / "webui" / "launch.py").write_text("print('ok')", encoding="utf-8")
    nv_bat = create_forge_launcher_bat(nv_dir).read_text(encoding="utf-8")
    assert "--cuda-malloc" in nv_bat
    assert "--opt-sdp-attention" in nv_bat


def test_forge_client_txt2img_uses_600s_timeout(tmp_path, monkeypatch):
    """HTTP timeout for /sdapi/v1/txt2img must be >= 600s so slow progressing AMD generations are not aborted at 120s."""
    client = ForgeClient(base_url="http://127.0.0.1:7860")
    monkeypatch.setattr("services.forge_client.OUTPUTS_DIR", tmp_path)
    monkeypatch.setattr(client, "is_server_ready", lambda timeout=1.0: True)
    monkeypatch.setattr(client, "has_script", lambda *a, **kw: False)
    monkeypatch.setattr(client, "ensure_system_options", lambda *a, **kw: True)
    monkeypatch.setattr(client, "free_vram", lambda *a, **kw: True)

    recorded_timeouts = []
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(buf, format="PNG")
    tiny_png = base64.b64encode(buf.getvalue()).decode("ascii")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"images": [tiny_png]}

    def fake_post(self_session, url, json=None, timeout=None):
        recorded_timeouts.append(timeout)
        return mock_resp

    mock_progress_resp = MagicMock()
    mock_progress_resp.status_code = 200
    mock_progress_resp.json.return_value = {"progress": 0.5, "state": {"sampling_step": 1, "sampling_steps": 2}}

    with patch("requests.Session.post", new=fake_post), \
         patch("requests.get", return_value=mock_progress_resp):
        out_path = client.text_to_image(prompt="a cat", width=512, height=512, steps=2, enable_hr=False)

    assert out_path is not None
    assert recorded_timeouts
    assert recorded_timeouts[0] >= 600


@pytest.mark.parametrize("vendor", ["amd", "intel", "cpu", "unknown", ""])
def test_pin_shared_memory_disabled_for_all_non_nvidia_vendors(vendor):
    ok, reason = should_enable_pin_shared_memory(
        llm_active=False,
        sdxl_fp8_enabled=True,
        total_ram_gb=32.0,
        avail_ram_mb=20000,
        vendor=vendor,
    )
    assert ok is False
    assert "Non-NVIDIA" in reason


def test_resolve_hardware_vram_budget_intel_igpu_returns_zero_not_8gb(monkeypatch):
    """Intel iGPU (registry vram_total_mb=0, no NVML) must return 0.0 GB instead of defaulting to 8.0 GB."""
    fake_pynvml = MagicMock()
    fake_pynvml.nvmlInit.side_effect = RuntimeError("NVML Shared Library Not Found")
    monkeypatch.setitem(__import__("sys").modules, "pynvml", fake_pynvml)

    fake_reg = {"gpu_name": "Intel(R) UHD Graphics 630", "vram_total_mb": 0, "vendor": "intel"}
    with patch("utils.system_monitor._detect_windows_gpu_via_registry", return_value=fake_reg), \
         patch("services.layer_budgeter.LayerBudgeter.detect_gpu_topology", return_value=(False, 700)):
        total_vram_gb, _ = resolve_hardware_vram_budget(system_monitor=None, use_cache=False)

    assert total_vram_gb == 0.0


@pytest.mark.parametrize("vendor", ["intel", "cpu", "unknown"])
def test_resolve_forge_startup_flags_non_nvidia_omits_cuda_and_pin_flags(tmp_path, monkeypatch, vendor):
    """Allowlist: Intel iGPU / CPU / unknown GPUs must never receive CUDA or pin-shared-memory flags."""
    forge_dir = _make_mock_forge_dir(tmp_path / f"forge_{vendor}")
    monkeypatch.setattr("utils.config_manager.ConfigManager.load_config", lambda: {"forge_ad_no_huggingface": False})
    hw_profile = {"vendor": vendor, "compute_cap": "N/A", "vram_total_mb": 0}

    with patch("services.layer_budgeter.LayerBudgeter.detect_hardware_kv_profile", return_value=hw_profile), \
         patch("services.art_director.vram_policy.resolve_hardware_vram_budget", return_value=(0.0, 700)):
        flags, meta = resolve_forge_startup_flags(
            total_ram_gb=32.0,
            avail_ram_mb=20000,
            forge_root=forge_dir,
            launcher_path=forge_dir / "forge_launcher.bat",
            skip_install=True,
            skip_torch_cuda_test=False,
            allow_nowebui=False,
        )

    assert "--cuda-malloc" not in flags
    assert "--opt-sdp-attention" not in flags
    assert "--pin-shared-memory" not in flags
    assert "--always-offload-from-vram" in flags
    assert "--no-half-vae" in flags
    assert "--vae-in-fp32" in flags
    assert meta["total_vram_gb"] == 0.0
    assert meta["pin_shared_memory"] is False
    assert meta["startup_always_offload"] is True

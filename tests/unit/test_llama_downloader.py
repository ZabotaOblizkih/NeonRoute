"""
tests/unit/test_llama_downloader.py
===================================
Unit-тесты для сервиса автозагрузки llama-server (services/llama_downloader.py)
и CLI-скрипта (scripts/download_llama_server.py).
"""

import io
import zipfile
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from services.llama_downloader import (
    resolve_required_build,
    select_download_urls,
    is_llama_server_installed,
    extract_binaries,
    download_and_extract_llama_server,
)


@pytest.fixture(autouse=True)
def _isolate_download_tempdir(tmp_path_factory, monkeypatch):
    """Изолирует кэш скачивания от общей папки TEMP и от tmp_path теста при pytest-xdist."""
    dl_tmp = tmp_path_factory.mktemp("llama_dl_temp")
    monkeypatch.setattr("services.llama_downloader.tempfile.gettempdir", lambda: str(dl_tmp))


MOCK_ASSETS = [
    {
        "name": "cudart-llama-bin-win-cuda-12.4-x64.zip",
        "browser_download_url": "https://example.com/cudart-12.4.zip",
    },
    {
        "name": "llama-b12426-bin-win-cuda-12.4-x64.zip",
        "browser_download_url": "https://example.com/cuda-12.4.zip",
    },
    {
        "name": "llama-b12426-bin-win-vulkan-x64.zip",
        "browser_download_url": "https://example.com/vulkan.zip",
    },
    {
        "name": "llama-b12426-bin-win-cpu-x64.zip",
        "browser_download_url": "https://example.com/cpu.zip",
    },
    {
        "name": "llama-b12426-bin-win-cuda-12.4-arm64.zip",
        "browser_download_url": "https://example.com/arm.zip",
    },
]


def test_resolve_required_build():
    """Проверка выбора типа сборки по вендору."""
    assert resolve_required_build("nvidia") == "cuda"
    assert resolve_required_build("GeForce RTX 4070") == "cuda"
    assert resolve_required_build("amd") == "vulkan"
    assert resolve_required_build("AMD Radeon") == "vulkan"
    assert resolve_required_build("intel") == "vulkan"
    assert resolve_required_build("cpu") == "cpu"
    assert resolve_required_build("unknown") == "cpu"


def test_select_download_urls_cuda():
    """Проверка выбора ассетов для CUDA: основной бинарник + cudart."""
    urls = select_download_urls(MOCK_ASSETS, "cuda")
    names = [name for name, _ in urls]
    assert "llama-b12426-bin-win-cuda-12.4-x64.zip" in names
    assert "cudart-llama-bin-win-cuda-12.4-x64.zip" in names
    assert len(urls) == 2


def test_select_download_urls_vulkan():
    """Проверка выбора ассетов для Vulkan (AMD/Intel)."""
    urls = select_download_urls(MOCK_ASSETS, "vulkan")
    names = [name for name, _ in urls]
    assert names == ["llama-b12426-bin-win-vulkan-x64.zip"]


def test_select_download_urls_cpu():
    """Проверка выбора ассетов для CPU."""
    urls = select_download_urls(MOCK_ASSETS, "cpu")
    names = [name for name, _ in urls]
    assert names == ["llama-b12426-bin-win-cpu-x64.zip"]


def test_is_llama_server_installed(tmp_path):
    """Проверка определения установленного llama-server."""
    assert is_llama_server_installed(tmp_path) is False

    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ" + b"\x00" * 2048)
    assert is_llama_server_installed(tmp_path) is True


def test_is_llama_server_installed_cuda_dependencies(tmp_path):
    """
    Проверка: если присутствует ggml-cuda.dll, наличие cudart64_*.dll
    И cublas64_*.dll строго обязательно.
    """
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ" + b"\x00" * 2048)

    cuda_dll = tmp_path / "ggml-cuda.dll"
    cuda_dll.write_bytes(b"CUDA" + b"\x00" * 1024)

    # Только ggml-cuda.dll без cudart и cublas -> False
    assert is_llama_server_installed(tmp_path) is False

    # Только cudart без cublas -> False
    cudart = tmp_path / "cudart64_12.dll"
    cudart.write_bytes(b"CUDART" + b"\x00" * 1024)
    assert is_llama_server_installed(tmp_path) is False

    # И cudart, и cublas -> True
    cublas = tmp_path / "cublas64_12.dll"
    cublas.write_bytes(b"CUBLAS" + b"\x00" * 1024)
    assert is_llama_server_installed(tmp_path) is True


def test_download_file_retry_and_resume(tmp_path):
    """Тест повторных попыток скачивания и докачки (Range/206)."""
    dest = tmp_path / "test_file.bin"
    mock_url = "https://example.com/big_file.bin"

    # 1. Попытка с ошибкой на 1-й итерации, успех на 2-й
    attempts = [0]

    class FakeResponse:
        status = 200
        headers = {"Content-Length": "100"}

        def __init__(self, data):
            self._io = io.BytesIO(data)

        def read(self, size):
            return self._io.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def mock_urlopen(req, timeout):
        attempts[0] += 1
        if attempts[0] == 1:
            raise urllib.error.URLError("Connection reset")
        return FakeResponse(b"A" * 100)

    import urllib.error
    from services.llama_downloader import download_file

    with patch("urllib.request.urlopen", side_effect=mock_urlopen), \
         patch("time.sleep", return_value=None) as mock_sleep:
        download_file(mock_url, dest, timeout=10, max_retries=3, retry_delay=0.1)
        assert attempts[0] == 2
        assert mock_sleep.called
        assert dest.is_file()
        assert dest.stat().st_size == 100


def test_verify_llama_server_binary_cuda_and_devices(tmp_path):
    """Проверка верификации: отказ при отсутствии cudart или при (none) устройствах."""
    from services.llama_downloader import verify_llama_server_binary

    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ" + b"\x00" * 2048)
    cuda_dll = tmp_path / "ggml-cuda.dll"
    cuda_dll.write_bytes(b"CUDA")

    # Без cudart/cublas -> False
    ok, err = verify_llama_server_binary(tmp_path)
    assert ok is False
    assert "отсутствуют cudart64_*.dll или cublas64_*.dll" in err

    # Добавляем DLL
    (tmp_path / "cudart64_12.dll").write_bytes(b"CUDART")
    (tmp_path / "cublas64_12.dll").write_bytes(b"CUBLAS")

    # Мокаем запуск --version и --list-devices
    def fake_run(cmd, *args, **kwargs):
        mock_res = MagicMock()
        mock_res.returncode = 0
        if "--version" in cmd:
            mock_res.stdout = "llama-server version 0.9.0"
        elif "--list-devices" in cmd:
            mock_res.stdout = "Available devices:\n (none)\n"
        return mock_res

    with patch("subprocess.run", side_effect=fake_run), \
         patch("services.layer_budgeter.LayerBudgeter.detect_hardware_kv_profile", return_value={"vendor": "nvidia"}):
        ok, err = verify_llama_server_binary(tmp_path)
        assert ok is False
        assert "Available devices: (none)" in err


def test_extract_binaries_filters_and_flattens(tmp_path):
    """Проверка распаковки: извлекаются только .exe и .dll прямо в целевую папку."""
    zip_path = tmp_path / "test_bin.zip"
    dest_dir = tmp_path / "extracted_bin"

    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("subfolder/llama-server.exe", b"fake exe data")
        zf.writestr("subfolder/ggml.dll", b"fake dll data")
        zf.writestr("subfolder/readme.txt", b"text should be ignored")
        zf.writestr("subfolder/license.md", b"markdown should be ignored")

    count = extract_binaries(zip_path, dest_dir)
    assert count == 2
    assert (dest_dir / "llama-server.exe").is_file()
    assert (dest_dir / "ggml.dll").is_file()
    assert not (dest_dir / "readme.txt").exists()
    assert not (dest_dir / "license.md").exists()


def test_download_and_extract_mocked(tmp_path):
    """Тестирование полного цикла скачивания с моком сети и верификации."""
    fake_zip_bytes = io.BytesIO()
    with zipfile.ZipFile(fake_zip_bytes, "w") as zf:
        zf.writestr("llama-server.exe", b"MZ" + b"\x00" * 2048)
        zf.writestr("ggml-cuda.dll", b"DLL" + b"\x00" * 1024)

    def mock_download_file(url, dest_path, progress=None):
        dest_path.write_bytes(fake_zip_bytes.getvalue())

    with patch("services.llama_downloader.fetch_release_assets", return_value=("b12426", MOCK_ASSETS)), \
         patch("services.llama_downloader.download_file", side_effect=mock_download_file), \
         patch("services.llama_downloader.verify_llama_server_binary", return_value=(True, "llama-server version 1.2.3")):

        ok, msg = download_and_extract_llama_server(target_dir=tmp_path, vendor="nvidia")
        assert ok is True
        assert "успешно установлен" in msg
        assert (tmp_path / "llama-server.exe").is_file()


def test_download_and_extract_abort_on_second_archive_error(tmp_path):
    """
    Проверяет, что при сбое скачивания второго архива (например, cudart)
    распаковка extract_binaries НЕ вызывается ни для одного архива,
    а целевая папка bin/ остаётся нетронутой (без полурабочего llama-server.exe).
    """
    download_calls = []

    def mock_download_file(url, dest_path, progress=None):
        download_calls.append(url)
        if len(download_calls) == 2:
            raise RuntimeError("Connection dropped during cudart download")
        dest_path.write_bytes(b"PK\x03\x04fake_first_zip")

    with patch("services.llama_downloader.fetch_release_assets", return_value=("b12426", MOCK_ASSETS)), \
         patch("services.llama_downloader.download_file", side_effect=mock_download_file), \
         patch("services.llama_downloader.extract_binaries") as mock_extract, \
         patch("services.llama_downloader.verify_llama_server_binary") as mock_verify:

        ok, msg = download_and_extract_llama_server(target_dir=tmp_path, vendor="nvidia")

        assert ok is False
        assert "Ошибка при скачивании" in msg
        assert "Connection dropped during cudart download" in msg
        # extract_binaries не должен вызываться вообще
        mock_extract.assert_not_called()
        mock_verify.assert_not_called()
        # В целевой папке не должно появиться файлов
        assert list(tmp_path.iterdir()) == []


def test_cli_download_llama_server_if_missing_error_exits_code_1(tmp_path, monkeypatch):
    """
    Проверяет, что при сбое скачивания CLI download_llama_server.py
    возвращает код 1 даже с флагом --if-missing (ADR-30 fix).
    """
    import sys
    from scripts.download_llama_server import main

    monkeypatch.setattr(
        "scripts.download_llama_server.download_and_extract_llama_server",
        lambda **kwargs: (False, "Network connection error")
    )
    monkeypatch.setattr(
        "scripts.download_llama_server.is_llama_server_installed",
        lambda path: False
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["download_llama_server.py", "--if-missing", "--target-dir", str(tmp_path)]
    )

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 1


def test_cli_download_llama_server_if_missing_already_installed_exits_0(tmp_path, monkeypatch):
    """Проверяет, что если движок уже установлен, --if-missing завершается с кодом 0."""
    import sys
    from scripts.download_llama_server import main

    monkeypatch.setattr(
        "scripts.download_llama_server.is_llama_server_installed",
        lambda path: True
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["download_llama_server.py", "--if-missing", "--target-dir", str(tmp_path)]
    )

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 0


def test_select_download_urls_cpu_no_avx2_priority():
    """
    Проверка выбора ассетов для CPU при cpu_avx2=False:
    строгое исключение avx2/avx512 и приоритет noavx -> avx -> cpu.
    """
    mixed_assets = [
        {"name": "llama-bin-win-avx2-x64.zip", "browser_download_url": "https://example.com/avx2.zip"},
        {"name": "llama-bin-win-avx512-x64.zip", "browser_download_url": "https://example.com/avx512.zip"},
        {"name": "llama-bin-win-noavx-x64.zip", "browser_download_url": "https://example.com/noavx.zip"},
        {"name": "llama-bin-win-avx-x64.zip", "browser_download_url": "https://example.com/avx.zip"},
        {"name": "llama-bin-win-cpu-x64.zip", "browser_download_url": "https://example.com/cpu.zip"},
    ]

    # 1. При наличии noavx выбирается noavx
    urls = select_download_urls(mixed_assets, "cpu", cpu_avx2=False)
    assert len(urls) == 1
    assert urls[0][0] == "llama-bin-win-noavx-x64.zip"

    # 2. Без noavx выбирается avx (без avx2/avx512)
    no_noavx = [a for a in mixed_assets if "noavx" not in a["name"]]
    urls_avx = select_download_urls(no_noavx, "cpu", cpu_avx2=False)
    assert len(urls_avx) == 1
    assert urls_avx[0][0] == "llama-bin-win-avx-x64.zip"

    # 3. Без noavx и avx выбирается нейтральный cpu
    cpu_only = [a for a in mixed_assets if "noavx" not in a["name"] and "win-avx-" not in a["name"]]
    urls_cpu = select_download_urls(cpu_only, "cpu", cpu_avx2=False)
    assert len(urls_cpu) == 1
    assert urls_cpu[0][0] == "llama-bin-win-cpu-x64.zip"

    # 4. Если остались только avx2 и avx512, они строго исключаются
    avx2_only = [
        {"name": "llama-bin-win-avx2-x64.zip", "browser_download_url": "https://example.com/avx2.zip"},
        {"name": "llama-bin-win-avx512-x64.zip", "browser_download_url": "https://example.com/avx512.zip"},
    ]
    urls_empty = select_download_urls(avx2_only, "cpu", cpu_avx2=False)
    assert len(urls_empty) == 0


def test_verify_llama_server_binary_illegal_instruction(tmp_path):
    """
    Проверка отлова ошибки 0xC000001D / STATUS_ILLEGAL_INSTRUCTION (-1073741795)
    в verify_llama_server_binary при вызове --list-devices.
    """
    from services.llama_downloader import verify_llama_server_binary

    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ" + b"\x00" * 2048)

    def fake_run(cmd, *args, **kwargs):
        mock_res = MagicMock()
        if "--version" in cmd:
            mock_res.returncode = 0
            mock_res.stdout = "llama-server version 0.9.0"
        elif "--list-devices" in cmd:
            mock_res.returncode = -1073741795  # 0xC000001D
            mock_res.stdout = ""
            mock_res.stderr = "Illegal instruction"
        return mock_res

    with patch("subprocess.run", side_effect=fake_run):
        ok, err = verify_llama_server_binary(tmp_path)
        assert ok is False
        assert "0xC000001D" in err
        assert "AVX2" in err


def test_download_and_extract_vulkan_fallback_to_cpu_on_illegal_instruction(tmp_path):
    """
    Проверка автоматического отката с Vulkan на CPU-сборку без AVX2
    при ошибке 0xC000001D во время верификации бинарника.
    """
    assets = [
        {"name": "llama-b1000-bin-win-vulkan-x64.zip", "browser_download_url": "https://example.com/vulkan.zip"},
        {"name": "llama-b1000-bin-win-avx2-x64.zip", "browser_download_url": "https://example.com/avx2.zip"},
        {"name": "llama-b1000-bin-win-noavx-x64.zip", "browser_download_url": "https://example.com/noavx.zip"},
    ]

    # Создадим фиктивную старую dll в tmp_path
    old_dll = tmp_path / "vulkan-1.dll"
    old_dll.write_bytes(b"OLD_DLL")

    fake_zip_bytes = io.BytesIO()
    with zipfile.ZipFile(fake_zip_bytes, "w") as zf:
        zf.writestr("llama-server.exe", b"MZ" + b"\x00" * 2048)
        zf.writestr("cpu_backend.dll", b"CPU_DLL")

    def mock_download_file(url, dest_path, progress=None):
        dest_path.write_bytes(fake_zip_bytes.getvalue())

    verify_calls = [0]

    def mock_verify(target_dir):
        verify_calls[0] += 1
        if verify_calls[0] == 1:
            # Первый вызов (для Vulkan) падает с 0xC000001D
            return False, "Сборка llama-server требует инструкции CPU AVX2 (ошибка 0xC000001D), которые не поддерживаются вашим процессором."
        # Второй вызов (после fallback на noavx) успешен
        return True, "llama-server version 1.2.3"

    with patch("services.llama_downloader.fetch_release_assets", return_value=("b1000", assets)), \
         patch("services.llama_downloader.download_file", side_effect=mock_download_file), \
         patch("services.llama_downloader.verify_llama_server_binary", side_effect=mock_verify):

        ok, msg = download_and_extract_llama_server(target_dir=tmp_path, vendor="amd")
        assert ok is True
        assert "успешно установлен" in msg
        assert verify_calls[0] == 2
        # Старая dll должна быть очищена, а новая CPU DLL распакована
        assert not old_dll.exists()
        assert (tmp_path / "cpu_backend.dll").is_file()
        assert (tmp_path / "llama-server.exe").is_file()


def test_format_llama_download_error_human_readable():
    import urllib.error
    import zipfile
    from services.llama_downloader import format_llama_download_error

    err_403 = urllib.error.HTTPError("https://api.github.com", 403, "Forbidden", {}, None)
    assert "ограничил запросы" in format_llama_download_error(err_403)
    assert "повреждён" in format_llama_download_error(zipfile.BadZipFile("bad"), asset_name="llama.zip")
    assert "обрыв соединения" in format_llama_download_error(TimeoutError("timed out"))
    assert "занят работающим процессом" in format_llama_download_error(PermissionError("locked"))


def test_llama_download_manager_persists_progress_and_deduplicates():
    import threading
    from services.llama_downloader import LlamaDownloadManager

    mgr = LlamaDownloadManager()
    gate = threading.Event()
    finished_evt = threading.Event()

    def fake_dl(target_dir=None, vendor=None, progress_callback=None, profile="standard"):
        if progress_callback:
            progress_callback("Загрузка llama.zip...", 50, 100)
        gate.wait(timeout=3.0)
        return False, "Не удалось скачать движок с GitHub (обрыв соединения)"

    mgr.subscribe(on_finished=lambda _p, _ok, _m: finished_evt.set())
    with patch("services.llama_downloader.download_and_extract_llama_server", side_effect=fake_dl):
        assert mgr.start_download(profile="standard") is True
        # Дублирующий запуск должен быть отклонён
        assert mgr.start_download(profile="standard") is False

        # Ждём обновления прогресса
        for _ in range(50):
            st = mgr.get_state()
            if st["current_bytes"] == 50:
                break
            threading.Event().wait(0.02)

        st = mgr.get_state()
        assert st["is_running"] is True
        assert st["profile"] == "standard"
        assert st["current_bytes"] == 50
        assert st["total_bytes"] == 100

        gate.set()
        assert finished_evt.wait(timeout=3.0)

        end_st = mgr.get_state()
        assert end_st["is_running"] is False
        assert end_st["last_success"] is False
        assert "обрыв соединения" in end_st["last_message"]


def test_download_cleans_stale_binaries_preserves_prismml_and_cudart(tmp_path):
    """Обновление удаляет старые ggml/llama файлы, но сохраняет bin/prismml/, пользовательские файлы и cudart без cudart-архива."""
    from services.llama_downloader import _cleanup_stale_llama_binaries

    # Подготовка старых файлов, подпапки prismml и CUDA runtime
    (tmp_path / "ggml-cpu-ssse3.dll").write_bytes(b"stale")
    (tmp_path / "llama-batched.exe").write_bytes(b"stale")
    (tmp_path / "mtmd.dll").write_bytes(b"stale")
    (tmp_path / ".gitkeep").write_bytes(b"")
    (tmp_path / "custom_user_note.txt").write_text("keep", encoding="utf-8")
    (tmp_path / "cudart64_12.dll").write_bytes(b"keep_cuda")
    (tmp_path / "cublas64_12.dll").write_bytes(b"keep_cublas")
    (tmp_path / "cublasLt64_12.dll").write_bytes(b"keep_cublasLt")

    prism_dir = tmp_path / "prismml"
    prism_dir.mkdir()
    (prism_dir / "llama-server.exe").write_bytes(b"prism_exe")
    (prism_dir / "ggml-cuda.dll").write_bytes(b"prism_dll")

    # 1. Без cudart-архива: старые llama/ggml удаляются, cudart и prismml сохраняются
    removed = _cleanup_stale_llama_binaries(tmp_path, include_cudart=False)
    assert removed == 3
    assert not (tmp_path / "ggml-cpu-ssse3.dll").exists()
    assert not (tmp_path / "llama-batched.exe").exists()
    assert not (tmp_path / "mtmd.dll").exists()
    assert (tmp_path / ".gitkeep").is_file()
    assert (tmp_path / "custom_user_note.txt").is_file()
    assert (tmp_path / "cudart64_12.dll").is_file()
    assert (tmp_path / "cublas64_12.dll").is_file()
    assert (tmp_path / "cublasLt64_12.dll").is_file()
    assert (prism_dir / "llama-server.exe").is_file()
    assert (prism_dir / "ggml-cuda.dll").is_file()

    # 2. С cudart-архивом (include_cudart=True): старые cudart/cublas тоже очищаются, prismml не трогается
    removed_cuda = _cleanup_stale_llama_binaries(tmp_path, include_cudart=True)
    assert removed_cuda == 3
    assert not (tmp_path / "cudart64_12.dll").exists()
    assert not (tmp_path / "cublas64_12.dll").exists()
    assert not (tmp_path / "cublasLt64_12.dll").exists()
    assert (prism_dir / "llama-server.exe").is_file()

    # 3. Полный прогон download_and_extract_llama_server удаляет старый файл перед распаковкой нового
    (tmp_path / "ggml-cpu-old.dll").write_bytes(b"stale_before_dl")
    fake_zip_bytes = io.BytesIO()
    with zipfile.ZipFile(fake_zip_bytes, "w") as zf:
        zf.writestr("llama-server.exe", b"MZ" + b"\x00" * 2048)
        zf.writestr("ggml-cuda.dll", b"DLL" + b"\x00" * 1024)

    def mock_download_file(url, dest_path, progress=None):
        dest_path.write_bytes(fake_zip_bytes.getvalue())

    with patch("services.llama_downloader.fetch_release_assets", return_value=("b12939", MOCK_ASSETS)), \
         patch("services.llama_downloader.download_file", side_effect=mock_download_file), \
         patch("services.llama_downloader.verify_llama_server_binary", return_value=(True, "b12939")):
        ok, _ = download_and_extract_llama_server(target_dir=tmp_path, vendor="nvidia")
        assert ok is True
        assert not (tmp_path / "ggml-cpu-old.dll").exists()
        assert (tmp_path / "llama-server.exe").is_file()
        assert (prism_dir / "llama-server.exe").is_file()


def test_download_file_sha256_verification_and_resume(tmp_path):
    """Проверка SHA256: успех, докачка 206, удаление битого .part при несовпадении, игнор не-SHA256 ETag."""
    import hashlib
    from services.llama_downloader import ChecksumMismatchError, download_file

    class FakeResp:
        def __init__(self, data: bytes, status: int = 200, headers: dict | None = None):
            self._io = io.BytesIO(data)
            self.status = status
            self.headers = headers or {"Content-Length": str(len(data))}

        def read(self, size):
            return self._io.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    full_data = b"GGUF_HEAD_" + (b"Z" * 1024)
    full_sha = hashlib.sha256(full_data).hexdigest()

    # 1. Точный expected_sha256 -> успех
    dest1 = tmp_path / "m1.gguf"
    with patch("urllib.request.urlopen", return_value=FakeResp(full_data)):
        download_file("https://example.com/m1.gguf", dest1, expected_sha256=full_sha)
    assert dest1.read_bytes() == full_data

    # 2. Докачка 206 с X-Linked-ETag, .part.meta.json и Content-Range
    dest2 = tmp_path / "m2.gguf"
    part2 = dest2.with_suffix(".gguf.part")
    meta2 = part2.with_name(part2.name + ".meta.json")
    part2.write_bytes(full_data[:200])
    import json
    meta2.write_text(
        json.dumps({"etag": f'"{full_sha}"', "total_bytes": len(full_data), "sha256": full_sha}),
        encoding="utf-8",
    )
    resp2 = FakeResp(
        full_data[200:],
        status=206,
        headers={
            "Content-Length": str(len(full_data) - 200),
            "Content-Range": f"bytes 200-{len(full_data) - 1}/{len(full_data)}",
            "X-Linked-ETag": f'"{full_sha}"',
        },
    )
    with patch("urllib.request.urlopen", return_value=resp2):
        download_file("https://example.com/m2.gguf", dest2, verify_etag_sha256=True)
    assert dest2.read_bytes() == full_data
    assert not part2.exists()
    assert not meta2.exists()

    # 3. Несовпадение SHA256 -> ChecksumMismatchError без ретраев, .part удаляется
    dest3 = tmp_path / "m3.gguf"
    part3 = dest3.with_suffix(".gguf.part")
    attempts = [0]

    def mock_open_bad(req, timeout):
        attempts[0] += 1
        return FakeResp(full_data)

    with patch("urllib.request.urlopen", side_effect=mock_open_bad):
        with pytest.raises(ChecksumMismatchError):
            download_file(
                "https://example.com/m3.gguf",
                dest3,
                max_retries=3,
                expected_sha256="0" * 64,
            )
    assert attempts[0] == 1
    assert not dest3.exists()
    assert not part3.exists()

    # 4. Не-SHA256 ETag (например, S3 multipart) не вызывает ложную ошибку; для .gguf проверяется заголовок GGUF
    dest4 = tmp_path / "m4.gguf"
    resp4 = FakeResp(full_data, headers={"Content-Length": str(len(full_data)), "ETag": '"deadbeef-4"'})
    with patch("urllib.request.urlopen", return_value=resp4):
        download_file("https://example.com/m4.gguf", dest4, verify_etag_sha256=True)
    assert dest4.read_bytes() == full_data


def test_download_file_truncated_stream_resumes_206_without_deleting_part(tmp_path):
    """Обрыв потока на 40% (downloaded < total) не удаляет .part и докачивается через 206 Range."""
    import hashlib
    from services.llama_downloader import download_file

    full_data = b"GGUF" + (b"X" * 996)
    full_sha = hashlib.sha256(full_data).hexdigest()
    split_at = 400
    seen_headers = []

    class TruncatedThenResumeResp:
        def __init__(self, data: bytes, status: int, headers: dict):
            self._io = io.BytesIO(data)
            self.status = status
            self.headers = headers

        def read(self, size):
            return self._io.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    call_idx = [0]

    def mock_open(req, timeout):
        call_idx[0] += 1
        seen_headers.append(dict(req.header_items()))
        if call_idx[0] == 1:
            return TruncatedThenResumeResp(
                full_data[:split_at],
                status=200,
                headers={"Content-Length": str(len(full_data)), "ETag": '"cdn-etag-1"'},
            )
        return TruncatedThenResumeResp(
            full_data[split_at:],
            status=206,
            headers={
                "Content-Length": str(len(full_data) - split_at),
                "Content-Range": f"bytes {split_at}-{len(full_data) - 1}/{len(full_data)}",
                "ETag": '"cdn-etag-1"',
            },
        )

    dest = tmp_path / "resumed.gguf"
    with patch("urllib.request.urlopen", side_effect=mock_open), \
         patch("time.sleep", return_value=None) as mock_sleep:
        download_file(
            "https://example.com/resumed.gguf",
            dest,
            max_retries=3,
            retry_delay=0.1,
            expected_sha256=full_sha,
        )

    assert call_idx[0] == 2
    assert mock_sleep.called
    assert seen_headers[1].get("Range") == f"bytes={split_at}-"
    assert seen_headers[1].get("If-range") == '"cdn-etag-1"'
    assert dest.read_bytes() == full_data


def test_download_file_200_instead_of_206_resets_part_and_etag_change(tmp_path):
    """Ответ 200 вместо 206 перезаписывает .part с 0; смена ETag при 206 сбрасывает .part."""
    import hashlib
    import json
    from services.llama_downloader import download_file

    full_data = b"GGUF" + (b"N" * 512)
    full_sha = hashlib.sha256(full_data).hexdigest()

    class FakeResp:
        def __init__(self, data: bytes, status: int = 200, headers: dict | None = None):
            self._io = io.BytesIO(data)
            self.status = status
            self.headers = headers or {}

        def read(self, size):
            return self._io.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    # 1. Сервер вернул 200 вместо 206 (проигнорировал Range / сработал If-Range) -> файл не дублируется
    dest1 = tmp_path / "reset200.gguf"
    part1 = dest1.with_suffix(".gguf.part")
    meta1 = part1.with_name(part1.name + ".meta.json")
    part1.write_bytes(b"OLD_STALE_PREFIX" * 10)
    meta1.write_text(json.dumps({"etag": '"old-etag"', "total_bytes": len(full_data)}), encoding="utf-8")

    with patch(
        "urllib.request.urlopen",
        return_value=FakeResp(
            full_data,
            status=200,
            headers={"Content-Length": str(len(full_data)), "ETag": '"new-etag"'},
        ),
    ):
        download_file("https://example.com/reset200.gguf", dest1, expected_sha256=full_sha)
    assert dest1.read_bytes() == full_data

    # 2. Смена ETag в 206 -> .part сбрасывается и на следующей попытке качается с 0
    dest2 = tmp_path / "etag_change.gguf"
    part2 = dest2.with_suffix(".gguf.part")
    meta2 = part2.with_name(part2.name + ".meta.json")
    part2.write_bytes(b"OLD" * 50)
    meta2.write_text(json.dumps({"etag": '"etag-v1"', "total_bytes": len(full_data)}), encoding="utf-8")

    attempts = [0]

    def mock_open_etag_change(req, timeout):
        attempts[0] += 1
        if attempts[0] == 1:
            return FakeResp(
                full_data[150:],
                status=206,
                headers={
                    "Content-Length": str(len(full_data) - 150),
                    "Content-Range": f"bytes 150-{len(full_data) - 1}/{len(full_data)}",
                    "ETag": '"etag-v2"',
                },
            )
        return FakeResp(
            full_data,
            status=200,
            headers={"Content-Length": str(len(full_data)), "ETag": '"etag-v2"'},
        )

    with patch("urllib.request.urlopen", side_effect=mock_open_etag_change), \
         patch("time.sleep", return_value=None):
        download_file(
            "https://example.com/etag_change.gguf",
            dest2,
            max_retries=3,
            retry_delay=0.1,
            expected_sha256=full_sha,
        )
    assert attempts[0] == 2
    assert dest2.read_bytes() == full_data


def test_download_file_redirect_captures_x_linked_etag_and_proxy_fallback(tmp_path):
    """
    Проверяет:
    1) _RedirectHeaderCaptureHandler сохраняет X-Linked-ETag до редиректа на CDN;
    2) При отсутствии SHA-256 (прокси без X-Linked-ETag) проверяются магические байты b'GGUF'.
    """
    import urllib.request
    from services.llama_downloader import (
        ChecksumMismatchError,
        _RedirectHeaderCaptureHandler,
        download_file,
    )

    captured = {}
    handler = _RedirectHeaderCaptureHandler(captured)
    orig_req = urllib.request.Request("https://huggingface.co/repo/resolve/main/model.gguf")
    redirected = handler.redirect_request(
        orig_req,
        None,
        302,
        "Found",
        {"X-Linked-ETag": f'"{"a" * 64}"', "X-Repo-Commit": "deadbeef"},
        "https://us.aws.cdn.hf.co/xet-bridge-us/abcdef",
    )
    assert redirected is not None
    assert captured["X-Linked-ETag"] == f'"{"a" * 64}"'
    assert captured["X-Repo-Commit"] == "deadbeef"

    class FakeResp:
        def __init__(self, data: bytes):
            self._io = io.BytesIO(data)
            self.status = 200
            self.headers = {"Content-Length": str(len(data))}

        def read(self, size):
            return self._io.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    # Прокси без ETag и X-Linked-ETag, но файл не GGUF (например HTML-заглушка) -> ChecksumMismatchError
    bad_dest = tmp_path / "html_proxy.gguf"
    with patch("urllib.request.urlopen", return_value=FakeResp(b"<html>502 Bad Gateway</html>")):
        with pytest.raises(ChecksumMismatchError):
            download_file("https://mirror.example.com/model.gguf", bad_dest, verify_etag_sha256=True)
    assert not bad_dest.exists()


def test_curated_gguf_models_have_valid_sha256():
    """Все модели стартового каталога CURATED_GGUF_MODELS содержат валидный 64-hex sha256."""
    import re
    from ui.dialogs.gguf_catalog_dialog import CURATED_GGUF_MODELS

    assert len(CURATED_GGUF_MODELS) >= 8
    for item in CURATED_GGUF_MODELS:
        sha = str(item.get("sha256") or "")
        assert re.fullmatch(r"[0-9a-f]{64}", sha), f"Invalid sha256 for {item.get('id')}: {sha!r}"


def test_adaptive_concurrency_controller_aimd():
    """Проверяет AIMD-регулятор: плавный рост при увеличении скорости и резкое снижение при ошибках."""
    from services.llama_downloader import _AdaptiveConcurrencyController

    now_val = [0.0]

    def fake_monotonic():
        return now_val[0]

    with patch("time.monotonic", side_effect=fake_monotonic):
        ctrl = _AdaptiveConcurrencyController(max_workers=6, initial_workers=2, eval_interval=0.2)
        assert ctrl.current_workers == 2
        now_val[0] = 0.25
        ctrl.record_bytes(100_000)
        assert ctrl.maybe_adjust() == 3  # 2 -> 3
        now_val[0] = 0.50
        ctrl.record_bytes(200_000)
        assert ctrl.maybe_adjust() == 4  # +100% скорость -> 3 -> 4
        # Ошибка -> немедленное снижение вдвое (MD) и ограничение потолка при серии ошибок
        assert ctrl.record_error() == 2
        assert ctrl.record_error() == 1
        assert ctrl.max_workers == 3


def test_download_file_multipart_parallel_pause_resume_and_fallback(tmp_path):
    """
    Проверяет умную многопоточную загрузку:
    1) Параллельное скачивание чанков через 206 Range с проверкой SHA-256;
    2) Пауза с сохранением completed_chunks в .part.meta.json и докачка только оставшихся чанков;
    3) Автоматический фолбэк в 1 поток, если сервер не поддерживает 206 Range.
    """
    import hashlib
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from services.llama_downloader import download_file

    payload = b"GGUF" + (b"P" * (128 * 1024 - 4))  # 128 KB
    valid_sha = hashlib.sha256(payload).hexdigest()
    requested_ranges = []
    req_lock = threading.Lock()
    pause_after_first_chunk = threading.Event()
    cancel_evt = threading.Event()
    support_range = {"enabled": True}

    class _MultipartHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            range_hdr = self.headers.get("Range")
            if support_range["enabled"] and range_hdr and range_hdr.startswith("bytes="):
                spec = range_hdr.split("=", 1)[1]
                start_s, end_s = spec.split("-", 1)
                start = int(start_s)
                end = int(end_s) if end_s else (len(payload) - 1)
                end = min(end, len(payload) - 1)
                part = payload[start : end + 1]
                with req_lock:
                    requested_ranges.append((start, end))
                self.send_response(206)
                self.send_header("Content-Length", str(len(part)))
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                self.send_header("ETag", f'"{valid_sha}"')
                self.send_header("X-Linked-ETag", f'"{valid_sha}"')
                self.end_headers()
                self.wfile.write(part)
                self.wfile.flush()
                if pause_after_first_chunk.is_set() and start >= 64 * 1024:
                    cancel_evt.set()
                return

            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("ETag", f'"{valid_sha}"')
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MultipartHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        base_url = f"http://127.0.0.1:{srv.server_port}/model.gguf"

        # 1. Полное параллельное скачивание (чанки по 32 КБ)
        dest1 = tmp_path / "mp_full.gguf"
        progress_points = []
        download_file(
            url=base_url,
            dest_path=dest1,
            progress_callback=lambda c, tot: progress_points.append((c, tot)),
            expected_sha256=valid_sha,
            adaptive_multipart=True,
            max_connections=4,
            multipart_threshold_bytes=1024,
            chunk_size_bytes=32 * 1024,
        )
        assert dest1.read_bytes() == payload
        assert progress_points and progress_points[-1] == (len(payload), len(payload))
        assert not dest1.with_suffix(".gguf.part").exists()

        # 2. Пауза посреди многопоточной загрузки и докачка только оставшихся чанков
        requested_ranges.clear()
        pause_after_first_chunk.set()
        dest2 = tmp_path / "mp_resume.gguf"
        with pytest.raises(InterruptedError):
            download_file(
                url=base_url,
                dest_path=dest2,
                cancel_event=cancel_evt,
                expected_sha256=valid_sha,
                adaptive_multipart=True,
                max_connections=2,
                multipart_threshold_bytes=1024,
                chunk_size_bytes=32 * 1024,
            )
        part2 = dest2.with_suffix(".gguf.part")
        meta2 = part2.with_name(part2.name + ".meta.json")
        assert part2.is_file()
        meta_obj = json.loads(meta2.read_text(encoding="utf-8"))
        assert len(meta_obj["completed_chunks"]) >= 1

        pause_after_first_chunk.clear()
        cancel_evt.clear()
        requested_ranges.clear()
        download_file(
            url=base_url,
            dest_path=dest2,
            expected_sha256=valid_sha,
            adaptive_multipart=True,
            max_connections=4,
            multipart_threshold_bytes=1024,
            chunk_size_bytes=32 * 1024,
        )
        assert dest2.read_bytes() == payload
        # На докачке не запрашивались уже завершённые чанки
        assert len(requested_ranges) < 5

        # 3. Сервер не поддерживает 206 -> фолбэк в 1 поток
        support_range["enabled"] = False
        dest3 = tmp_path / "fallback_200.gguf"
        download_file(
            url=base_url,
            dest_path=dest3,
            expected_sha256=valid_sha,
            adaptive_multipart=True,
            max_connections=4,
            multipart_threshold_bytes=1024,
            chunk_size_bytes=32 * 1024,
        )
        assert dest3.read_bytes() == payload
    finally:
        srv.shutdown()



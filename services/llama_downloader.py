"""
services/llama_downloader.py
============================
Автозагрузчик и валидатор локального бинарника llama-server.exe для NeonRoute.
Определяет тип видеокарты (NVIDIA CUDA / AMD Vulkan / Intel / CPU),
находит актуальные Windows x64 сборки в GitHub Releases llama.cpp,
скачивает и распаковывает в bin/, проверяя работоспособность.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Callable

import config

logger = logging.getLogger("NeonRoute.LlamaDownloader")

GITHUB_API_RELEASES_LATEST = "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest"
GITHUB_API_RELEASES_LIST = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=5"
USER_AGENT = "NeonRoute-LlamaDownloader"

SERVER_PROFILES: Dict[str, Dict[str, Any]] = {
    "standard": {
        "label": "llama.cpp (основной)",
        "releases_latest": GITHUB_API_RELEASES_LATEST,
        "releases_list": GITHUB_API_RELEASES_LIST,
        "target_dir": config.LOCAL_BIN_DIR,
    },
    "prismml": {
        "label": "PrismML llama.cpp (PTQ1_0 / Ternary-Bonsai)",
        "releases_latest": "https://api.github.com/repos/PrismML-Eng/llama.cpp/releases/latest",
        "releases_list": "https://api.github.com/repos/PrismML-Eng/llama.cpp/releases?per_page=5",
        "target_dir": getattr(config, "CUSTOM_BIN_PRISM_DIR", config.LOCAL_BIN_DIR / "prismml"),
    },
}


def get_profile_config(profile: str = "standard") -> Dict[str, Any]:
    """Возвращает конфигурацию профиля сервера ('standard' или 'prismml')."""
    return SERVER_PROFILES.get(profile, SERVER_PROFILES["standard"])


def is_llama_server_installed(target_dir: Optional[Path] = None, profile: str = "standard") -> bool:
    """
    Проверяет наличие рабочего llama-server.exe в целевой папке профиля (bin/ или bin/prismml/).
    Если обнаружен ggml-cuda.dll, обязательно проверяет наличие cudart64_*.dll И cublas64_*.dll
    (рядом с бинарником или в основном bin/).
    """
    prof_cfg = get_profile_config(profile)
    bin_dir = target_dir or prof_cfg["target_dir"]
    exe_path = bin_dir / "llama-server.exe"
    if not (exe_path.is_file() and exe_path.stat().st_size > 1024):
        return False

    cuda_backend = bin_dir / "ggml-cuda.dll"
    if cuda_backend.is_file():
        has_cudart = any(bin_dir.glob("cudart64_*.dll")) or any(config.LOCAL_BIN_DIR.glob("cudart64_*.dll"))
        has_cublas = any(bin_dir.glob("cublas64_*.dll")) or any(config.LOCAL_BIN_DIR.glob("cublas64_*.dll"))
        if not (has_cudart and has_cublas):
            return False

    return True


def resolve_required_build(vendor: Optional[str] = None) -> str:
    """
    Определяет необходимый тип сборки llama.cpp:
    - vendor == 'nvidia' -> 'cuda'
    - vendor in ('amd', 'intel') -> 'vulkan'
    - иначе / без GPU -> 'cpu'
    """
    if vendor:
        v = str(vendor).lower().strip()
        if any(x in v for x in ("nvidia", "cuda", "geforce", "rtx", "gtx", "quadro", "tesla")):
            return "cuda"
        if any(x in v for x in ("amd", "radeon", "intel", "arc", "vulkan")):
            return "vulkan"
        return "cpu"

    try:
        from services.layer_budgeter import LayerBudgeter
        profile = LayerBudgeter.detect_hardware_kv_profile()
        v = profile.get("vendor", "unknown").lower()
        vram = profile.get("vram_total_mb", 0)
        if v == "nvidia" and vram > 512:
            return "cuda"
        elif v in ("amd", "intel") and vram > 512:
            return "vulkan"
        else:
            return "cpu"
    except Exception as e:
        logger.debug(f"[LlamaDownloader] Ошибка автодетекта вендора: {e}")
        return "cpu"


def fetch_release_assets(timeout: int = 10, profile: str = "standard") -> Tuple[str, List[Dict[str, Any]]]:
    """
    Получает список релизных ассетов llama.cpp через GitHub REST API для заданного профиля.
    Корректно обрабатывает пустые релизы (например, метаданные v1.0.0),
    обращаясь к списку последних релизов.
    """
    prof_cfg = get_profile_config(profile)
    latest_url = prof_cfg["releases_latest"]
    list_url = prof_cfg["releases_list"]
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github.v3+json"}

    # 1. Попытка releases/latest
    try:
        req = urllib.request.Request(latest_url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assets = data.get("assets", [])
            win_count = sum(1 for a in assets if "win" in a.get("name", "").lower() and "x64" in a.get("name", "").lower())
            if win_count > 0:
                tag = data.get("tag_name", "latest")
                logger.info(f"[LlamaDownloader] ({profile}) Найден релиз {tag} ({len(assets)} ассетов).")
                return tag, assets
    except Exception as e:
        logger.debug(f"[LlamaDownloader] ({profile}) releases/latest fallback: {e}")

    # 2. Попытка releases (список)
    req = urllib.request.Request(list_url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        releases = json.loads(resp.read().decode("utf-8"))
        if not isinstance(releases, list):
            raise RuntimeError(f"Неожиданный ответ GitHub API: {releases}")

        for r in releases:
            assets = r.get("assets", [])
            win_assets = [
                a for a in assets
                if "win" in a.get("name", "").lower()
                and "x64" in a.get("name", "").lower()
                and "arm64" not in a.get("name", "").lower()
            ]
            if win_assets:
                tag = r.get("tag_name", "unknown")
                logger.info(f"[LlamaDownloader] Выбран релиз {tag} с Windows x64 сборками ({len(win_assets)} файлов).")
                return tag, assets

    raise RuntimeError("Не удалось найти подходящий релиз llama.cpp с Windows x64 ассетами.")


def select_download_urls(
    assets: List[Dict[str, Any]],
    build_type: str,
    cpu_avx2: Optional[bool] = None,
) -> List[Tuple[str, str]]:
    """
    Выбирает URL ассетов для скачивания в зависимости от типа сборки (cuda / vulkan / cpu).
    Возвращает список кортежей [(имя_файла, url_скачивания), ...].
    """
    if cpu_avx2 is None:
        try:
            from services.layer_budgeter import LayerBudgeter
            cpu_avx2 = LayerBudgeter.has_cpu_avx2()
        except Exception:
            cpu_avx2 = True

    x64_assets = [
        a for a in assets
        if "win" in a.get("name", "").lower()
        and "x64" in a.get("name", "").lower()
        and "arm64" not in a.get("name", "").lower()
    ]

    selected: List[Tuple[str, str]] = []

    if build_type == "cuda":
        # Ищем cuda-12.4 (наиболее универсальная) или любую cuda
        cuda_main = [a for a in x64_assets if "cuda-12.4" in a["name"].lower() and "cudart" not in a["name"].lower()]
        if not cuda_main:
            cuda_main = [a for a in x64_assets if "cuda" in a["name"].lower() and "cudart" not in a["name"].lower()]

        if cuda_main:
            chosen_main = cuda_main[0]
            selected.append((chosen_main["name"], chosen_main["browser_download_url"]))

            # Ищем соответствующий cudart архив (CUDA runtime DLLs)
            ver_tag = "12.4" if "12.4" in chosen_main["name"] else "cuda"
            cudart = [a for a in x64_assets if "cudart" in a["name"].lower() and ver_tag in a["name"].lower()]
            if cudart:
                selected.append((cudart[0]["name"], cudart[0]["browser_download_url"]))
        else:
            logger.warning("[LlamaDownloader] CUDA сборка не найдена, fallback на Vulkan/CPU.")
            build_type = "vulkan"

    if build_type == "vulkan":
        vulkan_assets = [a for a in x64_assets if "vulkan" in a["name"].lower()]
        if vulkan_assets:
            selected.append((vulkan_assets[0]["name"], vulkan_assets[0]["browser_download_url"]))
        else:
            logger.warning("[LlamaDownloader] Vulkan сборка не найдена, fallback на CPU.")
            build_type = "cpu"

    if build_type == "cpu" or not selected:
        if cpu_avx2 is False:
            candidates = [
                a for a in x64_assets
                if "cuda" not in a["name"].lower()
                and "avx2" not in a["name"].lower()
                and "avx512" not in a["name"].lower()
            ]
            chosen = None
            noavx = [a for a in candidates if "noavx" in a["name"].lower() or "no-avx" in a["name"].lower()]
            if noavx:
                chosen = noavx[0]
            else:
                avx = [a for a in candidates if "avx" in a["name"].lower()]
                if avx:
                    chosen = avx[0]
                else:
                    cpu_neutral = [a for a in candidates if "cpu" in a["name"].lower()]
                    if cpu_neutral:
                        chosen = cpu_neutral[0]
                    elif candidates:
                        chosen = candidates[0]
            if chosen:
                selected.append((chosen["name"], chosen["browser_download_url"]))
        else:
            cpu_assets = [a for a in x64_assets if ("avx2" in a["name"].lower() or "cpu" in a["name"].lower()) and "cuda" not in a["name"].lower()]
            if cpu_assets:
                selected.append((cpu_assets[0]["name"], cpu_assets[0]["browser_download_url"]))
            elif x64_assets:
                selected.append((x64_assets[0]["name"], x64_assets[0]["browser_download_url"]))

    return selected


def download_file(
    url: str,
    dest_path: Path,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    timeout: int = 60,
    max_retries: int = 3,
    retry_delay: float = 2.0,
    cancel_event: Optional[Any] = None,
) -> None:
    """
    Скачивает файл по прямой ссылке с таймаутом 60 сек, поддержкой докачки (Range/206)
    и до 3 повторных попыток при сетевых сбоях.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = dest_path.with_suffix(dest_path.suffix + ".part")

    last_error: Optional[Exception] = None

    for attempt in range(1, max_retries + 1):
        try:
            if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                raise InterruptedError("Загрузка отменена пользователем.")
            existing_bytes = temp_path.stat().st_size if temp_path.exists() else 0
            headers = {"User-Agent": USER_AGENT}
            if existing_bytes > 0:
                headers["Range"] = f"bytes={existing_bytes}-"

            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status_code = getattr(resp, "status", getattr(resp, "code", 200))
                content_len = resp.headers.get("Content-Length")
                total_len = int(content_len) if content_len else 0

                if status_code == 206:
                    mode = "ab"
                    downloaded = existing_bytes
                    total = existing_bytes + total_len
                else:
                    mode = "wb"
                    downloaded = 0
                    total = total_len

                with open(temp_path, mode) as out_f:
                    while True:
                        if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                            raise InterruptedError("Загрузка отменена пользователем.")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        downloaded += len(chunk)
                        if progress_callback:
                            progress_callback(downloaded, total)

            if dest_path.exists():
                dest_path.unlink()
            temp_path.replace(dest_path)
            return

        except Exception as e:
            if isinstance(e, InterruptedError) or (cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)()):
                raise InterruptedError("Загрузка отменена пользователем.")
            last_error = e
            logger.warning(
                f"[LlamaDownloader] Ошибка скачивания {dest_path.name} (попытка {attempt}/{max_retries}): {e}"
            )
            if attempt < max_retries:
                time.sleep(retry_delay)
            else:
                break

    if last_error:
        raise last_error


def extract_binaries(zip_path: Path, target_dir: Path) -> int:
    """Распаковывает только исполняемые файлы и библиотеки (.exe, .dll) в target_dir."""
    target_dir.mkdir(parents=True, exist_ok=True)
    extracted_count = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            fname = Path(member.filename).name
            suffix = fname.lower()
            if suffix.endswith(".exe") or suffix.endswith(".dll"):
                # Извлекаем напрямую в target_dir без вложенных путей
                dest_file = target_dir / fname
                with zf.open(member) as source_f, open(dest_file, "wb") as out_f:
                    shutil.copyfileobj(source_f, out_f)
                extracted_count += 1

    return extracted_count


def verify_llama_server_binary(target_dir: Path) -> Tuple[bool, str]:
    """
    Проверяет валидность скачанного llama-server.exe запуском с флагом --version.
    Если присутствует ggml-cuda.dll, проверяет наличие библиотек CUDA (cudart64_*.dll, cublas64_*.dll)
    и (если видеокарта NVIDIA) что llama-server.exe --list-devices не возвращает (none).
    """
    exe_path = target_dir / "llama-server.exe"
    if not exe_path.is_file():
        return False, "Файл llama-server.exe не найден в целевой директории."

    cuda_backend = target_dir / "ggml-cuda.dll"
    if cuda_backend.is_file():
        has_cudart = any(target_dir.glob("cudart64_*.dll"))
        has_cublas = any(target_dir.glob("cublas64_*.dll"))
        if not (has_cudart and has_cublas):
            return False, "Сборка CUDA неполная: отсутствуют cudart64_*.dll или cublas64_*.dll"

    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    env = os.environ.copy()
    env["PATH"] = f"{str(target_dir)}{os.pathsep}{env.get('PATH', '')}"

    try:
        res = subprocess.run(
            [str(exe_path), "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
            cwd=str(target_dir),
            env=env,
            creationflags=flags,
        )
        if res.returncode in (3221225501, -1073741795):
            return False, "Сборка llama-server требует инструкции CPU AVX2 (ошибка 0xC000001D), которые не поддерживаются вашим процессором."
        output = (res.stdout or res.stderr or "").strip()
        if not (res.returncode == 0 or "version:" in output.lower() or "llama" in output.lower()):
            return False, f"Ошибка выполнения llama-server.exe --version: {output[:80]}"
        ver_info = output.splitlines()[0] if output else "OK"
    except Exception as e:
        logger.warning(f"[LlamaDownloader] Ошибка валидации llama-server.exe: {e}")
        return False, str(e)

    # Пробный вызов --list-devices для всех типов сборок (не только CUDA)
    try:
        dev_res = subprocess.run(
            [str(exe_path), "--list-devices"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
            cwd=str(target_dir),
            env=env,
            creationflags=flags,
        )
        if dev_res.returncode in (3221225501, -1073741795):
            return False, "Сборка llama-server требует инструкции CPU AVX2 (ошибка 0xC000001D), которые не поддерживаются вашим процессором."

        dev_out = (dev_res.stdout or dev_res.stderr or "").strip()
        if cuda_backend.is_file():
            is_nvidia = False
            try:
                from services.layer_budgeter import LayerBudgeter
                profile = LayerBudgeter.detect_hardware_kv_profile()
                is_nvidia = profile.get("vendor", "").lower() == "nvidia"
            except Exception:
                pass

            if is_nvidia:
                if "(none)" in dev_out.lower() or "available devices: (none)" in dev_out.lower():
                    return False, "CUDA сборка не видит GPU устройств: Available devices: (none)"
    except Exception as e:
        logger.debug(f"[LlamaDownloader] Проверка --list-devices пропущена: {e}")

    return True, ver_info


def download_and_extract_llama_server(
    target_dir: Optional[Path] = None,
    vendor: Optional[str] = None,
    progress_callback: Optional[Callable[[str, int, int], None]] = None,
    profile: str = "standard",
) -> Tuple[bool, str]:
    """
    Главная функция: определяет сборку под конфигурацию ПК, скачивает архивы для профиля
    ('standard' или 'prismml'), распаковывает в target_dir и проверяет запуск.
    """
    prof_cfg = get_profile_config(profile)
    dest_dir = target_dir or prof_cfg["target_dir"]
    dest_dir.mkdir(parents=True, exist_ok=True)

    build_type = resolve_required_build(vendor)
    logger.info(f"[LlamaDownloader] ({profile}) Целевая сборка: {build_type.upper()} -> {dest_dir}")

    try:
        tag, assets = fetch_release_assets(profile=profile)
    except Exception as e:
        return False, f"Ошибка доступа к GitHub Releases ({profile}): {e}"

    urls = select_download_urls(assets, build_type)
    if not urls:
        return False, f"Не удалось найти URL для сборки {build_type} в релизе {tag}"

    cache_dir = Path(tempfile.gettempdir()) / "neonroute_llama_download"
    cache_dir.mkdir(parents=True, exist_ok=True)

    def _download_and_extract_archives(target_urls: List[Tuple[str, str]], status_suffix: str = "") -> Tuple[bool, str]:
        downloaded_archives: List[Tuple[str, Path]] = []
        for asset_name, url in target_urls:
            local_archive = cache_dir / asset_name
            logger.info(f"[LlamaDownloader] Загрузка {asset_name}{status_suffix} ...")
            if progress_callback:
                progress_callback(f"Загрузка {asset_name}{status_suffix}...", 0, 100)

            def _prog(cur, tot, aname=asset_name):
                if progress_callback:
                    progress_callback(f"Загрузка {aname}{status_suffix}...", cur, tot)

            try:
                download_file(url, local_archive, _prog)
                downloaded_archives.append((asset_name, local_archive))
            except Exception as e:
                return False, f"Ошибка при скачивании {asset_name}: {e}"

        for asset_name, local_archive in downloaded_archives:
            logger.info(f"[LlamaDownloader] Распаковка {asset_name}{status_suffix} ...")
            if progress_callback:
                progress_callback(f"Распаковка {asset_name}{status_suffix}...", 0, 100)
            try:
                extract_binaries(local_archive, dest_dir)
            except Exception as e:
                return False, f"Ошибка при распаковке {asset_name}: {e}"
        return True, ""

    ok_dl, err_dl = _download_and_extract_archives(urls)
    if not ok_dl:
        return False, err_dl

    # Проверка бинарника
    ok, ver_info = verify_llama_server_binary(dest_dir)

    # Автоматический откат с vulkan на cpu без AVX2 при ошибке 0xC000001D
    if not ok and build_type == "vulkan" and "0xC000001D" in ver_info:
        logger.warning(
            f"[LlamaDownloader] Vulkan сборка вызвала ошибку 0xC000001D (отсутствует AVX2). "
            f"Выполняется автоматический откат на CPU сборку без AVX2..."
        )
        for dll_file in dest_dir.glob("*.dll"):
            try:
                dll_file.unlink()
            except Exception as e:
                logger.debug(f"[LlamaDownloader] Ошибка очистки DLL {dll_file.name}: {e}")

        fallback_urls = select_download_urls(assets, "cpu", cpu_avx2=False)
        if not fallback_urls:
            return False, f"llama-server не поддерживает AVX2 (0xC000001D), но подходящая CPU-сборка без AVX2 не найдена в релизе {tag}"

        ok_fb, err_fb = _download_and_extract_archives(fallback_urls, " (CPU без AVX2)")
        if not ok_fb:
            return False, err_fb

        ok, ver_info = verify_llama_server_binary(dest_dir)

    if ok:
        return True, f"llama-server успешно установлен ({ver_info})"
    else:
        return False, f"llama-server установлен, но не прошел проверку запуска: {ver_info}"

"""
services/llama_downloader.py
============================
Автозагрузчик и валидатор локального бинарника llama-server.exe для NeonRoute.
Определяет тип видеокарты (NVIDIA CUDA / AMD Vulkan / Intel / CPU),
находит актуальные Windows x64 сборки в GitHub Releases llama.cpp,
скачивает и распаковывает в bin/, проверяя работоспособность.
"""

import collections
import concurrent.futures
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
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


_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)
_CONTENT_RANGE_416_RE = re.compile(r"^bytes\s+\*/(\d+)$", re.IGNORECASE)


class ChecksumMismatchError(ValueError):
    """Исключение при несовпадении контрольной суммы SHA256 скачанного файла."""


class _IncompleteDownloadError(IOError):
    """Внутреннее исключение при обрыве потока до получения всех Content-Length байт."""


def _normalize_sha256(value: Optional[str]) -> Optional[str]:
    """Нормализует 64-символьный hex SHA256 или возвращает None."""
    if not value:
        return None
    cleaned = str(value).strip().strip('"').strip("'")
    if _SHA256_HEX_RE.match(cleaned):
        return cleaned.lower()
    return None


def _extract_hf_sha256_from_headers(headers: Any) -> Optional[str]:
    """Извлекает SHA256 LFS-файла из заголовков ответа HuggingFace (X-Linked-ETag / ETag)."""
    if not headers:
        return None
    for header_name in ("X-Linked-ETag", "ETag"):
        candidate = _normalize_sha256(headers.get(header_name))
        if candidate:
            return candidate
    return None


def _parse_content_range(header_val: Optional[str]) -> Optional[Tuple[int, int, Optional[int]]]:
    """Парсит заголовок Content-Range: bytes start-end/total -> (start, end, total|None)."""
    if not header_val:
        return None
    m = _CONTENT_RANGE_RE.match(str(header_val).strip())
    if not m:
        return None
    start = int(m.group(1))
    end = int(m.group(2))
    total = int(m.group(3)) if m.group(3) != "*" else None
    return start, end, total


def _parse_416_total(header_val: Optional[str]) -> Optional[int]:
    """Парсит Content-Range: bytes */total из ответа 416 Range Not Satisfiable."""
    if not header_val:
        return None
    m = _CONTENT_RANGE_416_RE.match(str(header_val).strip())
    return int(m.group(1)) if m else None


def _part_meta_path(temp_path: Path) -> Path:
    return temp_path.with_name(temp_path.name + ".meta.json")


def _load_part_meta(meta_path: Path) -> Optional[Dict[str, Any]]:
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _save_part_meta(meta_path: Path, data: Dict[str, Any]) -> None:
    try:
        tmp_meta = meta_path.with_name(meta_path.name + ".tmp")
        tmp_meta.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp_meta.replace(meta_path)
    except Exception as e:
        logger.debug(f"[LlamaDownloader] Не удалось сохранить метаданные .part ({meta_path.name}): {e}")


def _cleanup_part_files(temp_path: Path, meta_path: Path) -> None:
    for p in (temp_path, meta_path):
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass


class _RedirectHeaderCaptureHandler(urllib.request.HTTPRedirectHandler):
    """Перехватывает X-Linked-ETag и X-Repo-Commit из ответа 302/307 до перехода на CDN."""

    def __init__(self, captured: Dict[str, str]):
        super().__init__()
        self._captured = captured

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if headers:
            for key in ("X-Linked-ETag", "X-Repo-Commit"):
                val = headers.get(key)
                if val and key not in self._captured:
                    self._captured[key] = str(val).strip()
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_url_capturing_redirects(
    req: urllib.request.Request,
    timeout: int,
    captured_headers: Dict[str, str],
):
    """Открывает URL, перехватывая заголовки редиректа (совместимо с моками urllib.request.urlopen)."""
    urlopen_fn = urllib.request.urlopen
    if getattr(urlopen_fn, "__module__", "") != "urllib.request":
        return urlopen_fn(req, timeout=timeout)
    opener = urllib.request.build_opener(_RedirectHeaderCaptureHandler(captured_headers))
    return opener.open(req, timeout=timeout)


def _compute_file_sha256(
    path: Path,
    cancel_event: Optional[Any] = None,
    chunk_size: int = 1024 * 1024,
) -> str:
    """Потоково вычисляет SHA256 файла с поддержкой отмены через cancel_event."""
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                raise InterruptedError("Загрузка отменена пользователем.")
            chunk = f.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def _verify_completed_file(
    temp_path: Path,
    meta_path: Path,
    dest_path: Path,
    target_sha256: Optional[str],
    cancel_event: Optional[Any] = None,
) -> None:
    """Проверяет целостность полностью скачанного .part-файла и переносит его в dest_path."""
    if target_sha256:
        actual_sha256 = _compute_file_sha256(temp_path, cancel_event=cancel_event)
        if actual_sha256 != target_sha256:
            logger.error(
                f"[LlamaDownloader] Ошибка проверки SHA-256 для {dest_path.name}: "
                f"ожидалось {target_sha256[:12]}…, получено {actual_sha256[:12]}…. "
                f"Повреждённый .part-файл удалён."
            )
            _cleanup_part_files(temp_path, meta_path)
            raise ChecksumMismatchError(
                f"Контрольная сумма SHA256 не совпадает для {dest_path.name} "
                f"(ожидалось {target_sha256[:12]}…, получено {actual_sha256[:12]}…). "
                f"Повреждённый .part-файл удалён."
            )
        logger.info(f"[LlamaDownloader] SHA-256 подтверждён ({target_sha256[:12]}…) | {dest_path.name}")
    else:
        logger.warning(
            f"[LlamaDownloader] SHA-256 недоступен для {dest_path.name}; "
            f"проверка выполнена по размеру файла."
        )
        if dest_path.suffix.lower() == ".gguf":
            with open(temp_path, "rb") as f:
                magic = f.read(4)
            if magic != b"GGUF":
                logger.error(
                    f"[LlamaDownloader] Повреждённый GGUF {dest_path.name}: "
                    f"ожидался заголовок b'GGUF', получено {magic!r}. .part-файл удалён."
                )
                _cleanup_part_files(temp_path, meta_path)
                raise ChecksumMismatchError(
                    f"Файл {dest_path.name} повреждён (отсутствует заголовок GGUF). "
                    f"Повреждённый .part-файл удалён."
                )

    if dest_path.exists():
        dest_path.unlink()
    temp_path.replace(dest_path)
    try:
        meta_path.unlink(missing_ok=True)
    except Exception:
        pass


class _AdaptiveConcurrencyController:
    """
    AIMD-регулятор числа параллельных потоков скачивания под текущую пропускную способность сети.
    Стартует с 2 потоков, плавно наращивает при росте скорости (+12% и выше) и снижает вдвое при ошибках/429/503.
    """

    def __init__(
        self,
        max_workers: int = 6,
        initial_workers: int = 2,
        eval_interval: float = 2.0,
    ):
        self.max_workers = max(1, int(max_workers))
        self.current_workers = max(1, min(self.max_workers, int(initial_workers)))
        self.eval_interval = max(0.2, float(eval_interval))
        self._lock = threading.Lock()
        self._window_bytes = 0
        self._window_errors = 0
        self._window_start = time.monotonic()
        self._prev_speed_bps: Optional[float] = None
        self.last_speed_bps: float = 0.0
        self._cooldown_until = 0.0
        self._error_burst = 0
        self._peak_workers_before_error = self.max_workers

    def record_bytes(self, nbytes: int) -> None:
        if nbytes <= 0:
            return
        with self._lock:
            self._window_bytes += nbytes

    def record_error(self) -> int:
        """Регистрирует сетевую ошибку/429/таймаут, снижает потоки вдвое (MD) и ограничивает потолок при серии сбоев."""
        with self._lock:
            self._window_errors += 1
            if self._error_burst == 0:
                self._peak_workers_before_error = self.current_workers
            self._error_burst += 1
            if self._error_burst >= 2 and self._peak_workers_before_error >= 3:
                self.max_workers = max(2, min(self.max_workers, self._peak_workers_before_error - 1))
            self.current_workers = max(1, self.current_workers // 2)
            self._prev_speed_bps = None
            self._cooldown_until = time.monotonic() + (self.eval_interval * 2.0)
            self._window_bytes = 0
            self._window_start = time.monotonic()
            return self.current_workers

    def maybe_adjust(self) -> int:
        """Периодически пересчитывает целевое число потоков на основе измеренной скорости."""
        now = time.monotonic()
        with self._lock:
            elapsed = now - self._window_start
            if elapsed < self.eval_interval:
                return self.current_workers

            speed_bps = self._window_bytes / max(0.001, elapsed)
            self.last_speed_bps = speed_bps
            errors = self._window_errors
            self._window_bytes = 0
            self._window_errors = 0
            self._window_start = now

            if errors > 0:
                self.current_workers = max(1, self.current_workers // 2)
                self._prev_speed_bps = None
                self._cooldown_until = now + (self.eval_interval * 2.0)
                return self.current_workers

            if now < self._cooldown_until:
                return self.current_workers

            self._error_burst = 0
            if self._prev_speed_bps is None:
                if self.current_workers < self.max_workers and speed_bps > 0:
                    self.current_workers += 1
                self._prev_speed_bps = speed_bps
            elif speed_bps >= self._prev_speed_bps * 1.12:
                if self.current_workers < self.max_workers:
                    self.current_workers += 1
                self._prev_speed_bps = speed_bps
            else:
                self._prev_speed_bps = max(self._prev_speed_bps * 0.9, speed_bps)

            return self.current_workers


def _probe_multipart_support(
    url: str,
    timeout: int,
    explicit_sha256: Optional[str],
    verify_etag_sha256: bool,
    multipart_threshold_bytes: int,
) -> Optional[Dict[str, Any]]:
    """
    Проверяет поддержку Range/206 и полный размер файла через Range: bytes=0-0.
    Возвращает метаданные для многопоточной загрузки или None (fallback на 1 поток).
    """
    headers = {"User-Agent": USER_AGENT, "Range": "bytes=0-0"}
    req = urllib.request.Request(url, headers=headers)
    captured_redirect_headers: Dict[str, str] = {}
    try:
        with _open_url_capturing_redirects(req, timeout, captured_redirect_headers) as resp:
            status_code = getattr(resp, "status", getattr(resp, "code", 200))
            if status_code != 206:
                logger.info(
                    f"[LlamaDownloader] Сервер вернул {status_code} на Range-пробу (многопоточность не поддерживается)"
                )
                return None
            cr_raw = resp.headers.get("Content-Range") if resp.headers else None
            parsed_cr = _parse_content_range(cr_raw)
            if parsed_cr is None:
                logger.warning(f"[LlamaDownloader] Range-проба: некорректный Content-Range={cr_raw!r} -> 1 поток")
                return None
            cr_start, _cr_end, total = parsed_cr
            if cr_start != 0 or total is None or total < multipart_threshold_bytes:
                return None

            target_sha256 = explicit_sha256
            if target_sha256 is None and verify_etag_sha256:
                target_sha256 = (
                    _normalize_sha256(captured_redirect_headers.get("X-Linked-ETag"))
                    or _extract_hf_sha256_from_headers(resp.headers)
                )

            resp_etag = ""
            if resp.headers and resp.headers.get("ETag"):
                resp_etag = str(resp.headers.get("ETag")).strip()
            elif captured_redirect_headers.get("X-Linked-ETag"):
                resp_etag = str(captured_redirect_headers["X-Linked-ETag"]).strip()

            return {
                "total_bytes": total,
                "etag": resp_etag,
                "sha256": target_sha256,
            }
    except Exception as e:
        logger.warning(f"[LlamaDownloader] Ошибка Range-пробы (откат на 1 поток): {e}")
        return None


def _download_file_multipart(
    url: str,
    dest_path: Path,
    temp_path: Path,
    meta_path: Path,
    probe_info: Dict[str, Any],
    progress_callback: Optional[Callable[[int, int], None]],
    timeout: int,
    max_retries: int,
    retry_delay: float,
    cancel_event: Optional[Any],
    max_connections: int,
    chunk_size_bytes: int,
    extra_meta: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Умная многопоточная загрузка файла чанками с динамическим AIMD-подбором числа потоков,
    независимыми файловыми дескрипторами (seek+write) и сохранением карты чанков для паузы/докачки.
    """
    total = int(probe_info["total_bytes"])
    probe_etag = str(probe_info.get("etag") or "")
    target_sha256 = probe_info.get("sha256")
    chunk_size = max(1024, int(chunk_size_bytes))

    part_meta = _load_part_meta(meta_path)
    can_resume = (
        temp_path.is_file()
        and temp_path.stat().st_size == total
        and part_meta is not None
        and part_meta.get("total_bytes") == total
        and isinstance(part_meta.get("completed_chunks"), list)
        and int(part_meta.get("chunk_size") or 0) == chunk_size
        and (not probe_etag or not part_meta.get("etag") or part_meta.get("etag") == probe_etag)
    )

    persisted_extra: Dict[str, Any] = {"url": url}
    if isinstance(part_meta, dict):
        for k in ("repo_id", "model_title", "url"):
            if part_meta.get(k):
                persisted_extra[k] = part_meta[k]
    if isinstance(extra_meta, dict):
        for k, v in extra_meta.items():
            if v:
                persisted_extra[k] = v

    def _build_meta_payload(chunks: List[int]) -> Dict[str, Any]:
        payload = dict(persisted_extra)
        payload.update({
            "etag": probe_etag,
            "total_bytes": total,
            "sha256": target_sha256 or "",
            "chunk_size": chunk_size,
            "completed_chunks": chunks,
        })
        return payload

    if can_resume:
        completed_set = {int(i) for i in part_meta["completed_chunks"]}
    else:
        _cleanup_part_files(temp_path, meta_path)
        try:
            with open(temp_path, "wb") as f:
                if total > 0:
                    f.seek(total - 1)
                    f.write(b"\x00")
        except OSError as disk_err:
            logger.error(
                f"[LlamaDownloader] Ошибка диска при предвыделении {temp_path.name} ({total} байт): {disk_err}"
            )
            _cleanup_part_files(temp_path, meta_path)
            raise
        completed_set = set()
        _save_part_meta(meta_path, _build_meta_payload([]))

    all_chunks: List[Tuple[int, int, int]] = []
    offset = 0
    idx = 0
    while offset < total:
        end = min(total - 1, offset + chunk_size - 1)
        all_chunks.append((idx, offset, end))
        offset = end + 1
        idx += 1

    pending_queue: collections.deque = collections.deque()
    completed_bytes = 0
    for c_idx, c_start, c_end in all_chunks:
        if c_idx in completed_set:
            completed_bytes += (c_end - c_start + 1)
        else:
            pending_queue.append((c_idx, c_start, c_end, 0))

    if not pending_queue:
        _verify_completed_file(temp_path, meta_path, dest_path, target_sha256, cancel_event=cancel_event)
        return

    controller = _AdaptiveConcurrencyController(max_workers=max_connections, initial_workers=min(2, max_connections))
    state_lock = threading.Lock()
    in_flight_bytes: Dict[int, int] = {}
    last_error: Optional[Exception] = None
    fatal_error: Optional[Exception] = None
    last_meta_save = time.monotonic()

    def _emit_progress() -> None:
        if not progress_callback:
            return
        with state_lock:
            cur_bytes = completed_bytes + sum(in_flight_bytes.values())
        progress_callback(min(total, cur_bytes), total)

    def _download_chunk(c_idx: int, c_start: int, c_end: int) -> int:
        if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
            raise InterruptedError("Загрузка отменена пользователем.")
        expected_len = c_end - c_start + 1
        headers = {"User-Agent": USER_AGENT, "Range": f"bytes={c_start}-{c_end}"}
        if probe_etag:
            headers["If-Range"] = probe_etag

        req = urllib.request.Request(url, headers=headers)
        captured: Dict[str, str] = {}
        written = 0
        with _open_url_capturing_redirects(req, timeout, captured) as resp:
            status_code = getattr(resp, "status", getattr(resp, "code", 200))
            if status_code != 206:
                raise _IncompleteDownloadError(
                    f"Сервер вернул {status_code} вместо 206 для чанка {c_idx} ({c_start}-{c_end})."
                )
            cr_raw = resp.headers.get("Content-Range") if resp.headers else None
            parsed_cr = _parse_content_range(cr_raw)
            if parsed_cr is None or parsed_cr[0] != c_start or (parsed_cr[2] is not None and parsed_cr[2] != total):
                raise _IncompleteDownloadError(f"Некорректный Content-Range для чанка {c_idx}: {cr_raw!r}")

            with open(temp_path, "r+b") as out_f:
                out_f.seek(c_start)
                while written < expected_len:
                    if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                        raise InterruptedError("Загрузка отменена пользователем.")
                    to_read = min(65536, expected_len - written)
                    chunk = resp.read(to_read)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    written += len(chunk)
                    controller.record_bytes(len(chunk))
                    with state_lock:
                        in_flight_bytes[c_idx] = written
                    _emit_progress()

        if written != expected_len:
            raise _IncompleteDownloadError(f"Чанк {c_idx} оборван: {written}/{expected_len} байт.")
        return expected_len

    _emit_progress()
    logger.info(
        f"[LlamaDownloader] Режим: многопоточный (AIMD старт={controller.current_workers}, макс={max_connections}) | "
        f"{dest_path.name} | {total / (1024 * 1024):.1f} МБ | чанков={len(pending_queue)}/{len(all_chunks)} | "
        f"resume={can_resume} | sha256={'да' if target_sha256 else 'нет'}"
    )

    last_logged_workers = controller.current_workers
    active_futures: Dict[concurrent.futures.Future, Tuple[int, int, int, int]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, max_connections)) as executor:
        while pending_queue or active_futures:
            if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                break
            if fatal_error is not None:
                break

            target_workers = controller.maybe_adjust()
            if target_workers != last_logged_workers:
                if target_workers > last_logged_workers:
                    logger.info(
                        f"[LlamaDownloader] AIMD: потоки {last_logged_workers} -> {target_workers} "
                        f"(скорость {controller.last_speed_bps / (1024 * 1024):.1f} МБ/с) | {dest_path.name}"
                    )
                last_logged_workers = target_workers
            while pending_queue and len(active_futures) < target_workers:
                if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                    break
                c_idx, c_start, c_end, attempt_no = pending_queue.popleft()
                fut = executor.submit(_download_chunk, c_idx, c_start, c_end)
                active_futures[fut] = (c_idx, c_start, c_end, attempt_no)

            if not active_futures:
                break

            done, _ = concurrent.futures.wait(
                active_futures.keys(),
                timeout=0.25,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for fut in done:
                c_idx, c_start, c_end, attempt_no = active_futures.pop(fut)
                with state_lock:
                    in_flight_bytes.pop(c_idx, None)
                try:
                    chunk_len = fut.result()
                    with state_lock:
                        completed_set.add(c_idx)
                        completed_bytes += chunk_len
                    now_ts = time.monotonic()
                    if now_ts - last_meta_save >= 0.5 or not pending_queue:
                        _save_part_meta(meta_path, _build_meta_payload(sorted(completed_set)))
                        last_meta_save = now_ts
                    _emit_progress()
                except InterruptedError:
                    pending_queue.appendleft((c_idx, c_start, c_end, attempt_no))
                except Exception as exc:
                    last_error = exc
                    new_w = controller.record_error()
                    last_logged_workers = new_w
                    next_attempt = attempt_no + 1
                    logger.warning(
                        f"[LlamaDownloader] Ошибка чанка {c_idx} ({dest_path.name}, "
                        f"попытка {next_attempt}/{max_retries}, потоки->{new_w}): {exc}"
                    )
                    if next_attempt < max_retries:
                        backoff = min(8.0, retry_delay * (2 ** attempt_no))
                        if cancel_event is not None and hasattr(cancel_event, "wait"):
                            if cancel_event.wait(backoff):
                                break
                        else:
                            time.sleep(backoff)
                        pending_queue.append((c_idx, c_start, c_end, next_attempt))
                    else:
                        logger.error(
                            f"[LlamaDownloader] Критическая ошибка чанка {c_idx} ({dest_path.name}): "
                            f"исчерпаны {max_retries} попытки ({exc})"
                        )
                        fatal_error = exc
                        break

    _save_part_meta(meta_path, _build_meta_payload(sorted(completed_set)))

    if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
        raise InterruptedError("Загрузка отменена пользователем.")
    if fatal_error is not None:
        raise fatal_error
    if last_error is not None and len(completed_set) < len(all_chunks):
        raise last_error

    _verify_completed_file(temp_path, meta_path, dest_path, target_sha256, cancel_event=cancel_event)


def download_file(
    url: str,
    dest_path: Path,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    timeout: int = 60,
    max_retries: int = 3,
    retry_delay: float = 2.0,
    cancel_event: Optional[Any] = None,
    expected_sha256: Optional[str] = None,
    verify_etag_sha256: bool = False,
    adaptive_multipart: bool = False,
    max_connections: int = 6,
    multipart_threshold_bytes: int = 16 * 1024 * 1024,
    chunk_size_bytes: int = 8 * 1024 * 1024,
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Скачивает файл по прямой ссылке с поддержкой безопасной докачки (Range/If-Range/Content-Range),
    sidecar-метаданных .part.meta.json, перехватом X-Linked-ETag до 302-редиректа,
    опциональной умной многопоточностью (AIMD), экспоненциальными повторами и проверкой SHA256.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    meta_path = _part_meta_path(temp_path)

    last_error: Optional[Exception] = None
    explicit_sha256 = _normalize_sha256(expected_sha256)

    if adaptive_multipart and max_connections > 1:
        if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
            raise InterruptedError("Загрузка отменена пользователем.")
        probe_info = _probe_multipart_support(
            url=url,
            timeout=timeout,
            explicit_sha256=explicit_sha256,
            verify_etag_sha256=verify_etag_sha256,
            multipart_threshold_bytes=multipart_threshold_bytes,
        )
        if probe_info is not None:
            _download_file_multipart(
                url=url,
                dest_path=dest_path,
                temp_path=temp_path,
                meta_path=meta_path,
                probe_info=probe_info,
                progress_callback=progress_callback,
                timeout=timeout,
                max_retries=max_retries,
                retry_delay=retry_delay,
                cancel_event=cancel_event,
                max_connections=max_connections,
                chunk_size_bytes=chunk_size_bytes,
                extra_meta=metadata,
            )
            return
        logger.info(f"[LlamaDownloader] Режим: однопоточный (Range/порог не активен) | {dest_path.name}")

    for attempt in range(1, max_retries + 1):
        try:
            if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                raise InterruptedError("Загрузка отменена пользователем.")

            existing_bytes = 0
            part_meta = _load_part_meta(meta_path)
            if temp_path.exists():
                if part_meta is None or not isinstance(part_meta.get("total_bytes"), int):
                    logger.warning(
                        f"[LlamaDownloader] Для {temp_path.name} отсутствуют или повреждены .meta.json — сброс .part."
                    )
                    _cleanup_part_files(temp_path, meta_path)
                    part_meta = None
                else:
                    existing_bytes = temp_path.stat().st_size

            headers = {"User-Agent": USER_AGENT}
            if existing_bytes > 0:
                headers["Range"] = f"bytes={existing_bytes}-"
                if part_meta and part_meta.get("etag"):
                    headers["If-Range"] = str(part_meta["etag"])

            req = urllib.request.Request(url, headers=headers)
            captured_redirect_headers: Dict[str, str] = {}
            target_sha256 = explicit_sha256

            try:
                resp_ctx = _open_url_capturing_redirects(req, timeout, captured_redirect_headers)
            except urllib.error.HTTPError as http_err:
                if http_err.code == 416 and existing_bytes > 0:
                    total_416 = _parse_416_total(
                        http_err.headers.get("Content-Range") if http_err.headers else None
                    )
                    expected_total_meta = part_meta.get("total_bytes") if part_meta else None
                    final_total_416 = total_416 if total_416 is not None else expected_total_meta
                    if final_total_416 is not None and existing_bytes == final_total_416:
                        sha_for_416 = target_sha256 or (
                            _normalize_sha256(part_meta.get("sha256")) if part_meta else None
                        )
                        _verify_completed_file(
                            temp_path, meta_path, dest_path, sha_for_416, cancel_event=cancel_event
                        )
                        return
                    logger.warning(
                        f"[LlamaDownloader] HTTP 416 для {dest_path.name} "
                        f"(existing={existing_bytes}, total={final_total_416}) — сброс .part."
                    )
                    _cleanup_part_files(temp_path, meta_path)
                    last_error = http_err
                    if attempt < max_retries:
                        time.sleep(min(8.0, retry_delay * (2 ** (attempt - 1))))
                        continue
                    raise
                raise

            with resp_ctx as resp:
                status_code = getattr(resp, "status", getattr(resp, "code", 200))
                content_len_hdr = resp.headers.get("Content-Length") if resp.headers else None
                content_len = int(content_len_hdr) if content_len_hdr else 0

                if target_sha256 is None and verify_etag_sha256:
                    target_sha256 = (
                        _normalize_sha256(captured_redirect_headers.get("X-Linked-ETag"))
                        or _extract_hf_sha256_from_headers(resp.headers)
                    )

                resp_etag = ""
                if resp.headers and resp.headers.get("ETag"):
                    resp_etag = str(resp.headers.get("ETag")).strip()
                elif captured_redirect_headers.get("X-Linked-ETag"):
                    resp_etag = str(captured_redirect_headers["X-Linked-ETag"]).strip()

                if status_code == 206:
                    cr_raw = resp.headers.get("Content-Range") if resp.headers else None
                    parsed_cr = _parse_content_range(cr_raw)
                    if parsed_cr is None:
                        logger.warning(
                            f"[LlamaDownloader] Ответ 206 без валидного Content-Range ({cr_raw!r}) — сброс .part."
                        )
                        _cleanup_part_files(temp_path, meta_path)
                        last_error = _IncompleteDownloadError("Некорректный Content-Range в ответе 206.")
                        if attempt < max_retries:
                            time.sleep(min(8.0, retry_delay * (2 ** (attempt - 1))))
                            continue
                        raise last_error

                    cr_start, _cr_end, cr_total = parsed_cr
                    total = cr_total if cr_total is not None else (existing_bytes + content_len)
                    meta_total = part_meta.get("total_bytes") if part_meta else None
                    meta_etag = str(part_meta.get("etag") or "") if part_meta else ""

                    cr_mismatch = cr_start != existing_bytes
                    total_mismatch = meta_total is not None and total > 0 and meta_total != total
                    etag_mismatch = bool(meta_etag and resp_etag and meta_etag != resp_etag)
                    if cr_mismatch or total_mismatch or etag_mismatch:
                        logger.warning(
                            f"[LlamaDownloader] Несовпадение параметров докачки 206 для {dest_path.name} "
                            f"(start={cr_start}/{existing_bytes}, total={total}/{meta_total}, "
                            f"etag_match={not etag_mismatch}) — сброс .part."
                        )
                        _cleanup_part_files(temp_path, meta_path)
                        last_error = _IncompleteDownloadError("Ревизия или смещение .part не совпадает.")
                        if attempt < max_retries:
                            time.sleep(min(8.0, retry_delay * (2 ** (attempt - 1))))
                            continue
                        raise last_error

                    mode = "ab"
                    downloaded = existing_bytes
                else:
                    if existing_bytes > 0:
                        logger.info(
                            f"[LlamaDownloader] Сервер вернул {status_code} вместо 206 для {dest_path.name} — "
                            f"перезапись .part с начала."
                        )
                    mode = "r+b" if temp_path.exists() else "wb"
                    downloaded = 0
                    total = content_len

                meta_payload: Dict[str, Any] = {"url": url}
                if isinstance(part_meta, dict):
                    for k in ("repo_id", "model_title", "url"):
                        if part_meta.get(k):
                            meta_payload[k] = part_meta[k]
                if isinstance(metadata, dict):
                    for k, v in metadata.items():
                        if v:
                            meta_payload[k] = v
                meta_payload.update({
                    "etag": resp_etag,
                    "total_bytes": total,
                    "sha256": target_sha256 or "",
                })
                _save_part_meta(meta_path, meta_payload)

                with open(temp_path, mode) as out_f:
                    if mode == "r+b":
                        out_f.seek(0)
                        out_f.truncate(0)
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

            if total > 0 and downloaded < total:
                raise _IncompleteDownloadError(
                    f"Поток оборван до завершения: получено {downloaded} из {total} байт."
                )
            if total > 0 and downloaded > total:
                _cleanup_part_files(temp_path, meta_path)
                raise _IncompleteDownloadError(
                    f"Получено больше байт, чем ожидалось ({downloaded} > {total}). .part удалён."
                )

            _verify_completed_file(
                temp_path, meta_path, dest_path, target_sha256, cancel_event=cancel_event
            )
            return

        except Exception as e:
            if isinstance(e, InterruptedError) or (
                cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)()
            ):
                raise InterruptedError("Загрузка отменена пользователем.")
            if isinstance(e, ChecksumMismatchError):
                raise
            last_error = e
            logger.warning(
                f"[LlamaDownloader] Ошибка скачивания {dest_path.name} "
                f"(попытка {attempt}/{max_retries}): {e}"
            )
            if attempt < max_retries:
                backoff = min(8.0, retry_delay * (2 ** (attempt - 1)))
                if cancel_event is not None and hasattr(cancel_event, "wait"):
                    cancel_event.wait(backoff)
                else:
                    time.sleep(backoff)
            else:
                break

    if last_error:
        logger.error(
            f"[LlamaDownloader] Загрузка {dest_path.name} провалена после {max_retries} попыток: {last_error}"
        )
        raise last_error


def _cleanup_stale_llama_binaries(target_dir: Path, include_cudart: bool = False) -> int:
    """
    Удаляет устаревшие бинарники и DLL llama.cpp только в корне target_dir,
    не затрагивая подпапки (например, bin/prismml/) и пользовательские файлы.
    CUDA runtime DLL (cudart64_*, cublas64_*, cublasLt64_*) удаляются только при include_cudart=True.
    """
    if not target_dir.is_dir():
        return 0

    removed = 0
    for item in target_dir.iterdir():
        if not item.is_file():
            continue
        name = item.name.lower()
        is_llama_bin = (
            (name.startswith("llama-") and (name.endswith(".exe") or name.endswith(".dll")))
            or name in ("llama.exe", "llama.dll", "mtmd.dll", "libomp.dll")
            or (name.startswith("ggml") and (name.endswith(".dll") or name.endswith(".exe")))
        )
        is_cudart_bin = include_cudart and (
            (name.startswith("cudart64_") or name.startswith("cublas64_") or name.startswith("cublaslt64_"))
            and name.endswith(".dll")
        )
        if not (is_llama_bin or is_cudart_bin):
            continue
        try:
            item.unlink()
            removed += 1
        except Exception as e:
            logger.debug(f"[LlamaDownloader] Не удалось удалить устаревший файл {item.name}: {e}")
    if removed:
        logger.info(f"[LlamaDownloader] Очищено устаревших файлов в {target_dir}: {removed}")
    return removed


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


def format_llama_download_error(exc: BaseException, stage: str = "download", asset_name: str = "") -> str:
    """Классифицирует ошибку загрузки/распаковки llama-server в понятное сообщение для пользователя."""
    target_label = f" ({asset_name})" if asset_name else ""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (403, 429):
            return f"GitHub временно ограничил запросы (HTTP {exc.code}). Попробуйте повторить загрузку через несколько минут."
        return f"Сервер GitHub вернул ошибку HTTP {exc.code}{target_label}: {exc.reason}"
    if isinstance(exc, (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionResetError, ConnectionAbortedError, ConnectionRefusedError)):
        return f"Не удалось скачать движок с GitHub{target_label} (обрыв соединения или таймаут). Проверьте сеть и повторите попытку."
    if isinstance(exc, zipfile.BadZipFile):
        return f"Скачанный архив{target_label} повреждён или загружен не полностью. Повторите загрузку."
    if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 32:
        return "Файл llama-server.exe занят работающим процессом. Остановите LLM-сервер и повторите обновление."
    if isinstance(exc, OSError):
        if getattr(exc, "errno", None) == errno.ENOSPC or getattr(exc, "winerror", None) == 112:
            return "Недостаточно свободного места на диске для скачивания или распаковки движка."
        return f"Ошибка файловой системы при этапе '{stage}'{target_label}: {exc}"
    if stage == "download":
        return f"Ошибка при скачивании{target_label}: {exc}"
    if stage == "extract":
        return f"Ошибка при распаковке{target_label}: {exc}"
    return f"Ошибка на этапе '{stage}'{target_label}: {exc}"


def _record_download_failure(stage: str, exc_or_msg: Any, exc_obj: Optional[BaseException] = None) -> None:
    """Фиксирует ошибку загрузки в лог и буфер баг-репорта."""
    logger.error(f"[LlamaDownloader] FAILED stage={stage} error={exc_or_msg}", exc_info=exc_obj is not None)
    try:
        from services.bug_report_service import record_last_error
        import traceback as _tb
        tb_str = "".join(_tb.format_exception(type(exc_obj), exc_obj, exc_obj.__traceback__)) if exc_obj else ""
        record_last_error(
            summary=f"LlamaDownloader ({stage}): {exc_or_msg}",
            traceback_text=tb_str,
            source="llama_downloader",
        )
    except Exception:
        pass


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
    t_start = time.perf_counter()
    prof_cfg = get_profile_config(profile)
    dest_dir = target_dir or prof_cfg["target_dir"]
    dest_dir.mkdir(parents=True, exist_ok=True)

    build_type = resolve_required_build(vendor)
    logger.info(f"[LlamaDownloader] START profile={profile} build={build_type.upper()} target={dest_dir}")

    try:
        tag, assets = fetch_release_assets(profile=profile)
    except Exception as e:
        msg = format_llama_download_error(e, stage="fetch")
        _record_download_failure("fetch", msg, e)
        return False, msg

    urls = select_download_urls(assets, build_type)
    if not urls:
        msg = f"Не удалось найти URL для сборки {build_type} в релизе {tag}"
        _record_download_failure("select_assets", msg)
        return False, msg

    logger.info(f"[LlamaDownloader] Resolved release tag={tag} assets={[name for name, _ in urls]}")

    cache_dir = Path(tempfile.gettempdir()) / "neonroute_llama_download"
    cache_dir.mkdir(parents=True, exist_ok=True)

    def _download_and_extract_archives(target_urls: List[Tuple[str, str]], status_suffix: str = "") -> Tuple[bool, str]:
        downloaded_archives: List[Tuple[str, Path]] = []
        for asset_name, url in target_urls:
            local_archive = cache_dir / asset_name
            logger.info(f"[LlamaDownloader] STAGE=download asset={asset_name}{status_suffix} url={url} -> {local_archive}")
            if progress_callback:
                progress_callback(f"Загрузка {asset_name}{status_suffix}...", 0, 100)

            def _prog(cur, tot, aname=asset_name):
                if progress_callback:
                    progress_callback(f"Загрузка {aname}{status_suffix}...", cur, tot)

            t_dl = time.perf_counter()
            try:
                download_file(url, local_archive, _prog)
                dl_sec = max(0.01, time.perf_counter() - t_dl)
                size_mb = (local_archive.stat().st_size / (1024 * 1024)) if local_archive.exists() else 0.0
                logger.info(f"[LlamaDownloader] DOWNLOAD_DONE asset={asset_name} size={size_mb:.1f}MB time={dl_sec:.1f}s speed={size_mb / dl_sec:.1f}MB/s")
                downloaded_archives.append((asset_name, local_archive))
            except Exception as e:
                msg = format_llama_download_error(e, stage="download", asset_name=asset_name)
                _record_download_failure("download", msg, e)
                return False, msg

        has_cudart_archive = any("cudart" in aname.lower() for aname, _ in downloaded_archives)
        _cleanup_stale_llama_binaries(dest_dir, include_cudart=has_cudart_archive)

        for asset_name, local_archive in downloaded_archives:
            logger.info(f"[LlamaDownloader] STAGE=extract asset={asset_name}{status_suffix} -> {dest_dir}")
            if progress_callback:
                progress_callback(f"Распаковка {asset_name}{status_suffix}...", 0, 100)
            try:
                extract_binaries(local_archive, dest_dir)
            except Exception as e:
                msg = format_llama_download_error(e, stage="extract", asset_name=asset_name)
                _record_download_failure("extract", msg, e)
                return False, msg
        return True, ""

    ok_dl, err_dl = _download_and_extract_archives(urls)
    if not ok_dl:
        logger.info(f"[LlamaDownloader] DONE ok=False duration={time.perf_counter() - t_start:.1f}s")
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
            msg = f"llama-server не поддерживает AVX2 (0xC000001D), но подходящая CPU-сборка без AVX2 не найдена в релизе {tag}"
            _record_download_failure("fallback_select", msg)
            return False, msg

        ok_fb, err_fb = _download_and_extract_archives(fallback_urls, " (CPU без AVX2)")
        if not ok_fb:
            return False, err_fb

        ok, ver_info = verify_llama_server_binary(dest_dir)

    total_sec = time.perf_counter() - t_start
    logger.info(f"[LlamaDownloader] DONE ok={ok} duration={total_sec:.1f}s info={ver_info}")
    if ok:
        return True, f"llama-server успешно установлен ({ver_info})"
    else:
        msg = f"llama-server установлен, но не прошел проверку запуска: {ver_info}"
        _record_download_failure("verify", msg)
        return False, msg


class LlamaDownloadManager:
    """
    Потокобезопасный синглтон фоновой загрузки llama-server, независимый от жизненного цикла UI-диалогов.
    Позволяет закрывать и повторно открывать LLMEngineSettingsDialog с восстановлением прогресса/ошибки.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._is_running: bool = False
        self._profile: Optional[str] = None
        self._status_text: str = ""
        self._current_bytes: int = 0
        self._total_bytes: int = 0
        self._last_success: Optional[bool] = None
        self._last_message: Optional[str] = None
        self._progress_listeners: List[Callable[[str, int, int], None]] = []
        self._finished_listeners: List[Callable[[str, bool, str], None]] = []

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "is_running": self._is_running,
                "profile": self._profile,
                "status_text": self._status_text,
                "current_bytes": self._current_bytes,
                "total_bytes": self._total_bytes,
                "last_success": self._last_success,
                "last_message": self._last_message,
            }

    def subscribe(
        self,
        on_progress: Optional[Callable[[str, int, int], None]] = None,
        on_finished: Optional[Callable[[str, bool, str], None]] = None,
    ) -> None:
        with self._lock:
            if on_progress is not None and on_progress not in self._progress_listeners:
                self._progress_listeners.append(on_progress)
            if on_finished is not None and on_finished not in self._finished_listeners:
                self._finished_listeners.append(on_finished)

    def unsubscribe(
        self,
        on_progress: Optional[Callable[[str, int, int], None]] = None,
        on_finished: Optional[Callable[[str, bool, str], None]] = None,
    ) -> None:
        with self._lock:
            if on_progress is not None and on_progress in self._progress_listeners:
                self._progress_listeners.remove(on_progress)
            if on_finished is not None and on_finished in self._finished_listeners:
                self._finished_listeners.remove(on_finished)

    def start_download(
        self,
        profile: str = "standard",
        target_dir: Optional[Path] = None,
        vendor: Optional[str] = None,
    ) -> bool:
        with self._lock:
            if self._is_running:
                logger.info(f"[LlamaDownloader] SKIP duplicate download (already running: profile={self._profile})")
                return False
            self._is_running = True
            self._profile = profile
            self._status_text = f"Загрузка {profile} с GitHub..."
            self._current_bytes = 0
            self._total_bytes = 0
            self._last_success = None
            self._last_message = None

        def _on_progress(msg: str, cur: int, tot: int) -> None:
            with self._lock:
                self._status_text = msg
                self._current_bytes = int(cur or 0)
                self._total_bytes = int(tot or 0)
                listeners = list(self._progress_listeners)
            for cb in listeners:
                try:
                    cb(msg, cur, tot)
                except Exception:
                    pass

        def _worker() -> None:
            ok = False
            res_str = ""
            try:
                ok, res_str = download_and_extract_llama_server(
                    target_dir=target_dir,
                    vendor=vendor,
                    progress_callback=_on_progress,
                    profile=profile,
                )
            except Exception as exc:
                res_str = format_llama_download_error(exc, stage="worker")
                _record_download_failure("worker", res_str, exc)
                ok = False
            finally:
                with self._lock:
                    self._is_running = False
                    self._last_success = bool(ok)
                    self._last_message = res_str
                    listeners = list(self._finished_listeners)
                for cb in listeners:
                    try:
                        cb(profile, bool(ok), res_str)
                    except Exception:
                        pass

        threading.Thread(target=_worker, daemon=True, name=f"LlamaDownload_{profile}").start()
        return True


_DOWNLOAD_MANAGER: Optional[LlamaDownloadManager] = None
_DOWNLOAD_MANAGER_LOCK = threading.Lock()


def get_llama_download_manager() -> LlamaDownloadManager:
    global _DOWNLOAD_MANAGER
    with _DOWNLOAD_MANAGER_LOCK:
        if _DOWNLOAD_MANAGER is None:
            _DOWNLOAD_MANAGER = LlamaDownloadManager()
        return _DOWNLOAD_MANAGER

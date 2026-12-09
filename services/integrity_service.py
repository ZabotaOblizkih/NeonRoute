"""
services/integrity_service.py
=============================
Единый источник правды (SSOT) для:
- периметра целостности и списка исключений NeonRoute;
- потокового расчёта SHA-256 и канонического aggregate_hash;
- сборки, чтения и атомарной записи release_manifest.json;
- фоновой warn-only проверки локальной целостности;
- загрузки удалённого манифеста с GitHub Releases и 3-way анализа (B, L, R);
- выборочного скачивания и безопасного применения обновлений через TemporaryDirectory.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from utils.file_utils import atomic_write_json

logger = logging.getLogger("NeonRoute.Integrity")

MANIFEST_FILENAME = "release_manifest.json"
SCHEMA_VERSION = 1
GITHUB_REPO = "ZabotaOblizkih/NeonRoute"
TARGET_BRANCH = "ui-fluent-redesign"
CHUNK_SIZE = 131072  # 128 KB

# ---------------------------------------------------------------------------
# Единый периметр целостности и исключения
# ---------------------------------------------------------------------------

RELEASE_ROOT_FILES: Tuple[str, ...] = (
    "main.py",
    "run_mobile_server.py",
    "config.py",
    "server_config.ini",
    "requirements.txt",
    "requirements-voice.txt",
    "run.bat",
    "run_debug.bat",
    "run_llama_server.bat",
    "install.bat",
    "README.md",
    "Agentrules.md",
    "ARCHITECTURE.md",
    "pytest.ini",
)

# Пользовательские / изменяемые файлы не входят в периметр контроля целостности
INTEGRITY_ROOT_FILES: Tuple[str, ...] = tuple(
    f for f in RELEASE_ROOT_FILES if f not in ("server_config.ini",)
)

INTEGRITY_SOURCE_DIRS: Tuple[str, ...] = (
    "core",
    "services",
    "ui",
    "mobile_server",
    "utils",
    "scripts",
    "audio",
    "assets",
)

# Дополнительные каталоги релиза, которые копируются в сборку (включая lorebooks/exports),
# но пользовательские экспортированные файлы не должны вызывать ложных срабатываний.
RELEASE_EXTRA_DIRS: Tuple[str, ...] = (
    "lorebooks",
    "exports",
)

INTEGRITY_DATA_FILES: Tuple[str, ...] = (
    "data/model_presets_catalog.json",
    "data/lora_registry.json",
)

INTEGRITY_DATA_DIRS: Tuple[str, ...] = (
    "data/skill_icons",
)

INTEGRITY_AVATAR_FILES: Tuple[str, ...] = (
    "avatars/assistant.jpg",
    "avatars/engenier.jpg",
    "avatars/RP_chat.jpg",
)

EXCLUDED_TOP_DIRS = {
    "history",
    "outputs",
    "logs",
    "workspace",
    "backgrounds",
    "knowledge_base",
    "characters",
    "exports",
    "lorebooks",
    "bin",
    "models",
    "runtime",
    "wheels",
    "dist",
    "tests",
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".cache",
    ".gemini",
}

EXCLUDED_DIR_NAMES = {
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".git",
}

EXCLUDED_EXACT_FILES = {
    "config.json",
    "server_config.ini",
    MANIFEST_FILENAME,
    "data/art_director_models.json",
    "data/user_personas.json",
    "data/models_cache.json",
    "docs/assets/splash.gif",
}

EXCLUDED_PREFIXES = (
    "data/memory.db",
    "data/cache/",
    "data/kv_slots/",
    "data/vector_memory/",
    "data/update_rollback/",
    "data/update_staging/",
)

ROLLBACK_DIR_REL = "data/update_rollback"
ROLLBACK_META_FILENAME = "rollback_meta.json"
STAGING_DIR_REL = "data/update_staging"
STAGING_META_FILENAME = "staging_meta.json"

EXCLUDED_EXTENSIONS = (".pyc", ".pyo", ".log", ".tmp", ".bak")


def normalize_rel_path(rel_path: str) -> str:
    """Нормализует относительный путь в POSIX-формат без ведущих ./ и /."""
    norm = str(rel_path).replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def is_path_in_integrity_perimeter(rel_path: str) -> bool:
    """
    Возвращает True, если путь входит в периметр контроля целостности
    и не попадает ни под одно правило исключений.
    """
    norm = normalize_rel_path(rel_path)
    if not norm:
        return False

    lower = norm.lower()
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False

    # Защита от self-hashing и небезопасных путей
    if ".." in parts:
        return False

    # Исключённые точные файлы и префиксы
    if lower in EXCLUDED_EXACT_FILES or norm in EXCLUDED_EXACT_FILES:
        return False

    for pref in EXCLUDED_PREFIXES:
        if lower.startswith(pref):
            return False

    # Исключённые директории верхнего уровня и вложенные кэши
    if parts[0].lower() in EXCLUDED_TOP_DIRS:
        return False
    if any(part in EXCLUDED_DIR_NAMES for part in parts):
        return False

    # Исключённые имена/расширения файлов
    filename = parts[-1].lower()
    if filename.startswith("hotfix_"):
        return False
    if any(filename.endswith(ext) for ext in EXCLUDED_EXTENSIONS):
        return False

    # Включаемые пути
    if len(parts) == 1:
        return norm in INTEGRITY_ROOT_FILES

    top = parts[0]
    if top in INTEGRITY_SOURCE_DIRS:
        return True
    if norm in INTEGRITY_DATA_FILES:
        return True
    if any(norm.startswith(d + "/") for d in INTEGRITY_DATA_DIRS):
        return True
    if norm in INTEGRITY_AVATAR_FILES:
        return True

    return False


def collect_integrity_files(root_dir: Path) -> List[Tuple[str, Path]]:
    """
    Сканирует root_dir и возвращает отсортированный по POSIX-пути список
    (rel_path, abs_path) для всех файлов, входящих в периметр целостности.
    """
    root = Path(root_dir).resolve()
    collected: List[Tuple[str, Path]] = []
    if not root.is_dir():
        return collected

    for dirpath, dirnames, filenames in os.walk(root):
        cur_dir = Path(dirpath)
        rel_dir = cur_dir.relative_to(root)
        rel_dir_posix = "" if str(rel_dir) == "." else normalize_rel_path(str(rel_dir))

        # Отсекаем исключённые поддиректории на лету
        pruned: List[str] = []
        for d in dirnames:
            if d in EXCLUDED_DIR_NAMES:
                continue
            cand_rel = f"{rel_dir_posix}/{d}" if rel_dir_posix else d
            top = cand_rel.split("/")[0].lower()
            if top in EXCLUDED_TOP_DIRS:
                continue
            if cand_rel.lower().startswith(("data/cache", "data/kv_slots", "data/vector_memory")):
                continue
            if d.startswith("hotfix_"):
                continue
            pruned.append(d)
        dirnames[:] = sorted(pruned)

        for fname in sorted(filenames):
            rel = f"{rel_dir_posix}/{fname}" if rel_dir_posix else fname
            if is_path_in_integrity_perimeter(rel):
                collected.append((rel, cur_dir / fname))

    collected.sort(key=lambda item: item[0])
    return collected


# ---------------------------------------------------------------------------
# Потоковое хэширование и канонический aggregate_hash
# ---------------------------------------------------------------------------

def compute_file_sha256(file_path: Path, chunk_size: int = CHUNK_SIZE) -> Optional[str]:
    """
    Вычисляет SHA-256 файла в бинарном режиме (rb) чанками.
    Возвращает hex-строку в нижнем регистре или None при отсутствии/ошибке чтения.
    """
    try:
        p = Path(file_path)
        if not p.is_file():
            return None
        hasher = hashlib.sha256()
        with open(p, "rb") as f:
            while True:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest().lower()
    except Exception:
        return None


def compute_aggregate_hash(files_map: Dict[str, Dict[str, Any]]) -> str:
    """
    Вычисляет детерминированный aggregate_hash от канонической UTF-8 строки:
    отсортированные нормализованные POSIX-пути вида f"{rel_path}:{sha256}:{size}\\n".
    Исключает release_manifest.json (защита от самохэширования).
    """
    normalized_entries: List[Tuple[str, str, int]] = []
    for raw_path, meta in files_map.items():
        norm_path = normalize_rel_path(raw_path)
        if not norm_path or norm_path == MANIFEST_FILENAME:
            continue
        sha = str(meta.get("sha256", "")).strip().lower()
        size = int(meta.get("size", 0))
        normalized_entries.append((norm_path, sha, size))

    normalized_entries.sort(key=lambda x: x[0])
    canonical = "".join(f"{path}:{sha}:{size}\n" for path, sha, size in normalized_entries)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest().lower()


# ---------------------------------------------------------------------------
# Манифест: сборка, чтение, запись
# ---------------------------------------------------------------------------

def build_release_manifest(
    root_dir: Path,
    app_version: str,
    target_branch: str = TARGET_BRANCH,
) -> Dict[str, Any]:
    """Формирует словарь release_manifest.json для собранного каталога релиза."""
    files_map: Dict[str, Dict[str, Any]] = {}
    for rel_path, abs_path in collect_integrity_files(root_dir):
        if rel_path == MANIFEST_FILENAME:
            continue
        sha = compute_file_sha256(abs_path)
        if sha is None:
            continue
        size = abs_path.stat().st_size
        files_map[rel_path] = {
            "sha256": sha,
            "size": size,
        }

    agg_hash = compute_aggregate_hash(files_map)
    return {
        "schema_version": SCHEMA_VERSION,
        "app_version": str(app_version),
        "tag": f"v{app_version}",
        "target_branch": target_branch,
        "aggregate_hash": agg_hash,
        "files": files_map,
    }


def load_local_manifest(base_dir: Path) -> Optional[Dict[str, Any]]:
    """Безопасно загружает локальный release_manifest.json, возвращает None при отсутствии/сбое."""
    manifest_path = Path(base_dir) / MANIFEST_FILENAME
    if not manifest_path.is_file():
        return None
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
            return None
        return data
    except Exception as e:
        logger.warning(f"[Integrity] Не удалось прочитать {MANIFEST_FILENAME}: {e}")
        return None


def save_local_manifest(base_dir: Path, manifest: Dict[str, Any]) -> bool:
    """Атомарно сохраняет release_manifest.json в base_dir."""
    manifest_path = Path(base_dir) / MANIFEST_FILENAME
    return atomic_write_json(manifest_path, manifest)


# ---------------------------------------------------------------------------
# Фоновая warn-only проверка локальной целостности
# ---------------------------------------------------------------------------

@dataclass
class StartupIntegrityReport:
    manifest_present: bool
    app_version: Optional[str] = None
    code_version: Optional[str] = None
    expected_aggregate_hash: Optional[str] = None
    checked_count: int = 0
    mismatches: List[Tuple[str, str, str]] = field(default_factory=list)  # (rel_path, actual, expected)
    version_mismatch: Optional[Tuple[str, str]] = None  # (code_version, manifest_version)


_LAST_INTEGRITY_REPORT: Optional[StartupIntegrityReport] = None


def get_last_integrity_report() -> Optional[StartupIntegrityReport]:
    return _LAST_INTEGRITY_REPORT


def set_last_integrity_report(report: StartupIntegrityReport) -> None:
    global _LAST_INTEGRITY_REPORT
    _LAST_INTEGRITY_REPORT = report


def verify_local_integrity(
    base_dir: Path,
    log_warnings: bool = True,
    code_version: Optional[str] = None,
) -> StartupIntegrityReport:
    """
    Выполняет warn-only проверку локальных файлов против release_manifest.json.
    Никогда не бросает исключений и не прерывает запуск приложения.
    """
    try:
        base = Path(base_dir).resolve()
        resolved_code_version = code_version
        if resolved_code_version is None:
            try:
                import config as _cfg
                cfg_base = Path(getattr(_cfg, "BASE_DIR", "")).resolve()
                if base == cfg_base:
                    resolved_code_version = str(
                        getattr(_cfg, "CODE_APP_VERSION", getattr(_cfg, "APP_VERSION", "")) or ""
                    ).strip() or None
            except Exception:
                resolved_code_version = None

        manifest = load_local_manifest(base)
        if manifest is None:
            if log_warnings:
                logger.info(
                    "[Integrity] Локальный release_manifest.json отсутствует — "
                    f"базовый эталон B недоступен (code=v{resolved_code_version or '?'}, warn-only пропуск)."
                )
            report = StartupIntegrityReport(
                manifest_present=False,
                code_version=resolved_code_version,
            )
            set_last_integrity_report(report)
            return report

        files_section = manifest.get("files", {})
        mismatches: List[Tuple[str, str, str]] = []
        checked = 0

        for raw_rel, meta in sorted(files_section.items()):
            rel_path = normalize_rel_path(raw_rel)
            if not is_path_in_integrity_perimeter(rel_path):
                continue
            if not isinstance(meta, dict):
                continue
            expected_sha = str(meta.get("sha256", "")).strip().lower()
            if not expected_sha:
                continue

            checked += 1
            actual_sha = compute_file_sha256(base / rel_path)
            if actual_sha is None:
                mismatches.append((rel_path, "<missing>", expected_sha))
                if log_warnings:
                    logger.warning(
                        f"[HASH MISMATCH] {rel_path}: current=<missing>, expected={expected_sha}"
                    )
            elif actual_sha != expected_sha:
                mismatches.append((rel_path, actual_sha, expected_sha))
                if log_warnings:
                    logger.warning(
                        f"[HASH MISMATCH] {rel_path}: current={actual_sha}, expected={expected_sha}"
                    )

        manifest_ver = str(manifest.get("app_version") or "").strip() or None
        version_mismatch: Optional[Tuple[str, str]] = None
        if resolved_code_version and manifest_ver and resolved_code_version != manifest_ver:
            version_mismatch = (resolved_code_version, manifest_ver)
            if log_warnings:
                logger.warning(
                    f"[Integrity] ⚠️ Рассинхрон версий: код config.py=v{resolved_code_version}, "
                    f"release_manifest.json=v{manifest_ver}. Возможна неполная установка или частичное обновление!"
                )

        agg_hash = manifest.get("aggregate_hash")
        agg_short = str(agg_hash)[:12] if agg_hash else "N/A"
        report = StartupIntegrityReport(
            manifest_present=True,
            app_version=manifest_ver,
            code_version=resolved_code_version,
            expected_aggregate_hash=agg_hash,
            checked_count=checked,
            mismatches=mismatches,
            version_mismatch=version_mismatch,
        )
        if log_warnings:
            if not mismatches and not version_mismatch:
                logger.info(
                    f"[Integrity] Проверка целостности пройдена: {checked} файлов соответствуют эталону "
                    f"(manifest=v{manifest_ver or '?'}, code=v{resolved_code_version or '?'}, agg={agg_short})."
                )
            elif mismatches:
                logger.warning(
                    f"[Integrity] Обнаружены расхождения целостности: {len(mismatches)} из {checked} файлов "
                    f"(manifest=v{manifest_ver or '?'}, code=v{resolved_code_version or '?'})."
                )
        set_last_integrity_report(report)
        return report
    except Exception as e:
        if log_warnings:
            logger.warning(f"[Integrity] Ошибка фоновой проверки целостности (игнорируется): {e}")
        report = StartupIntegrityReport(manifest_present=False)
        set_last_integrity_report(report)
        return report


# ---------------------------------------------------------------------------
# Загрузка удалённого манифеста и 3-way анализ (B, L, R)
# ---------------------------------------------------------------------------

class FileUpdateStatus(str, Enum):
    UPDATE_SAFE = "update_safe"          # B есть, L == B, R != B (или L отсутствует) -> отмечен по умолчанию
    CONFLICT_LOCAL = "conflict_local"    # B есть, L есть, L != B, R != B, L != R -> не отмечен по умолчанию
    NO_BASE_DIFF = "no_base_diff"        # B отсутствует, L != R -> не отмечен по умолчанию (требует выбора)
    UP_TO_DATE = "up_to_date"            # L == R


@dataclass
class ThreeWayFileEntry:
    rel_path: str
    status: FileUpdateStatus
    base_sha: Optional[str]
    local_sha: Optional[str]
    remote_sha: str
    remote_size: int
    default_checked: bool


@dataclass
class ThreeWayReport:
    remote_version: str
    remote_tag: str
    remote_aggregate_hash: str
    local_version: Optional[str]
    local_aggregate_hash: Optional[str]
    base_available: bool
    is_up_to_date: bool
    entries: List[ThreeWayFileEntry] = field(default_factory=list)


UPDATE_CHECK_CONNECT_TIMEOUT = 8.0
UPDATE_CHECK_READ_TIMEOUT = 20.0
DEFAULT_UPDATE_CHECK_TIMEOUT: Tuple[float, float] = (
    UPDATE_CHECK_CONNECT_TIMEOUT,
    UPDATE_CHECK_READ_TIMEOUT,
)
_UPDATE_USER_AGENT = "NeonRoute-Updater"


def _build_update_session(trust_env: bool = True) -> requests.Session:
    """Создаёт HTTP-сессию с повторными попытками для проверки обновлений."""
    session = requests.Session()
    session.trust_env = trust_env
    retry = Retry(
        total=2,
        connect=2,
        read=2,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _http_get_with_retry(
    url: str,
    headers: Dict[str, str],
    timeout: Union[float, Tuple[float, float]],
    cancel_check: Optional[Callable[[], bool]] = None,
) -> requests.Response:
    """
    Выполняет GET-запрос с retry и автоматическим обходом системного прокси,
    если он настроен и вызвал ProxyError или Timeout.
    """
    if cancel_check and cancel_check():
        raise InterruptedError("Проверка обновлений отменена.")

    try:
        with _build_update_session(trust_env=True) as session:
            return session.get(url, headers=headers, timeout=timeout)
    except (requests.exceptions.ProxyError, requests.exceptions.Timeout) as first_err:
        if cancel_check and cancel_check():
            raise InterruptedError("Проверка обновлений отменена.")
        has_proxies = bool(urllib.request.getproxies())
        if not has_proxies:
            raise
        logger.warning(
            "[Integrity] Запрос %s через системный прокси завершился ошибкой (%s); повтор без прокси.",
            url,
            first_err,
        )
        with _build_update_session(trust_env=False) as session:
            return session.get(url, headers=headers, timeout=timeout)


def _format_network_error(exc: Exception, prefix: str = "Сетевая ошибка при проверке обновлений") -> str:
    """Формирует понятное пользователю сообщение об ошибке сети."""
    if isinstance(exc, requests.exceptions.ProxyError):
        return f"{prefix}: ошибка подключения через прокси. Проверьте настройки прокси или VPN."
    if isinstance(exc, requests.exceptions.Timeout):
        return (
            f"{prefix}: превышено время ожидания ответа от GitHub. "
            "Проверьте подключение к интернету, VPN или прокси и повторите попытку."
        )
    if isinstance(exc, requests.exceptions.ConnectionError):
        return f"{prefix}: не удалось установить соединение с GitHub. Проверьте подключение к интернету."
    return f"{prefix}: {exc}"


def _fetch_manifest_direct_fallback(
    repo: str,
    timeout: Union[float, Tuple[float, float]],
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[str]]:
    """
    Резервная загрузка release_manifest.json напрямую через github.com/releases/latest/download/
    в обход api.github.com (на случай таймаута API или rate limit).
    """
    direct_url = f"https://github.com/{repo}/releases/latest/download/{MANIFEST_FILENAME}"
    try:
        resp = _http_get_with_retry(
            direct_url,
            headers={"User-Agent": _UPDATE_USER_AGENT},
            timeout=timeout,
            cancel_check=cancel_check,
        )
        if resp.status_code != 200:
            return None, None, f"Не удалось скачать {MANIFEST_FILENAME}: HTTP {resp.status_code}"
        remote_manifest = resp.json()
        if not isinstance(remote_manifest, dict) or not isinstance(remote_manifest.get("files"), dict):
            return None, None, f"Некорректный формат удалённого {MANIFEST_FILENAME}."
    except InterruptedError as e:
        return None, None, str(e)
    except requests.RequestException as e:
        logger.warning("[Integrity] Fallback-загрузка %s не удалась: %s", direct_url, e)
        return None, None, _format_network_error(e)
    except Exception as e:
        logger.warning("[Integrity] Ошибка разбора fallback-манифеста %s: %s", direct_url, e)
        return None, None, f"Ошибка загрузки {MANIFEST_FILENAME}: {e}"

    tag_name = str(remote_manifest.get("tag") or "").strip()
    app_version = str(remote_manifest.get("app_version") or "").strip()
    zip_name = f"NeonRoute_v{app_version}.zip" if app_version else None
    zip_url = (
        f"https://github.com/{repo}/releases/download/{tag_name}/{zip_name}"
        if tag_name and zip_name
        else None
    )
    html_url = (
        f"https://github.com/{repo}/releases/tag/{tag_name}"
        if tag_name
        else f"https://github.com/{repo}/releases"
    )
    release_meta = {
        "tag_name": tag_name,
        "html_url": html_url,
        "body": "",
        "zip_url": zip_url,
        "zip_name": zip_name,
        "zip_size": 0,
    }
    return remote_manifest, release_meta, None


def fetch_remote_release_manifest(
    repo: str = GITHUB_REPO,
    timeout: Union[float, Tuple[float, float]] = DEFAULT_UPDATE_CHECK_TIMEOUT,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[str]]:
    """
    Запрашивает последний релиз с release_manifest.json на GitHub Releases.
    При сбое или ограничении api.github.com использует прямой fallback через github.com.
    Возвращает (remote_manifest, release_meta, error_message).
    """
    headers = {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": _UPDATE_USER_AGENT,
    }
    releases_to_check: List[Dict[str, Any]] = []
    api_error: Optional[str] = None

    try:
        latest_url = f"https://api.github.com/repos/{repo}/releases/latest"
        resp = _http_get_with_retry(latest_url, headers=headers, timeout=timeout, cancel_check=cancel_check)
        if resp.status_code == 200:
            releases_to_check.append(resp.json())
        elif resp.status_code in (403, 429):
            api_error = f"Превышен лимит запросов GitHub API (HTTP {resp.status_code}). Попробуйте позже."
        elif resp.status_code != 404:
            api_error = f"Ошибка GitHub API: HTTP {resp.status_code}"
    except InterruptedError as e:
        return None, None, str(e)
    except requests.RequestException as e:
        logger.warning("[Integrity] Сетевая ошибка при запросе %s: %s", f"api.github.com/repos/{repo}/releases/latest", e)
        api_error = _format_network_error(e)

    if api_error is not None:
        logger.info("[Integrity] Переход на прямой fallback после ошибки GitHub API: %s", api_error)
        fb_manifest, fb_meta, fb_err = _fetch_manifest_direct_fallback(
            repo=repo,
            timeout=timeout,
            cancel_check=cancel_check,
        )
        if fb_manifest is not None:
            return fb_manifest, fb_meta, None
        return None, None, fb_err or api_error

    if not releases_to_check:
        try:
            list_url = f"https://api.github.com/repos/{repo}/releases?per_page=5"
            resp = _http_get_with_retry(list_url, headers=headers, timeout=timeout, cancel_check=cancel_check)
            if resp.status_code == 200 and isinstance(resp.json(), list):
                releases_to_check.extend(resp.json())
            elif resp.status_code in (403, 429):
                return None, None, f"Превышен лимит запросов GitHub API (HTTP {resp.status_code})."
            else:
                return None, None, f"Релизы не найдены (HTTP {resp.status_code})."
        except InterruptedError as e:
            return None, None, str(e)
        except requests.RequestException as e:
            logger.warning("[Integrity] Сетевая ошибка при получении списка релизов: %s", e)
            return None, None, _format_network_error(e, "Сетевая ошибка при получении списка релизов")

    chosen_release = None
    manifest_asset = None
    zip_asset = None

    for rel in releases_to_check:
        if rel.get("draft"):
            continue
        assets = rel.get("assets") or []
        m_asset = next((a for a in assets if a.get("name") == MANIFEST_FILENAME), None)
        if m_asset:
            chosen_release = rel
            manifest_asset = m_asset
            zip_asset = next(
                (a for a in assets if str(a.get("name", "")).lower().endswith(".zip")),
                None,
            )
            break

    if not chosen_release or not manifest_asset:
        return None, None, f"В последнем релизе не найден файл {MANIFEST_FILENAME}."

    try:
        dl_url = manifest_asset.get("browser_download_url")
        if not dl_url:
            return None, None, f"В релизе отсутствует ссылка на {MANIFEST_FILENAME}."
        m_resp = _http_get_with_retry(
            dl_url,
            headers={"User-Agent": _UPDATE_USER_AGENT},
            timeout=timeout,
            cancel_check=cancel_check,
        )
        if m_resp.status_code != 200:
            return None, None, f"Не удалось скачать {MANIFEST_FILENAME}: HTTP {m_resp.status_code}"
        remote_manifest = m_resp.json()
        if not isinstance(remote_manifest, dict) or not isinstance(remote_manifest.get("files"), dict):
            return None, None, f"Некорректный формат удалённого {MANIFEST_FILENAME}."
    except InterruptedError as e:
        return None, None, str(e)
    except requests.RequestException as e:
        logger.warning("[Integrity] Ошибка загрузки %s: %s", MANIFEST_FILENAME, e)
        return None, None, _format_network_error(e, f"Ошибка загрузки {MANIFEST_FILENAME}")
    except Exception as e:
        return None, None, f"Ошибка загрузки {MANIFEST_FILENAME}: {e}"

    release_meta = {
        "tag_name": chosen_release.get("tag_name", ""),
        "html_url": chosen_release.get("html_url", ""),
        "body": chosen_release.get("body", "") or "",
        "zip_url": zip_asset.get("browser_download_url") if zip_asset else None,
        "zip_name": zip_asset.get("name") if zip_asset else None,
        "zip_size": zip_asset.get("size", 0) if zip_asset else 0,
    }
    return remote_manifest, release_meta, None


def analyze_three_way_updates(
    base_dir: Path,
    remote_manifest: Dict[str, Any],
    local_manifest: Optional[Dict[str, Any]] = None,
    current_app_version: Optional[str] = None,
) -> ThreeWayReport:
    """
    Выполняет 3-way анализ (B, L, R) для файлов периметра целостности.
    """
    base = Path(base_dir).resolve()
    if local_manifest is None:
        local_manifest = load_local_manifest(base)

    base_available = local_manifest is not None
    local_files = (local_manifest or {}).get("files", {})
    local_agg = (local_manifest or {}).get("aggregate_hash")
    local_ver = (local_manifest or {}).get("app_version") or current_app_version

    remote_ver = str(remote_manifest.get("app_version", ""))
    remote_tag = str(remote_manifest.get("tag", f"v{remote_ver}"))
    remote_agg = str(remote_manifest.get("aggregate_hash", "")).lower()
    remote_files = remote_manifest.get("files", {})

    # Быстрая проверка по aggregate_hash (при совпадении всех SHA-256 цикл обновлений невозможен)
    if (
        base_available
        and local_agg
        and remote_agg
        and local_agg.lower() == remote_agg
    ):
        return ThreeWayReport(
            remote_version=remote_ver,
            remote_tag=remote_tag,
            remote_aggregate_hash=remote_agg,
            local_version=local_ver,
            local_aggregate_hash=local_agg,
            base_available=True,
            is_up_to_date=True,
            entries=[],
        )

    entries: List[ThreeWayFileEntry] = []
    for raw_rel, r_meta in sorted(remote_files.items()):
        rel_path = normalize_rel_path(raw_rel)
        if not is_path_in_integrity_perimeter(rel_path):
            continue
        if not isinstance(r_meta, dict):
            continue

        remote_sha = str(r_meta.get("sha256", "")).strip().lower()
        remote_size = int(r_meta.get("size", 0))
        if not remote_sha:
            continue

        b_meta = local_files.get(rel_path) if base_available else None
        base_sha = str(b_meta.get("sha256", "")).strip().lower() if isinstance(b_meta, dict) else None
        if base_sha == "":
            base_sha = None

        local_sha = compute_file_sha256(base / rel_path)

        if local_sha is not None and local_sha == remote_sha:
            continue

        if base_available and base_sha is not None:
            if local_sha is None or local_sha == base_sha:
                status = FileUpdateStatus.UPDATE_SAFE
                default_checked = True
            else:
                # L != B и R != L
                status = FileUpdateStatus.CONFLICT_LOCAL
                default_checked = False
        elif base_available and base_sha is None:
            # Новый файл в релизе (отсутствовал в B)
            if local_sha is None:
                status = FileUpdateStatus.UPDATE_SAFE
                default_checked = True
            else:
                status = FileUpdateStatus.CONFLICT_LOCAL
                default_checked = False
        else:
            # Базовый эталон B недоступен
            status = FileUpdateStatus.NO_BASE_DIFF
            default_checked = False

        entries.append(
            ThreeWayFileEntry(
                rel_path=rel_path,
                status=status,
                base_sha=base_sha,
                local_sha=local_sha,
                remote_sha=remote_sha,
                remote_size=remote_size,
                default_checked=default_checked,
            )
        )

    return ThreeWayReport(
        remote_version=remote_ver,
        remote_tag=remote_tag,
        remote_aggregate_hash=remote_agg,
        local_version=local_ver,
        local_aggregate_hash=local_agg,
        base_available=base_available,
        is_up_to_date=(len(entries) == 0),
        entries=entries,
    )


# ---------------------------------------------------------------------------
# Выборочное скачивание и безопасное применение через TemporaryDirectory
# ---------------------------------------------------------------------------

@dataclass
class UpdateApplyResult:
    applied_files: List[str] = field(default_factory=list)
    locked_files: List[str] = field(default_factory=list)
    missing_in_archive: List[str] = field(default_factory=list)
    backup_files: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    manifest_updated: bool = False
    rolled_back: bool = False
    rolled_back_files: List[str] = field(default_factory=list)
    auto_added_code_files: List[str] = field(default_factory=list)
    staged: bool = False


def is_atomic_code_file(rel_path: str) -> bool:
    """Возвращает True для взаимосвязанных файлов кода (.py), которые нельзя обновлять по частям."""
    norm = normalize_rel_path(rel_path)
    return bool(norm) and is_path_in_integrity_perimeter(norm) and norm.lower().endswith(".py")


def expand_atomic_code_selection(
    selected_files: List[str],
    available_entries: Optional[List[ThreeWayFileEntry]] = None,
) -> Tuple[List[str], List[str]]:
    """
    Если среди выбранных файлов есть хотя бы один .py-файл, автоматически добавляет
    все остальные изменённые .py-файлы из available_entries (атомарный бандл кода).
    Возвращает (итоговый_список, список_автодобавленных_файлов).
    """
    selected_norm = {normalize_rel_path(p) for p in selected_files if is_path_in_integrity_perimeter(p)}
    if not available_entries or not any(is_atomic_code_file(p) for p in selected_norm):
        return sorted(selected_norm), []

    auto_added: List[str] = []
    for entry in available_entries:
        rel = normalize_rel_path(entry.rel_path)
        if is_atomic_code_file(rel) and rel not in selected_norm:
            selected_norm.add(rel)
            auto_added.append(rel)

    auto_added.sort()
    if auto_added:
        logger.info(
            f"[Updater] Атомарный бандл кода: автоматически добавлено {len(auto_added)} "
            f"связанных .py-файлов: {', '.join(auto_added[:8])}"
            + (" ..." if len(auto_added) > 8 else "")
        )
    return sorted(selected_norm), auto_added


def _strip_release_archive_prefix(member_name: str, app_version: str = "") -> Optional[str]:
    """
    Безопасно нормализует путь элемента внутри ZIP-архива, защищает от Zip Slip
    и снимает корневой префикс NeonRoute_v{version}/ (если он присутствует).
    """
    raw = str(member_name).replace("\\", "/")
    if not raw or raw.endswith("/"):
        return None

    # Защита от абсолютных путей, дисков Windows и ..
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        return None
    parts = [p for p in raw.split("/") if p and p != "."]
    if not parts or ".." in parts:
        return None

    expected_prefix = f"NeonRoute_v{app_version}" if app_version else ""
    if expected_prefix and parts[0] == expected_prefix:
        parts = parts[1:]
    elif parts[0].startswith("NeonRoute_v"):
        parts = parts[1:]

    if not parts:
        return None
    return "/".join(parts)


def _rollback_applied_files(
    rollback_records: List[Tuple[str, Path, Optional[Path], bool]],
) -> List[str]:
    """Откатывает уже применённые файлы в обратном порядке (восстанавливает или удаляет новые)."""
    rolled_back: List[str] = []
    for rel_path, dest_file, snapshot_path, existed_before in reversed(rollback_records):
        try:
            if existed_before and snapshot_path is not None and snapshot_path.is_file():
                tmp_restore = dest_file.with_name(f".{dest_file.name}.rb.tmp")
                shutil.copy2(snapshot_path, tmp_restore)
                os.replace(tmp_restore, dest_file)
                rolled_back.append(rel_path)
            elif not existed_before and dest_file.is_file():
                dest_file.unlink()
                rolled_back.append(rel_path)
        except Exception as rb_err:
            logger.error(f"[Updater] Не удалось откатить {rel_path}: {rb_err}")
    return rolled_back


def _backup_user_state(base: Path, dst_root: Path) -> List[str]:
    """Сохраняет согласованные копии config.json и data/memory.db (через sqlite3 backup)."""
    backed_up: List[str] = []
    cfg_src = base / "config.json"
    if cfg_src.is_file():
        cfg_dst = dst_root / "user_state" / "config.json"
        cfg_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cfg_src, cfg_dst)
        backed_up.append("config.json")

    db_src = base / "data" / "memory.db"
    if db_src.is_file():
        db_dst = dst_root / "user_state" / "data" / "memory.db"
        db_dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            src_conn = sqlite3.connect(str(db_src), timeout=5.0)
            dst_conn = sqlite3.connect(str(db_dst))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            backed_up.append("data/memory.db")
        except Exception as db_err:
            logger.warning(f"[Updater] Не удалось сделать sqlite-бэкап data/memory.db, копирую напрямую: {db_err}")
            try:
                shutil.copy2(db_src, db_dst)
                backed_up.append("data/memory.db")
            except Exception:
                pass
    return backed_up


def _restore_user_state(base: Path, rb_dir: Path, user_state_files: List[str]) -> None:
    """Восстанавливает config.json, data/memory.db и сбрасывает data/models_cache.json при откате."""
    state_dir = rb_dir / "user_state"
    for rel_path in user_state_files:
        norm = normalize_rel_path(rel_path)
        src = (state_dir / norm).resolve()
        dst = (base / norm).resolve()
        if not src.is_file() or not str(dst).startswith(str(base)):
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst = dst.with_name(f".{dst.name}.rb.tmp")
            shutil.copy2(src, tmp_dst)
            os.replace(tmp_dst, dst)
        except Exception as st_err:
            logger.warning(f"[Updater] Не удалось восстановить {norm} при откате: {st_err}")

    # Удаляем кэш моделей, чтобы старая версия пересобрала его под свою схему
    models_cache = base / "data" / "models_cache.json"
    if models_cache.is_file():
        try:
            models_cache.unlink()
        except OSError:
            pass


def _persist_rollback_snapshot(
    base: Path,
    applied_set: set,
    rollback_records: List[Tuple[str, Path, Optional[Path], bool]],
    previous_manifest: Optional[Dict[str, Any]],
    target_version: str,
) -> bool:
    """Сохраняет снимок предыдущей версии в data/update_rollback для отката в 1 клик."""
    rb_dir = (base / ROLLBACK_DIR_REL).resolve()
    if not str(rb_dir).startswith(str(base)):
        return False

    prev_ver = str((previous_manifest or {}).get("app_version") or "").strip()
    if not prev_ver:
        try:
            import config as _cfg
            if base == Path(getattr(_cfg, "BASE_DIR", "")).resolve():
                prev_ver = str(getattr(_cfg, "CODE_APP_VERSION", getattr(_cfg, "APP_VERSION", "")) or "").strip()
        except Exception:
            prev_ver = ""

    tmp_rb_dir = base / "data" / ".update_rollback.staging"
    try:
        if tmp_rb_dir.exists():
            shutil.rmtree(tmp_rb_dir, ignore_errors=True)
        files_dir = tmp_rb_dir / "files"
        files_dir.mkdir(parents=True, exist_ok=True)

        entries: List[Dict[str, Any]] = []
        for rel_path, _dest, snapshot_path, existed_before in rollback_records:
            if rel_path not in applied_set:
                continue
            if existed_before and snapshot_path is not None and snapshot_path.is_file():
                dst_snap = (files_dir / rel_path).resolve()
                if not str(dst_snap).startswith(str(files_dir.resolve())):
                    continue
                dst_snap.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(snapshot_path, dst_snap)
            entries.append({"rel_path": rel_path, "existed": bool(existed_before)})

        if not entries:
            shutil.rmtree(tmp_rb_dir, ignore_errors=True)
            return False

        user_state_files = _backup_user_state(base, tmp_rb_dir)

        meta = {
            "schema_version": 1,
            "previous_version": prev_ver or "unknown",
            "target_version": target_version or "unknown",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "files": entries,
            "user_state_files": user_state_files,
            "previous_manifest": previous_manifest,
        }
        atomic_write_json(tmp_rb_dir / ROLLBACK_META_FILENAME, meta)

        if rb_dir.exists():
            shutil.rmtree(rb_dir, ignore_errors=True)
        os.replace(tmp_rb_dir, rb_dir)
        logger.info(
            f"[Updater] Снимок отката сохранён: v{prev_ver or '?'} -> v{target_version or '?'} "
            f"({len(entries)} файлов, user_state={user_state_files})."
        )
        return True
    except Exception as e:
        logger.warning(f"[Updater] Не удалось сохранить снимок отката: {e}")
        if tmp_rb_dir.exists():
            shutil.rmtree(tmp_rb_dir, ignore_errors=True)
        return False


def get_rollback_snapshot_info(base_dir: Path) -> Optional[Dict[str, Any]]:
    """Возвращает метаданные сохранённого снимка отката или None, если откат недоступен."""
    try:
        base = Path(base_dir).resolve()
        meta_path = base / ROLLBACK_DIR_REL / ROLLBACK_META_FILENAME
        if not meta_path.is_file():
            return None
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("files"), list) or not data["files"]:
            return None
        return data
    except Exception:
        return None


def rollback_to_previous_version(base_dir: Path) -> UpdateApplyResult:
    """
    Откатывает приложение к предыдущей версии по снимку из data/update_rollback.
    При ошибке/блокировке восстанавливает состояние до отката (без полусостояния).
    """
    base = Path(base_dir).resolve()
    result = UpdateApplyResult()
    meta = get_rollback_snapshot_info(base)
    if meta is None:
        result.errors.append("Снимок предыдущей версии не найден.")
        return result

    rb_dir = (base / ROLLBACK_DIR_REL).resolve()
    files_dir = rb_dir / "files"
    prev_ver = str(meta.get("previous_version") or "?")
    logger.info(f"[Updater] ⏪ Старт отката к предыдущей версии v{prev_ver}...")

    with tempfile.TemporaryDirectory(prefix="neonroute_rb_") as tmp_dir:
        guard_root = Path(tmp_dir) / "guard"
        guard_root.mkdir(parents=True, exist_ok=True)
        guard_records: List[Tuple[str, Path, Optional[Path], bool]] = []

        for entry in meta.get("files", []):
            if not isinstance(entry, dict):
                continue
            rel_path = normalize_rel_path(str(entry.get("rel_path") or ""))
            if not rel_path or not is_path_in_integrity_perimeter(rel_path):
                continue
            existed_before = bool(entry.get("existed", True))
            dest_file = (base / rel_path).resolve()
            if not str(dest_file).startswith(str(base)):
                continue

            # Снимок текущего файла на случай сбоя самого отката
            cur_existed = dest_file.is_file()
            guard_snap: Optional[Path] = None
            if cur_existed:
                guard_snap = (guard_root / rel_path).resolve()
                guard_snap.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest_file, guard_snap)

            tmp_dest = dest_file.with_name(f".{dest_file.name}.rb.tmp")
            try:
                if existed_before:
                    src_snap = (files_dir / rel_path).resolve()
                    if not src_snap.is_file():
                        result.missing_in_archive.append(rel_path)
                        break
                    dest_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_snap, tmp_dest)
                    os.replace(tmp_dest, dest_file)
                else:
                    if dest_file.is_file():
                        dest_file.unlink()
                result.applied_files.append(rel_path)
                guard_records.append((rel_path, dest_file, guard_snap, cur_existed))
            except PermissionError as perm_err:
                logger.warning(f"[Updater] Файл занят при откате: {rel_path} ({perm_err})")
                result.locked_files.append(rel_path)
                break
            except OSError as os_err:
                if getattr(os_err, "winerror", None) in (5, 32):
                    result.locked_files.append(rel_path)
                else:
                    result.errors.append(f"{rel_path}: {os_err}")
                break
            finally:
                if tmp_dest.exists():
                    try:
                        tmp_dest.unlink()
                    except OSError:
                        pass

        if result.locked_files or result.errors or result.missing_in_archive:
            rolled = _rollback_applied_files(guard_records)
            result.rolled_back = True
            result.rolled_back_files = rolled
            result.applied_files.clear()
            logger.error(
                f"[Updater] ❌ Откат к v{prev_ver} прерван (locked={result.locked_files}, "
                f"errors={result.errors}, missing={result.missing_in_archive}). "
                f"Состояние возвращено ({len(rolled)} файлов)."
            )
            return result

    prev_manifest = meta.get("previous_manifest")
    if isinstance(prev_manifest, dict) and isinstance(prev_manifest.get("files"), dict):
        result.manifest_updated = save_local_manifest(base, prev_manifest)

    user_state_files = meta.get("user_state_files") or []
    if isinstance(user_state_files, list):
        _restore_user_state(base, rb_dir, [str(x) for x in user_state_files])

    try:
        shutil.rmtree(rb_dir, ignore_errors=True)
    except Exception:
        pass

    logger.info(
        f"[Updater] ⏪ Откат к версии v{prev_ver} завершён: файлов={len(result.applied_files)}, "
        f"manifest_updated={result.manifest_updated}."
    )
    return result


def apply_selective_update_from_zip(
    zip_path: Path,
    base_dir: Path,
    selected_files: List[str],
    remote_manifest: Dict[str, Any],
    entry_map: Optional[Dict[str, ThreeWayFileEntry]] = None,
    atomic_code: bool = False,
    atomic_rollback: bool = False,
    save_rollback_snapshot: bool = False,
) -> UpdateApplyResult:
    """
    Распаковывает только выбранные файлы из zip_path во временную директорию
    и безопасно применяет их в base_dir с защитой от Zip Slip, созданием .bak
    для конфликтных файлов и обработкой WinError 32 / PermissionError.
    При atomic_code=True выбор любого .py-файла расширяется на весь бандл .py-файлов.
    При atomic_rollback=True любая ошибка/блокировка/отсутствие файла откатывает транзакцию.
    """
    base = Path(base_dir).resolve()
    app_ver = str(remote_manifest.get("app_version", ""))
    result = UpdateApplyResult()

    if atomic_code and entry_map:
        expanded, auto_added = expand_atomic_code_selection(selected_files, list(entry_map.values()))
        selected_set = set(expanded)
        result.auto_added_code_files = auto_added
    else:
        selected_set = {normalize_rel_path(p) for p in selected_files if is_path_in_integrity_perimeter(p)}

    if not selected_set:
        return result

    logger.info(
        f"[Updater] Старт обновления до v{app_ver or '?'}: файлов={len(selected_set)}, "
        f"atomic_code={atomic_code}, atomic_rollback={atomic_rollback}."
    )

    with tempfile.TemporaryDirectory(prefix="neonroute_apply_") as tmp_dir:
        extract_root = Path(tmp_dir) / "extracted"
        rollback_root = Path(tmp_dir) / "rollback"
        extract_root.mkdir(parents=True, exist_ok=True)
        rollback_root.mkdir(parents=True, exist_ok=True)
        extracted_map: Dict[str, Path] = {}
        archive_manifest: Optional[Dict[str, Any]] = None

        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                rel_path = _strip_release_archive_prefix(member.filename, app_version=app_ver)
                if not rel_path:
                    continue
                if rel_path == MANIFEST_FILENAME:
                    try:
                        with zf.open(member, "r") as mf:
                            parsed_m = json.loads(mf.read().decode("utf-8"))
                        if isinstance(parsed_m, dict) and isinstance(parsed_m.get("files"), dict):
                            archive_manifest = parsed_m
                    except Exception as m_err:
                        logger.warning(f"[Updater] Не удалось прочитать {MANIFEST_FILENAME} из архива: {m_err}")
                    continue
                if rel_path not in selected_set:
                    continue

                target_tmp = (extract_root / rel_path).resolve()
                # Дополнительная проверка Zip Slip на уровне resolved path
                if not str(target_tmp).startswith(str(extract_root.resolve())):
                    continue

                target_tmp.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src_f, open(target_tmp, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                extracted_map[rel_path] = target_tmp

        missing = [rel_path for rel_path in sorted(selected_set) if rel_path not in extracted_map]
        if missing:
            result.missing_in_archive.extend(missing)
            if atomic_rollback:
                logger.error(
                    f"[Updater] Отмена обновления: в архиве отсутствуют файлы ({len(missing)}): "
                    f"{', '.join(missing[:5])}"
                )
                return result

        rollback_records: List[Tuple[str, Path, Optional[Path], bool]] = []
        need_snapshots = atomic_rollback or save_rollback_snapshot
        pre_update_manifest = load_local_manifest(base) if save_rollback_snapshot else None

        for rel_path in sorted(selected_set):
            src_file = extracted_map.get(rel_path)
            if src_file is None or not src_file.is_file():
                continue

            dest_file = (base / rel_path).resolve()
            if not str(dest_file).startswith(str(base)):
                continue
            dest_file.parent.mkdir(parents=True, exist_ok=True)

            # Снимок исходного файла для возможного атомарного отката / возврата к прошлой версии
            snapshot_path: Optional[Path] = None
            existed_before = dest_file.is_file()
            if need_snapshots and existed_before:
                snapshot_path = (rollback_root / rel_path).resolve()
                snapshot_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest_file, snapshot_path)

            # Резервная копия для конфликтных файлов перед перезаписью
            entry_info = (entry_map or {}).get(rel_path)
            is_conflict = entry_info is not None and entry_info.status in (
                FileUpdateStatus.CONFLICT_LOCAL,
                FileUpdateStatus.NO_BASE_DIFF,
            )
            if is_conflict and existed_before:
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                bak_path = dest_file.with_name(f"{dest_file.name}.{stamp}.bak")
                try:
                    shutil.copy2(dest_file, bak_path)
                    result.backup_files.append(normalize_rel_path(str(bak_path.relative_to(base))))
                except Exception as bak_err:
                    logger.warning(f"[Updater] Не удалось создать резервную копию для {rel_path}: {bak_err}")

            # Атомарная замена в целевой директории с обработкой WinError 32 / PermissionError
            tmp_dest = dest_file.with_name(f".{dest_file.name}.upd.tmp")
            try:
                shutil.copy2(src_file, tmp_dest)
                os.replace(tmp_dest, dest_file)
                result.applied_files.append(rel_path)
                if need_snapshots:
                    rollback_records.append((rel_path, dest_file, snapshot_path, existed_before))
            except PermissionError as perm_err:
                logger.warning(f"[Updater] Файл занят процессом (требует перезапуска): {rel_path} ({perm_err})")
                result.locked_files.append(rel_path)
                if atomic_rollback:
                    break
            except OSError as os_err:
                if getattr(os_err, "winerror", None) in (5, 32):
                    logger.warning(f"[Updater] WinError {os_err.winerror} для {rel_path}: {os_err}")
                    result.locked_files.append(rel_path)
                else:
                    logger.error(f"[Updater] Ошибка записи {rel_path}: {os_err}")
                    result.errors.append(f"{rel_path}: {os_err}")
                if atomic_rollback:
                    break
            finally:
                if tmp_dest.exists():
                    try:
                        tmp_dest.unlink()
                    except OSError:
                        pass

        if atomic_rollback and (result.locked_files or result.errors):
            rolled = _rollback_applied_files(rollback_records)
            result.rolled_back = True
            result.rolled_back_files = rolled
            result.applied_files.clear()
            logger.error(
                f"[Updater] ❌ Сбой/блокировка при обновлении (locked={result.locked_files}, "
                f"errors={result.errors}). Выполнен откат {len(rolled)} файлов — "
                "приложение оставлено в исходном состоянии."
            )
            return result

        if save_rollback_snapshot and result.applied_files and not result.rolled_back:
            _persist_rollback_snapshot(
                base=base,
                applied_set=set(result.applied_files),
                rollback_records=rollback_records,
                previous_manifest=pre_update_manifest,
                target_version=str((archive_manifest or remote_manifest).get("app_version", app_ver)),
            )

    # Обновление локального release_manifest.json (приоритет у манифеста из архива)
    effective_remote = archive_manifest or remote_manifest
    if result.applied_files or archive_manifest is not None:
        eff_ver = str(effective_remote.get("app_version", app_ver))
        local_manifest = load_local_manifest(base) or {
            "schema_version": SCHEMA_VERSION,
            "app_version": eff_ver,
            "tag": effective_remote.get("tag", f"v{eff_ver}"),
            "target_branch": effective_remote.get("target_branch", TARGET_BRANCH),
            "files": {},
        }
        files_dict = dict(local_manifest.get("files") or {})
        remote_files = effective_remote.get("files") or {}
        locked_or_errored = set(result.locked_files) | {e.split(":", 1)[0] for e in result.errors}

        # 1. Применённые файлы и файлы, уже совпадающие локально с эталоном релиза
        for raw_rel, r_meta in remote_files.items():
            rel_path = normalize_rel_path(raw_rel)
            if not isinstance(r_meta, dict):
                continue
            if rel_path in result.applied_files:
                files_dict[rel_path] = dict(r_meta)
            elif rel_path not in locked_or_errored:
                r_sha = str(r_meta.get("sha256", "")).strip().lower()
                if r_sha and compute_file_sha256(base / rel_path) == r_sha:
                    files_dict[rel_path] = dict(r_meta)

        # 2. Удаляем устаревшие записи о файлах, которых больше нет в новом релизе
        for old_rel in list(files_dict.keys()):
            if old_rel not in remote_files and not (base / old_rel).is_file():
                files_dict.pop(old_rel, None)

        # Если конфликтов/блокировок/пропусков не осталось, принимаем метаданные релиза полностью
        if not result.locked_files and not result.errors and not result.missing_in_archive:
            for old_rel in list(files_dict.keys()):
                if old_rel not in remote_files:
                    files_dict.pop(old_rel, None)
            local_manifest["app_version"] = eff_ver
            local_manifest["tag"] = effective_remote.get("tag", f"v{eff_ver}")
            local_manifest["target_branch"] = effective_remote.get("target_branch", TARGET_BRANCH)

        local_manifest["files"] = files_dict
        local_manifest["aggregate_hash"] = compute_aggregate_hash(files_dict)
        result.manifest_updated = save_local_manifest(base, local_manifest)

    logger.info(
        f"[Updater] ✅ Обновление до v{effective_remote.get('app_version', app_ver)} завершено: "
        f"обновлено={len(result.applied_files)}, .bak={len(result.backup_files)}, "
        f"manifest_updated={result.manifest_updated}."
    )
    return result


def download_and_apply_selective_update(
    zip_url: str,
    base_dir: Path,
    selected_files: List[str],
    remote_manifest: Dict[str, Any],
    entry_map: Optional[Dict[str, ThreeWayFileEntry]] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    timeout: float = 30.0,
    atomic_code: bool = True,
    atomic_rollback: bool = True,
    save_rollback_snapshot: bool = True,
) -> UpdateApplyResult:
    """
    Скачивает релизный ZIP во временную директорию и применяет выбранные файлы.
    """
    with tempfile.TemporaryDirectory(prefix="neonroute_dl_") as tmp_dir:
        zip_path = Path(tmp_dir) / "release.zip"
        if progress_cb:
            progress_cb(0, 100, "Скачивание архива обновления...")

        with requests.get(
            zip_url,
            headers={"User-Agent": "NeonRoute-Updater"},
            stream=True,
            timeout=timeout,
        ) as resp:
            if resp.status_code != 200:
                raise RuntimeError(f"Ошибка загрузки архива: HTTP {resp.status_code}")
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with open(zip_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=131072):
                    if cancel_check and cancel_check():
                        raise InterruptedError("Обновление отменено пользователем.")
                    if not chunk:
                        continue
                    f.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb:
                        progress_cb(downloaded, total, "Скачивание архива обновления...")

        if progress_cb:
            progress_cb(100, 100, "Применение выбранных файлов...")

        return apply_selective_update_from_zip(
            zip_path=zip_path,
            base_dir=base_dir,
            selected_files=selected_files,
            remote_manifest=remote_manifest,
            entry_map=entry_map,
            atomic_code=atomic_code,
            atomic_rollback=atomic_rollback,
            save_rollback_snapshot=save_rollback_snapshot,
        )


def prepare_staged_update_from_zip(
    zip_path: Path,
    base_dir: Path,
    selected_files: List[str],
    remote_manifest: Dict[str, Any],
    entry_map: Optional[Dict[str, ThreeWayFileEntry]] = None,
    atomic_code: bool = True,
) -> UpdateApplyResult:
    """
    Распаковывает и валидирует файлы обновления в data/update_staging/ без изменения
    живых файлов приложения. Применение выполняется внешним процессом после перезапуска.
    """
    base = Path(base_dir).resolve()
    app_ver = str(remote_manifest.get("app_version", ""))
    result = UpdateApplyResult(staged=True)

    if atomic_code and entry_map:
        expanded, auto_added = expand_atomic_code_selection(selected_files, list(entry_map.values()))
        selected_set = set(expanded)
        result.auto_added_code_files = auto_added
    else:
        selected_set = {normalize_rel_path(p) for p in selected_files if is_path_in_integrity_perimeter(p)}

    if not selected_set:
        return result

    staging_dir = (base / STAGING_DIR_REL).resolve()
    tmp_staging = base / "data" / ".update_staging.tmp"
    if tmp_staging.exists():
        shutil.rmtree(tmp_staging, ignore_errors=True)

    files_dir = tmp_staging / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    extracted_paths: set = set()
    archive_manifest: Optional[Dict[str, Any]] = None

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                rel_path = _strip_release_archive_prefix(member.filename, app_version=app_ver)
                if not rel_path:
                    continue
                if rel_path == MANIFEST_FILENAME:
                    try:
                        with zf.open(member, "r") as mf:
                            parsed_m = json.loads(mf.read().decode("utf-8"))
                        if isinstance(parsed_m, dict) and isinstance(parsed_m.get("files"), dict):
                            archive_manifest = parsed_m
                    except Exception as m_err:
                        logger.warning(f"[Updater] Не удалось прочитать {MANIFEST_FILENAME} из архива: {m_err}")
                    continue
                if rel_path not in selected_set:
                    continue

                target_tmp = (files_dir / rel_path).resolve()
                if not str(target_tmp).startswith(str(files_dir.resolve())):
                    continue
                target_tmp.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src_f, open(target_tmp, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                extracted_paths.add(rel_path)

        missing = [p for p in sorted(selected_set) if p not in extracted_paths]
        if missing:
            result.missing_in_archive.extend(missing)
            shutil.rmtree(tmp_staging, ignore_errors=True)
            logger.error(f"[Updater] Отмена staging: в архиве отсутствуют файлы ({len(missing)}): {missing[:5]}")
            return result

        effective_remote = archive_manifest or remote_manifest
        conflict_files = [
            rel_p
            for rel_p in sorted(selected_set)
            if (entry_map or {}).get(rel_p) is not None
            and (entry_map or {})[rel_p].status in (FileUpdateStatus.CONFLICT_LOCAL, FileUpdateStatus.NO_BASE_DIFF)
        ]

        staging_meta = {
            "schema_version": 1,
            "target_version": str(effective_remote.get("app_version", app_ver)),
            "files": sorted(selected_set),
            "conflict_files": conflict_files,
            "effective_remote_manifest": effective_remote,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        atomic_write_json(tmp_staging / STAGING_META_FILENAME, staging_meta)

        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        os.replace(tmp_staging, staging_dir)

        result.applied_files = sorted(selected_set)
        logger.info(
            f"[Updater] Пакет обновления до v{staging_meta['target_version']} подготовлен в staging: "
            f"{len(result.applied_files)} файлов."
        )
        return result
    except Exception as e:
        if tmp_staging.exists():
            shutil.rmtree(tmp_staging, ignore_errors=True)
        result.errors.append(str(e))
        logger.error(f"[Updater] Ошибка подготовки staging-обновления: {e}")
        return result


def download_and_stage_update(
    zip_url: str,
    base_dir: Path,
    selected_files: List[str],
    remote_manifest: Dict[str, Any],
    entry_map: Optional[Dict[str, ThreeWayFileEntry]] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    timeout: float = 30.0,
) -> UpdateApplyResult:
    """Скачивает релизный ZIP во временную папку и подготавливает staging-пакет."""
    with tempfile.TemporaryDirectory(prefix="neonroute_dl_") as tmp_dir:
        zip_path = Path(tmp_dir) / "release.zip"
        if progress_cb:
            progress_cb(0, 100, "Скачивание архива обновления...")

        with requests.get(
            zip_url,
            headers={"User-Agent": "NeonRoute-Updater"},
            stream=True,
            timeout=timeout,
        ) as resp:
            if resp.status_code != 200:
                raise RuntimeError(f"Ошибка загрузки архива: HTTP {resp.status_code}")
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with open(zip_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=131072):
                    if cancel_check and cancel_check():
                        raise InterruptedError("Обновление отменено пользователем.")
                    if not chunk:
                        continue
                    f.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb:
                        progress_cb(downloaded, total, "Скачивание архива обновления...")

        if progress_cb:
            progress_cb(100, 100, "Подготовка пакета обновления (staging)...")

        return prepare_staged_update_from_zip(
            zip_path=zip_path,
            base_dir=base_dir,
            selected_files=selected_files,
            remote_manifest=remote_manifest,
            entry_map=entry_map,
            atomic_code=True,
        )


def apply_staged_update(base_dir: Path) -> UpdateApplyResult:
    """
    Применяет подготовленный staging-пакет из data/update_staging/ (вызывается после выхода из NeonRoute).
    Создаёт снимок отката (код + config.json + data/memory.db), заменяет файлы атомарно
    и при любой ошибке откатывает изменения.
    """
    base = Path(base_dir).resolve()
    result = UpdateApplyResult()
    staging_dir = (base / STAGING_DIR_REL).resolve()
    meta_path = staging_dir / STAGING_META_FILENAME

    if not meta_path.is_file():
        result.errors.append("Подготовленный пакет обновления не найден.")
        return result

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as e:
        result.errors.append(f"Повреждён {STAGING_META_FILENAME}: {e}")
        return result

    files_list = [normalize_rel_path(p) for p in (meta.get("files") or []) if is_path_in_integrity_perimeter(p)]
    conflict_set = {normalize_rel_path(p) for p in (meta.get("conflict_files") or [])}
    effective_remote = meta.get("effective_remote_manifest") or {}
    target_ver = str(meta.get("target_version") or effective_remote.get("app_version") or "")
    files_dir = staging_dir / "files"

    if not files_list:
        result.errors.append("Список файлов в staging пуст.")
        return result

    pre_update_manifest = load_local_manifest(base)
    logger.info(f"[Updater] Применение staged-обновления до v{target_ver or '?'} ({len(files_list)} файлов)...")

    with tempfile.TemporaryDirectory(prefix="neonroute_stage_apply_") as tmp_dir:
        rollback_root = Path(tmp_dir) / "rollback"
        rollback_root.mkdir(parents=True, exist_ok=True)
        rollback_records: List[Tuple[str, Path, Optional[Path], bool]] = []

        for rel_path in files_list:
            src_file = (files_dir / rel_path).resolve()
            if not src_file.is_file() or not str(src_file).startswith(str(files_dir.resolve())):
                result.missing_in_archive.append(rel_path)
                break

            dest_file = (base / rel_path).resolve()
            if not str(dest_file).startswith(str(base)):
                continue
            dest_file.parent.mkdir(parents=True, exist_ok=True)

            existed_before = dest_file.is_file()
            snapshot_path: Optional[Path] = None
            if existed_before:
                snapshot_path = (rollback_root / rel_path).resolve()
                snapshot_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest_file, snapshot_path)

            if rel_path in conflict_set and existed_before:
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                bak_path = dest_file.with_name(f"{dest_file.name}.{stamp}.bak")
                try:
                    shutil.copy2(dest_file, bak_path)
                    result.backup_files.append(normalize_rel_path(str(bak_path.relative_to(base))))
                except Exception as bak_err:
                    logger.warning(f"[Updater] Не удалось создать .bak для {rel_path}: {bak_err}")

            tmp_dest = dest_file.with_name(f".{dest_file.name}.upd.tmp")
            try:
                shutil.copy2(src_file, tmp_dest)
                os.replace(tmp_dest, dest_file)
                result.applied_files.append(rel_path)
                rollback_records.append((rel_path, dest_file, snapshot_path, existed_before))
            except PermissionError as perm_err:
                logger.warning(f"[Updater] Файл занят при staged-применении: {rel_path} ({perm_err})")
                result.locked_files.append(rel_path)
                break
            except OSError as os_err:
                if getattr(os_err, "winerror", None) in (5, 32):
                    result.locked_files.append(rel_path)
                else:
                    result.errors.append(f"{rel_path}: {os_err}")
                break
            finally:
                if tmp_dest.exists():
                    try:
                        tmp_dest.unlink()
                    except OSError:
                        pass

        if result.locked_files or result.errors or result.missing_in_archive:
            rolled = _rollback_applied_files(rollback_records)
            result.rolled_back = True
            result.rolled_back_files = rolled
            result.applied_files.clear()
            logger.error(
                f"[Updater] ❌ Сбой при staged-применении (locked={result.locked_files}, "
                f"errors={result.errors}, missing={result.missing_in_archive}). Откат {len(rolled)} файлов."
            )
            return result

        _persist_rollback_snapshot(
            base=base,
            applied_set=set(result.applied_files),
            rollback_records=rollback_records,
            previous_manifest=pre_update_manifest,
            target_version=target_ver,
        )

    # Обновление release_manifest.json
    if isinstance(effective_remote, dict) and isinstance(effective_remote.get("files"), dict):
        result.manifest_updated = save_local_manifest(base, effective_remote)

    try:
        shutil.rmtree(staging_dir, ignore_errors=True)
    except Exception:
        pass

    logger.info(
        f"[Updater] ✅ Staged-обновление до v{target_ver or '?'} успешно применено: "
        f"файлов={len(result.applied_files)}, manifest_updated={result.manifest_updated}."
    )
    return result

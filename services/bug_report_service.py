"""
services/bug_report_service.py
==============================
Изолированный сервис диагностики, маскирования чувствительных данных,
сборки отчёта об ошибке и отправки его на Cloudflare Worker (GitHub Issues proxy).

Не зависит от Qt-виджетов и может тестироваться напрямую в pytest.
Сетевой запрос выполняется исключительно при явном вызове send_bug_report().
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger("NeonRoute.BugReport")

DEFAULT_BUG_REPORT_ENDPOINT = "https://neonroute-bug-reporter.neonroute-logs-2026.workers.dev"
MAX_TITLE_CHARS = 200
DEFAULT_MAX_BODY_CHARS = 14000
TRUNCATION_MARKER = "\n\n... [Отчёт усечён до лимита символов]"

# Предкомпилированные регулярные выражения для санитизации чувствительных данных
_WIN_USER_PATH_RE = re.compile(
    r"(?i)([a-z]:[\\/]+users[\\/]+)([^\\/\s\"'<>|]+)"
)
_URL_CREDS_RE = re.compile(
    r"(?i)(https?://)([^:@/\s]+):([^@/\s]+)@"
)
_TOKEN_PREFIX_RE = re.compile(
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{10,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{10,}\b"
    r"|\bhf_[A-Za-z0-9]{10,}\b"
    r"|\bsk-or-v1-[A-Za-z0-9_\-]{16,}\b"
    r"|\bsk-[A-Za-z0-9_\-]{12,}\b"
    r"|\bAIza[A-Za-z0-9_\-]{20,}\b"
    r"|\bAQ\.[A-Za-z0-9_\-.]{20,}"
    r"|\bcsk-[A-Za-z0-9_\-]{12,}\b"
    r"|\bgsk_[A-Za-z0-9_\-]{16,}\b"
    r"|\bxai-[A-Za-z0-9_\-]{16,}\b"
    r"|\bnvapi-[A-Za-z0-9_\-]{16,}\b"
    r"|\bpplx-[A-Za-z0-9_\-]{16,}\b"
    r"|\br8_[A-Za-z0-9_\-]{16,}\b"
    r"|\bplln_[A-Za-z0-9_\-]{12,}"
    r"|\bdpapi:[^\s\"',;\}]+"
)
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:token|api_key|apikey|key|secret|password|auth|access_token|x-amz-signature|x-amz-credential|x-amz-security-token|signature|awsaccesskeyid)=)([^&\s\"']+)"
)
_BEARER_RE = re.compile(
    r"(?i)\b(authorization\s*:\s*bearer\s+)([^\s\"']+)"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(github_token|hf_token|civitai_api_key|cloud_api_key|api_key|secret_key|password)\b(\s*[=:]\s*[\"']?)([^\s\"',;\}]+)"
)


@dataclass
class BugReportPayload:
    """Подготовленный и очищенный от секретов отчёт об ошибке."""

    title: str
    body: str
    app_version: str = "N/A"
    category: str = "manual"
    environment: Dict[str, Any] = field(default_factory=dict)


@dataclass
class BugReportResult:
    """Нормализованный результат отправки отчёта на Cloudflare Worker."""

    ok: bool
    status_code: Optional[int]
    message: str
    issue_url: Optional[str] = None
    issue_number: Optional[int] = None


_LAST_ERROR_LOCK = threading.Lock()
_LAST_ERROR: Optional[Dict[str, str]] = None


def record_last_error(summary: str, traceback_text: str = "", source: str = "runtime") -> None:
    """Запоминает последнюю ошибку рантайма для автоподстановки в ручной баг-репорт."""
    clean_sum = (summary or "").strip()
    clean_tb = (traceback_text or "").strip()
    if not clean_sum and not clean_tb:
        return
    with _LAST_ERROR_LOCK:
        global _LAST_ERROR
        _LAST_ERROR = {
            "summary": clean_sum,
            "traceback": clean_tb,
            "source": (source or "runtime").strip() or "runtime",
        }


def get_last_recorded_error() -> Optional[Dict[str, str]]:
    """Возвращает копию последней зафиксированной ошибки рантайма или None."""
    with _LAST_ERROR_LOCK:
        return dict(_LAST_ERROR) if _LAST_ERROR else None


def clear_last_recorded_error() -> None:
    """Очищает буфер последней ошибки рантайма."""
    with _LAST_ERROR_LOCK:
        global _LAST_ERROR
        _LAST_ERROR = None


def get_bug_report_endpoint() -> str:
    """Возвращает URL Cloudflare Worker из окружения, config.json или значения по умолчанию."""
    env_url = os.environ.get("NEONROUTE_BUG_REPORT_URL", "").strip()
    if env_url:
        return env_url
    try:
        from utils.config_manager import ConfigManager

        cfg = ConfigManager.load_config()
        cfg_url = str(cfg.get("bug_report_endpoint_url", "") or "").strip()
        if cfg_url:
            return cfg_url
    except Exception:
        pass
    return DEFAULT_BUG_REPORT_ENDPOINT


def _replace_path_variants(text: str, raw_path: str, placeholder: str) -> str:
    """Заменяет прямые и обратные слеши пути на плейсхолдер без учёта регистра."""
    clean = (raw_path or "").strip().rstrip("\\/")
    if not clean or len(clean) < 3:
        return text

    variants = {
        clean,
        clean.replace("\\", "/"),
        clean.replace("/", "\\"),
    }
    for variant in sorted(variants, key=len, reverse=True):
        pattern = re.compile(re.escape(variant), re.IGNORECASE)
        text = pattern.sub(placeholder, text)
    return text


def sanitize_text(text: str) -> str:
    """
    Маскирует пути пользователя Windows, переменные окружения (BASE_DIR, FORGE_ROOT_DIR,
    USERPROFILE, USERNAME), учётные данные в URL и известные форматы токенов/API-ключей.
    """
    if text is None:
        return ""
    result = str(text)
    if not result:
        return ""

    # 1. Замена известных корневых директорий приложения и Forge
    try:
        import config as _cfg

        base_dir = getattr(_cfg, "BASE_DIR", None)
        if base_dir:
            result = _replace_path_variants(result, str(base_dir), "<APP_DIR>")
        forge_dir = getattr(_cfg, "FORGE_ROOT_DIR", None)
        if forge_dir:
            result = _replace_path_variants(result, str(forge_dir), "<FORGE_DIR>")
    except Exception:
        pass

    # 2. Замена USERPROFILE / HOME из окружения
    for env_key in ("USERPROFILE", "HOME"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            result = _replace_path_variants(result, env_val, "<USER_HOME>")

    # 3. Замена любых Windows-путей вида C:\Users\<name> или C:/Users/<name>
    result = _WIN_USER_PATH_RE.sub(r"\1<USER>", result)

    # 4. Маскирование учётных данных и токенов
    result = _URL_CREDS_RE.sub(r"\1<USER>:<REDACTED>@", result)
    result = _TOKEN_PREFIX_RE.sub("<REDACTED_TOKEN>", result)
    result = _QUERY_SECRET_RE.sub(r"\1<REDACTED>", result)
    result = _BEARER_RE.sub(r"\1<REDACTED>", result)
    result = _KV_SECRET_RE.sub(r"\1\2<REDACTED>", result)

    # 5. Замена имени пользователя из окружения (при длине >= 3 во избежание ложных срабатываний)
    username = os.environ.get("USERNAME", "").strip()
    if len(username) >= 3:
        user_re = re.compile(
            r"(?i)(?<![a-z0-9_])" + re.escape(username) + r"(?![a-z0-9_])"
        )
        result = user_re.sub("<USER>", result)

    return result


def _normalize_short_hash(raw: Any) -> Optional[str]:
    """Нормализует хэш сборки/коммита до 7–12 символов без пробелов и санитизирует его."""
    if raw is None:
        return None
    parts = str(raw).strip().split()
    if not parts:
        return None
    cleaned = sanitize_text(parts[0]).strip()
    if not cleaned:
        return None
    return cleaned[:12]


def _resolve_build_hash() -> str:
    """
    Определяет короткий хэш сборки/коммита из config, release_manifest.json или .git.
    При любых сбоях возвращает 'N/A'.
    """
    try:
        import config as _cfg

        # 1. Опциональные атрибуты в config
        for attr in ("BUILD_HASH", "APP_BUILD_HASH", "GIT_COMMIT"):
            short = _normalize_short_hash(getattr(_cfg, attr, None))
            if short:
                return short

        base_dir_raw = getattr(_cfg, "BASE_DIR", None)
        if not base_dir_raw:
            return "N/A"
        base_dir = Path(base_dir_raw)

        # 2. release_manifest.json в BASE_DIR
        manifest_path = base_dir / "release_manifest.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(manifest, dict):
                    for key in ("build_hash", "git_commit", "commit", "aggregate_hash"):
                        short = _normalize_short_hash(manifest.get(key))
                        if short:
                            return short
            except Exception:
                pass

        # 3. .git/HEAD -> refs/... или packed-refs (без subprocess)
        git_dir = base_dir / ".git"
        head_path = git_dir / "HEAD"
        if head_path.is_file():
            head_text = head_path.read_text(encoding="utf-8", errors="replace").strip()
            if head_text.lower().startswith("ref:"):
                ref_rel = head_text[4:].strip().lstrip("/")
                ref_file = git_dir / ref_rel
                if ref_file.is_file():
                    short = _normalize_short_hash(
                        ref_file.read_text(encoding="utf-8", errors="replace")
                    )
                    if short:
                        return short

                packed_refs = git_dir / "packed-refs"
                if packed_refs.is_file():
                    for line in packed_refs.read_text(encoding="utf-8", errors="replace").splitlines():
                        line = line.strip()
                        if not line or line.startswith("#") or line.startswith("^"):
                            continue
                        tokens = line.split()
                        if len(tokens) >= 2 and tokens[1] == ref_rel:
                            short = _normalize_short_hash(tokens[0])
                            if short:
                                return short
            else:
                short = _normalize_short_hash(head_text)
                if short:
                    return short
    except Exception:
        pass

    return "N/A"


def collect_environment_summary() -> Dict[str, Any]:
    """
    Собирает краткий срез окружения (версия приложения, build_hash, ОС, Python, GPU/VRAM, RAM,
    статус зависимостей). Каждый блок изолирован try/except с безопасным fallback 'N/A'.
    """
    summary: Dict[str, Any] = {
        "app_version": "N/A",
        "build_hash": _resolve_build_hash(),
        "integrity": "N/A",
        "os": "N/A",
        "python": "N/A",
        "gpu": "N/A",
        "vram_total_mb": "N/A",
        "vram_free_mb": "N/A",
        "ram_total_gb": "N/A",
        "ram_available_gb": "N/A",
        "gpu_owner": "N/A",
        "runtime_profile": {},
        "forge_startup": {},
        "missing_dependencies": "N/A",
        "packages": {},
    }

    # 1. Версия приложения
    try:
        import config as _cfg

        ver = getattr(_cfg, "APP_VERSION", None)
        if ver:
            summary["app_version"] = str(ver)
    except Exception:
        pass

    # 2. ОС и платформа
    try:
        summary["os"] = f"{platform.system()} {platform.release()} ({platform.machine()})"
    except Exception:
        pass

    # 3. Версия Python
    try:
        summary["python"] = platform.python_version()
    except Exception:
        pass

    # 4. GPU и VRAM (через pynvml или системный реестр без запуска QThread)
    try:
        gpu_name = None
        vram_mb = None
        vram_free_mb = None
        try:
            import pynvml

            pynvml.nvmlInit()
            try:
                if pynvml.nvmlDeviceGetCount() > 0:
                    handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                    raw_name = pynvml.nvmlDeviceGetName(handle)
                    if isinstance(raw_name, bytes):
                        raw_name = raw_name.decode("utf-8", errors="replace")
                    gpu_name = str(raw_name)
                    mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
                    vram_mb = int(mem.total // (1024 * 1024))
                    vram_free_mb = int(mem.free // (1024 * 1024))
            finally:
                try:
                    pynvml.nvmlShutdown()
                except Exception:
                    pass
        except Exception:
            pass

        if not gpu_name:
            from utils.system_monitor import _detect_windows_gpu_via_registry

            reg_info = _detect_windows_gpu_via_registry()
            if reg_info.get("gpu_name") and reg_info.get("gpu_name") != "Unknown GPU":
                gpu_name = str(reg_info["gpu_name"])
                if reg_info.get("vram_total_mb"):
                    vram_mb = int(reg_info["vram_total_mb"])

        if gpu_name:
            summary["gpu"] = sanitize_text(gpu_name)
        if vram_mb is not None:
            summary["vram_total_mb"] = vram_mb
        if vram_free_mb is not None:
            summary["vram_free_mb"] = vram_free_mb
    except Exception:
        pass

    # 5. Системная RAM
    try:
        import psutil

        vm = psutil.virtual_memory()
        summary["ram_total_gb"] = round(vm.total / (1024 ** 3), 2)
        summary["ram_available_gb"] = round(vm.available / (1024 ** 3), 2)
    except Exception:
        pass

    # 6. Недостающие опциональные зависимости
    try:
        from services.environment_doctor import EnvironmentDoctor

        missing = EnvironmentDoctor.check_missing(verbose=False)
        if isinstance(missing, list):
            summary["missing_dependencies"] = [
                str(item.get("key", item.get("name", "unknown")))
                for item in missing
                if isinstance(item, dict)
            ]
    except Exception:
        pass

    # 7. Версии ключевых библиотек
    try:
        from importlib.metadata import version as _pkg_version

        pkgs: Dict[str, str] = {}
        for pkg_name in ("PyQt6", "PyQt6-Fluent-Widgets", "requests", "psutil", "pynvml"):
            try:
                pkgs[pkg_name] = _pkg_version(pkg_name)
            except Exception:
                pkgs[pkg_name] = "N/A"
        summary["packages"] = pkgs
    except Exception:
        pass

    # 8. Статус целостности файлов (из последнего отчёта, без повторного сканирования диска)
    try:
        from services.integrity_service import get_last_integrity_report

        rep = get_last_integrity_report()
        if rep is not None:
            if not rep.manifest_present:
                summary["integrity"] = "NO_MANIFEST"
            elif rep.mismatches:
                preview = ", ".join(sanitize_text(m[0]) for m in rep.mismatches[:5])
                ver_note = (
                    f", VERSION_DESYNC(code={rep.version_mismatch[0]}!=manifest={rep.version_mismatch[1]})"
                    if getattr(rep, "version_mismatch", None)
                    else ""
                )
                summary["integrity"] = f"MISMATCH ({len(rep.mismatches)}/{rep.checked_count}: {preview}){ver_note}"
            elif getattr(rep, "version_mismatch", None):
                code_v, manifest_v = rep.version_mismatch
                summary["integrity"] = (
                    f"VERSION_DESYNC (code=v{code_v} != manifest=v{manifest_v}, {rep.checked_count} files OK)"
                )
            else:
                summary["integrity"] = f"OK ({rep.checked_count} files)"
    except Exception:
        pass

    # 9. Текущий владелец GPU (без принудительной инициализации синглтона)
    try:
        arb_mod = sys.modules.get("services.vram_arbiter")
        arb_cls = getattr(arb_mod, "VRAMArbiter", None) if arb_mod is not None else None
        arb_inst = getattr(arb_cls, "_instance", None) if arb_cls is not None else None
        owner = getattr(arb_inst, "_current_owner", None) if arb_inst is not None else None
        if owner is not None:
            summary["gpu_owner"] = str(getattr(owner, "value", owner))
    except Exception:
        pass

    # 10. Безопасный срез конфигурации (режим, LLM, Forge — без секретов и пользовательских путей)
    try:
        from utils.config_manager import ConfigManager
        import config as _cfg

        cfg = ConfigManager.load_config()
        if isinstance(cfg, dict):
            profile: Dict[str, Any] = {}
            for key in ("last_mode", "llm_backend", "lm_studio_model", "selected_model", "selected_forge_checkpoint"):
                val = cfg.get(key)
                if val is not None and str(val).strip():
                    profile[key] = sanitize_text(str(val).strip())[:120]
            cloud_cfg = cfg.get("cloud_api")
            if isinstance(cloud_cfg, dict):
                profile["cloud_api_enabled"] = bool(cloud_cfg.get("enabled", False))
                c_url = str(cloud_cfg.get("base_url") or "").strip()
                if c_url:
                    profile["cloud_base_url"] = sanitize_text(c_url)[:120]
            cloud_img_cfg = cfg.get("cloud_image_api")
            if isinstance(cloud_img_cfg, dict):
                profile["cloud_image_enabled"] = bool(cloud_img_cfg.get("enabled", False))
                ci_url = str(cloud_img_cfg.get("base_url") or "").strip()
                if ci_url:
                    profile["cloud_image_base_url"] = sanitize_text(ci_url)[:120]
            profile["forge_configured"] = bool(getattr(_cfg, "FORGE_ROOT_DIR", None))
            summary["runtime_profile"] = profile
    except Exception:
        pass

    # 8. Стартовые флаги Forge и причина --skip-torch-cuda-test (через единую сводку vram_policy)
    try:
        import config as _cfg
        from services.art_director.vram_policy import collect_forge_startup_diagnostics

        raw_extra = getattr(_cfg, "FORGE_EXTRA_ARGS", None)
        forge_diag = collect_forge_startup_diagnostics(
            extra_args=list(raw_extra) if raw_extra else None,
            forge_root=getattr(_cfg, "FORGE_ROOT_DIR", None),
            launcher_path=getattr(_cfg, "FORGE_LAUNCHER_PATH", None),
        )
        summary["forge_startup"] = {
            "flags": [sanitize_text(str(f)) for f in forge_diag.get("flags", [])],
            "cuda_test": {
                k: sanitize_text(str(v)) if isinstance(v, str) else v
                for k, v in (forge_diag.get("cuda_test") or {}).items()
            },
            "cuda_line": sanitize_text(str(forge_diag.get("cuda_line", ""))),
            "summary_line": sanitize_text(str(forge_diag.get("summary_line", ""))),
        }
    except Exception:
        summary["forge_startup"] = {}

    return summary


def _read_tail_lines(path: Path, max_lines: int) -> List[str]:
    """Безопасно читает последние max_lines строк из текстового файла."""
    if max_lines <= 0 or not path.is_file():
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        return lines[-max_lines:]
    except Exception:
        return []


def _collect_recent_logs(log_tail_lines: int) -> str:
    """Собирает хвост свежих логов и сводку WARNING/ERROR/CRITICAL за всю сессию."""
    if log_tail_lines <= 0:
        return ""

    chunks: List[str] = []
    warn_err_chunk: Optional[str] = None

    # 1. Буфер текущей сессии (только если ui.log_console уже загружен или доступен)
    try:
        log_console_mod = sys.modules.get("ui.log_console")
        if log_console_mod is not None and hasattr(log_console_mod, "_CURRENT_SESSION_LOGS"):
            logs_lock = getattr(log_console_mod, "_LOGS_LOCK", None)
            if logs_lock is not None:
                with logs_lock:
                    session_buf = list(log_console_mod._CURRENT_SESSION_LOGS)
            else:
                session_buf = list(log_console_mod._CURRENT_SESSION_LOGS)
            if session_buf:
                tail = [msg for msg, _lvl in session_buf[-log_tail_lines:]]
                chunks.append("### Session Log Tail\n" + "\n".join(tail))
                warn_err = [
                    msg for msg, lvl in session_buf
                    if str(lvl).upper() in ("WARNING", "ERROR", "CRITICAL")
                ][-30:]
                if warn_err:
                    warn_err_chunk = "### Session Warnings & Errors\n" + "\n".join(warn_err)
    except Exception:
        pass

    # 2. Файлы логов на диске (если буфер пуст или для полноты картины)
    try:
        import config as _cfg

        logs_dir = Path(getattr(_cfg, "LOGS_DIR", Path("logs")))
        if not chunks:
            neon_lines = _read_tail_lines(logs_dir / "neonroute.log", max(log_tail_lines, 400))
            if neon_lines:
                chunks.append("### neonroute.log (tail)\n" + "\n".join(neon_lines[-log_tail_lines:]))
                disk_warn_err = [
                    ln for ln in neon_lines
                    if any(tag in ln for tag in ("[WARNING]", "[ERROR]", "[CRITICAL]"))
                ][-30:]
                if disk_warn_err and not warn_err_chunk:
                    warn_err_chunk = "### neonroute.log Warnings & Errors\n" + "\n".join(disk_warn_err)

        crash_lines = _read_tail_lines(logs_dir / "crash.log", min(log_tail_lines, 30))
        if crash_lines:
            chunks.append("### crash.log (tail)\n" + "\n".join(crash_lines))

        stderr_lines = _read_tail_lines(logs_dir / "stderr.log", min(log_tail_lines, 30))
        if stderr_lines:
            chunks.append("### stderr.log (tail)\n" + "\n".join(stderr_lines))

        llama_lines = _read_tail_lines(logs_dir / "llama_server.log", min(log_tail_lines, 40))
        if llama_lines:
            chunks.append("### llama_server.log (tail)\n" + "\n".join(llama_lines))

        forge_lines = _read_tail_lines(logs_dir / "forge.log", min(log_tail_lines, 30))
        if forge_lines:
            chunks.append("### forge.log (tail)\n" + "\n".join(forge_lines))
    except Exception:
        pass

    if warn_err_chunk:
        chunks.append(warn_err_chunk)

    return "\n\n".join(chunks)


def build_bug_report_payload(
    error_summary: str = "",
    traceback_text: str = "",
    log_tail_lines: int = 80,
    max_body_chars: int = DEFAULT_MAX_BODY_CHARS,
    source: str = "manual",
) -> BugReportPayload:
    """
    Формирует очищенный и ограниченный по длине BugReportPayload для предпросмотра и отправки.
    """
    env_summary = collect_environment_summary()
    app_version = str(env_summary.get("app_version", "N/A"))

    eff_summary = (error_summary or "").strip()
    eff_tb = (traceback_text or "").strip()
    last_err = get_last_recorded_error()
    used_last_err_as_primary = False
    if not eff_summary and not eff_tb and last_err:
        eff_summary = last_err.get("summary", "")
        eff_tb = last_err.get("traceback", "")
        used_last_err_as_primary = True

    clean_summary = sanitize_text(eff_summary)
    if clean_summary:
        first_line = clean_summary.splitlines()[0].strip()
        raw_title = f"[Bug] {first_line}"
    else:
        raw_title = f"[Bug Report] NeonRoute {app_version} ({source})"

    title = raw_title[:MAX_TITLE_CHARS].strip()

    sections: List[str] = [
        "## Описание проблемы\n" + (clean_summary or "_Опишите, что произошло и как воспроизвести ошибку._"),
        f"## Источник\n`{sanitize_text(source)}`",
        (
            "## Окружение\n"
            f"- **App Version**: `{env_summary.get('app_version', 'N/A')}`\n"
            f"- **Build Hash**: `{env_summary.get('build_hash', 'N/A')}`\n"
            f"- **Integrity**: `{env_summary.get('integrity', 'N/A')}`\n"
            f"- **OS**: `{env_summary.get('os', 'N/A')}`\n"
            f"- **Python**: `{env_summary.get('python', 'N/A')}`\n"
            f"- **GPU**: `{env_summary.get('gpu', 'N/A')}` (VRAM: `{env_summary.get('vram_free_mb', 'N/A')}` free / `{env_summary.get('vram_total_mb', 'N/A')}` total MB, Owner: `{env_summary.get('gpu_owner', 'N/A')}`)\n"
            f"- **RAM**: `{env_summary.get('ram_available_gb', 'N/A')}` / `{env_summary.get('ram_total_gb', 'N/A')}` GB\n"
            f"- **Runtime Profile**: `{env_summary.get('runtime_profile', {})}`\n"
            f"- **Missing Deps**: `{env_summary.get('missing_dependencies', 'N/A')}`\n"
            f"- **Packages**: `{env_summary.get('packages', {})}`"
        ),
    ]

    try:
        forge_startup = env_summary.get("forge_startup")
        if isinstance(forge_startup, dict):
            summary_line = str(forge_startup.get("summary_line") or "").strip()
            cuda_line = str(forge_startup.get("cuda_line") or "").strip()
            flags_val = forge_startup.get("flags")
            fs_lines = []
            if isinstance(flags_val, list):
                flags_str = " ".join(str(f) for f in flags_val) if flags_val else "<none>"
                fs_lines.append(f"- **Flags**: `{sanitize_text(flags_str)}`")
            if cuda_line and cuda_line not in summary_line:
                fs_lines.append(f"- **CUDA Test**: `{sanitize_text(cuda_line)}`")
            if summary_line:
                fs_lines.append(f"- **Startup Summary**: `{sanitize_text(summary_line)}`")
            elif cuda_line and not fs_lines:
                fs_lines.append(f"- **CUDA Test**: `{sanitize_text(cuda_line)}`")
            if fs_lines:
                sections.append("## Флаги запуска Forge\n" + "\n".join(fs_lines))
    except Exception:
        pass

    clean_tb = sanitize_text(eff_tb)
    if clean_tb:
        sections.append(f"## Traceback\n```python\n{clean_tb}\n```")

    if last_err and not used_last_err_as_primary:
        le_parts = []
        if last_err.get("source"):
            le_parts.append(f"- **Source**: `{sanitize_text(last_err['source'])}`")
        if last_err.get("summary"):
            le_parts.append(f"- **Summary**: {sanitize_text(last_err['summary'])}")
        if last_err.get("traceback"):
            le_parts.append(f"```python\n{sanitize_text(last_err['traceback'])}\n```")
        if le_parts:
            sections.append("## Last Error\n" + "\n".join(le_parts))

    raw_logs = _collect_recent_logs(log_tail_lines)
    clean_logs = sanitize_text(raw_logs.strip())
    if clean_logs:
        sections.append(f"## Логи\n```text\n{clean_logs}\n```")

    body = "\n\n".join(sections)

    if max_body_chars > 0 and len(body) > max_body_chars:
        if clean_logs and len(sections) >= 2:
            prefix = "\n\n".join(sections[:-1])
            log_wrapper_overhead = len("\n\n## Логи\n```text\n\n```")
            head_marker = "... [Ранние строки лога усечены до лимита символов]\n"
            avail = max_body_chars - len(prefix) - log_wrapper_overhead - len(head_marker)
            if avail >= 200:
                tail_slice = clean_logs[-avail:]
                nl_pos = tail_slice.find("\n")
                if 0 <= nl_pos < len(tail_slice) - 1:
                    tail_slice = tail_slice[nl_pos + 1:]
                body = f"{prefix}\n\n## Логи\n```text\n{head_marker}{tail_slice}\n```"
            else:
                keep_len = max(0, max_body_chars - len(TRUNCATION_MARKER))
                body = body[:keep_len].rstrip() + TRUNCATION_MARKER
        else:
            keep_len = max(0, max_body_chars - len(TRUNCATION_MARKER))
            body = body[:keep_len].rstrip() + TRUNCATION_MARKER

    return BugReportPayload(
        title=title,
        body=body,
        app_version=app_version,
        category=source or "manual",
        environment=env_summary,
    )


def send_bug_report(
    endpoint_url: str,
    title: str,
    body: str,
    timeout: float = 15.0,
    app_version: str = "",
    category: str = "manual",
) -> BugReportResult:
    """
    Выполняет явную отправку отчёта об ошибке на Cloudflare Worker через POST JSON.
    """
    url = (endpoint_url or "").strip()
    if not url or not (url.startswith("https://") or url.startswith("http://")):
        return BugReportResult(
            ok=False,
            status_code=None,
            message="URL сервиса отправки отчётов не настроен (укажите NEONROUTE_BUG_REPORT_URL).",
        )

    clean_title = sanitize_text((title or "").strip())[:MAX_TITLE_CHARS]
    clean_body = sanitize_text((body or "").strip())
    if not clean_title or not clean_body:
        return BugReportResult(
            ok=False,
            status_code=None,
            message="Заголовок и текст отчёта не могут быть пустыми.",
        )

    payload: Dict[str, Any] = {
        "title": clean_title,
        "body": clean_body,
        "category": (category or "manual").strip() or "manual",
    }
    if app_version:
        payload["app_version"] = str(app_version).strip()

    try:
        resp = requests.post(
            url,
            json=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "NeonRoute-BugReporter",
            },
            timeout=timeout,
        )
    except requests.exceptions.Timeout:
        return BugReportResult(
            ok=False,
            status_code=None,
            message="Превышено время ожидания ответа от сервера отчётов.",
        )
    except requests.exceptions.ConnectionError:
        return BugReportResult(
            ok=False,
            status_code=None,
            message="Не удалось подключиться к серверу отправки отчётов.",
        )
    except requests.exceptions.RequestException as exc:
        return BugReportResult(
            ok=False,
            status_code=None,
            message=f"Сетевая ошибка при отправке отчёта: {sanitize_text(str(exc))}",
        )

    data: Optional[Dict[str, Any]] = None
    try:
        parsed = resp.json()
        if isinstance(parsed, dict):
            data = parsed
    except ValueError:
        data = None

    if 200 <= resp.status_code < 300:
        issue_url = data.get("issue_url") if data else None
        issue_number = data.get("issue_number") if data else None
        msg = "Отчёт успешно отправлен."
        if issue_number is not None:
            msg = f"Отчёт успешно отправлен (Issue #{issue_number})."
        return BugReportResult(
            ok=True,
            status_code=resp.status_code,
            message=msg,
            issue_url=str(issue_url) if issue_url else None,
            issue_number=int(issue_number) if isinstance(issue_number, int) else None,
        )

    err_detail = ""
    if data and data.get("error"):
        err_detail = str(data["error"])
    elif resp.text:
        err_detail = resp.text[:200]
    err_detail = sanitize_text(err_detail).strip()

    return BugReportResult(
        ok=False,
        status_code=resp.status_code,
        message=f"Сервер вернул ошибку HTTP {resp.status_code}" + (f": {err_detail}" if err_detail else "."),
    )

"""
Подключение штатного DSH-рантайма к локальному шлюзу модели NeonRoute.

Модуль не содержит agent-loop и не регистрирует инструменты DSH. Он только:
- создаёт изолированный DSH-профиль на официальном `dsh-base` (+ SDK surface);
- запускает DSH 0.3.0-rc.2 с рабочей директорией сессии;
- управляет жизненным циклом loopback-шлюза модели;
- обменивается с DSH по официальному SDK JSON-RPC протоколу.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

from services.dsh_model_gateway import DshModelGateway
from services.lm_studio import LMStudioClient
from services.telemetry import CacheState, ContextSnapshot, TurnMetrics, build_cache_state


logger = logging.getLogger("NeonRoute.DshAgentRuntime")

DSH_EXPECTED_VERSION = "0.3.0-rc.3"
DSH_COMPATIBLE_VERSION_PREFIX = "0.3.0-rc."
DSH_DEFAULT_PROFILE = "sdk"
DSH_PROVIDER = "neonroute"
DSH_MODEL_ID = "neonroute-engineer"

_DSH_BUNDLES = (
    "@deepseek-ai/dsh-base",
    "@deepseek-ai/dsh-sdk-app",
)

# Штатное сжатие DSH (compaction-basic). Политика всегда производна от
# итогового контекстного окна NeonRoute: ручное окно не пересчитывается.
_DSH_COMPACTION_ROW_ID = "compaction-basic"
_DSH_COMPACTION_THRESHOLD_RATIO = 0.65
_DSH_COMPACTION_MIN_MESSAGE_BUDGET_TOKENS = 1024
_DSH_COMPACTION_MIN_HEADROOM_TOKENS = 512
_DSH_COMPACTION_MAX_HEADROOM_TOKENS = 4096
_DSH_COMPACTION_MIN_RETAIN_TOKENS = 256
_DSH_COMPACTION_MAX_RETAIN_TOKENS = 4096
_DSH_COMPACTION_MIN_SUMMARY_TOKENS = 256
_DSH_COMPACTION_MAX_SUMMARY_TOKENS = 2048

_version_cache: Dict[str, str] = {}
_version_cache_lock = threading.Lock()


class DshRuntimeError(RuntimeError):
    pass


class DshProtocolError(DshRuntimeError):
    pass


def _build_dsh_compaction_policy(
    context_window: int,
    max_tokens: int,
    *,
    provider: str = DSH_PROVIDER,
    model: str = DSH_MODEL_ID,
) -> Optional[Dict[str, Any]]:
    """Строит политику compaction-basic под уже выбранное окно модели.

    Окно не изменяется и не подгоняется: все ограничения DSH вычисляются
    относительно переданного context_window. Если окно физически не оставляет
    места под историю и резерв ответа, возвращается None (автосжатие
    отключается, ручное окно остаётся прежним).
    """
    try:
        window = int(context_window)
        reserve = max(0, int(max_tokens))
    except (TypeError, ValueError, OverflowError):
        return None
    if window <= 0:
        return None

    message_budget = window - reserve
    if message_budget < _DSH_COMPACTION_MIN_MESSAGE_BUDGET_TOKENS:
        return None

    headroom = min(
        _DSH_COMPACTION_MAX_HEADROOM_TOKENS,
        max(_DSH_COMPACTION_MIN_HEADROOM_TOKENS, message_budget // 8),
    )
    threshold = min(
        int(window * _DSH_COMPACTION_THRESHOLD_RATIO),
        message_budget - headroom,
    )
    if threshold <= 0:
        return None

    retain = min(
        _DSH_COMPACTION_MAX_RETAIN_TOKENS,
        max(_DSH_COMPACTION_MIN_RETAIN_TOKENS, threshold // 4),
    )
    if retain >= threshold:
        retain = max(0, threshold - 1)

    summary_max = min(
        _DSH_COMPACTION_MAX_SUMMARY_TOKENS,
        max(_DSH_COMPACTION_MIN_SUMMARY_TOKENS, message_budget // 8),
    )
    if (
        headroom >= message_budget
        or threshold > message_budget - headroom
        or retain >= threshold
        or summary_max <= 0
    ):
        return None

    return {
        "provider": str(provider or DSH_PROVIDER),
        "model": str(model or DSH_MODEL_ID),
        "thresholdRatio": _DSH_COMPACTION_THRESHOLD_RATIO,
        "headroomTokens": int(headroom),
        "maxTokens": int(summary_max),
        "retainTokens": int(retain),
    }


def _render_dsh_compaction_patch(policy: Optional[Dict[str, Any]]) -> str:
    """Рендерит YAML-строку compaction-basic для cordis.patch.yml."""
    if not policy:
        return (
            f"- id: {_DSH_COMPACTION_ROW_ID}\n"
            "  config:\n"
            "    auto: false\n"
        )
    provider = str(policy.get("provider") or DSH_PROVIDER)
    model = str(policy.get("model") or DSH_MODEL_ID)
    threshold_ratio = float(
        policy.get("thresholdRatio", _DSH_COMPACTION_THRESHOLD_RATIO)
    )
    return (
        f"- id: {_DSH_COMPACTION_ROW_ID}\n"
        "  config:\n"
        "    auto: true\n"
        "    modelPolicies:\n"
        f"      - provider: {provider}\n"
        f"        model: {model}\n"
        f"        thresholdRatio: {threshold_ratio:g}\n"
        f"        headroomTokens: {int(policy['headroomTokens'])}\n"
        f"        maxTokens: {int(policy['maxTokens'])}\n"
        f"        retainTokens: {int(policy['retainTokens'])}\n"
    )


def _windows_hidden_kwargs() -> Dict[str, Any]:
    if sys.platform != "win32":
        return {}
    return {
        "creationflags": subprocess.CREATE_NO_WINDOW,
        "startupinfo": subprocess.STARTUPINFO(),
    }


def _is_electron_runtime(node_executable: str, cli_path: Path) -> bool:
    cli_norm = str(cli_path).replace("/", "\\").lower()
    exe_name = Path(node_executable).name.lower()
    return "dsh-desktop-host" in cli_norm or exe_name == "deepseek harness.exe"


def _dsh_cli_args(node_executable: str, cli_path: Path, *extra_args: str) -> list[str]:
    args = [node_executable]
    if _is_electron_runtime(node_executable, cli_path):
        args.append("--expose-internals")
    args.append(str(cli_path))
    args.extend(extra_args)
    return args


def _default_dsh_install_dir() -> Optional[Path]:
    try:
        import config

        candidate = Path(config.LOCAL_BIN_DIR) / "dsh"
    except Exception:
        candidate = Path(__file__).resolve().parent.parent / "bin" / "dsh"
    if (candidate / "lib" / "bin.js").is_file() or (
        candidate / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
    ).is_file():
        return candidate
    return None


def _resolve_dsh_paths(
    dsh_install_dir: Optional[Path] = None,
    dsh_node_executable: Optional[str] = None,
) -> tuple[str, Path]:
    raw_install = dsh_install_dir or os.environ.get("DSH_INSTALL_DIR") or _default_dsh_install_dir()
    install = Path(raw_install) if raw_install else Path()
    node = str(dsh_node_executable or os.environ.get("DSH_NODE_EXECUTABLE") or "").strip()
    if not str(raw_install or "").strip() or not install.parts:
        raise DshRuntimeError(
            f"Не задан DSH_INSTALL_DIR и не найден автономный CLI в bin/dsh. "
            f"Запустите scripts/download_dsh.py для установки DSH {DSH_EXPECTED_VERSION}."
        )

    direct_cli = install / "lib" / "bin.js"
    npm_cli = install / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
    desktop_cli = install / "resources" / "app.asar" / "dsh" / "node_modules" / "@deepseek-ai" / "dsh-desktop-host" / "lib" / "cli.js"
    desktop_exe = install / "DeepSeek Harness.exe"

    if direct_cli.is_file():
        cli_path = direct_cli
    elif npm_cli.is_file():
        cli_path = npm_cli
    elif (install / "resources" / "app.asar").is_file():
        cli_path = desktop_cli
        if not node and desktop_exe.exists():
            node = str(desktop_exe)
    else:
        cli_path = direct_cli

    if not node:
        node = shutil.which("node") or ""

    if not node:
        raise DshRuntimeError(
            "Не задан DSH_NODE_EXECUTABLE и node не найден в PATH. Невозможно запустить DSH-рантайм."
        )
    return node, cli_path


@dataclass(frozen=True)
class DshAvailability:
    installed: bool
    node_found: bool
    npm_found: bool
    install_dir: Optional[Path] = None
    cli_path: Optional[Path] = None
    node_executable: str = ""
    reason: str = ""

    @property
    def ready(self) -> bool:
        return self.installed and self.node_found


def check_dsh_availability(
    dsh_install_dir: Optional[Path] = None,
    dsh_node_executable: Optional[str] = None,
) -> DshAvailability:
    """Проверяет наличие DSH CLI и Node.js/npm без запуска дочернего процесса."""
    npm_exe = shutil.which("npm.cmd") or shutil.which("npm") or ""
    raw_install = dsh_install_dir or os.environ.get("DSH_INSTALL_DIR") or _default_dsh_install_dir()
    explicit_node = str(dsh_node_executable or os.environ.get("DSH_NODE_EXECUTABLE") or "").strip()
    node_exe = explicit_node or (shutil.which("node") or "")

    if not str(raw_install or "").strip():
        return DshAvailability(
            installed=False,
            node_found=bool(node_exe),
            npm_found=bool(npm_exe),
            install_dir=None,
            cli_path=None,
            node_executable=node_exe,
            reason=(
                f"Не задан DSH_INSTALL_DIR и не найден автономный CLI в bin/dsh "
                f"(ожидается @deepseek-ai/dsh {DSH_EXPECTED_VERSION})."
            ),
        )

    try:
        resolved_node, cli_path = _resolve_dsh_paths(dsh_install_dir, dsh_node_executable)
    except DshRuntimeError as exc:
        install = Path(raw_install)
        cli_candidate = install / "lib" / "bin.js"
        if not cli_candidate.is_file():
            cli_candidate = install / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
        return DshAvailability(
            installed=cli_candidate.is_file(),
            node_found=bool(node_exe),
            npm_found=bool(npm_exe),
            install_dir=install,
            cli_path=cli_candidate if cli_candidate.is_file() else None,
            node_executable=node_exe,
            reason=str(exc),
        )

    install = Path(raw_install)
    cli_ok = cli_path.is_file() or (install / "resources" / "app.asar").is_file()
    return DshAvailability(
        installed=cli_ok,
        node_found=bool(resolved_node),
        npm_found=bool(npm_exe),
        install_dir=install,
        cli_path=cli_path,
        node_executable=resolved_node,
        reason="" if cli_ok else f"Точка входа DSH CLI не найдена в {install}.",
    )


def cleanup_incomplete_dsh_install(target_dir: Path, keep_cache: bool = True) -> None:
    """
    Удаляет незавершённую установку node_modules (и staging-мусор npm),
    если CLI (lib/bin.js) отсутствует. Кэш npm сохраняется, чтобы повторная
    установка переиспользовала уже скачанные пакеты.
    """
    if (target_dir / "lib" / "bin.js").is_file() or (
        target_dir / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
    ).is_file():
        return

    node_modules = target_dir / "node_modules"
    if node_modules.exists():
        shutil.rmtree(node_modules, ignore_errors=True)

    for entry in target_dir.glob(".npm-*"):
        if keep_cache and entry.name == ".npm-cache":
            continue
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            try:
                entry.unlink()
            except OSError:
                pass


def _dsh_version(node_executable: str, cli_path: Path, cwd: Path) -> str:
    cache_key = f"{node_executable}|{cli_path}"
    with _version_cache_lock:
        cached = _version_cache.get(cache_key)
    if cached:
        return cached

    env = os.environ.copy()
    if _is_electron_runtime(node_executable, cli_path):
        env["ELECTRON_RUN_AS_NODE"] = "1"
    else:
        env.pop("ELECTRON_RUN_AS_NODE", None)
    try:
        completed = subprocess.run(
            _dsh_cli_args(node_executable, cli_path, "--version"),
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            **_windows_hidden_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DshRuntimeError(f"Не удалось проверить версию DSH: {exc}") from exc

    version = (completed.stdout or "").strip().splitlines()[-1].strip() if completed.stdout else ""
    if completed.returncode != 0 or not version:
        detail = (completed.stderr or completed.stdout or "").strip()[:400]
        raise DshRuntimeError(
            f"DSH не подтвердил версию (код {completed.returncode}): {detail or 'нет вывода'}"
        )
    if version != DSH_EXPECTED_VERSION and not version.startswith(DSH_COMPATIBLE_VERSION_PREFIX):
        raise DshRuntimeError(
            f"Требуется DSH {DSH_EXPECTED_VERSION}, обнаружен {version}."
        )
    with _version_cache_lock:
        _version_cache[cache_key] = version
    return version


class DshAgentRuntime:
    """
    Один изолированный DSH-рантайм для инженерной сессии.

    Ядро агента, инструменты, системный промпт, цикл и ограничения остаются
    штатными DSH. NeonRoute управляет только моделью, рабочей директорией,
    окружением профиля и lifecycle процесса.
    """

    def __init__(
        self,
        lm_client: LMStudioClient,
        *,
        workspace: Optional[Path] = None,
        dsh_home: Optional[Path] = None,
        profile_name: str = DSH_DEFAULT_PROFILE,
        dsh_install_dir: Optional[Path] = None,
        dsh_node_executable: Optional[str] = None,
        mode: str = "engineer",
        gpu_ratio: str = "1.0",
        model_id: str = DSH_MODEL_ID,
        provider: str = DSH_PROVIDER,
        session: Optional[Dict[str, Any]] = None,
        local_model: Optional[str] = None,
        enable_thinking: Optional[bool] = None,
        sampling_params: Optional[Dict[str, Any]] = None,
        fallback_model: str = "",
        neonroute_session_id: Optional[str] = None,
        context_limit: Optional[int] = None,
        context_limit_source: Optional[str] = None,
        event_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        status_callback: Optional[Callable[[str, str], None]] = None,
        approval_handler: Optional[Callable[[Dict[str, Any]], str]] = None,
        question_handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        delta_callback: Optional[Callable[[str, str], None]] = None,
        gateway_prepare_task: Optional[Callable[[], None]] = None,
        initialize_timeout: float = 120.0,
    ) -> None:
        if workspace is None:
            from services.engineer_workspace import EngineerWorkspace

            workspace = EngineerWorkspace.get_workspace_dir(create=False)
        self._workspace = Path(workspace).resolve()
        if dsh_home is None:
            from config import BASE_DIR

            dsh_home = Path(BASE_DIR) / "data" / "dsh_home"
        self._dsh_home = Path(dsh_home).resolve()
        self._profile_name = profile_name
        self._mode = mode
        self._gpu_ratio = gpu_ratio
        self._model_id = model_id
        self._provider = provider
        self._event_callback = event_callback
        self._status_callback = status_callback
        self._approval_handler = approval_handler
        self._question_handler = question_handler
        self._initialize_timeout = initialize_timeout
        self._lm_client = lm_client
        self._generation_lock = threading.Lock()
        self._local_model = str(local_model or "").strip() or None
        self._session: Optional[Dict[str, Any]] = None
        self._enable_thinking = enable_thinking
        self._sampling_params = (
            dict(sampling_params) if isinstance(sampling_params, dict) else None
        )
        self._neonroute_session_id = (
            str(neonroute_session_id or "").strip() or None
        )
        try:
            self._context_limit_tokens = max(0, int(context_limit or 0))
        except (TypeError, ValueError):
            self._context_limit_tokens = 0
        self._context_limit_explicit = context_limit is not None
        self._context_limit_source = (
            str(context_limit_source or "").strip() or "unknown"
        )
        self._context_limit_source_explicit = context_limit_source is not None
        self._telemetry_lock = threading.Lock()
        self._telemetry_turn_active = False
        self._turn_call_metrics: List[Dict[str, Any]] = []
        self._node_executable, self._cli_path = _resolve_dsh_paths(
            dsh_install_dir,
            dsh_node_executable,
        )

        self._gateway = DshModelGateway(
            lm_client,
            mode=mode,
            gpu_ratio=gpu_ratio,
            prepare_task=gateway_prepare_task,
            model=self._local_model,
            enable_thinking=self._enable_thinking,
            sampling_params=self._sampling_params,
            on_call_metrics=self._on_gateway_call_metrics,
            delta_callback=delta_callback,
        )
        self._process: Optional[subprocess.Popen] = None
        self._stdout_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: Dict[int, Dict[str, Any]] = {}
        self._next_request_id = 1
        self._event_log: List[Dict[str, Any]] = []
        self._event_log_lock = threading.Lock()
        self._stderr_tail: Deque[str] = deque(maxlen=200)
        self._stderr_lock = threading.Lock()
        self._initialized = False

        if isinstance(session, dict):
            self.configure_session(session, fallback_model=fallback_model)

    @property
    def workspace(self) -> Path:
        return self._workspace

    @property
    def dsh_home(self) -> Path:
        return self._dsh_home

    @property
    def gateway(self) -> DshModelGateway:
        return self._gateway

    @property
    def local_model(self) -> Optional[str]:
        with self._generation_lock:
            return self._local_model

    def configure_session(
        self,
        session: Optional[Dict[str, Any]],
        *,
        fallback_model: str = "",
    ) -> None:
        """Фиксирует модель, thinking и sampling текущей сессии NeonRoute."""
        from services.session_manager import get_effective_sampling_params
        from services.telemetry import resolve_context_limit
        from utils.config_manager import (
            ConfigManager,
            resolve_session_model,
            resolve_session_thinking_override,
        )

        app_cfg = ConfigManager.load_config() or {}
        sess = session if isinstance(session, dict) else {}
        model = resolve_session_model(
            sess,
            mode=self._mode,
            cfg=app_cfg,
            fallback_model=fallback_model,
        )
        thinking = resolve_session_thinking_override(sess, model)
        sampling = get_effective_sampling_params(
            mode=self._mode,
            model_name=model,
            session=sess,
            app_config=app_cfg,
        )
        context_limit = resolve_context_limit(
            mode=self._mode,
            model_name=model,
            session=sess,
            app_config=app_cfg,
        )
        resolved_context_limit = max(0, int(getattr(context_limit, "limit_tokens", 0) or 0))
        resolved_context_source = str(
            getattr(context_limit, "source", "") or "unknown"
        )
        if isinstance(sampling, dict):
            if int(context_limit.limit_tokens or 0) > 0:
                sampling["configured_limit"] = int(context_limit.limit_tokens)
                sampling["trim_threshold"] = int(
                    getattr(context_limit, "trim_threshold_tokens", 0)
                    or int(context_limit.limit_tokens * 0.9)
                )
                sampling["context_source"] = str(context_limit.source or "")
            if not sampling.get("context_length"):
                sampling["context_length"] = int(context_limit.limit_tokens or 0)
        with self._generation_lock:
            self._local_model = str(model or "").strip() or None
            self._session = dict(sess) if isinstance(sess, dict) else None
            self._enable_thinking = thinking
            self._sampling_params = dict(sampling) if isinstance(sampling, dict) else None
            if not self._context_limit_explicit:
                self._context_limit_tokens = resolved_context_limit
            if not self._context_limit_source_explicit:
                self._context_limit_source = resolved_context_source
            if self._neonroute_session_id is None:
                session_id = sess.get("id") if isinstance(sess, dict) else None
                if session_id:
                    self._neonroute_session_id = str(session_id).strip() or None
            local_model = self._local_model
            enable_thinking = self._enable_thinking
            sampling_params = (
                dict(self._sampling_params) if self._sampling_params else None
            )
        self._gateway.configure_generation(
            model=local_model,
            enable_thinking=enable_thinking,
            sampling_params=sampling_params,
        )

    @property
    def is_running(self) -> bool:
        proc = self._process
        return bool(self._initialized and proc is not None and proc.poll() is None)

    def _resolve_generation_profile(self) -> tuple[int, int]:
        from config import MASTER_MAX_RESPONSE_TOKENS
        from services.session_manager import get_effective_sampling_params
        from services.telemetry import resolve_context_limit
        from utils.config_manager import ConfigManager, resolve_session_model

        app_cfg = ConfigManager.load_config()
        with self._generation_lock:
            model = self._local_model
            sampling = dict(self._sampling_params) if self._sampling_params else None
            session = self._session
        if not model:
            model = resolve_session_model(None, mode=self._mode, cfg=app_cfg)
        if sampling is None:
            sampling = get_effective_sampling_params(
                mode=self._mode,
                model_name=model,
                app_config=app_cfg,
            )
        max_tokens = min(
            int(sampling.get("max_tokens") or MASTER_MAX_RESPONSE_TOKENS),
            MASTER_MAX_RESPONSE_TOKENS,
        )
        max_tokens = max(1, max_tokens)

        context_limit = resolve_context_limit(
            mode=self._mode,
            model_name=model,
            session=session,
            app_config=app_cfg,
        )
        raw_sampling_ctx = sampling.get("context_length") if isinstance(sampling, dict) else None
        try:
            explicit_ctx = int(raw_sampling_ctx) if raw_sampling_ctx is not None else 0
        except (TypeError, ValueError):
            explicit_ctx = 0
        session_defines_context = isinstance(session, dict) and bool(
            session.get("is_custom_sampling") or session.get("context_length")
        )
        if (
            explicit_ctx > 0
            and not context_limit.cloud_active
            and not session_defines_context
        ):
            context_window = explicit_ctx
        else:
            context_window = int(context_limit.limit_tokens or 0)
        # Явно переданное рантайму окно является ручным и имеет высший приоритет.
        if self._context_limit_explicit and self._context_limit_tokens > 0:
            context_window = int(self._context_limit_tokens)
        if context_window <= 0:
            context_window = 14336
        return max(1, context_window), max_tokens

    def _write_profile(
        self,
        context_window: int,
        max_tokens: int,
        compaction_policy: Optional[Dict[str, Any]] = None,
    ) -> Path:
        profile_dir = self._dsh_home / "profiles" / self._profile_name
        profile_dir.mkdir(parents=True, exist_ok=True)

        package = {
            "name": self._profile_name,
            "private": True,
            "dsh": {
                "profile": {
                    "bundles": list(_DSH_BUNDLES),
                }
            },
        }
        (profile_dir / "package.json").write_text(
            json.dumps(package, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        if compaction_policy is None:
            compaction_policy = _build_dsh_compaction_policy(
                context_window,
                max_tokens,
                provider=self._provider,
                model=self._model_id,
            )

        patch = (
            "- id: llm-pi-ai\n"
            "  config:\n"
            "    providers:\n"
            f"      {self._provider}:\n"
            "        displayName: NeonRoute\n"
            "        api: openai-completions\n"
            f"        baseURL: {self._gateway.base_url}\n"
            "        apiKeyEnv: NEONROUTE_DSH_TOKEN\n"
            f"        defaultMaxTokens: {max_tokens}\n"
            "        models:\n"
            f"          - id: {self._model_id}\n"
            "            name: NeonRoute Engineer\n"
            f"            contextWindow: {context_window}\n"
            "\n"
            f"{_render_dsh_compaction_patch(compaction_policy)}"
        )
        patch_path = profile_dir / "cordis.patch.yml"
        patch_path.write_text(patch, encoding="utf-8")
        return patch_path

    def _process_env(self) -> Dict[str, str]:
        env = os.environ.copy()
        if _is_electron_runtime(self._node_executable, self._cli_path):
            env["ELECTRON_RUN_AS_NODE"] = "1"
        else:
            env.pop("ELECTRON_RUN_AS_NODE", None)
        env["DSH_HOME"] = str(self._dsh_home)
        env["DSH_PROFILE"] = self._profile_name
        env["NEONROUTE_DSH_TOKEN"] = self._gateway.token
        return env

    def _initialize_params(self, max_tokens: int) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "cwd": str(self._workspace),
            "provider": self._provider,
            "model": self._model_id,
            "maxTokens": max_tokens,
        }
        if self._approval_handler is not None:
            params["approvalRequests"] = True
        if self._question_handler is not None:
            params["capabilities"] = {"userQuestions": True}
        return params

    def start(self) -> None:
        if self.is_running:
            return
        if not self._workspace.is_dir():
            raise DshRuntimeError(f"Рабочая директория DSH не существует: {self._workspace}")

        self._check_version()
        self._dsh_home.mkdir(parents=True, exist_ok=True)
        self._gateway.start()

        try:
            context_window, max_tokens = self._resolve_generation_profile()
            compaction_policy = _build_dsh_compaction_policy(
                context_window,
                max_tokens,
                provider=self._provider,
                model=self._model_id,
            )
            if compaction_policy is None:
                logger.warning(
                    f"[DSH-Runtime] Автосжатие DSH отключено: contextWindow={context_window}, "
                    f"maxTokens={max_tokens}; ручное контекстное окно не изменено."
                )
            else:
                logger.info(
                    f"[DSH-Runtime] compaction: contextWindow={context_window} | "
                    f"provider={compaction_policy['provider']} | "
                    f"model={compaction_policy['model']} | "
                    f"thresholdRatio={compaction_policy['thresholdRatio']} | "
                    f"headroom={compaction_policy['headroomTokens']} | "
                    f"retain={compaction_policy['retainTokens']} | "
                    f"summaryMax={compaction_policy['maxTokens']}"
                )
            patch_path = self._write_profile(
                context_window,
                max_tokens,
                compaction_policy,
            )
            self._process = subprocess.Popen(
                [
                    *_dsh_cli_args(self._node_executable, self._cli_path),
                    "--profile",
                    self._profile_name,
                    "--patch",
                    str(patch_path),
                ],
                cwd=str(self._workspace),
                env=self._process_env(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **_windows_hidden_kwargs(),
            )
            self._stdout_thread = threading.Thread(
                target=self._read_stdout,
                name="DSHJsonRpcStdout",
                daemon=True,
            )
            self._stderr_thread = threading.Thread(
                target=self._read_stderr,
                name="DSHStderr",
                daemon=True,
            )
            self._stdout_thread.start()
            self._stderr_thread.start()

            params = self._initialize_params(max_tokens)
            result = self.request(
                "initialize",
                params,
                timeout=self._initialize_timeout,
            )
            server_info = result.get("serverInfo") if isinstance(result, dict) else None
            if not isinstance(server_info, dict) or server_info.get("name") != "deepseek-harness-sdk-runtime":
                raise DshProtocolError(
                    f"DSH SDK не подтвердил handshake: {result!r}"
                )
            self._initialized = True
            logger.info(
                f"[DSH-Runtime] Запущен DSH {DSH_EXPECTED_VERSION} | profile={self._profile_name} | "
                f"workspace={self._workspace} | gateway={self._gateway.base_url}"
            )
        except Exception:
            self.stop()
            raise

    def _check_version(self) -> None:
        _dsh_version(self._node_executable, self._cli_path, self._workspace)

    def _read_stderr(self) -> None:
        proc = self._process
        if proc is None or proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                text = str(line).rstrip("\r\n")
                if not text:
                    continue
                with self._stderr_lock:
                    self._stderr_tail.append(text)
                logger.debug(f"[DSH stderr] {text}")
        except Exception as exc:
            logger.debug(f"[DSH-Runtime] stderr reader stopped: {exc}")

    def _read_stdout(self) -> None:
        proc = self._process
        if proc is None or proc.stdout is None:
            return
        try:
            for raw_line in proc.stdout:
                line = str(raw_line).strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except Exception:
                    logger.warning(f"[DSH-Runtime] Не-JSON строка в stdout DSH: {line[:300]}")
                    continue
                if isinstance(message, dict):
                    self._handle_message(message)
        except Exception as exc:
            logger.debug(f"[DSH-Runtime] stdout reader stopped: {exc}")
        finally:
            self._fail_pending(
                DshProtocolError(
                    "DSH-процесс завершился до ответа на запрос. "
                    f"stderr: {self.stderr_tail()[-1000:]}"
                )
            )

    def _handle_message(self, message: Dict[str, Any]) -> None:
        if "id" in message and "method" not in message:
            self._handle_response(message)
            return
        if "id" in message and "method" in message:
            self._handle_server_request(message)
            return
        method = message.get("method")
        params = message.get("params")
        if method == "session.event" and isinstance(params, dict):
            session_id = str(params.get("sessionId") or "")
            event = params.get("event")
            if isinstance(event, dict):
                record = {"sessionId": session_id, "event": event}
                with self._event_log_lock:
                    self._event_log.append(record)
                if self._event_callback:
                    try:
                        self._event_callback(session_id, event)
                    except Exception:
                        logger.exception("[DSH-Runtime] event_callback failed")
        elif method == "session.status" and isinstance(params, dict):
            session_id = str(params.get("sessionId") or "")
            status = str(params.get("status") or "")
            if self._status_callback:
                try:
                    self._status_callback(session_id, status)
                except Exception:
                    logger.exception("[DSH-Runtime] status_callback failed")

    def _handle_response(self, message: Dict[str, Any]) -> None:
        request_id = message.get("id")
        with self._pending_lock:
            waiter = self._pending.pop(request_id, None)
        if waiter is None:
            return
        if message.get("error") is not None:
            waiter["error"] = DshProtocolError(str(message["error"]))
        else:
            waiter["result"] = message.get("result")
        waiter["event"].set()

    def _handle_server_request(self, message: Dict[str, Any]) -> None:
        method = str(message.get("method") or "")
        request_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        if method == "approval/request":
            handler = self._approval_handler
            fallback: Any = {"outcome": "cancelled"}
        elif method == "user-question/ask":
            handler = self._question_handler
            fallback = {"cancelled": True}
        else:
            self._send_json({
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {
                    "code": -32601,
                    "message": f"Client handler unavailable for {method}",
                },
            })
            return

        if handler is None:
            self._send_json({"jsonrpc": "2.0", "id": request_id, "result": fallback})
            return

        def _run_handler() -> None:
            result: Any = fallback
            try:
                result = handler(params)
                if method == "approval/request":
                    outcome = str(result or "")
                    if outcome not in ("allowed-once", "rejected", "cancelled"):
                        result = {"outcome": "cancelled"}
                    else:
                        result = {"outcome": outcome}
                else:
                    if not isinstance(result, dict):
                        result = {"cancelled": True}
            except Exception as exc:
                logger.error(f"[DSH-Runtime] Ошибка host-обработчика '{method}': {exc}")
                result = fallback
            try:
                self._send_json({
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": result,
                })
            except Exception as exc:
                logger.debug(f"[DSH-Runtime] Не удалось ответить на host-запрос '{method}': {exc}")

        threading.Thread(
            target=_run_handler,
            name=f"DSHHostRequest-{method}",
            daemon=True,
        ).start()

    def _fail_pending(self, error: DshProtocolError) -> None:
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for waiter in pending:
            waiter["error"] = error
            waiter["event"].set()
        self._initialized = False

    def _send_json(self, payload: Dict[str, Any]) -> None:
        proc = self._process
        if proc is None or proc.stdin is None:
            raise DshProtocolError("DSH-процесс не запущен.")
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                raise DshProtocolError(f"Не удалось записать JSON-RPC в DSH: {exc}") from exc

    def request(self, method: str, params: Any = None, *, timeout: float = 120.0) -> Any:
        proc = self._process
        if proc is None or proc.poll() is not None:
            raise DshProtocolError("DSH-процесс не запущен.")
        with self._pending_lock:
            request_id = self._next_request_id
            self._next_request_id += 1
            waiter = {"event": threading.Event()}
            self._pending[request_id] = waiter
        try:
            self._send_json({
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                **({"params": params} if params is not None else {}),
            })
        except Exception:
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise
        if not waiter["event"].wait(timeout=timeout):
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise DshProtocolError(f"Таймаут ответа DSH на '{method}' ({timeout}с).")
        if "error" in waiter:
            raise waiter["error"]
        return waiter.get("result")

    def set_neonroute_session_id(self, session_id: Optional[str]) -> None:
        """Bind telemetry to the owning NeonRoute chat, never to the DSH UUID."""
        self._neonroute_session_id = str(session_id or "").strip() or None

    def _begin_telemetry_turn(self) -> None:
        with self._telemetry_lock:
            self._turn_call_metrics = []
            self._telemetry_turn_active = True

    def _on_gateway_call_metrics(self, metrics: Dict[str, Any]) -> None:
        """Thread-safe sink called by the loopback gateway's upstream producer."""
        if not isinstance(metrics, dict):
            return
        with self._telemetry_lock:
            if not self._telemetry_turn_active:
                return
            self._turn_call_metrics.append(dict(metrics))

    def _collect_turn_call_metrics(self) -> List[Dict[str, Any]]:
        with self._telemetry_lock:
            calls = [
                dict(item)
                for item in self._turn_call_metrics
                if isinstance(item, dict)
            ]
            self._turn_call_metrics = []
            self._telemetry_turn_active = False
        return calls

    @staticmethod
    def _event_payload(record: Any) -> Dict[str, Any]:
        if not isinstance(record, dict):
            return {}
        inner = record.get("event")
        if isinstance(inner, dict):
            return inner
        return record

    @staticmethod
    def _sum_optional(calls: List[Dict[str, Any]], key: str) -> Optional[int]:
        values: List[int] = []
        for call in calls:
            value = call.get(key)
            if value is None or isinstance(value, bool):
                continue
            try:
                values.append(int(value))
            except (TypeError, ValueError, OverflowError):
                continue
        return sum(values) if values else None

    @staticmethod
    def _as_optional_int(value: Any) -> Optional[int]:
        if value is None or isinstance(value, bool):
            return None
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _as_optional_float(value: Any) -> Optional[float]:
        if value is None or isinstance(value, bool):
            return None
        try:
            return float(value)
        except (TypeError, ValueError, OverflowError):
            return None

    def _collect_event_stats(
        self,
        events: List[Dict[str, Any]],
    ) -> tuple[Optional[int], Optional[int], Optional[float]]:
        """Derive real model-step/tool facts from DSH events.

        Reuses the existing tool-event normalizer for duration_ms instead of
        parsing tool payloads a second time in this module.
        """
        steps: set[int] = set()
        tool_call_count = 0
        tool_result_count = 0
        tool_durations: List[float] = []
        try:
            from services.dsh_tool_event_normalizer import DshToolEventNormalizer

            normalizer = DshToolEventNormalizer()
        except Exception:
            normalizer = None

        for record in events or []:
            event = self._event_payload(record)
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("type") or "")
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            raw_step = data.get("step")
            if (
                isinstance(raw_step, int)
                and not isinstance(raw_step, bool)
                and raw_step >= 0
            ):
                steps.add(raw_step)
            if normalizer is None:
                continue
            try:
                if event_type == "tool/call":
                    normalized = normalizer.normalize_tool_call(
                        event,
                        workspace_dir=self._workspace,
                    )
                    tool_call_count += 1
                    if normalized.step is not None and normalized.step >= 0:
                        steps.add(int(normalized.step))
                elif event_type == "tool/result":
                    normalized = normalizer.normalize_tool_result(
                        event,
                        workspace_dir=self._workspace,
                    )
                    tool_result_count += 1
                    if normalized.step is not None and normalized.step >= 0:
                        steps.add(int(normalized.step))
                    if normalized.duration_ms is not None:
                        tool_durations.append(float(normalized.duration_ms))
            except Exception:
                logger.debug(
                    "[DSH-Runtime] Не удалось нормализовать tool-событие для телеметрии",
                    exc_info=True,
                )

        tool_calls: Optional[int] = None
        if tool_call_count or tool_result_count:
            tool_calls = tool_call_count if tool_call_count > 0 else tool_result_count
        steps_count = len(steps) if steps else None
        tool_duration_ms = sum(tool_durations) if tool_durations else None
        return steps_count, tool_calls, tool_duration_ms

    def _build_context_snapshot(
        self,
        final_call: Dict[str, Any],
        *,
        turn_id: str,
        captured_at: float,
    ) -> Optional[ContextSnapshot]:
        prompt_tokens = self._as_optional_int(final_call.get("prompt_tokens"))
        used_tokens = prompt_tokens
        source = "server_usage"
        if used_tokens is None:
            used_tokens = self._as_optional_int(
                final_call.get("estimated_prompt_tokens")
            )
            source = "estimate"
        if used_tokens is None:
            return None

        limit_tokens = self._as_optional_int(final_call.get("context_limit"))
        if limit_tokens is None or limit_tokens <= 0:
            limit_tokens = int(self._context_limit_tokens or 0)
        limit_source = str(final_call.get("context_limit_source") or "").strip()
        if not limit_source or limit_source == "unknown":
            limit_source = self._context_limit_source or "unknown"
        runtime_limit = self._as_optional_int(
            final_call.get("runtime_limit_tokens")
        )
        reserved_output = self._as_optional_int(
            final_call.get("reserved_output_tokens")
        )
        system_tokens = self._as_optional_int(final_call.get("system_tokens"))
        history_tokens = self._as_optional_int(final_call.get("history_tokens"))
        return ContextSnapshot(
            session_id=self._neonroute_session_id,
            turn_id=turn_id,
            limit_tokens=max(0, int(limit_tokens or 0)),
            limit_source=str(limit_source or "unknown"),
            runtime_limit_tokens=runtime_limit,
            used_tokens=max(0, int(used_tokens)),
            reserved_output_tokens=max(0, int(reserved_output or 0)),
            source=source,
            system_tokens=system_tokens,
            tools_rag_tokens=None,
            history_tokens=history_tokens,
            other_tokens=None,
            breakdown_source="estimate",
            captured_at=float(captured_at),
            model_id=str(final_call.get("model_id") or ""),
            requested_model_id=str(final_call.get("requested_model_id") or ""),
            backend_kind=str(final_call.get("backend_kind") or "unknown"),
            context_epoch=0,
        )

    def _build_turn_metrics(
        self,
        calls: List[Dict[str, Any]],
        events: List[Dict[str, Any]],
        *,
        started_at: float,
        started_mono: float,
    ) -> TurnMetrics:
        final_call = calls[-1]
        prompt_tokens = self._sum_optional(calls, "prompt_tokens")
        completion_tokens = self._sum_optional(calls, "completion_tokens")
        decode_values = [
            value
            for value in (
                self._as_optional_float(call.get("decode_ms"))
                for call in calls
            )
            if value is not None
        ]
        decode_ms = sum(decode_values) if decode_values else None
        ttft_ms = self._as_optional_float(calls[0].get("ttft_ms"))
        tokens_per_second = None
        if (
            completion_tokens is not None
            and completion_tokens > 0
            and decode_ms is not None
            and decode_ms > 0
        ):
            tokens_per_second = float(completion_tokens) / (decode_ms / 1000.0)

        turn_id = uuid.uuid4().hex
        finished_at = time.time()
        total_ms = max(0.0, (time.perf_counter() - started_mono) * 1000.0)
        model_id = str(final_call.get("model_id") or "")
        backend_kind = str(final_call.get("backend_kind") or "unknown")
        usage_source = (
            "server_usage"
            if prompt_tokens is not None or completion_tokens is not None
            else "none"
        )

        cache = final_call.get("cache_state")
        if isinstance(cache, CacheState):
            cache = replace(cache, session_id=self._neonroute_session_id or "")
        else:
            cache_n = self._as_optional_int(final_call.get("cache_n"))
            prompt_n = self._as_optional_int(final_call.get("prompt_n"))
            cached_tokens = self._as_optional_int(final_call.get("cached_tokens"))
            if model_id and (
                cache_n is not None
                or prompt_n is not None
                or cached_tokens is not None
            ):
                cache = build_cache_state(
                    session_id=str(self._neonroute_session_id or ""),
                    model_id=model_id,
                    backend_kind=backend_kind,
                    is_cloud=bool(final_call.get("is_cloud"))
                    or backend_kind == "cloud",
                    cache_n=int(cache_n or 0),
                    prompt_n=int(prompt_n or 0),
                    cache_n_known=cache_n is not None,
                    prompt_n_known=prompt_n is not None,
                    prompt_tokens=int(
                        self._as_optional_int(final_call.get("prompt_tokens")) or 0
                    ),
                    cached_tokens=cached_tokens,
                    updated_at=finished_at,
                )
            else:
                cache = None

        context = self._build_context_snapshot(
            final_call,
            turn_id=turn_id,
            captured_at=finished_at,
        )
        steps, tool_calls, tool_duration_ms = self._collect_event_stats(events)

        return TurnMetrics(
            session_id=self._neonroute_session_id,
            turn_id=turn_id,
            request_id=uuid.uuid4().hex,
            purpose="engineer",
            is_service=False,
            model_id=model_id,
            backend_kind=backend_kind,
            started_at=float(started_at) if started_at is not None else finished_at,
            finished_at=finished_at,
            queue_wait_ms=None,
            ttft_ms=ttft_ms,
            decode_ms=decode_ms,
            total_ms=total_ms,
            tokens_per_second=tokens_per_second,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            usage_source=usage_source,
            cache=cache,
            context=context,
            tool_calls=tool_calls,
            tool_duration_ms=tool_duration_ms,
            steps=steps,
        )

    def _finalize_telemetry_turn(
        self,
        *,
        started_at: float,
        started_mono: float,
        start_index: int,
    ) -> None:
        try:
            wait_for_idle = getattr(self._gateway, "wait_for_idle", None)
            if callable(wait_for_idle):
                try:
                    wait_for_idle(timeout=5.0)
                except Exception:
                    logger.debug(
                        "[DSH-Runtime] Не удалось дождаться завершения upstream-потоков",
                        exc_info=True,
                    )
            events = self.events_since(start_index)
            calls = self._collect_turn_call_metrics()
            if not calls:
                return
            metrics = self._build_turn_metrics(
                calls,
                events,
                started_at=started_at,
                started_mono=started_mono,
            )
            signal_obj = getattr(self._lm_client, "generation_telemetry", None)
            emit = getattr(signal_obj, "emit", None)
            if callable(emit):
                emit(metrics)
            else:
                logger.debug(
                    "[DSH-Runtime] lm_client не предоставляет generation_telemetry"
                )
        except Exception:
            logger.exception("[DSH-Runtime] Не удалось собрать телеметрию инженерного хода")
        finally:
            with self._telemetry_lock:
                self._telemetry_turn_active = False
                self._turn_call_metrics = []

    def prompt(
        self,
        session_id: str,
        text: str,
        *,
        timeout: float = 300.0,
        neonroute_session_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not self._initialized:
            raise DshProtocolError("DSH-рантайм не инициализирован.")
        if neonroute_session_id is not None:
            self.set_neonroute_session_id(neonroute_session_id)
        with self._event_log_lock:
            start_index = len(self._event_log)
        turn_started_at = time.time()
        turn_started_mono = time.perf_counter()
        self._begin_telemetry_turn()
        try:
            self.request(
                "session/prompt",
                {
                    "sessionId": session_id,
                    "contentBlocks": [{"type": "text", "text": text}],
                },
                timeout=30.0,
            )
            self.request("session/wait", {"sessionId": session_id}, timeout=timeout)
            with self._event_log_lock:
                return list(self._event_log[start_index:])
        finally:
            self._finalize_telemetry_turn(
                started_at=turn_started_at,
                started_mono=turn_started_mono,
                start_index=start_index,
            )

    def resume_session(self, session_id: str, *, permission_mode: Optional[str] = None) -> None:
        """Восстанавливает сохранённую DSH-сессию после перезапуска рантайма."""
        if not self._initialized:
            raise DshProtocolError("DSH-рантайм не инициализирован.")
        params: Dict[str, Any] = {"sessionId": session_id}
        if permission_mode:
            params["permissionMode"] = permission_mode
        self.request("session/resume", params, timeout=60.0)

    def cancel(self) -> None:
        """Штатная отмена SDK-рантайма: закрытие процесса и его loopback-шлюза."""
        self.stop()

    def events_since(self, index: int) -> List[Dict[str, Any]]:
        with self._event_log_lock:
            return list(self._event_log[index:])

    def stderr_tail(self) -> str:
        with self._stderr_lock:
            return "\n".join(self._stderr_tail)

    def stop(self, timeout: float = 10.0) -> None:
        proc = self._process
        try:
            if proc is not None and proc.poll() is None:
                if self._initialized:
                    try:
                        self.request("shutdown", timeout=min(5.0, timeout))
                    except Exception as exc:
                        logger.debug(f"[DSH-Runtime] shutdown не подтверждён: {exc}")
                else:
                    proc.terminate()
            if proc is not None:
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    try:
                        if stream is not None:
                            stream.close()
                    except Exception:
                        pass
        finally:
            self._process = None
            self._initialized = False
            for thread in (self._stdout_thread, self._stderr_thread):
                if thread is not None and thread is not threading.current_thread():
                    thread.join(timeout=2.0)
            self._stdout_thread = None
            self._stderr_thread = None
            self._fail_pending(DshProtocolError("DSH-рантайм остановлен."))
            try:
                self._gateway.stop()
            except Exception:
                logger.exception("[DSH-Runtime] Ошибка остановки loopback-шлюза")

    def __enter__(self) -> "DshAgentRuntime":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


__all__ = [
    "DSH_EXPECTED_VERSION",
    "DshAgentRuntime",
    "DshProtocolError",
    "DshRuntimeError",
]

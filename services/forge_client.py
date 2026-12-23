"""
Stable Diffusion WebUI Forge Client for NeonRoute
Communicates with Forge REST API at http://127.0.0.1:7860
Supports pre-flight server availability checks, checkpoint switching,
txt2img generation, and hardware-safe cancellation.
"""

import os
import re
import time
import json
import copy
import socket
import base64
import logging
import threading
import requests
from pathlib import Path
from typing import List, Dict, Tuple, Optional, Any
from PyQt6.QtCore import QObject, pyqtSignal
from config import OUTPUTS_DIR, DEFAULT_SD_SETTINGS, FORGE_ENABLE_VAE_TILING, FORGE_ROOT_DIR
from core.forge_locator import get_clean_forge_env

logger = logging.getLogger("NeonRoute.ForgeClient")

SDXL_MARKERS = ("xl", "sdxl", "pony", "dmd", "insta", "mop")


def is_sdxl_checkpoint(model_name: str) -> bool:
    """
    Определяет, относится ли чекпоинт к архитектуре SDXL.
    Проверяет маркеры в имени файла: 'xl', 'sdxl', 'pony', 'dmd', 'insta', 'mop' (без учета регистра)
    либо сверяет размер/метаданные, если модель присутствует в реестре.
    """
    if not model_name:
        return False
    name_str = str(model_name).strip()
    if not name_str:
        return False
    name_lower = name_str.lower()

    if any(m in name_lower for m in SDXL_MARKERS):
        return True

    try:
        from services.art_director_config import load_art_director_models
        for m in load_art_director_models():
            ckpt = str(m.get("checkpoint", "")).lower()
            m_id = str(m.get("id", "")).lower()
            m_name = str(m.get("name", "")).lower()
            if name_lower in (ckpt, m_id, m_name) or (ckpt and ckpt in name_lower):
                arch = str(m.get("architecture", "")).lower()
                base_model = str(m.get("base_model", "")).lower()
                if "sdxl" in arch or "sdxl" in base_model or "pony" in arch:
                    return True
                if any(m_marker in ckpt for m_marker in SDXL_MARKERS):
                    return True
                size_gb = m.get("size_gb") or m.get("size")
                if size_gb and isinstance(size_gb, (int, float)) and size_gb > 5.0:
                    return True
    except Exception:
        pass

    return False

STAGE_DETECTORS = [
    ("hand_yolov8", "✋ Улучшение рук"),
    ("face_mesh_eyes", "👁️ Детализация взгляда"),
    ("face", "👤 Улучшение лица"),
    ("person_yolov8", "✨ Детализация силуэта"),
    ("deepfashion", "👗 Прорисовка костюма"),
    ("codeformer", "🪄 Нейрореставрация"),
    ("gfpgan", "🪄 Нейрореставрация"),
]

# Фильтр экстремальных динамических перекрытий, где детектор YOLO ошибается в геометрии лица
INTIMATE_DYNAMIC_TRIGGERS = [
    "oral", "blowjob", "blow job", "deepthroat", "kneeling", "on knees",
    "close-up interaction", "closeup interaction", "минет", "на коленях"
]


def has_intimate_or_dynamic_triggers(text: str) -> bool:
    """
    Detects intimate or dynamic triggers in prompt where face_yolov8n ADetailer
    fails due to extreme angles, occlusions, or tilted views.
    """
    if not text:
        return False
    lower = text.lower()
    for trig in INTIMATE_DYNAMIC_TRIGGERS:
        if " " in trig or "-" in trig:
            if trig in lower or trig.replace("-", " ") in lower or trig.replace(" ", "-") in lower:
                return True
        else:
            if re.search(rf"\b{re.escape(trig)}\b", lower):
                return True
    return False


class ForgeOfflineError(ConnectionError):
    """Raised when Forge server is not reachable or still booting."""
    pass


class CloudImageAPIError(RuntimeError):
    """Raised when cloud image generation fails due to config, auth, quota, or provider error."""
    pass


class ForgeClient(QObject):
    generation_progress = pyqtSignal(str, int)  # stage_name, percent
    image_saved = pyqtSignal(str)  # file_path
    _instance: Optional['ForgeClient'] = None

    @classmethod
    def get_instance(cls) -> 'ForgeClient':
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, base_url: str = "http://127.0.0.1:7860", parent=None, system_monitor=None):
        super().__init__(parent)
        ForgeClient._instance = self
        self.base_url = base_url.rstrip("/")
        self.system_monitor = system_monitor
        self._unload_lock = threading.Lock()
        self._last_vram_wait_ts: float = 0.0
        self._current_session: Optional[requests.Session] = None
        self._is_aborted = False
        self._checkpoint_unloaded = False
        self._has_loaded_model_in_vram = False
        self._last_vram_policy_key: Optional[Tuple[bool, int]] = None
        self._last_vram_mode: Optional[str] = None
        self._last_always_offload: Optional[bool] = None
        self._last_requested_checkpoint: Optional[str] = None
        self._last_requested_dtype: Optional[str] = None
        self._never_oom_vae_active: bool = False
        self._cached_scripts: Optional[Dict[str, List[str]]] = None
        self._cached_models: Optional[List[Dict[str, str]]] = None
        self._cached_models_ts: float = 0.0
        self._checkpoint_cache_size: int = 0
        self._cached_upscalers: Optional[List[str]] = None
        self._cached_samplers: Optional[List[str]] = None
        self._cached_schedulers: Optional[List[str]] = None
        self._cached_embeddings: Optional[List[str]] = None
        self._free_vram_supported: bool = True
        self._free_vram_warned: bool = False
        self.last_generation_info: Dict[str, Any] = {}

    def get_installed_embeddings(self) -> List[str]:
        """Опрашивает доступные Textual Inversion эмбеддинги с локальным файловым сканированием."""
        if self._cached_embeddings is not None:
            return self._cached_embeddings
        found = []
        try:
            resp = requests.get(f"{self.base_url}/sdapi/v1/embeddings", timeout=1.0)
            if resp.status_code == 200:
                loaded = resp.json().get("loaded", {})
                found.extend([k for k in loaded.keys()])
        except Exception:
            pass

        # Надежный поиск файлов на диске через единый резолвер AssetValidator (без хардкода путей)
        local_emb_dirs = []
        try:
            from core.forge_locator import resolve_forge_embeddings_directories
            from services.asset_validator import AssetValidator
            local_emb_dirs.extend(AssetValidator.resolve_embeddings_dirs())
            for d in resolve_forge_embeddings_directories(forge_root=FORGE_ROOT_DIR):
                if d not in local_emb_dirs:
                    local_emb_dirs.append(d)
            webui_dir = AssetValidator.resolve_webui_dir(FORGE_ROOT_DIR)
            if webui_dir is not None:
                for sub in (webui_dir / "embeddings", webui_dir / "models" / "embeddings"):
                    r = sub.resolve()
                    if r not in local_emb_dirs:
                        local_emb_dirs.append(r)
        except Exception:
            local_emb_dirs = [
                FORGE_ROOT_DIR / "embeddings",
                FORGE_ROOT_DIR / "models" / "embeddings",
            ]
        for d in local_emb_dirs:
            if d.exists():
                try:
                    for f in d.rglob("*"):
                        if f.is_file() and f.suffix.lower() in (".pt", ".bin", ".safetensors"):
                            stem = f.stem
                            if stem not in found:
                                found.append(stem)
                except Exception:
                    pass

        self._cached_embeddings = found
        if found:
            logger.info(f"[ForgeClient] Активные эмбеддинги: {self._cached_embeddings}")
        return self._cached_embeddings

    def _fetch_cached_names(
        self,
        endpoint: str,
        cache_attr: str,
        label: str,
        keys: Tuple[str, ...] = ("name",),
    ) -> List[str]:
        """Fetches and caches a list of named items from a Forge /sdapi/v1/* endpoint."""
        cached = getattr(self, cache_attr, None)
        if cached is not None:
            return cached
        try:
            resp = requests.get(f"{self.base_url}{endpoint}", timeout=2.0)
            if resp.status_code == 200:
                data = resp.json()
                result: List[str] = []
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    val = next((str(item[k]).strip() for k in keys if item.get(k)), "")
                    if val and val not in result:
                        result.append(val)
                setattr(self, cache_attr, result)
                logger.info(f"Forge detected {label}: {result}")
                return result
        except Exception as e:
            logger.debug(f"Could not fetch {label} from Forge: {e}")
        return []

    def get_upscalers(self) -> List[str]:
        """
        Retrieves list of available upscalers from Forge (/sdapi/v1/upscalers).
        Fast check with 2.0s timeout, cached in self._cached_upscalers.
        """
        return self._fetch_cached_names("/sdapi/v1/upscalers", "_cached_upscalers", "upscalers")

    def get_samplers(self) -> List[str]:
        """Retrieves available samplers from Forge (/sdapi/v1/samplers), cached."""
        return self._fetch_cached_names("/sdapi/v1/samplers", "_cached_samplers", "samplers")

    def get_schedulers(self) -> List[str]:
        """Retrieves available schedulers from Forge (/sdapi/v1/schedulers), cached."""
        return self._fetch_cached_names(
            "/sdapi/v1/schedulers", "_cached_schedulers", "schedulers", keys=("label", "name")
        )

    def has_script(self, script_title: str, tab: str = "txt2img") -> bool:
        """Проверяет наличие alwayson-скрипта в Forge (/sdapi/v1/scripts) с кэшированием."""
        if not script_title:
            return False
        try:
            if self._cached_scripts is None:
                resp = requests.get(f"{self.base_url}/sdapi/v1/scripts", timeout=1.5)
                if getattr(resp, "status_code", None) == 200:
                    data = resp.json()
                    if isinstance(data, dict) and any(isinstance(v, list) for v in data.values()):
                        self._cached_scripts = {
                            str(k): [str(s).strip().lower() for s in v]
                            for k, v in data.items()
                            if isinstance(v, list)
                        }
            if isinstance(self._cached_scripts, dict):
                return script_title.strip().lower() in self._cached_scripts.get(tab, [])
        except Exception:
            pass
        return False

    def resolve_safe_hires_settings(
        self,
        requested_upscaler: Optional[str] = None,
        requested_denoising: Optional[float] = None
    ) -> tuple[str, float]:
        """
        Dynamically selects a safe, high-quality upscaler with intelligent denoising pairing:
        - If 'R-ESRGAN 4x+' (or 'R-ESRGAN 4x+ Anime6B' for anime) is available in Forge,
          prioritize it while preserving the author's custom denoising strength (e.g. 0.35 for realistic models).
        - If only built-in 'Latent' is available (fallback): if denoise < 0.48, automatically
          adjust to 0.50 to eliminate latent space blur.
        """
        available = self.get_upscalers()
        available_map = {u.strip().lower(): u for u in available}

        target = (requested_upscaler or DEFAULT_SD_SETTINGS.get("hr_upscaler", "R-ESRGAN 4x+")).strip()
        default_denoise = DEFAULT_SD_SETTINGS.get("denoising_strength", 0.35)
        denoise = requested_denoising if requested_denoising is not None else default_denoise

        selected_upscaler = None

        # Built-in Latent upscalers are always supported by Forge core even though
        # /sdapi/v1/upscalers only returns pixel-space / ESRGAN upscalers.
        if target.lower() == "latent" or target.lower().startswith("latent ("):
            if denoise < 0.48:
                denoise = 0.50
            return target, denoise

        # Priority 1: Check if requested upscaler or ESRGAN is available
        if target.lower() in available_map:
            selected_upscaler = available_map[target.lower()]
            if selected_upscaler.lower() == "latent" or selected_upscaler.lower().startswith("latent ("):
                if denoise < 0.48:
                    denoise = 0.50
            return selected_upscaler, denoise

        logger.warning(
            f"[ForgeClient] Апскейлер '{target}' не найден в Forge "
            f"(отсутствует в папке или удалён). Доступные: {available}."
        )

        if "anime" in target.lower() and "r-esrgan 4x+ anime6b" in available_map:
            selected_upscaler = available_map["r-esrgan 4x+ anime6b"]
        elif "r-esrgan 4x+" in available_map:
            selected_upscaler = available_map["r-esrgan 4x+"]
        elif "r-esrgan 4x+ anime6b" in available_map:
            selected_upscaler = available_map["r-esrgan 4x+ anime6b"]

        if selected_upscaler:
            logger.warning(
                f"[ForgeClient] Резервная замена апскейлера: '{target}' -> '{selected_upscaler}' (denoise={denoise})."
            )
            return selected_upscaler, denoise

        # Fallback to native Latent (built into SD core, 0 network downloads)
        if denoise < 0.48:
            denoise = 0.50
        logger.error(
            f"[ForgeClient] Ошибка выбора апскейлера: '{target}' и резервные ESRGAN не найдены в Forge. "
            f"Аварийный откат на встроенный 'Latent' (denoise={denoise})."
        )
        return "Latent", denoise

    def is_server_ready(self, timeout: float = 1.0) -> bool:
        """
        Fast lightweight pre-flight check to verify if Forge port is open
        and responding to API requests via /sdapi/v1/options (with 404 fallback to cached get_models).
        In Cloud Image API mode, validates active cloud configuration without touching port 7860.
        """
        from utils.config_manager import get_active_cloud_image_config, is_cloud_image_enabled
        if is_cloud_image_enabled():
            return get_active_cloud_image_config() is not None

        try:
            with socket.create_connection(("127.0.0.1", 7860), timeout=timeout):
                pass
        except (socket.timeout, ConnectionRefusedError, OSError):
            return False

        try:
            resp = requests.get(f"{self.base_url}/sdapi/v1/options", timeout=timeout)
            if resp.status_code == 200:
                return True
            if resp.status_code == 404:
                return bool(self._get_models_cached())
            return False
        except Exception:
            return False

    def check_health(self) -> Tuple[bool, str]:
        """Checks if SD Forge server (or active Cloud Image API) is reachable."""
        from utils.config_manager import get_active_cloud_image_config, is_cloud_image_enabled
        if is_cloud_image_enabled():
            cloud_cfg = get_active_cloud_image_config()
            if cloud_cfg is not None:
                return True, f"Cloud Art: {cloud_cfg['model_id']}"
            return False, "Cloud Art: не настроен"

        try:
            resp = requests.get(f"{self.base_url}/sdapi/v1/options", timeout=1.5)
            if resp.status_code == 200:
                return True, "SD Forge Online"
            if resp.status_code == 404:
                if self._get_models_cached():
                    return True, "SD Forge Online"
                return False, "HTTP 404"
            return False, f"HTTP {resp.status_code}"
        except requests.exceptions.ConnectionError:
            return False, "SD Forge Offline"
        except Exception as e:
            return False, f"Offline ({str(e)})"

    @staticmethod
    def parse_progress_payload(
        data: Dict[str, Any],
        is_hr_enabled: bool = False,
        steps_hr: int = 0,
        last_step: int = 0,
        base_pass_finished: bool = False,
    ) -> Tuple[Dict[str, Any], bool]:
        """Нормализует JSON-ответ /sdapi/v1/progress и определяет стадию генерации."""
        state = data.get("state") or {}
        raw_textinfo = str(state.get("textinfo") or "")
        textinfo = raw_textinfo.lower()
        step = int(state.get("sampling_step") or 0)
        total_steps = int(state.get("sampling_steps") or 0)
        progress_float = float(data.get("progress") or 0.0)
        eta_relative = float(data.get("eta_relative") or 0.0)

        stage_name = None
        for keyword, title in STAGE_DETECTORS:
            if keyword in textinfo:
                stage_name = title
                break

        if not stage_name:
            if step < last_step and last_step > 0:
                base_pass_finished = True
            if "hires" in textinfo or base_pass_finished or (is_hr_enabled and step > 0 and total_steps == steps_hr):
                stage_name = "🔍 Повышение четкости"
            elif total_steps > 0 or step > 0 or progress_float > 0.0:
                stage_name = "🎨 Создание общего плана"

        if total_steps > 0:
            pct = int((step / total_steps) * 100)
        else:
            pct = int(progress_float * 100)
        pct = max(0, min(100, pct))

        parsed = {
            "progress": progress_float,
            "step": step,
            "total_steps": total_steps,
            "eta_relative": eta_relative,
            "textinfo": raw_textinfo,
            "stage_name": stage_name,
            "percent": pct,
        }
        return parsed, base_pass_finished

    def get_progress(self, timeout: float = 1.0) -> Dict[str, Any]:
        """Возвращает нормализованный снимок прогресса генерации из /sdapi/v1/progress."""
        try:
            resp = requests.get(
                f"{self.base_url}/sdapi/v1/progress",
                params={"skip_current_image": "true"},
                timeout=timeout,
            )
            if resp.status_code == 200:
                parsed, _ = self.parse_progress_payload(resp.json())
                return parsed
        except Exception:
            pass
        return {
            "progress": 0.0,
            "step": 0,
            "total_steps": 0,
            "eta_relative": 0.0,
            "textinfo": "",
            "stage_name": None,
            "percent": 0,
        }

    def _get_models_cached(self) -> List[Dict[str, str]]:
        """Returns cached sd-models within 10s TTL, otherwise calls zero-arg get_models()."""
        if (
            self._cached_models is not None
            and (time.monotonic() - self._cached_models_ts) < 10.0
        ):
            return list(self._cached_models)
        return self.get_models()

    def get_models(self, force_refresh: bool = False) -> List[Dict[str, str]]:
        """
        Retrieves list of checkpoints available in Forge (or active Cloud Image model) and updates the 10s TTL cache.
        """
        from utils.config_manager import get_active_cloud_image_config, is_cloud_image_enabled
        if is_cloud_image_enabled():
            cloud_cfg = get_active_cloud_image_config()
            if cloud_cfg is None:
                return []
            entry = {
                "title": f"cloud::{cloud_cfg['preset']}::{cloud_cfg['model_id']}",
                "model_name": cloud_cfg["model_id"],
                "display_name": cloud_cfg["model_display_name"],
            }
            self._cached_models = [entry]
            self._cached_models_ts = time.monotonic()
            return [entry]

        try:
            resp = requests.get(f"{self.base_url}/sdapi/v1/sd-models", timeout=2.5)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list) and data:
                    self._cached_models = list(data)
                    self._cached_models_ts = time.monotonic()
                    return list(data)
                return data if isinstance(data, list) else []
            return []
        except Exception as e:
            logger.debug(f"Failed to fetch models from Forge: {e}")
            return []

    def get_disk_checkpoints(self) -> Tuple[bool, List[str]]:
        """
        Scans local Forge checkpoint directories strictly on disk.
        Returns (found_any_dir, filenames) so callers can distinguish
        'Forge directory not configured/offline' from '0 checkpoints on disk'.
        """
        import config
        mod_root = globals().get("FORGE_ROOT_DIR")
        cfg_root = getattr(config, "FORGE_ROOT_DIR", None)
        curr_root = mod_root if (mod_root is not None and mod_root != cfg_root) else (cfg_root or mod_root)

        candidate_dirs = []
        if (mod_root is None or mod_root == cfg_root) and hasattr(config, "get_forge_models_dir"):
            try:
                candidate_dirs.append(config.get_forge_models_dir())
            except Exception:
                pass
        if curr_root:
            p_root = Path(curr_root).resolve()
            candidate_dirs.extend([
                p_root / "models" / "Stable-diffusion",
                p_root / "webui" / "models" / "Stable-diffusion",
                p_root / "webui_forge_cu121_torch231" / "webui" / "models" / "Stable-diffusion"
            ])

        seen_dirs = set()
        checkpoints: List[str] = []
        for cand_dir in candidate_dirs:
            try:
                r_dir = Path(cand_dir).resolve()
                if r_dir in seen_dirs or not r_dir.is_dir():
                    continue
                seen_dirs.add(r_dir)
                for f in r_dir.iterdir():
                    if f.is_file() and f.suffix.lower() in (".safetensors", ".ckpt"):
                        if f.name not in checkpoints:
                            checkpoints.append(f.name)
            except Exception as e:
                logger.debug(f"Failed to scan local Forge models dir {cand_dir}: {e}")

        return bool(seen_dirs), checkpoints

    def get_installed_checkpoints(self) -> List[str]:
        """
        Retrieves list of checkpoint names/files installed in Forge.
        Queries GET http://127.0.0.1:7860/sdapi/v1/sd-models only if Forge is running.
        Otherwise immediately falls back to fast local disk scan (<1 ms).
        """
        checkpoints: List[str] = []
        if hasattr(self, "is_running") and self.is_running():
            try:
                resp = requests.get(f"{self.base_url}/sdapi/v1/sd-models", timeout=1.0)
                if resp.status_code == 200:
                    data = resp.json()
                    for item in data:
                        if isinstance(item, dict):
                            fn = item.get("filename")
                            name = ""
                            if fn:
                                name = Path(fn).name
                            if not name:
                                name = item.get("model_name") or item.get("title", "")
                            name = str(name).strip()
                            if name and name not in checkpoints:
                                checkpoints.append(name)
            except Exception as e:
                logger.debug(f"Failed to fetch installed checkpoints from Forge API: {e}")

        _, disk_checkpoints = self.get_disk_checkpoints()
        for name in disk_checkpoints:
            if name not in checkpoints:
                checkpoints.append(name)

        return checkpoints

    def refresh_checkpoints(self) -> bool:
        """
        Triggers POST /sdapi/v1/refresh-checkpoints to re-scan Forge models folder.
        """
        try:
            resp = requests.post(f"{self.base_url}/sdapi/v1/refresh-checkpoints", timeout=10.0)
            return resp.status_code == 200
        except Exception as e:
            logger.debug(f"Failed to refresh Forge checkpoints via API: {e}")
            return False

    @staticmethod
    def launch_forge_process_silently(launcher_path: Optional[Path] = None):
        """
        Safely launches Forge background process on Windows strictly without
        command prompt or PowerShell windows popping up (SW_HIDE + CREATE_NO_WINDOW).
        """
        import subprocess
        import sys
        from config import FORGE_LAUNCHER_PATH

        target = launcher_path or FORGE_LAUNCHER_PATH
        if not target.exists():
            logger.error(f"Forge launcher not found: {target}")
            return None

        startupinfo = None
        creationflags = 0
        if sys.platform == "win32":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0  # SW_HIDE
            creationflags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP

        cmd = ["cmd.exe", "/c", str(target)]
        try:
            from config import FORGE_EXTRA_ARGS
            from services.art_director.vram_policy import resolve_forge_startup_flags

            startup_flags, startup_meta = resolve_forge_startup_flags(
                llm_active=False,
                extra_args=list(FORGE_EXTRA_ARGS) if FORGE_EXTRA_ARGS else None,
                launcher_path=target,
            )
            cmd.extend(startup_flags)
            ad_no_hf_val = startup_meta.get("ad_no_huggingface", True)
            logger.info(
                f"[ForgeClient] Стартовые флаги Forge: VRAM={startup_meta['total_vram_gb']:.1f}GB | "
                f"ad_no_huggingface={ad_no_hf_val} | "
                f"pin_shared_memory={startup_meta['pin_shared_memory']} ({startup_meta['pin_reason']})"
            )
            if not ad_no_hf_val:
                logger.info("[ForgeClient] 🌐 Флаг --ad-no-huggingface выключен (снят): автоскачивание моделей ADetailer с Hugging Face разрешено.")
        except Exception:
            pass

        return subprocess.Popen(
            cmd,
            cwd=str(target.parent),
            startupinfo=startupinfo,
            creationflags=creationflags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=get_clean_forge_env()
        )

    def get_current_model(self) -> Optional[str]:
        """Queries currently loaded checkpoint model in Forge."""
        try:
            resp = requests.get(f"{self.base_url}/sdapi/v1/options", timeout=2.5)
            if resp.status_code == 200:
                return resp.json().get("sd_model_checkpoint")
        except Exception as e:
            logger.debug(f"Failed to query active Forge checkpoint: {e}")
        return None

    def _wait_for_vram_clear(self):
        """Ожидание физического освобождения VRAM драйвером WDDM после выгрузки LLM."""
        if hasattr(self, "_last_vram_wait_ts") and (time.time() - self._last_vram_wait_ts < 2.0):
            return

        logger.info("ForgeClient: ожидание освобождения адресного пространства VRAM драйвером...")
        monitor = getattr(self, "system_monitor", None)
        if not monitor and hasattr(self, "parent") and self.parent():
            monitor = getattr(self.parent(), "system_monitor", None)

        if monitor and hasattr(monitor, "get_free_vram_mb"):
            total_vram_mb = 8192
            try:
                if hasattr(monitor, "get_total_vram_mb"):
                    cand = monitor.get_total_vram_mb()
                    if isinstance(cand, (int, float)) and cand > 0:
                        total_vram_mb = int(cand)
                elif isinstance(getattr(monitor, "_last_emitted_stats", None), dict):
                    cand = monitor._last_emitted_stats.get("vram_total_mb")
                    if isinstance(cand, (int, float)) and cand > 0:
                        total_vram_mb = int(cand)
                else:
                    import pynvml
                    pynvml.nvmlInit()
                    handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                    info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                    total_vram_mb = int(info.total / (1024 * 1024))
            except Exception:
                pass
            target_free_mb = min(3800, max(512, int(total_vram_mb * 0.65)))

            start_t = time.time()
            # Динамическое ожидание (до 4.0 секунд с шагом 150 мс), пока free_mb >= target_free_mb
            free_mb = 0
            while time.time() - start_t < 4.0:
                free_mb = monitor.get_free_vram_mb()
                if free_mb >= target_free_mb:
                    logger.info(f"ForgeClient: VRAM свободна ({free_mb} MB >= {target_free_mb} MB), продолжение.")
                    self._last_vram_wait_ts = time.time()
                    return
                time.sleep(0.15)
            logger.info(f"ForgeClient: завершено динамическое ожидание VRAM (достигнут лимит 4.0 сек, доступно {free_mb} MB, порог {target_free_mb} MB).")
        else:
            time.sleep(1.2)

        self._last_vram_wait_ts = time.time()

    def set_model(self, checkpoint_title: str, models: Optional[List[Dict[str, str]]] = None) -> bool:
        """Switches active checkpoint model in Forge, avoiding redundant reloads."""
        if not checkpoint_title:
            return False
        try:
            self._checkpoint_unloaded = False

            # Ищем точный title модели из списка /sdapi/v1/sd-models
            target_title = checkpoint_title
            models = models if models is not None else self._get_models_cached()
            search_str = checkpoint_title.lower().replace(".safetensors", "").replace(".ckpt", "")
            matched = False
            for m in models:
                m_title = m.get("title", "")
                m_name = m.get("model_name", "")
                m_fn = Path(m.get("filename", "")).name.lower()
                comb = f"{m_title.lower()} {m_name.lower()} {m_fn}"
                if search_str == "realistic" and "cyber" in comb:
                    continue
                if (search_str in m_title.lower() or 
                    search_str in m_name.lower() or 
                    search_str in m_fn):
                    target_title = m_title
                    matched = True
                    break

            # Если список моделей доступен, но запрошенный чекпоинт отсутствует:
            # Не отправляем заведомо несуществующее имя в POST /options (вызывающее HTTP 500).
            # Выбираем безопасный fallback той же архитектуры или текущую активную модель.
            if models and not matched:
                is_req_xl = is_sdxl_checkpoint(checkpoint_title)
                same_arch_model = next(
                    (m.get("title") for m in models if m.get("title") and is_sdxl_checkpoint(m.get("title")) == is_req_xl),
                    None
                )
                current = self.get_current_model()
                current_valid = bool(current and any(m.get("title") == current for m in models))

                if current_valid and (is_sdxl_checkpoint(current) == is_req_xl or not same_arch_model):
                    fallback_title = current
                elif same_arch_model:
                    fallback_title = same_arch_model
                elif current_valid:
                    fallback_title = current
                else:
                    fallback_title = models[0].get("title", "")

                if fallback_title:
                    logger.warning(
                        f"[ForgeClient] Запрошенный чекпоинт '{checkpoint_title}' не найден среди моделей Forge ({len(models)} доступно). "
                        f"Выбран безопасный fallback: '{fallback_title}'."
                    )
                    target_title = fallback_title

            current = self.get_current_model()
            if current and (current == target_title or target_title in current):
                self._last_resolved_title = current
                self._last_requested_checkpoint = current
                logger.info(f"Forge checkpoint '{target_title}' is already active.")
                return True

            self._wait_for_vram_clear()

            # В пропатченном Forge 2.0 POST /options обновляет shared.opts и запускает
            # refresh_model_loading_parameters(). Сама модель загрузится в VRAM на следующем txt2img.
            from utils.config_manager import ConfigManager
            config = ConfigManager.load_config()
            sdxl_fp8_enabled = config.get("forge_sdxl_fp8_enabled", True)

            target_dtype = "fp8e4" if (is_sdxl_checkpoint(target_title) and sdxl_fp8_enabled) else "Auto"
            opt_payload: Dict[str, Any] = {
                "sd_model_checkpoint": target_title,
                "forge_unet_storage_dtype": target_dtype
            }

            # На системах <= 16.5 ГБ RAM предотвращаем кэширование старых моделей в системной памяти
            try:
                import psutil
                if (psutil.virtual_memory().total / (1024.0 ** 3)) <= 16.5:
                    opt_payload["sd_checkpoint_cache"] = 0
                    opt_payload["sd_checkpoints_limit"] = 1
                    opt_payload["sd_checkpoints_keep_in_cpu"] = False
                    self._system_options_ensured = True
            except Exception:
                pass

            fp8_note = "ВКЛ (fp8e4, экономия ~2.5ГБ VRAM)" if target_dtype == "fp8e4" else "ВЫКЛ (Auto/fp16)"
            logger.info(f"[ForgeClient] Чекпоинт '{target_title}' запрошен с forge_unet_storage_dtype='{target_dtype}' [Квантомания: {fp8_note}]")

            ok = self.set_options(opt_payload, timeout=30.0)
            if not ok:
                logger.error(f"Failed to set model {target_title} via /sdapi/v1/options")
                return False

            self._last_resolved_title = target_title
            self._last_requested_checkpoint = target_title
            self._last_requested_dtype = target_dtype
            logger.info(f"Forge checkpoint successfully queued: {target_title}")
            self._checkpoint_unloaded = False
            return True
        except Exception as e:
            logger.error(f"Failed to set model in Forge: {e}")
            return False

    set_active_checkpoint = set_model

    def set_options(self, options: Dict[str, Any], timeout: float = 10.0) -> bool:
        """Безопасная отправка настроек через POST /sdapi/v1/options."""
        try:
            resp = requests.post(
                f"{self.base_url}/sdapi/v1/options",
                json=options,
                timeout=timeout
            )
            if resp.status_code == 200:
                logger.info(f"[ForgeClient] Опции успешно применены: {list(options.keys())}")
                return True
            logger.warning(f"[ForgeClient] Не удалось применить опции {list(options.keys())}: HTTP {resp.status_code} - {resp.text[:100]}")
            return False
        except Exception as e:
            logger.debug(f"[ForgeClient] Ошибка вызова set_options: {e}")
            return False

    def ensure_system_options(self, force: bool = False) -> bool:
        """Гарантирует безопасные системные настройки Forge (кэш чекпоинтов в RAM) для систем с <= 16.5 ГБ RAM."""
        if not force and getattr(self, "_system_options_ensured", False):
            return True
        try:
            import psutil
            total_ram_gb = psutil.virtual_memory().total / (1024.0 ** 3)
            if total_ram_gb <= 16.5:
                ok = self.set_options({
                    "sd_checkpoint_cache": 0,
                    "sd_checkpoints_limit": 1,
                    "sd_checkpoints_keep_in_cpu": False,
                })
                if ok:
                    self._system_options_ensured = True
                return ok
        except Exception as e:
            logger.debug(f"[ForgeClient] ensure_system_options error: {e}")
        return True

    def unload_checkpoint(self) -> bool:
        """Unloads checkpoint from VRAM to RAM (~3.2GB) and purges PyTorch CUDA cache."""
        from utils.config_manager import is_cloud_image_enabled
        if is_cloud_image_enabled() and not getattr(self, "_has_loaded_model_in_vram", False):
            return True
        with self._unload_lock:
            if getattr(self, "_checkpoint_unloaded", False):
                return True
            try:
                resp = requests.post(f"{self.base_url}/sdapi/v1/unload-checkpoint", timeout=18.0)
                if resp.status_code == 200:
                    self.free_vram(force=True, unload_models=True)
                    self._checkpoint_unloaded = True
                    self._has_loaded_model_in_vram = False
                    used_vram_mb: Any = "?"
                    avail_ram_mb: Any = "?"
                    ram_extra = ""
                    try:
                        from services.layer_budgeter import LayerBudgeter
                        import psutil
                        used_vram_mb = round(LayerBudgeter.get_current_used_vram_mb(), 1)
                        avail_ram_mb = round(psutil.virtual_memory().available / 1048576, 1)
                        diag = LayerBudgeter.get_host_memory_diagnostics(include_processes=True)
                        extra_parts = []
                        if "avail_phys_mb" in diag:
                            extra_parts.append(
                                f"Phys={diag['avail_phys_mb']} MB, CommitFree={diag.get('avail_pagefile_mb')}/{diag.get('total_pagefile_mb')} MB"
                            )
                        fg_mem = diag.get("forge_mem")
                        if fg_mem:
                            extra_parts.append(f"Forge(RSS={fg_mem['rss_mb']}MB, Commit={fg_mem['commit_mb']}MB)")
                        nr_mem = diag.get("neonroute_mem")
                        if nr_mem:
                            extra_parts.append(f"NeonRoute(RSS={nr_mem['rss_mb']}MB, Commit={nr_mem['commit_mb']}MB)")
                        if extra_parts:
                            ram_extra = " | " + " | ".join(extra_parts)
                    except Exception:
                        pass
                    logger.info(
                        f"Successfully unloaded Forge checkpoint (VRAM used: {used_vram_mb} MB | RAM free: {avail_ram_mb} MB{ram_extra})."
                    )
                    return True
                else:
                    logger.warning(f"Forge unload-checkpoint status {resp.status_code}: {resp.text[:100]}")
                    self.free_vram(force=True, unload_models=True)
                    self._checkpoint_unloaded = False
                    return False
            except requests.exceptions.ReadTimeout as e:
                logger.warning(
                    f"[ForgeClient] Таймаут (18.0с) ожидания /sdapi/v1/unload-checkpoint. "
                    f"Сервер Forge переносит веса в RAM. Пауза 1.0с перед аварийной очисткой VRAM: {e}"
                )
                time.sleep(1.0)
                self.free_vram(force=True, unload_models=True)
                self._checkpoint_unloaded = False
                return False
            except Exception as e:
                logger.debug(f"Failed to unload Forge checkpoint: {e}")
                self.free_vram(force=True, unload_models=True)
                self._checkpoint_unloaded = False
                return False

    def free_vram(self, always_offload: Optional[bool] = None, inference_memory_mb: Optional[int] = None, unload_models: bool = True, force: bool = False) -> bool:
        """Принудительно очищает PyTorch CUDA кэш и синхронизирует режим выгрузки с vram_policy."""
        from utils.config_manager import is_cloud_image_enabled
        if is_cloud_image_enabled() and not getattr(self, "_has_loaded_model_in_vram", False):
            return True
        if getattr(self, "_free_vram_supported", True) is False:
            return False

        if not force and unload_models and getattr(self, "_checkpoint_unloaded", False) and always_offload is None and inference_memory_mb is None:
            return True
        try:
            payload = {"unload_models": unload_models}
            if always_offload is not None:
                payload["always_offload"] = bool(always_offload)
            if inference_memory_mb is not None:
                payload["inference_memory_mb"] = int(inference_memory_mb)
            resp = requests.post(f"{self.base_url}/sdapi/v1/free-vram", json=payload, timeout=10.0)
            if resp.status_code == 404:
                self._free_vram_supported = False
                if not getattr(self, "_free_vram_warned", False):
                    self._free_vram_warned = True
                    logger.warning(
                        "[ForgeClient] Эндпоинт /sdapi/v1/free-vram недоступен (HTTP 404). "
                        "Обнаружен оригинальный Forge без патча NeonRoute. Выгрузка VRAM деградирует до базового режима."
                    )
                return False

            ok = resp.status_code == 200
            if ok and unload_models:
                self._has_loaded_model_in_vram = False
            return ok
        except Exception as e:
            logger.debug(f"Failed to call free-vram: {e}")
            return False

    def reload_checkpoint(self, checkpoint_name: Optional[str] = None) -> bool:
        """Перезагрузка чекпоинта с гарантированным ожиданием очистки VRAM после LLM."""
        self._wait_for_vram_clear()

        try:
            logger.info("Reloading Forge checkpoint into VRAM...")
            resp = requests.post(f"{self.base_url}/sdapi/v1/reload-checkpoint", timeout=30.0)
            if resp.status_code == 200:
                self._checkpoint_unloaded = False
                self._has_loaded_model_in_vram = True
                logger.info("Successfully reloaded Forge checkpoint.")
                if checkpoint_name:
                    return self.set_model(checkpoint_name)
                return True
            logger.warning(f"Forge reload-checkpoint returned status {resp.status_code}: {resp.text[:100]}")
            return False
        except Exception as e:
            logger.error(f"Failed to reload Forge checkpoint: {e}")
            return False

    def interrupt(self):
        """Immediately interrupts Forge generation on the server side."""
        self._is_aborted = True
        try:
            # Увеличен таймаут с 2.0 до 5.0с для безопасной обработки сигнала прерывания сервером Forge
            requests.post(f"{self.base_url}/sdapi/v1/interrupt", timeout=5.0)
            logger.info("Sent interrupt signal to Forge.")
        except Exception as e:
            logger.warning(f"Could not send interrupt to Forge: {e}")

        if self._current_session:
            try:
                self._current_session.close()
            except Exception:
                pass

    def _detect_adetailer_needed(self, prompt: str, target_model_name: str = "") -> bool:
        """
        Автоопределение необходимости ADetailer на основе промпта и модели:
        - Отключает для SDXL архитектуры (аппаратный ADetailer Guard на 8GB VRAM)
        - Отключает для динамических/интимных поз
        - Отключает для чистого 2D-аниме (MeinaHentai)
        - Отключает при отсутствии маркеров человека/персонажа (пейзажи, техника, интерьеры)
        """
        if is_sdxl_checkpoint(target_model_name):
            logger.info(f"[ForgeClient] ADetailer Guard: SDXL model '{target_model_name}' active. Optimal profile: inpaint 768px, conf 0.32/0.28.")
        if has_intimate_or_dynamic_triggers(prompt):
            logger.info("ADetailer automatically disabled for dynamic/intimate scene.")
            return False

        _is_anime = any(k in target_model_name for k in ("meina", "anime", "meinahentai"))
        if _is_anime:
            logger.info("ADetailer automatically disabled for clean 2D anime/MeinaHentai mode.")
            return False

        human_markers = [
            "1girl", "1boy", "girl", "boy", "man", "woman", "women", "female", "male",
            "person", "people", "portrait", "face", "character", "warrior", "watchmaker",
            "detective", "soldier", "knight", "queen", "king", "princess", "prince",
            "empress", "emperor", "lady", "lord", "elf", "maiden", "fairy", "sorceress",
            "witch", "hero", "inventor", "mechanic", "engineer", "noble", "goddess",
            "девушк", "парен", "мужчин", "женщин", "человек", "портрет", "лицо",
            "королев", "корол", "принцесс", "принц", "владычиц", "госпож",
            "часовщик", "эльф", "дева", "колдунь", "маг", "изобретател"
        ]
        has_human = any(re.search(rf"\b{re.escape(m)}", prompt.lower()) for m in human_markers)
        if not has_human:
            logger.info("ADetailer automatically disabled: no character/human markers detected in prompt.")
            return False

        return True

    def text_to_image(
        self,
        prompt: str,
        negative_prompt: Optional[str] = None,
        steps: Optional[int] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        cfg_scale: Optional[float] = None,
        sampler_name: Optional[str] = None,
        scheduler: Optional[str] = None,
        checkpoint: Optional[str] = None,
        seed: int = -1,
        clip_skip: int = 1,
        enable_hr: Optional[bool] = None,
        hr_scale: Optional[float] = None,
        hr_upscaler: Optional[str] = None,
        denoising_strength: float = 0.35,
        hr_second_pass_steps: int = 16,
        enable_adetailer: Optional[bool] = None,
        enable_hand_adetailer: bool = True,
        ad_denoising_strength: Optional[float] = None,
        ad_prompt: Optional[str] = None,
        ad_negative_prompt: Optional[str] = None,
        ad_mask_blur: Optional[int] = None,
        output_dir: Optional[Path | str] = None,
        session_id: Optional[str] = None,
        **kwargs
    ) -> Path:
        """
        Generates an image via Forge txt2img and saves it to C:/NeonRoute/outputs.
        Performs pre-flight check to verify server readiness before sending request.
        Uses WebUI reference parameters: DPM++ 2M Karras, 28 steps, CFG 6.8, base sanitary negative,
        calibrated Hires.fix (R-ESRGAN 4x+ / Latent, scale 1.30, denoising 0.35, 16 second-pass steps, timeout 180s),
        and optional ADetailer face recovery (face_yolov8n.pt, denoising 0.35, confidence 0.3)
        with automatic multi-tier fallback (strips ADetailer first, then falls back to enable_hr=False on memory errors).
        """
        for _hr_k in ("enable_hr", "hr_scale", "hr_upscaler", "hr_second_pass_steps"):
            kwargs.pop(_hr_k, None)

        from utils.config_manager import is_cloud_image_enabled
        if is_cloud_image_enabled():
            return self._run_cloud_image_pipeline(
                tab="txt2img",
                prompt=prompt,
                negative_prompt=negative_prompt,
                steps=steps,
                width=width,
                height=height,
                cfg_scale=cfg_scale,
                seed=seed,
                output_dir=output_dir,
                session_id=session_id,
                **kwargs,
            )

        return self._run_sdapi_pipeline(
            endpoint="/sdapi/v1/txt2img",
            tab="txt2img",
            prompt=prompt,
            negative_prompt=negative_prompt,
            steps=steps,
            width=width,
            height=height,
            cfg_scale=cfg_scale,
            sampler_name=sampler_name,
            scheduler=scheduler,
            checkpoint=checkpoint,
            seed=seed,
            clip_skip=clip_skip,
            enable_hr=enable_hr,
            hr_scale=hr_scale,
            hr_upscaler=hr_upscaler,
            denoising_strength=denoising_strength,
            hr_second_pass_steps=hr_second_pass_steps,
            enable_adetailer=enable_adetailer,
            enable_hand_adetailer=enable_hand_adetailer,
            ad_denoising_strength=ad_denoising_strength,
            ad_prompt=ad_prompt,
            ad_negative_prompt=ad_negative_prompt,
            ad_mask_blur=ad_mask_blur,
            output_dir=output_dir,
            session_id=session_id,
            **kwargs,
        )

    def image_to_image(
        self,
        init_image_path: Path | str,
        prompt: str,
        negative_prompt: Optional[str] = None,
        steps: Optional[int] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        cfg_scale: Optional[float] = None,
        sampler_name: Optional[str] = None,
        scheduler: Optional[str] = None,
        checkpoint: Optional[str] = None,
        seed: int = -1,
        clip_skip: int = 1,
        denoising_strength: float = 0.35,
        resize_mode: int = 0,
        enable_adetailer: Optional[bool] = None,
        enable_hand_adetailer: bool = True,
        ad_denoising_strength: Optional[float] = None,
        ad_prompt: Optional[str] = None,
        ad_negative_prompt: Optional[str] = None,
        ad_mask_blur: Optional[int] = None,
        output_dir: Optional[Path | str] = None,
        session_id: Optional[str] = None,
        **kwargs
    ) -> Path:
        """
        Generates an edited image via Forge img2img (/sdapi/v1/img2img) using init_image_path.
        Reuses VRAM/FP8/ADetailer/Watchdog pipeline without txt2img Hires.fix fields.
        """
        src_path = Path(init_image_path)
        if not src_path.is_file():
            raise FileNotFoundError(f"Исходное изображение для img2img не найдено: {src_path}")

        raw_bytes = src_path.read_bytes()
        b64_img = base64.b64encode(raw_bytes).decode("utf-8")

        if not width or not height:
            try:
                from PIL import Image
                with Image.open(src_path) as im:
                    w_src, h_src = im.size
                width = width or w_src
                height = height or h_src
            except Exception:
                width = width or 512
                height = height or 512

        clean_denoise = float(denoising_strength) if denoising_strength is not None else 0.35
        extra_payload = {
            "init_images": [b64_img],
            "resize_mode": int(resize_mode),
            "denoising_strength": clean_denoise,
        }

        for _hr_k in ("enable_hr", "hr_scale", "hr_upscaler", "hr_second_pass_steps"):
            kwargs.pop(_hr_k, None)

        from utils.config_manager import is_cloud_image_enabled
        if is_cloud_image_enabled():
            return self._run_cloud_image_pipeline(
                tab="img2img",
                prompt=prompt,
                negative_prompt=negative_prompt,
                steps=steps,
                width=width,
                height=height,
                cfg_scale=cfg_scale,
                seed=seed,
                init_image_path=src_path,
                output_dir=output_dir,
                session_id=session_id,
                **kwargs,
            )

        return self._run_sdapi_pipeline(
            endpoint="/sdapi/v1/img2img",
            tab="img2img",
            prompt=prompt,
            negative_prompt=negative_prompt,
            steps=steps,
            width=width,
            height=height,
            cfg_scale=cfg_scale,
            sampler_name=sampler_name,
            scheduler=scheduler,
            checkpoint=checkpoint,
            seed=seed,
            clip_skip=clip_skip,
            enable_hr=False,
            hr_scale=1.0,
            hr_upscaler=None,
            denoising_strength=clean_denoise,
            hr_second_pass_steps=0,
            enable_adetailer=enable_adetailer,
            enable_hand_adetailer=enable_hand_adetailer,
            ad_denoising_strength=ad_denoising_strength,
            ad_prompt=ad_prompt,
            ad_negative_prompt=ad_negative_prompt,
            ad_mask_blur=ad_mask_blur,
            output_dir=output_dir,
            session_id=session_id,
            extra_payload=extra_payload,
            **kwargs,
        )

    def _run_sdapi_pipeline(
        self,
        endpoint: str = "/sdapi/v1/txt2img",
        tab: str = "txt2img",
        prompt: str = "",
        negative_prompt: Optional[str] = None,
        steps: Optional[int] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        cfg_scale: Optional[float] = None,
        sampler_name: Optional[str] = None,
        scheduler: Optional[str] = None,
        checkpoint: Optional[str] = None,
        seed: int = -1,
        clip_skip: int = 1,
        enable_hr: Optional[bool] = None,
        hr_scale: Optional[float] = None,
        hr_upscaler: Optional[str] = None,
        denoising_strength: float = 0.35,
        hr_second_pass_steps: int = 16,
        enable_adetailer: Optional[bool] = None,
        enable_hand_adetailer: bool = True,
        ad_denoising_strength: Optional[float] = None,
        ad_prompt: Optional[str] = None,
        ad_negative_prompt: Optional[str] = None,
        ad_mask_blur: Optional[int] = None,
        output_dir: Optional[Path | str] = None,
        session_id: Optional[str] = None,
        extra_payload: Optional[Dict[str, Any]] = None,
        **kwargs
    ) -> Path:
        """Общее ядро инференса SD WebUI Forge для /sdapi/v1/txt2img и /sdapi/v1/img2img."""
        self._is_aborted = False

        # Fast pre-flight check
        if not self.is_server_ready(timeout=1.0):
            err_msg = (
                "⚠️ SD WebUI Forge не запущен или еще загружается. "
                "Запустите Forge через кнопку в нижней панели и дождитесь зеленого индикатора."
            )
            logger.warning(err_msg)
            raise ForgeOfflineError(err_msg)

        # Switch checkpoint if specified or reload previously unloaded checkpoint
        model_synced_via_set = False
        if checkpoint:
            model_synced_via_set = bool(self.set_model(checkpoint))
        elif getattr(self, "_checkpoint_unloaded", False):
            self.reload_checkpoint()
        else:
            self._wait_for_vram_clear()
        self._checkpoint_unloaded = False

        if not model_synced_via_set:
            self.ensure_system_options()

        # Detect if model is MoP DMD SDXL
        target_model_name = (checkpoint or "").lower()
        if not target_model_name:
            cached_curr = getattr(self, "_last_resolved_title", None)
            if cached_curr:
                target_model_name = cached_curr.lower()
            elif self.is_server_ready(timeout=0.5):
                curr = self.get_current_model()
                if curr:
                    target_model_name = curr.lower()

        is_mop = any(k in target_model_name for k in ["mop", "pervert", "dmd"])

        # Санирование строк промптов: очистка от переносов строк, табуляций и лишних пробелов с сохранением тегов LoRA
        clean_prompt = " ".join((prompt or "").replace('\r', ' ').replace('\n', ' ').split())
        clean_negative = " ".join((negative_prompt or "").replace('\r', ' ').replace('\n', ' ').split())

        # Гарантируем кратность 64 и минимальный размер не менее 64x64
        target_w = int(width) if width else 512
        target_h = int(height) if height else 512
        clean_width = max(64, (target_w // 64) * 64)
        clean_height = max(64, (target_h // 64) * 64)

        is_img2img = (tab == "img2img")

        # Resolve Hires.fix parameters (Dynamic Safe Check) — только для txt2img с активным Hires.fix
        if is_img2img:
            is_hr_enabled = False
            scale_hr = 1.0
            steps_hr = 0
            safe_upscaler = "None"
            safe_denoise = float(denoising_strength) if denoising_strength is not None else 0.35
        else:
            is_hr_enabled = DEFAULT_SD_SETTINGS.get("enable_hr", True) if enable_hr is None else bool(enable_hr)
            scale_hr = DEFAULT_SD_SETTINGS.get("hr_scale", 1.30) if hr_scale is None else hr_scale
            steps_hr = DEFAULT_SD_SETTINGS.get("hr_second_pass_steps", 16) if hr_second_pass_steps is None else hr_second_pass_steps
            req_denoise = float(denoising_strength) if denoising_strength is not None else DEFAULT_SD_SETTINGS.get("denoising_strength", 0.35)
            if is_hr_enabled:
                safe_upscaler, safe_denoise = self.resolve_safe_hires_settings(
                    requested_upscaler=hr_upscaler or DEFAULT_SD_SETTINGS.get("hr_upscaler", "R-ESRGAN 4x+"),
                    requested_denoising=req_denoise,
                )
            else:
                safe_upscaler = hr_upscaler or DEFAULT_SD_SETTINGS.get("hr_upscaler", "R-ESRGAN 4x+")
                safe_denoise = req_denoise

        # Строгая валидация числовых типов параметров сэмплинга
        clean_seed = int(seed) if seed is not None else -1
        clean_steps = max(1, int(steps)) if steps is not None else 20
        clean_cfg = float(cfg_scale) if cfg_scale is not None else 7.0

        # 1, 2, 4. Full payload
        payload = {
            "prompt": clean_prompt,
            "negative_prompt": clean_negative,
            "steps": clean_steps,
            "width": clean_width,
            "height": clean_height,
            "cfg_scale": clean_cfg,
            "sampler_name": sampler_name or DEFAULT_SD_SETTINGS.get("sampler_name", "DPM++ 2M"),
            "scheduler": scheduler or DEFAULT_SD_SETTINGS.get("scheduler", "Karras"),
            "seed": clean_seed,
            "subseed_strength": 0,
            "restore_faces": False,
            "clip_skip": clip_skip,
            "send_images": True,
            "save_images": False,
            "denoising_strength": safe_denoise,
        }

        if not is_img2img:
            payload["enable_hr"] = is_hr_enabled
            payload["hr_scale"] = scale_hr
            payload["hr_upscaler"] = safe_upscaler
            payload["hr_second_pass_steps"] = steps_hr
            # Защита от TypeError в Forge (processing.py:1405): при активном Hires.fix передаём пустой список,
            # исключая попадание None из Pydantic-схемы Forge в проверку 'Use same choices' not in self.hr_additional_modules
            if is_hr_enabled:
                payload["hr_additional_modules"] = kwargs.get("hr_additional_modules") if kwargs.get("hr_additional_modules") is not None else []
        elif isinstance(extra_payload, dict):
            payload.update(extra_payload)

        override_dict = {
            "CLIP_stop_at_last_layers": clip_skip,
            "sd_vae": "Automatic"
        }

        # ЖЕЛЕЗНЫЙ ХАРДЛОК ЧЕКПОИНТА: передаем модель прямо в override_settings только если set_model её ещё не синхронизировал
        target_model_title = target_model_name
        if checkpoint:
            # Используем уже разрешенный в set_model title без повторного сетевого опроса get_models()
            cached_title = getattr(self, "_last_resolved_title", None)
            if cached_title and checkpoint.lower().replace(".safetensors", "").replace(".ckpt", "") in cached_title.lower():
                target_model_title = cached_title
                models = []
            else:
                target_model_title = checkpoint
                models = self.get_models()
            search_str = checkpoint.lower().replace(".safetensors", "").replace(".ckpt", "")
            for m in models:
                m_title = m.get("title", "")
                m_name = m.get("model_name", "")
                m_fn = Path(m.get("filename", "")).name.lower()
                comb = f"{m_title.lower()} {m_name.lower()} {m_fn}"
                if search_str == "realistic" and "cyber" in comb:
                    continue
                if (search_str in m_title.lower() or 
                    search_str in m_name.lower() or 
                    search_str in m_fn):
                    target_model_title = m_title
                    break

        from utils.config_manager import ConfigManager
        config = ConfigManager.load_config()
        sdxl_fp8_enabled = config.get("forge_sdxl_fp8_enabled", True)
        active_target = target_model_title if checkpoint else target_model_name
        target_dtype = "fp8e4" if (is_sdxl_checkpoint(active_target) and sdxl_fp8_enabled) else "Auto"

        already_synced_via_set = bool(
            checkpoint
            and model_synced_via_set
            and getattr(self, "_last_requested_checkpoint", None) == target_model_title
            and getattr(self, "_last_requested_dtype", None) == target_dtype
        )
        if not already_synced_via_set:
            if checkpoint:
                override_dict["sd_model_checkpoint"] = target_model_title
            override_dict["forge_unet_storage_dtype"] = target_dtype
            fp8_note = "ВКЛ (fp8e4, экономия ~2.5ГБ VRAM)" if target_dtype == "fp8e4" else "ВЫКЛ (Auto/fp16)"
            logger.info(f"[ForgeClient] Чекпоинт '{active_target}' запрошен с forge_unet_storage_dtype='{target_dtype}' [Квантомания: {fp8_note}]")
            self._last_requested_checkpoint = target_model_title if checkpoint else getattr(self, "_last_requested_checkpoint", None)
            self._last_requested_dtype = target_dtype

        if override_dict:
            payload["override_settings"] = override_dict
            # Отключаем откат настроек, чтобы Forge не тратил VRAM на обратную загрузку старой модели
            payload["override_settings_restore_afterwards"] = False

        # 3. Сквозная передача alwayson_scripts (Zero-Logic ADetailer)
        width = clean_width
        height = clean_height
        steps = clean_steps
        cfg_scale = clean_cfg
        enable_hr = is_hr_enabled

        if "alwayson_scripts" in kwargs and kwargs["alwayson_scripts"]:
            payload["alwayson_scripts"] = copy.deepcopy(kwargs["alwayson_scripts"])

        # ADetailer отправляем только если расширение реально установлено в Forge (/sdapi/v1/scripts).
        # Если скрипта нет, Forge отклоняет весь запрос: HTTP 422 {"detail":"Script 'ADetailer' not found"}.
        # Вырезаем ADetailer только при достоверно полученном ответе от /sdapi/v1/scripts.
        if isinstance(payload.get("alwayson_scripts"), dict) and "ADetailer" in payload["alwayson_scripts"]:
            _ = self.has_script("ADetailer", tab=tab)
            if isinstance(self._cached_scripts, dict) and not self.has_script("ADetailer", tab=tab):
                logger.warning(
                    "[ForgeClient] ADetailer запрошен, но расширение не установлено в Forge (/sdapi/v1/scripts). "
                    "Скрипт удалён из запроса, генерация продолжится без прохода по лицу/рукам."
                )
                payload["alwayson_scripts"].pop("ADetailer", None)
                if not payload["alwayson_scripts"]:
                    payload.pop("alwayson_scripts", None)

        has_ad = bool("alwayson_scripts" in payload and "ADetailer" in payload["alwayson_scripts"])

        ad_args = (
            payload["alwayson_scripts"]["ADetailer"].get("args", [])
            if has_ad and "alwayson_scripts" in payload and "ADetailer" in payload["alwayson_scripts"]
            else []
        )
        slot_dicts = [s for s in ad_args[2:] if isinstance(s, dict)]
        has_hands_ad = bool(kwargs.get("enable_hand_adetailer", False)) or len(slot_dicts) >= 2
        ad_inpaint_sz = max(
            [int(s.get("ad_inpaint_width", 512) or 512) for s in slot_dicts],
            default=512,
        )
        lora_count = len(re.findall(r"<lora:[^>]+>", clean_prompt, flags=re.IGNORECASE))

        try:
            from services.art_director.vram_policy import (
                resolve_forge_offload_policy,
                resolve_checkpoint_file_size_mb,
                format_vram_planner_log,
            )
            monitor = getattr(self, "system_monitor", None)
            if not monitor and hasattr(self, "parent") and self.parent():
                monitor = getattr(self.parent(), "system_monitor", None)

            forge_holds_vram = False
            try:
                from services.vram_arbiter import VRAMArbiter, GPUOwner
                arb = VRAMArbiter.get_instance()
                forge_holds_vram = bool(
                    arb._current_owner == GPUOwner.DIFFUSION
                    and not getattr(self, "_checkpoint_unloaded", False)
                    and getattr(self, "_has_loaded_model_in_vram", False)
                )
            except Exception:
                forge_holds_vram = bool(
                    not getattr(self, "_checkpoint_unloaded", False)
                    and getattr(self, "_has_loaded_model_in_vram", False)
                )

            ckpt_size_mb = resolve_checkpoint_file_size_mb(active_target)
            offload_pol = resolve_forge_offload_policy(
                width=clean_width,
                height=clean_height,
                architecture="sdxl" if is_sdxl_checkpoint(active_target) else "sd15",
                is_fp8=(target_dtype == "fp8e4"),
                enable_adetailer=has_ad,
                active_lora_count=lora_count,
                system_monitor=monitor,
                enable_hr=bool(is_hr_enabled),
                hr_scale=float(scale_hr or 1.0),
                hr_upscaler=str(safe_upscaler or "Latent"),
                enable_hand_adetailer=has_hands_ad,
                ad_inpaint_size=ad_inpaint_sz,
                vae_tiling=bool(FORGE_ENABLE_VAE_TILING),
                checkpoint_size_mb=ckpt_size_mb,
                forge_holds_vram=forge_holds_vram,
            )
            logger.info(format_vram_planner_log(offload_pol))

            want_offload = bool(offload_pol["always_offload"])
            target_inf_mb = int(offload_pol["inference_memory_mb"])
            target_mode = str(offload_pol.get("mode", "DEFAULT"))
            host_ram_starved = bool(offload_pol.get("host_ram_starved", False))
            policy_key = (want_offload, target_inf_mb)
            prev_key = getattr(self, "_last_vram_policy_key", None)
            prev_mode = getattr(self, "_last_vram_mode", None)

            # При первом входе в STAGE_OFFLOAD (включая prev_mode is None), при понижении режима
            # либо при дефиците системной RAM принудительно очищаем старые хвосты в VRAM (unload_models=True)
            entering_stage_offload = (
                target_mode == "STAGE_OFFLOAD"
                and (prev_mode != "STAGE_OFFLOAD" or host_ram_starved)
            )

            if prev_key != policy_key or entering_stage_offload:
                self._last_vram_policy_key = policy_key
                self._last_vram_mode = target_mode
                self._last_always_offload = want_offload
                self.free_vram(
                    always_offload=want_offload,
                    inference_memory_mb=target_inf_mb,
                    unload_models=entering_stage_offload,
                )

            # Host RAM Starvation Guard: принудительный даунгрейд в fp8e4, отключение Hires и вторых слотов ADetailer
            if offload_pol.get("force_fp8_storage") and is_sdxl_checkpoint(active_target):
                logger.warning(
                    f"[Host-RAM-Guard] Критический дефицит системной RAM + малый VRAM для '{active_target}': "
                    "принудительный даунгрейд forge_unet_storage_dtype='fp8e4'."
                )
                target_dtype = "fp8e4"
                if checkpoint:
                    override_dict["sd_model_checkpoint"] = target_model_title
                override_dict["forge_unet_storage_dtype"] = "fp8e4"
                payload["override_settings"] = override_dict
                payload["override_settings_restore_afterwards"] = False
                self._last_requested_dtype = "fp8e4"

            if offload_pol.get("force_disable_hr") and payload.get("enable_hr"):
                payload["enable_hr"] = False
                payload.pop("hr_additional_modules", None)
                is_hr_enabled = False
                enable_hr = False

            if offload_pol.get("disable_secondary_adetailer") and has_ad and len(ad_args) > 3:
                slot1_model = ad_args[2].get("ad_model") if isinstance(ad_args[2], dict) else None
                if slot1_model != "None":
                    payload["alwayson_scripts"]["ADetailer"]["args"] = list(ad_args[:3])
                    ad_args = payload["alwayson_scripts"]["ADetailer"]["args"]
                    logger.warning("[Host-RAM-Guard] Дефицит RAM: вторичный слот рук удалён (оставлен только слот лица).")
                else:
                    logger.info("[Host-RAM-Guard] Слот лица отключён (Model=None) — сохранён единственный активный слот рук (ADetailer).")

            if "want_vae_tiling" in kwargs:
                want_vae_tiling = bool(kwargs["want_vae_tiling"])
            else:
                want_vae_tiling = bool(FORGE_ENABLE_VAE_TILING or offload_pol.get("enable_vae_tiling", False))
            if want_vae_tiling or getattr(self, "_never_oom_vae_active", False):
                if self.has_script("Never OOM Integrated", tab=tab):
                    scripts_map = payload.setdefault("alwayson_scripts", {})
                    if "Never OOM Integrated" not in scripts_map:
                        scripts_map["Never OOM Integrated"] = {"args": [False, want_vae_tiling]}
                        self._never_oom_vae_active = want_vae_tiling
                    else:
                        _args = scripts_map["Never OOM Integrated"].get("args", [])
                        if len(_args) > 1:
                            self._never_oom_vae_active = bool(_args[1])
                else:
                    self._never_oom_vae_active = False
        except Exception as _pol_err:
            offload_pol = {"mode": "DEFAULT", "always_offload": False}
            logger.debug(f"[ForgeClient] Ошибка применения vram_policy: {_pol_err}")

        if has_ad and ad_args:
            # ad_args: [ad_enable, ad_skip_img2img, face_slot, hand_slot, ...]
            slots_summary = []
            for idx, slot in enumerate(ad_args[2:], start=1):
                if isinstance(slot, dict):
                    m = slot.get("ad_model", "none")
                    if m == "None":
                        slots_summary.append(f"Slot{idx}(SKIPPED)")
                    else:
                        d = slot.get("ad_denoising_strength", 0.0)
                        sz = slot.get("ad_inpaint_width", 0)
                        st = slot.get("ad_steps", "auto")
                        slots_summary.append(f"Slot{idx}({m}: d={d}, steps={st}, {sz}px)")
            if slots_summary:
                logger.info(f"[ForgeClient.ADetailer] Активные слоты в payload: {' | '.join(slots_summary)}")

        if is_img2img:
            init_imgs = payload.get("init_images") or []
            b64_first = str(init_imgs[0]) if init_imgs else ""
            init_kb = round(len(b64_first) * 3 / 4 / 1024, 1) if b64_first else 0.0
            logger.info(
                f"[SD Forge] Старт {endpoint}: {clean_width}x{clean_height}, шаги={clean_steps}, CFG={clean_cfg}, "
                f"denoise={payload.get('denoising_strength')}, init_img={init_kb}KB, ADetailer={has_ad}, VRAMMode={offload_pol.get('mode')}"
            )
        else:
            logger.info(
                f"[SD Forge] Старт {endpoint}: {clean_width}x{clean_height}, шаги={clean_steps}, CFG={clean_cfg}, "
                f"Hires.fix={enable_hr}, ADetailer={has_ad}, VRAMMode={offload_pol.get('mode')}"
            )

        stop_poller = threading.Event()
        watchdog_triggered = threading.Event()

        def _poll_progress_loop():
            last_stage = ""
            last_pct = -1
            base_pass_finished = False
            last_step = 0
            last_activity_time = time.time()
            # Расширен таймаут с 40.0 до 90.0с для безопасного завершения Hires.fix и ADetailer
            stagnation_timeout = 90.0

            while not stop_poller.wait(0.35):
                if self._is_aborted:
                    break
                try:
                    resp = requests.get(
                        f"{self.base_url}/sdapi/v1/progress",
                        params={"skip_current_image": "true"},
                        timeout=2.0
                    )
                    if resp.status_code != 200:
                        if time.time() - last_activity_time > stagnation_timeout:
                            logger.error(f"[Forge Watchdog] Ядро Forge не отвечает более {stagnation_timeout}с. Принудительный сброс сокета.")
                            watchdog_triggered.set()
                            self.interrupt()
                            break
                        continue

                    data = resp.json()
                    parsed, base_pass_finished = self.parse_progress_payload(
                        data,
                        is_hr_enabled=is_hr_enabled,
                        steps_hr=steps_hr,
                        last_step=last_step,
                        base_pass_finished=base_pass_finished,
                    )
                    textinfo = parsed["textinfo"].lower()
                    step = parsed["step"]
                    total_steps = parsed["total_steps"]
                    progress_float = parsed["progress"]

                    # Сбрасываем таймер застоя при смене шага, прогрессе или смене внутреннего состояния
                    if step != last_step or progress_float > 0 or textinfo:
                        last_activity_time = time.time()

                    # Сторожевой контроль зависания шагов (deadlock в CUDA)
                    if total_steps > 0 and (time.time() - last_activity_time > stagnation_timeout):
                        logger.error(f"[Forge Watchdog] Генерация застряла на шаге {step}/{total_steps} (таймаут {stagnation_timeout}с).")
                        watchdog_triggered.set()
                        self.interrupt()
                        break

                    stage_name = parsed["stage_name"] or "🎨 Создание общего плана"
                    last_step = step
                    pct = parsed["percent"]

                    if stage_name != last_stage or abs(pct - last_pct) >= 2:
                        last_stage = stage_name
                        last_pct = pct
                        self.generation_progress.emit(stage_name, pct)

                except Exception:
                    if time.time() - last_activity_time > stagnation_timeout:
                        logger.error(f"[Forge Watchdog] Потеря связи с сервером Forge во время генерации ({stagnation_timeout}с).")
                        watchdog_triggered.set()
                        self.interrupt()
                        break

        poller_thread = threading.Thread(target=_poll_progress_loop, daemon=True)
        poller_thread.start()

        self._current_session = requests.Session()
        self._checkpoint_unloaded = False
        try:
            current_payload = copy.deepcopy(payload)

            def _send_request(p: dict) -> Optional[requests.Response]:
                self._checkpoint_unloaded = False
                t0 = time.time()
                # Общий HTTP-таймаут увеличен до 600 с, чтобы не обрывать живую
                # медленную генерацию (например, на AMD RX 560 25 шагов занимают ~150 с).
                # Зависания без прогресса по-прежнему отсекает watchdog (stagnation_timeout=90s).
                resp = self._current_session.post(
                    f"{self.base_url}{endpoint}",
                    json=copy.deepcopy(p),
                    timeout=600
                )
                elapsed = time.time() - t0
                if resp.status_code == 200:
                    self._has_loaded_model_in_vram = True
                    logger.info(f"[SD Forge] Генерация успешно завершена за {elapsed:.2f} с (HTTP 200)")
                else:
                    logger.warning(f"[SD Forge] Ответ API HTTP {resp.status_code} за {elapsed:.2f} с: {resp.text[:120]}")
                    self._invalidate_cuda_test_if_cuda_error(resp.text)
                return resp

            resp = None
            last_err = None

            # Attempt 1: Full request (with ADetailer and Hires.fix if requested)
            try:
                resp = _send_request(current_payload)
            except requests.exceptions.ConnectionError:
                raise
            except Exception as req_err:
                last_err = req_err
                logger.warning(f"Forge txt2img initial attempt failed: {req_err}")

            if watchdog_triggered.is_set():
                raise TimeoutError("Ядро Forge зависло или превысило лимит ожидания шага (Watchdog reset).")

            if self._is_aborted:
                raise InterruptedError("Генерация изображения была отменена пользователем.")

            # Fallback 1: If failed and ADetailer is present, retry without ADetailer while keeping Hires.fix enabled
            has_ad_in_payload = "ADetailer" in (current_payload.get("alwayson_scripts") or {})
            if (resp is None or resp.status_code != 200) and has_ad_in_payload:
                status_info = f"HTTP {resp.status_code}" if resp is not None else str(last_err)
                logger.warning(
                    f"Forge txt2img with ADetailer failed ({status_info}). "
                    "Retrying generation without ADetailer while keeping Hires.fix enabled..."
                )
                scripts_dict = current_payload.get("alwayson_scripts")
                if isinstance(scripts_dict, dict):
                    scripts_dict.pop("ADetailer", None)
                    if not scripts_dict:
                        current_payload.pop("alwayson_scripts", None)
                try:
                    resp = _send_request(current_payload)
                    last_err = None
                except requests.exceptions.ConnectionError:
                    raise
                except Exception as ad_err:
                    last_err = ad_err
                    logger.warning(f"Forge retry without ADetailer failed: {ad_err}")
                    resp = None

            if watchdog_triggered.is_set():
                raise TimeoutError("Ядро Forge зависло или превысило лимит ожидания шага (Watchdog reset).")

            if self._is_aborted:
                raise InterruptedError("Генерация изображения была отменена пользователем.")

            # Fallback 2: Only as extreme emergency fallback if retry with upscale failed due to memory error
            if (resp is None or resp.status_code != 200) and current_payload.get("enable_hr"):
                err_text = resp.text if resp is not None else str(last_err)
                is_oom = any(kw in err_text.lower() for kw in [
                    "out of memory", "outofmemory", "cuda out of memory", "cuda error", "memory", "allocation on device"
                ])
                status_info = f"HTTP {resp.status_code}" if resp is not None else str(last_err)
                logger.warning(
                    f"Forge txt2img with Hires.fix failed ({status_info}, memory_error={is_oom}). "
                    "Emergency last-resort fallback: retrying generation with enable_hr=False..."
                )
                if is_oom:
                    self.free_vram(always_offload=True, inference_memory_mb=1024, unload_models=True)
                current_payload["enable_hr"] = False
                current_payload.pop("hr_additional_modules", None)
                current_payload.pop("alwayson_scripts", None)
                try:
                    resp = _send_request(current_payload)
                    last_err = None
                except requests.exceptions.ConnectionError:
                    raise
                except Exception as hr_err:
                    logger.error(f"Fallback txt2img without Hires.fix failed: {hr_err}")
                    raise

            if watchdog_triggered.is_set():
                raise TimeoutError("Ядро Forge зависло или превысило лимит ожидания шага (Watchdog reset).")

            if self._is_aborted:
                raise InterruptedError("Генерация изображения была отменена пользователем.")

            if resp is None:
                if last_err:
                    raise last_err
                raise RuntimeError("Не удалось получить ответ от Forge API.")

            if resp.status_code != 200:
                self._invalidate_cuda_test_if_cuda_error(resp.text)
                raise RuntimeError(f"Forge API error {resp.status_code}: {resp.text[:200]}")

            data = resp.json()
            images = data.get("images", [])

            # Fallback if empty images with Hires
            if not images and current_payload.get("enable_hr"):
                logger.warning("Forge returned empty images list with Hires.fix. Retrying without Hires.fix...")
                current_payload["enable_hr"] = False
                current_payload.pop("hr_additional_modules", None)
                current_payload.pop("alwayson_scripts", None)
                resp = _send_request(current_payload)
                if resp.status_code == 200:
                    data = resp.json()
                    images = data.get("images", [])

            if not images:
                raise ValueError("Forge вернул пустой список изображений.")

            # Store last generation metadata (seed, parameters, info)
            info_raw = data.get("info", "")
            if isinstance(info_raw, str):
                try:
                    self.last_generation_info = json.loads(info_raw)
                except Exception:
                    self.last_generation_info = {}
            elif isinstance(info_raw, dict):
                self.last_generation_info = info_raw
            else:
                self.last_generation_info = {}

            if "seed" not in self.last_generation_info or self.last_generation_info.get("seed") in (None, -1):
                if clean_seed != -1:
                    self.last_generation_info["seed"] = clean_seed

            actual_seed = self.last_generation_info.get("seed", clean_seed)
            logger.info(f"[SD Forge] Фактический Seed инференса: {actual_seed}")

            # Direct extraction of original uncompressed PNG from images[0]
            def _decode_png(raw_b64_str: str) -> bytes:
                if "," in raw_b64_str:
                    raw_b64_str = raw_b64_str.split(",", 1)[1]
                b = base64.b64decode(raw_b64_str)
                if len(b) < 100:
                    raise ValueError("Получены поврежденные или неполные байты изображения от Forge.")
                return b

            def _measure_dims(b: bytes, fallback_w: int, fallback_h: int) -> Tuple[int, int]:
                if len(b) >= 24 and b.startswith(b"\x89PNG\r\n\x1a\n"):
                    try:
                        import struct
                        return struct.unpack(">II", b[16:24])
                    except Exception:
                        pass
                try:
                    import io
                    from PIL import Image
                    with Image.open(io.BytesIO(b)) as img:
                        return img.size
                except Exception:
                    if is_hr_enabled and scale_hr:
                        return (int(clean_width * scale_hr), int(clean_height * scale_hr))
                    return (fallback_w, fallback_h)

            image_bytes = _decode_png(images[0])
            actual_w, actual_h = _measure_dims(image_bytes, clean_width, clean_height)

            # Детектор пустого/чёрного кадра (возможное NaN-переполнение в VAE) ДО сохранения на диск
            if len(image_bytes) < 10_000 and actual_w >= 512 and actual_h >= 512:
                retry_mode_note = f"{tab}: seed=-1, denoise=0.32" if is_img2img else f"{tab}: seed=-1, enable_hr=False"
                logger.warning(
                    f"[ForgeClient] Обнаружен пустой/чёрный кадр (возможное NaN-переполнение в VAE): "
                    f"размер файла всего {len(image_bytes)} байт при разрешении {actual_w}x{actual_h}. "
                    f"Выполняется автоматический восстановительный ретрай ({retry_mode_note})..."
                )
                try:
                    self.free_vram(always_offload=False, inference_memory_mb=768)
                except Exception:
                    pass

                retry_payload = copy.deepcopy(current_payload)
                retry_payload["seed"] = -1
                if retry_payload.get("enable_hr"):
                    retry_payload["enable_hr"] = False
                elif "denoising_strength" in retry_payload:
                    retry_payload["denoising_strength"] = 0.32

                resp_retry = _send_request(retry_payload)
                if resp_retry is not None and resp_retry.status_code == 200:
                    retry_data = resp_retry.json()
                    retry_images = retry_data.get("images", [])
                    if retry_images:
                        retry_bytes = _decode_png(retry_images[0])
                        retry_w, retry_h = _measure_dims(retry_bytes, clean_width, clean_height)
                        if len(retry_bytes) < 10_000 and retry_w >= 512 and retry_h >= 512:
                            raise RuntimeError(
                                f"Forge вернул пустой/чёрный кадр (NaN в VAE) даже после восстановительного ретрая "
                                f"({len(retry_bytes)} байт, {retry_w}x{retry_h})."
                            )
                        # Восстановительный ретрай успешен
                        image_bytes = retry_bytes
                        actual_w, actual_h = retry_w, retry_h
                        data = retry_data
                        info_raw = data.get("info", "")
                        logger.info(
                            f"[ForgeClient] Восстановительный ретрай успешно восстановил кадр "
                            f"({len(image_bytes)} байт, {actual_w}x{actual_h})."
                        )
                    else:
                        raise RuntimeError("Восстановительный ретрай Forge вернул пустой список изображений.")
                else:
                    status_c = resp_retry.status_code if resp_retry is not None else "нет ответа"
                    raise RuntimeError(f"Сбой восстановительного ретрая Forge: {status_c}")

            # Save 100% original full-size image to session or global outputs directory
            if output_dir:
                save_dir = Path(output_dir)
            elif session_id:
                save_dir = OUTPUTS_DIR / "sessions" / str(session_id) / "images"
            else:
                save_dir = OUTPUTS_DIR

            save_dir.mkdir(parents=True, exist_ok=True)
            filename = f"gen_{int(time.time())}_{os.urandom(3).hex()}.png"
            file_path = save_dir / filename
            with open(file_path, "wb") as f:
                f.write(image_bytes)

            logger.info(f"Successfully saved original full-resolution PNG to {file_path} ({len(image_bytes)} bytes, {actual_w}x{actual_h})")

            # Notify UI strictly after file is flushed & closed on disk, before finally unload_checkpoint()
            try:
                self.image_saved.emit(str(file_path))
            except Exception:
                pass
            on_image_saved = kwargs.get("on_image_saved")
            if callable(on_image_saved):
                try:
                    on_image_saved(file_path)
                except Exception as _cb_err:
                    logger.debug(f"[ForgeClient] on_image_saved callback error: {_cb_err}")

            return file_path

        except requests.exceptions.ConnectionError as conn_err:
            # Различаем два случая: сервер реально оффлайн ИЛИ сорвалось keep-alive соединение
            # после ответа сервера с ошибкой (HTTP 5xx / ConnectionResetError [WinError 10054]).
            server_alive = False
            try:
                server_alive = self.is_server_ready(timeout=2.0)
            except Exception:
                server_alive = False

            if server_alive:
                err_msg = (
                    "Соединение с Forge прервано после ответа с ошибкой (сброс keep-alive сессии). "
                    "Forge запущен и отвечает — повторите генерацию."
                )
                logger.error(f"[ForgeClient] {err_msg} Причина: {conn_err}")
                raise RuntimeError(err_msg) from conn_err

            err_msg = (
                "⚠️ SD WebUI Forge не запущен или еще загружается. "
                "Запустите Forge через кнопку в нижней панели и дождитесь зеленого индикатора."
            )
            logger.warning(err_msg)
            raise ForgeOfflineError(err_msg)
        finally:
            stop_poller.set()
            if poller_thread.is_alive():
                poller_thread.join(timeout=1.5)
            if self._current_session:
                self._current_session.close()
                self._current_session = None

            # Гарантированная выгрузка чекпоинта в системную RAM и очистка CUDA-кэша под LLM
            try:
                unloaded = self.unload_checkpoint()
                if unloaded:
                    logger.info("[ForgeClient] VRAM успешно зачищена: чекпоинт сброшен в RAM, память свободна под LLM.")
                else:
                    logger.warning("[ForgeClient] Выгрузка чекпоинта Forge завершилась с ошибкой, выполнена аварийная очистка кэша.")
            except Exception as _e_clean:
                logger.debug(f"[ForgeClient] Не удалось выполнить автозачистку VRAM: {_e_clean}")

    # =========================================================================
    # Сброс кэша CUDA-проверки при runtime-ошибках ядра
    # =========================================================================

    _CUDA_KERNEL_ERROR_MARKERS = (
        "cuda error",
        "no kernel image is available",
        "cuda error: no kernel image",
        "invalid device function",
        "cudaerrornokernelimage",
        "not compiled with cuda enabled",
        "torch not compiled with cuda",
    )

    def _invalidate_cuda_test_if_cuda_error(self, error_text: Any) -> bool:
        """Сбрасывает запись cuda_test в 'invalid', если ошибка содержит признаки CUDA-ядра.

        Применяется к runtime-ошибкам генерации (например, ``CUDA error: no kernel image
        is available for execution on the device`` на несовместимой сборке torch), чтобы
        следующий запуск Forge прошёл полную CUDA-проверку без --skip-torch-cuda-test.
        """
        try:
            text = str(error_text or "").lower()
        except Exception:
            return False
        if not text or not any(m in text for m in self._CUDA_KERNEL_ERROR_MARKERS):
            return False
        try:
            from services.art_director.vram_policy import (
                set_forge_cuda_test_status,
                compute_forge_cuda_env_fingerprint,
            )
            import config as _cfg
            forge_root = getattr(_cfg, "FORGE_ROOT_DIR", None)
            launcher_path = getattr(_cfg, "FORGE_LAUNCHER_PATH", None)
            fp, bd = compute_forge_cuda_env_fingerprint(
                forge_root=forge_root, launcher_path=launcher_path
            )
            set_forge_cuda_test_status(
                "invalid",
                reason=f"runtime CUDA error: {str(error_text)[:200]}",
                fingerprint=fp,
                driver=str(bd.get("driver", "")),
                environ_complete=bool(bd.get("environ_complete", False)),
                forge_root=forge_root,
                launcher_path=launcher_path,
            )
            logger.warning(
                "[ForgeClient] Обнаружена runtime-ошибка CUDA-ядра; запись cuda_test сброшена в "
                "'invalid' — следующий запуск Forge выполнит полную CUDA-проверку."
            )
            return True
        except Exception as e:
            logger.debug(f"[ForgeClient] Не удалось сбросить cuda_test после CUDA-ошибки: {e}")
            return False

    # =========================================================================
    # Облачный транспорт генерации изображений (OpenAI / OpenRouter / Gemini / HF)
    # =========================================================================

    @staticmethod
    def _clean_prompt_for_cloud_image(prompt: str, cloud_prompt: Optional[str] = None) -> str:
        """Очищает локальные Pony/SDXL теги (<lora:...>, score_9, absurdres), сохраняя естественное описание."""
        raw = str(cloud_prompt or "").strip()
        txt = raw if raw else str(prompt or "").strip()
        txt = re.sub(r"<lora:[^>]+>", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"[\(\[]\s*lora:[a-zA-Z0-9_\-.]+(?::[0-9.]+)?\s*[\)\]]", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"(?<!<)\b(?:\(?\[?)lora:[a-zA-Z0-9_\-.]+(?::[0-9.]+)?(?:\)?\]?)(?!>)", "", txt, flags=re.IGNORECASE)
        if not raw:
            noise_tokens = (
                r"\bscore_9\b",
                r"\bscore_8_up\b",
                r"\bscore_7_up\b",
                r"\bscore_6_up\b",
                r"\bscore_5_up\b",
                r"\bscore_4_up\b",
                r"\bmasterpiece\b",
                r"\bbest quality\b",
                r"\babsurdres\b",
                r"\bvery aesthetic\b",
                r"\bsource_anime\b",
            )
            for pat in noise_tokens:
                txt = re.sub(pat, "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*,\s*(?:,\s*)+", ", ", txt)
        return txt.strip(" ,")

    @staticmethod
    def _snap_cloud_dimension(val: Optional[int], default: int = 1024) -> int:
        """Приводит размер кадра к ближайшему кратному 64 в диапазоне 256..2048."""
        try:
            num = int(val) if val is not None else 0
        except (ValueError, TypeError):
            num = 0
        if num <= 0:
            return default
        snapped = int(round(num / 64.0)) * 64
        return max(256, min(2048, snapped))

    @classmethod
    def _resolve_cloud_aspect_and_size(
        cls,
        width: Optional[int],
        height: Optional[int],
        configured_ar: str = "auto",
        model_id: str = "",
    ) -> Tuple[str, str, int, int]:
        """Преобразует габариты кадра в aspect_ratio, OpenAI size и точные (w, h) для облачных Image API."""
        from services.art_director.geometry import resolve_aspect_ratio_geometry

        ar_cfg = str(configured_ar or "auto").strip().lower()
        allowed_ratios = {
            "1:1": 1.0,
            "16:9": 16 / 9,
            "9:16": 9 / 16,
            "4:3": 4 / 3,
            "3:4": 3 / 4,
            "3:2": 1.5,
            "2:3": 2 / 3,
        }
        has_explicit_dims = bool(width and height and int(width) > 0 and int(height) > 0)
        if not has_explicit_dims and ar_cfg and ar_cfg not in ("auto", "none", "null"):
            geo = resolve_aspect_ratio_geometry(ar_cfg, model_key="sdxl")
            out_w = cls._snap_cloud_dimension(geo.get("width"), 1024)
            out_h = cls._snap_cloud_dimension(geo.get("height"), 1024)
        else:
            out_w = cls._snap_cloud_dimension(width, 1024)
            out_h = cls._snap_cloud_dimension(height, 1024)

        if not has_explicit_dims and ar_cfg in allowed_ratios:
            ar = ar_cfg
        else:
            try:
                w_num = float(out_w)
                h_num = float(out_h)
                ratio = (w_num / h_num) if h_num > 0 else 1.0
            except (ValueError, TypeError):
                ratio = 1.0
            ar = min(allowed_ratios.keys(), key=lambda k: abs(allowed_ratios[k] - ratio))

        mid_low = (model_id or "").lower()
        is_dalle3 = "dall-e-3" in mid_low
        if ar in ("16:9", "4:3", "3:2"):
            size = "1792x1024" if is_dalle3 else "1536x1024"
        elif ar in ("9:16", "3:4", "2:3"):
            size = "1024x1792" if is_dalle3 else "1024x1536"
        else:
            size = "1024x1024"
        return ar, size, out_w, out_h

    @staticmethod
    def _decode_cloud_image_ref(raw_ref: str, timeout: float = 30.0) -> bytes:
        """Декодирует data:image/...;base64,... или скачивает временный URL изображения."""
        val = str(raw_ref or "").strip()
        if not val:
            raise CloudImageAPIError("Облачный API вернул пустую ссылку на изображение.")
        if val.startswith("data:") and ";base64," in val:
            b64_part = val.split(";base64,", 1)[1].strip()
            return base64.b64decode(b64_part)
        if val.startswith(("https://", "http://")):
            dl = requests.get(val, timeout=timeout)
            if dl.status_code != 200:
                raise CloudImageAPIError(f"Не удалось скачать сгенерированное изображение (HTTP {dl.status_code}).")
            return dl.content
        return base64.b64decode(val)

    @staticmethod
    def _raise_cloud_image_http_error(resp: requests.Response, model_id: str) -> None:
        if resp.status_code in (401, 403):
            raise CloudImageAPIError(
                f"Ошибка авторизации облачного Image API (HTTP {resp.status_code}): проверьте API-ключ и права доступа."
            )
        detail = ""
        try:
            err_json = resp.json()
            if isinstance(err_json, list) and err_json:
                err_json = err_json[0]
            if isinstance(err_json, dict):
                inner = err_json.get("error")
                if isinstance(inner, dict):
                    detail = str(inner.get("message") or "").strip()
                elif isinstance(err_json.get("errors"), list) and err_json["errors"]:
                    first_e = err_json["errors"][0]
                    if isinstance(first_e, dict):
                        detail = str(first_e.get("message") or first_e.get("code") or "").strip()
                    else:
                        detail = str(first_e).strip()
                else:
                    detail = str(err_json.get("message") or err_json.get("error") or "").strip()
        except Exception:
            detail = ""
        if not detail:
            detail = (resp.text or "").strip()[:320]
        if detail:
            try:
                from services.bug_report_service import sanitize_text
                detail = sanitize_text(detail).replace("\n", " ")[:320]
            except Exception:
                detail = detail.replace("\n", " ")[:320]
        if resp.status_code == 429:
            suffix = f": {detail}" if detail else ". Повторите попытку позже."
            raise CloudImageAPIError(
                f"Ограничение / квота облачного Image API (HTTP 429){suffix}"
            )
        if resp.status_code == 404:
            suffix = f": {detail}" if detail else "."
            raise CloudImageAPIError(
                f"Модель '{model_id}' или эндпоинт не найдены у облачного Image-провайдера (HTTP 404){suffix}"
            )
        raise CloudImageAPIError(f"Ошибка облачного Image API [HTTP {resp.status_code}]: {detail}")

    def _run_cloud_image_pipeline(
        self,
        *,
        tab: str,
        prompt: str,
        negative_prompt: Optional[str] = None,
        steps: Optional[int] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        cfg_scale: Optional[float] = None,
        seed: int = -1,
        init_image_path: Optional[Path] = None,
        output_dir: Optional[Path | str] = None,
        session_id: Optional[str] = None,
        **kwargs,
    ) -> Path:
        from utils.config_manager import ConfigManager, get_active_cloud_image_config, is_cloud_image_enabled

        cfg = ConfigManager.load_config()
        if not is_cloud_image_enabled(cfg):
            raise CloudImageAPIError("Облачная генерация изображений отключена в конфигурации.")
        cloud_cfg = get_active_cloud_image_config(cfg)
        if cloud_cfg is None:
            raise CloudImageAPIError(
                "Облачная генерация изображений включена, но не заполнены Base URL, API Key или Model ID. "
                "Откройте «Параметры и настройки → Облачные модели генерации изображения»."
            )

        self._is_aborted = False
        protocol = cloud_cfg["protocol"]
        preset = cloud_cfg["preset"]
        base_url = cloud_cfg["base_url"].rstrip("/")
        api_key = cloud_cfg["api_key"]
        model_id = cloud_cfg["model_id"]
        clean_prompt = self._clean_prompt_for_cloud_image(prompt, kwargs.get("cloud_prompt"))
        if not clean_prompt:
            raise CloudImageAPIError("Промпт для генерации изображения пуст.")

        ar, size_str, req_w, req_h = self._resolve_cloud_aspect_and_size(
            width, height, cloud_cfg.get("default_aspect_ratio", "auto"), model_id
        )
        log_ar, log_dim = ar, size_str
        if protocol == "cloudflare_workers_ai":
            if "flux-1-schnell" in model_id.lower():
                log_ar, log_dim = "1:1", "1024x1024"
            else:
                log_dim = f"{req_w}x{req_h}"

        logger.info(
            f"[CloudImage] Генерация ({tab}) через '{preset}' [{protocol}] | model='{model_id}' | ar={log_ar} ({log_dim})"
        )
        try:
            self.generation_progress.emit(f"☁️ Генерация ({cloud_cfg['model_display_name']})...", 25)
        except Exception:
            pass

        init_b64: Optional[str] = None
        init_mime = "image/png"
        if init_image_path is not None and Path(init_image_path).is_file():
            raw_src = Path(init_image_path).read_bytes()
            init_b64 = base64.b64encode(raw_src).decode("utf-8")
            suf = Path(init_image_path).suffix.lower()
            if suf in (".jpg", ".jpeg"):
                init_mime = "image/jpeg"
            elif suf == ".webp":
                init_mime = "image/webp"

        if self._is_aborted:
            raise InterruptedError("Генерация изображения была отменена пользователем.")

        image_bytes: Optional[bytes] = None
        sent_negative_prompt = ""
        sent_steps: Optional[int] = None
        sent_cfg_scale: Optional[float] = None
        sent_denoise: Optional[float] = None

        if protocol == "openrouter_chat":
            endpoint = f"{base_url}/chat/completions"
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
            if init_b64 is not None:
                msg_content: Any = [
                    {"type": "text", "text": clean_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{init_mime};base64,{init_b64}"}},
                ]
            else:
                msg_content = clean_prompt
            payload: Dict[str, Any] = {
                "model": model_id,
                "messages": [{"role": "user", "content": msg_content}],
                "modalities": ["image", "text"],
                "image_config": {"aspect_ratio": ar},
            }
            resp = requests.post(endpoint, json=payload, headers=headers, timeout=(15.0, 180.0))
            if resp.status_code != 200:
                self._raise_cloud_image_http_error(resp, model_id)
            data = resp.json()
            choices = data.get("choices") or []
            msg_obj = choices[0].get("message", {}) if choices else {}
            imgs = msg_obj.get("images") or []
            if imgs and isinstance(imgs[0], dict):
                img_u = imgs[0].get("image_url")
                raw_url = img_u.get("url") if isinstance(img_u, dict) else str(img_u or "")
                image_bytes = self._decode_cloud_image_ref(raw_url)
            if image_bytes is None:
                m_content = msg_obj.get("content")
                if isinstance(m_content, list):
                    for part in m_content:
                        if isinstance(part, dict) and part.get("type") == "image_url":
                            iu = part.get("image_url")
                            raw_u = iu.get("url") if isinstance(iu, dict) else str(iu or "")
                            if raw_u:
                                image_bytes = self._decode_cloud_image_ref(raw_u)
                                break
                elif isinstance(m_content, str):
                    m_b64 = re.search(r"data:image/[a-zA-Z0-9+]+;base64,[A-Za-z0-9+/=]+", m_content)
                    if m_b64:
                        image_bytes = self._decode_cloud_image_ref(m_b64.group(0))

        elif protocol == "gemini_native":
            clean_mid = model_id[7:] if model_id.startswith("models/") else model_id
            endpoint = f"{base_url}/models/{clean_mid}:generateContent"
            headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
            parts: List[Dict[str, Any]] = [{"text": clean_prompt}]
            if init_b64 is not None:
                parts.append({"inline_data": {"mime_type": init_mime, "data": init_b64}})
            payload = {
                "contents": [{"parts": parts}],
                "generationConfig": {
                    "responseModalities": ["TEXT", "IMAGE"],
                    "imageConfig": {"aspectRatio": ar},
                },
            }
            resp = requests.post(endpoint, json=payload, headers=headers, timeout=(15.0, 180.0))
            if resp.status_code != 200:
                self._raise_cloud_image_http_error(resp, model_id)
            data = resp.json()
            for cand in (data.get("candidates") or []):
                c_parts = (cand.get("content") or {}).get("parts") or []
                for part in c_parts:
                    if not isinstance(part, dict):
                        continue
                    inl = part.get("inlineData") or part.get("inline_data")
                    if isinstance(inl, dict) and inl.get("data"):
                        image_bytes = base64.b64decode(str(inl["data"]))
                        break
                if image_bytes is not None:
                    break

        elif protocol == "cloudflare_workers_ai":
            from utils.config_manager import parse_cloudflare_ai_base_url

            acc_id, cf_run_base, _cf_acc_base = parse_cloudflare_ai_base_url(base_url)
            if not acc_id:
                raise CloudImageAPIError(
                    "Не указан Cloudflare Account ID. Вставьте Account ID (или ссылку из браузера Cloudflare) "
                    "в настройках облачного Image API."
                )
            clean_mid = model_id.lstrip("/")
            endpoint = f"{cf_run_base.rstrip('/')}/{clean_mid}"
            low_mid = clean_mid.lower()
            is_flux1_schnell = "flux-1-schnell" in low_mid
            is_flux2 = "flux-2-" in low_mid
            is_leonardo = low_mid.startswith("@cf/leonardo/") or "lucid-origin" in low_mid or "phoenix-1.0" in low_mid
            cf_w, cf_h = req_w, req_h
            neg_prompt = re.sub(r"<lora:[^>]+>", "", str(negative_prompt or ""), flags=re.IGNORECASE).strip(" ,")

            if init_b64 is not None:
                if is_flux1_schnell:
                    raise CloudImageAPIError(
                        "Модель '@cf/black-forest-labs/flux-1-schnell' в Cloudflare Workers AI поддерживает только txt2img."
                    )
                if is_flux2:
                    eff_steps = int(steps) if (steps is not None and int(steps) > 0) else (20 if "flux-2-dev" in low_mid else 4)
                    eff_steps = min(max(eff_steps, 1), 50)
                    sent_steps = eff_steps
                    multipart_files: Dict[str, Any] = {
                        "prompt": (None, clean_prompt),
                        "width": (None, str(cf_w)),
                        "height": (None, str(cf_h)),
                        "steps": (None, str(eff_steps)),
                        "input_image_0": (Path(init_image_path).name, raw_src, init_mime),
                    }
                    if isinstance(seed, int) and seed >= 0:
                        multipart_files["seed"] = (None, str(seed))
                    resp = requests.post(
                        endpoint,
                        files=multipart_files,
                        headers={"Authorization": f"Bearer {api_key}"},
                        timeout=(15.0, 180.0),
                    )
                else:
                    sent_denoise = 0.65
                    payload = {
                        "prompt": clean_prompt,
                        "image_b64": init_b64,
                        "strength": 0.65,
                    }
                    resp = requests.post(
                        endpoint,
                        json=payload,
                        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        timeout=(15.0, 180.0),
                    )
            elif is_flux1_schnell:
                payload = {"prompt": clean_prompt}
                req_w, req_h = 1024, 1024
                resp = requests.post(
                    endpoint,
                    json=payload,
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    timeout=(15.0, 180.0),
                )
            elif is_flux2:
                eff_steps = int(steps) if (steps is not None and int(steps) > 0) else (20 if "flux-2-dev" in low_mid else 4)
                eff_steps = min(max(eff_steps, 1), 50)
                sent_steps = eff_steps
                multipart_files = {
                    "prompt": (None, clean_prompt),
                    "width": (None, str(cf_w)),
                    "height": (None, str(cf_h)),
                    "steps": (None, str(eff_steps)),
                }
                if isinstance(seed, int) and seed >= 0:
                    multipart_files["seed"] = (None, str(seed))
                resp = requests.post(
                    endpoint,
                    files=multipart_files,
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=(15.0, 180.0),
                )
            else:
                sent_negative_prompt = neg_prompt
                payload = {
                    "prompt": clean_prompt,
                    "negative_prompt": neg_prompt,
                    "width": cf_w,
                    "height": cf_h,
                }
                if kwargs.get("num_steps") is not None and int(kwargs["num_steps"]) > 0:
                    sent_steps = int(kwargs["num_steps"])
                    payload["num_steps"] = sent_steps
                if kwargs.get("guidance") is not None:
                    sent_cfg_scale = float(kwargs["guidance"])
                    payload["guidance"] = sent_cfg_scale
                if isinstance(seed, int) and seed >= 0:
                    payload["seed"] = seed
                json_headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                }
                resp = requests.post(endpoint, json=payload, headers=json_headers, timeout=(15.0, 180.0))
                if is_leonardo and resp.status_code in (400, 422):
                    sent_negative_prompt = ""
                    sent_steps = None
                    sent_cfg_scale = None
                    resp = requests.post(
                        endpoint,
                        json={"prompt": clean_prompt, "width": cf_w, "height": cf_h},
                        headers=json_headers,
                        timeout=(15.0, 180.0),
                    )
                if not is_leonardo and resp.status_code in (400, 422):
                    sent_negative_prompt = ""
                    sent_steps = None
                    sent_cfg_scale = None
                    resp = requests.post(
                        endpoint,
                        json={"prompt": clean_prompt},
                        headers=json_headers,
                        timeout=(15.0, 180.0),
                    )
            if resp.status_code != 200:
                self._raise_cloud_image_http_error(resp, model_id)

            ctype = str(resp.headers.get("Content-Type") or "").lower()
            raw_body = resp.content or b""
            if "json" in ctype or raw_body.lstrip().startswith(b"{"):
                cf_data = resp.json()
                if isinstance(cf_data, dict) and cf_data.get("success") is False:
                    self._raise_cloud_image_http_error(resp, model_id)
                res_obj = cf_data.get("result") if isinstance(cf_data, dict) else None
                raw_img = ""
                if isinstance(res_obj, dict):
                    raw_img = str(res_obj.get("image") or "").strip()
                    if not raw_img and isinstance(res_obj.get("images"), list) and res_obj["images"]:
                        raw_img = str(res_obj["images"][0] or "").strip()
                elif isinstance(cf_data, dict):
                    raw_img = str(cf_data.get("image") or "").strip()
                if raw_img:
                    image_bytes = self._decode_cloud_image_ref(raw_img)
            else:
                image_bytes = raw_body

        elif protocol == "hf_inference":
            if init_b64 is not None:
                raise CloudImageAPIError(
                    "Hugging Face Inference поддерживает только текстовую генерацию (txt2img) без редактирования исходного кадра."
                )
            endpoint = base_url if base_url.endswith(f"/{model_id}") else f"{base_url}/{model_id}"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "image/png",
            }
            payload = {"inputs": clean_prompt, "parameters": {"width": req_w, "height": req_h}}
            resp = requests.post(endpoint, json=payload, headers=headers, timeout=(15.0, 180.0))
            if resp.status_code in (400, 422):
                resp = requests.post(endpoint, json={"inputs": clean_prompt}, headers=headers, timeout=(15.0, 180.0))
            if resp.status_code != 200:
                self._raise_cloud_image_http_error(resp, model_id)
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if "json" in ctype:
                try:
                    j_data = resp.json()
                    if isinstance(j_data, dict) and j_data.get("error"):
                        raise CloudImageAPIError(f"Hugging Face API: {j_data['error']}")
                except CloudImageAPIError:
                    raise
                except Exception:
                    pass
            image_bytes = resp.content

        else:
            auth_headers: Dict[str, str] = {}
            if api_key:
                auth_headers["Authorization"] = f"Bearer {api_key}"
            if init_image_path is not None and Path(init_image_path).is_file():
                endpoint = f"{base_url}/images/edits"
                with open(init_image_path, "rb") as img_f:
                    resp = requests.post(
                        endpoint,
                        headers=auth_headers,
                        data={"model": model_id, "prompt": clean_prompt, "size": size_str},
                        files={"image": (Path(init_image_path).name, img_f, init_mime)},
                        timeout=(15.0, 180.0),
                    )
            else:
                endpoint = f"{base_url}/images/generations"
                req_headers = {"Content-Type": "application/json", **auth_headers}
                payload = {
                    "model": model_id,
                    "prompt": clean_prompt,
                    "n": 1,
                    "size": size_str,
                    "response_format": "b64_json",
                }
                resp = requests.post(endpoint, json=payload, headers=req_headers, timeout=(15.0, 180.0))
                if resp.status_code == 400 and "response_format" in (resp.text or "").lower():
                    payload.pop("response_format", None)
                    resp = requests.post(endpoint, json=payload, headers=req_headers, timeout=(15.0, 180.0))
            if resp.status_code != 200:
                self._raise_cloud_image_http_error(resp, model_id)
            data = resp.json()
            items = data.get("data") or []
            if items and isinstance(items[0], dict):
                if items[0].get("b64_json"):
                    image_bytes = self._decode_cloud_image_ref(str(items[0]["b64_json"]))
                elif items[0].get("url"):
                    image_bytes = self._decode_cloud_image_ref(str(items[0]["url"]))

        if self._is_aborted:
            raise InterruptedError("Генерация изображения была отменена пользователем.")

        if not image_bytes or len(image_bytes) < 100:
            raise CloudImageAPIError(
                f"Облачный провайдер '{preset}' ({model_id}) не вернул изображение в ответе."
            )

        actual_w, actual_h = req_w, req_h
        try:
            import io
            from PIL import Image
            with Image.open(io.BytesIO(image_bytes)) as img:
                actual_w, actual_h = img.size
                if img.format != "PNG":
                    buf = io.BytesIO()
                    img.convert("RGBA" if "A" in img.getbands() else "RGB").save(buf, format="PNG")
                    image_bytes = buf.getvalue()
        except Exception:
            pass

        if output_dir:
            save_dir = Path(output_dir)
        elif session_id:
            save_dir = OUTPUTS_DIR / "sessions" / str(session_id) / "images"
        else:
            save_dir = OUTPUTS_DIR

        save_dir.mkdir(parents=True, exist_ok=True)
        filename = f"cloud_gen_{int(time.time())}_{os.urandom(3).hex()}.png"
        file_path = save_dir / filename
        with open(file_path, "wb") as f:
            f.write(image_bytes)

        self.last_generation_info = {
            "is_cloud": True,
            "seed": seed if isinstance(seed, int) and seed >= 0 else -1,
            "cloud_provider": preset,
            "cloud_model": model_id,
            "prompt": clean_prompt,
            "negative_prompt": sent_negative_prompt,
            "steps": sent_steps,
            "sampler_name": None,
            "cfg_scale": sent_cfg_scale,
            "denoising_strength": sent_denoise,
            "width": actual_w,
            "height": actual_h,
        }
        try:
            self.generation_progress.emit("☁️ Готово", 100)
        except Exception:
            pass
        try:
            self.image_saved.emit(str(file_path))
        except Exception:
            pass
        on_image_saved = kwargs.get("on_image_saved")
        if callable(on_image_saved):
            try:
                on_image_saved(file_path)
            except Exception as _cb_err:
                logger.debug(f"[ForgeClient] on_image_saved callback error: {_cb_err}")

        logger.info(
            f"[CloudImage] Изображение сохранено: {file_path} ({len(image_bytes)} bytes, {actual_w}x{actual_h})"
        )
        return file_path

    # Alias txt2img / img2img
    txt2img = text_to_image
    img2img = image_to_image

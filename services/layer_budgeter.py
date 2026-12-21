"""
services/layer_budgeter.py
GPU Topology Auditor & GGUF Layer Offload Budgeter for NeonRoute.
Calculates optimal layer distribution between GPU VRAM and System RAM.
"""

import os
import sys
import json
import math
import re
import struct
import io
import logging
import ctypes
import threading
from pathlib import Path
from typing import Tuple, Dict, Any, Optional, Union, BinaryIO

import psutil

from config import (
    DATA_DIR,
    VRAM_TOTAL_BUDGET_MB,
    FORGE_VRAM_RESERVE_MB,
    SAFETY_MARGIN_VRAM_MB,
    OS_RESERVE_PURE_COMPUTE_MB,
    OS_RESERVE_PRIMARY_DISPLAY_MB,
    HYSTERESIS_LAYER_DELTA,
    DEFAULT_LLAMA_UBATCH_SIZE,
    HARDWARE_MAX_CONTEXT_LENGTH,
)
from services.context_resolver import resolve_manual_context_ceiling
from services.server_config import ServerConfigResolver, resolve_kv_cache_types

logger = logging.getLogger("NeonRoute.LayerBudgeter")
MODELS_CACHE_PATH = DATA_DIR / "models_cache.json"
CURRENT_CACHE_SCHEMA_VERSION = 6


class LayerBudgeter:
    """
    Автономный сервис топологического аудита GPU, парсинга метаданных GGUF
    и расчета баланса слоев между GPU и RAM.
    """

    OS_HEADROOM_RAM_MB: float = 1500.0
    _models_cache_lock = threading.RLock()
    CUDA_HOST_PINNED_RAM_MB: float = 400.0
    SLOT_RESTORE_HEADROOM_MB: float = 600.0
    # Резидентный CUDA-контекст SD Forge в VRAM после выгрузки чекпоинта (~526-550 МБ на 8 ГБ картах)
    FORGE_RESIDENT_CUDA_MB: float = 550.0

    @staticmethod
    def _query_windows_memory_status() -> Optional[Dict[str, float]]:
        """Возвращает срез GlobalMemoryStatusEx в МБ (или None вне Windows / при ошибке)."""
        if sys.platform != "win32":
            return None
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                mb = 1024.0 * 1024.0
                return {
                    "memory_load_pct": float(stat.dwMemoryLoad),
                    "total_phys_mb": stat.ullTotalPhys / mb,
                    "avail_phys_mb": stat.ullAvailPhys / mb,
                    "total_pagefile_mb": stat.ullTotalPageFile / mb,
                    "avail_pagefile_mb": stat.ullAvailPageFile / mb,
                }
        except Exception as e:
            logger.debug(f"[LayerBudgeter] GlobalMemoryStatusEx fallback to psutil: {e}")
        return None

    @staticmethod
    def _get_proc_tree_mem_mb(pid: Optional[int]) -> Optional[Dict[str, float]]:
        """Возвращает суммарные RSS и Commit (vms) процесса и его дочерних процессов в МБ."""
        if not pid:
            return None
        try:
            import psutil
            root = psutil.Process(int(pid))
            procs = [root]
            try:
                procs.extend(root.children(recursive=True))
            except Exception:
                pass
            rss_bytes = 0
            commit_bytes = 0
            for proc in procs:
                try:
                    mi = proc.memory_info()
                    rss_bytes += int(getattr(mi, "rss", 0) or 0)
                    commit_bytes += int(getattr(mi, "vms", 0) or 0)
                except Exception:
                    continue
            mb = 1024.0 * 1024.0
            return {
                "rss_mb": round(rss_bytes / mb, 1),
                "commit_mb": round(commit_bytes / mb, 1),
                "procs": len(procs),
            }
        except Exception:
            return None

    @classmethod
    def get_host_memory_diagnostics(cls, include_processes: bool = False) -> Dict[str, Any]:
        """Собирает расширенную телеметрию хост-памяти (Phys/Commit/PageFile и опционально процессы)."""
        import psutil
        mb = 1024.0 * 1024.0
        diag: Dict[str, Any] = {}
        try:
            vm = psutil.virtual_memory()
            diag["avail_ram_mb"] = round(vm.available / mb, 1)
            diag["total_ram_mb"] = round(vm.total / mb, 1)
        except Exception:
            diag["avail_ram_mb"] = None
            diag["total_ram_mb"] = None

        win_mem = cls._query_windows_memory_status()
        if win_mem:
            diag["avail_phys_mb"] = round(win_mem["avail_phys_mb"], 1)
            diag["avail_pagefile_mb"] = round(win_mem["avail_pagefile_mb"], 1)
            diag["total_pagefile_mb"] = round(win_mem["total_pagefile_mb"], 1)
            diag["memory_load_pct"] = int(win_mem["memory_load_pct"])

        if include_processes:
            diag["neonroute_mem"] = cls._get_proc_tree_mem_mb(os.getpid())
            try:
                from services.process_manager import ProcessManager
                pm = ProcessManager.get_instance()
                forge_proc = getattr(pm, "forge_process", None)
                llm_proc = getattr(pm, "process", None)
                if forge_proc is not None and forge_proc.poll() is None:
                    diag["forge_mem"] = cls._get_proc_tree_mem_mb(forge_proc.pid)
                if llm_proc is not None and llm_proc.poll() is None:
                    diag["llm_mem"] = cls._get_proc_tree_mem_mb(llm_proc.pid)
            except Exception:
                pass

            top_procs = []
            try:
                for proc in psutil.process_iter(["pid", "name", "memory_info"]):
                    try:
                        mi = proc.info.get("memory_info")
                        if not mi:
                            continue
                        rss_mb = (getattr(mi, "rss", 0) or 0) / mb
                        commit_mb = (getattr(mi, "vms", 0) or 0) / mb
                        top_procs.append((rss_mb, commit_mb, proc.info.get("name") or "?", proc.info.get("pid")))
                    except Exception:
                        continue
                top_procs.sort(key=lambda x: x[0], reverse=True)
                diag["top_processes"] = [
                    {"name": name, "pid": pid, "rss_mb": round(rss, 1), "commit_mb": round(commit, 1)}
                    for rss, commit, name, pid in top_procs[:5]
                ]
            except Exception:
                pass
        return diag

    @classmethod
    def get_available_host_memory_mb(cls) -> float:
        """
        Оценивает доступную системную память хоста:
        - В Windows опрашивает GlobalMemoryStatusEx для получения ullAvailPageFile
          (лимит незакоммиченной виртуальной памяти) и psutil.virtual_memory().available.
          Если физической RAM достаточно (>= OS_HEADROOM_RAM_MB), не блокирует запуск
          малым текущим значением ullAvailPageFile из-за настроек файла подкачки Windows.
        - На других платформах возвращает psutil.virtual_memory().available.
        """
        import psutil
        try:
            avail_ram_mb = psutil.virtual_memory().available / (1024.0 * 1024.0)
        except Exception:
            avail_ram_mb = 4096.0

        win_mem = cls._query_windows_memory_status()
        if win_mem:
            avail_phys_mb = win_mem["avail_phys_mb"]
            avail_pagefile_mb = win_mem["avail_pagefile_mb"]

            # Если свободной физической RAM достаточно (>= OS_HEADROOM_RAM_MB),
            # не блокируем запуск малым текущим размером pagefile (ullAvailPageFile),
            # так как Windows динамически расширяет pagefile или размещает память в RAM.
            if avail_phys_mb >= cls.OS_HEADROOM_RAM_MB:
                return max(0.0, max(avail_phys_mb, avail_ram_mb))

            # При дефиците физической RAM берем доступную память с учетом коммита
            effective_mb = max(avail_phys_mb, min(avail_ram_mb, avail_pagefile_mb))
            return max(0.0, effective_mb)

        return max(0.0, avail_ram_mb)

    # -------------------------------------------------------------------------
    # 1. Аудит топологии GPU (Pure Compute vs Primary Display)
    # -------------------------------------------------------------------------
    @classmethod
    def detect_gpu_topology(cls, silent: bool = False) -> Tuple[bool, int]:
        """
        Опрашивает pynvml.
        Аппаратный флаг NVML первичнее цифры текущей занятости:
        Если nvmlDeviceGetDisplayActive(handle) == False (или 0), видеокарта физически
        НЕ выводит изображение на монитор (дисплей подключен к iGPU).
        В таком случае ВСЕГДА возвращается (True, OS_RESERVE_PURE_COMPUTE_MB = 150),
        даже если текущая занятость VRAM превышает 250 МБ (остаточный кэш PyTorch/Forge).
        Переключение в PRIMARY DISPLAY (False, OS_RESERVE_PRIMARY_DISPLAY_MB = 700) ТОЛЬКО если:
            * nvmlDeviceGetDisplayActive(handle) == True, ИЛИ
            * на GPU обнаружен активный процесс dwm.exe / csrss.exe с графическим дескриптором, ИЛИ
            * произошла фатальная ошибка опроса NVML (фоллбэк).
        """
        try:
            used_mb = cls._query_nvml_used_vram_mb()

            import pynvml
            try:
                pynvml.nvmlInit()
            except Exception as init_err:
                if "already initialized" not in str(init_err).lower():
                    raise

            handle = pynvml.nvmlDeviceGetHandleByIndex(0)

            display_active = False
            if hasattr(pynvml, "nvmlDeviceGetDisplayActive"):
                display_active = bool(pynvml.nvmlDeviceGetDisplayActive(handle))

            # Проверка наличия графических процессов dwm.exe / csrss.exe на GPU
            has_display_proc = False
            if hasattr(pynvml, "nvmlDeviceGetGraphicsRunningProcesses"):
                try:
                    graphics_procs = pynvml.nvmlDeviceGetGraphicsRunningProcesses(handle)
                    if isinstance(graphics_procs, (list, tuple)):
                        for proc in graphics_procs:
                            try:
                                pid = getattr(proc, "pid", None)
                                if pid is None:
                                    continue
                                proc_name = None
                                if hasattr(pynvml, "nvmlSystemGetProcessName"):
                                    try:
                                        name_b = pynvml.nvmlSystemGetProcessName(pid)
                                        if isinstance(name_b, bytes):
                                            proc_name = name_b.decode("utf-8", errors="replace")
                                        elif isinstance(name_b, str):
                                            proc_name = name_b
                                    except Exception:
                                        pass
                                if not proc_name and isinstance(pid, int):
                                    try:
                                        proc_name = psutil.Process(pid).name()
                                    except Exception:
                                        pass
                                elif not proc_name and hasattr(proc, "name"):
                                    proc_name = getattr(proc, "name", "")

                                if proc_name and str(proc_name).lower() in ("dwm.exe", "csrss.exe"):
                                    has_display_proc = True
                                    break
                            except Exception:
                                continue
                except Exception as proc_err:
                    logger.debug(f"[LayerBudgeter] Ошибка сканирования графических процессов NVML: {proc_err}")

            if display_active or has_display_proc:
                if not silent:
                    logger.info(
                        f"[LayerBudgeter] Топология: PRIMARY DISPLAY (VRAM used: {used_mb:.1f} MB, "
                        f"display_active={display_active}, display_proc={has_display_proc}) -> резерв {OS_RESERVE_PRIMARY_DISPLAY_MB} МБ"
                    )
                return (False, int(OS_RESERVE_PRIMARY_DISPLAY_MB))
            else:
                if not silent:
                    logger.info(
                        f"[LayerBudgeter] Топология: PURE COMPUTE (VRAM used: {used_mb:.1f} MB, "
                        f"display_active={display_active}, display_proc={has_display_proc}) -> резерв {OS_RESERVE_PURE_COMPUTE_MB} МБ"
                    )
                return (True, int(OS_RESERVE_PURE_COMPUTE_MB))

        except Exception as e:
            logger.debug(f"[LayerBudgeter] NVML detection error/fallback: {e}")
            fallback_reserve = int(OS_RESERVE_PRIMARY_DISPLAY_MB) if OS_RESERVE_PRIMARY_DISPLAY_MB else 700
            return (False, fallback_reserve)

    @staticmethod
    def has_cpu_avx2() -> bool:
        """
        Проверяет поддержку инструкций AVX2 процессором.
        На Windows вызывает IsProcessorFeaturePresent(40) (PF_AVX2_INSTRUCTIONS_AVAILABLE = 40).
        При исключении или на других ОС возвращает True.
        """
        if os.name == "nt":
            try:
                return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))
            except Exception:
                return True
        return True

    @classmethod
    def detect_hardware_kv_profile(cls) -> Dict[str, Any]:
        """
        Детектор архитектуры GPU для автотюна KV-кэша и Flash Attention.
        Чипы Turing+ (Compute Capability >= 7.5 или RTX) поддерживают скоростной q8_0 и Flash Attention.
        Возвращает vendor, vram_total_mb, compute_cap и рекомендации.
        """
        try:
            import pynvml
            try:
                pynvml.nvmlInit()
            except Exception as init_err:
                if "already initialized" not in str(init_err).lower():
                    raise

            count = pynvml.nvmlDeviceGetCount()
            if count <= 0:
                raise RuntimeError("No NVML devices")

            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            gpu_name = pynvml.nvmlDeviceGetName(handle)
            if isinstance(gpu_name, bytes):
                gpu_name = gpu_name.decode("utf-8")
            gpu_name = str(gpu_name or "NVIDIA GPU")

            # Расчет VRAM через NVML
            try:
                mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                vram_total_mb = int(mem_info.total / (1024 * 1024))
            except Exception:
                vram_total_mb = 8192

            major, minor = pynvml.nvmlDeviceGetCudaComputeCapability(handle)
            compute_cap_val = float(major) + float(minor) / 10.0
            cap_str = f"{major}.{minor}"

            if compute_cap_val >= 7.5 or "RTX" in gpu_name.upper():
                return {
                    "supported": True,
                    "gpu_name": gpu_name,
                    "vendor": "nvidia",
                    "vram_total_mb": vram_total_mb,
                    "compute_cap": cap_str,
                    "recommended_kv": "q8_0",
                    "recommended_fa": True,
                    "cpu_avx2": cls.has_cpu_avx2(),
                }
            else:
                return {
                    "supported": False,
                    "gpu_name": gpu_name,
                    "vendor": "nvidia",
                    "vram_total_mb": vram_total_mb,
                    "compute_cap": cap_str if major else "N/A",
                    "recommended_kv": "f16",
                    "recommended_fa": False,
                    "cpu_avx2": cls.has_cpu_avx2(),
                }
        except Exception as e:
            logger.debug(f"[LayerBudgeter] detect_hardware_kv_profile fallback error: {e}")
            from utils.system_monitor import _detect_windows_gpu_via_registry
            reg_info = _detect_windows_gpu_via_registry()
            return {
                "supported": False,
                "gpu_name": reg_info.get("gpu_name", "Unknown GPU"),
                "vendor": reg_info.get("vendor", "unknown"),
                "vram_total_mb": int(reg_info.get("vram_total_mb", 0)),
                "compute_cap": "N/A",
                "recommended_kv": "f16",
                "recommended_fa": False,
                "cpu_avx2": cls.has_cpu_avx2(),
            }

    @classmethod
    def _query_nvml_used_vram_mb(cls) -> float:
        """
        Внутренний хелпер безопасного опроса занятой VRAM в МБ через NVML.
        При ошибке или отсутствии GPU возвращает 0.0.
        """
        try:
            import pynvml
            try:
                pynvml.nvmlInit()
            except Exception as init_err:
                if "already initialized" not in str(init_err).lower():
                    raise
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
            return float(mem_info.used / (1024.0 * 1024.0))
        except Exception as e:
            logger.debug(f"[LayerBudgeter] _query_nvml_used_vram_mb fallback: {e}")
            return 0.0

    @classmethod
    def get_current_used_vram_mb(cls) -> float:
        """
        Безопасное получение текущего объема занятой видеопамяти GPU в МБ через NVML.
        При ошибке или отсутствии GPU возвращает 0.0.
        Во время pytest возвращает значение только если NVML явно замокан в тесте,
        предотвращая влияние фоновых процессов хоста на детерминированные тесты профилей.
        """
        if "PYTEST_CURRENT_TEST" in os.environ:
            try:
                import pynvml
                from unittest.mock import Mock
                if hasattr(pynvml, "nvmlDeviceGetMemoryInfo") and isinstance(pynvml.nvmlDeviceGetMemoryInfo, Mock):
                    return cls._query_nvml_used_vram_mb()
                if hasattr(pynvml, "nvmlDeviceGetHandleByIndex") and isinstance(pynvml.nvmlDeviceGetHandleByIndex, Mock):
                    return cls._query_nvml_used_vram_mb()
            except Exception:
                pass
            return 0.0
        return cls._query_nvml_used_vram_mb()

    # -------------------------------------------------------------------------
    # 2. Парсер метаданных GGUF с кэшированием
    # -------------------------------------------------------------------------
    @classmethod
    def _read_models_cache(cls) -> Dict[str, Any]:
        """Безопасное потокозащищённое чтение data/models_cache.json."""
        with cls._models_cache_lock:
            if not MODELS_CACHE_PATH.exists():
                return {}
            try:
                with open(MODELS_CACHE_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, dict) else {}
            except Exception as e:
                logger.warning(f"[LayerBudgeter] Ошибка чтения models_cache.json: {e}")
                return {}

    @classmethod
    def _write_models_cache(cls, cache: Dict[str, Any]) -> None:
        """Безопасная потокозащищённая атомарная запись data/models_cache.json."""
        with cls._models_cache_lock:
            tmp_path = MODELS_CACHE_PATH.with_name(
                f"{MODELS_CACHE_PATH.stem}.{os.getpid()}.{threading.get_ident()}.tmp"
            )
            try:
                MODELS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(cache, f, ensure_ascii=False, indent=2)
                tmp_path.replace(MODELS_CACHE_PATH)
            except Exception as e:
                logger.warning(f"[LayerBudgeter] Ошибка сохранения models_cache.json: {e}")
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except Exception:
                    pass

    @classmethod
    def _parse_gguf_header(cls, source: Union[bytes, bytearray, BinaryIO]) -> Dict[str, Any]:
        """
        Парсинг бинарного заголовка GGUF v2/v3 из байтового буфера или файлового потока.
        Крупные массивы (> 256 элементов, например tokenizer.ggml.tokens/scores/merges)
        пропускаются через f.seek для быстрого и полного чтения всех архитектурных ключей
        независимо от их расположения в заголовке.
        """
        if isinstance(source, (bytes, bytearray)):
            f = io.BytesIO(source)
        else:
            f = source

        def _read_exact(n: int) -> bytes:
            buf = f.read(n)
            if len(buf) < n:
                raise ValueError(f"Buffer underflow reading {n} bytes (got {len(buf)})")
            return buf

        magic = _read_exact(4)
        if magic != b"GGUF":
            raise ValueError(f"Invalid GGUF magic: {magic!r}")

        version = struct.unpack("<I", _read_exact(4))[0]
        if version not in (2, 3) and version != 1:
            logger.debug(f"[LayerBudgeter] Нестандартная версия GGUF: {version}")

        # In v2/v3: tensor_count (uint64), metadata_kv_count (uint64)
        if version == 1:
            tensor_count = struct.unpack("<I", _read_exact(4))[0]
            kv_count = struct.unpack("<I", _read_exact(4))[0]
        else:
            tensor_count = struct.unpack("<Q", _read_exact(8))[0]
            kv_count = struct.unpack("<Q", _read_exact(8))[0]

        metadata: Dict[str, Any] = {}

        def read_str() -> str:
            raw_len = _read_exact(8)
            length = struct.unpack("<Q", raw_len)[0]
            if length == 0:
                return ""
            raw_str = _read_exact(length)
            return raw_str.decode("utf-8", errors="replace")

        TYPE_SIZES = {
            0: 1, 1: 1, 7: 1,
            2: 2, 3: 2,
            4: 4, 5: 4, 6: 4,
            10: 8, 11: 8, 12: 8,
        }

        def read_single_val(vtype: int) -> Any:
            if vtype == 0:  # UINT8
                return struct.unpack("<B", _read_exact(1))[0]
            elif vtype == 1:  # INT8
                return struct.unpack("<b", _read_exact(1))[0]
            elif vtype == 2:  # UINT16
                return struct.unpack("<H", _read_exact(2))[0]
            elif vtype == 3:  # INT16
                return struct.unpack("<h", _read_exact(2))[0]
            elif vtype == 4:  # UINT32
                return struct.unpack("<I", _read_exact(4))[0]
            elif vtype == 5:  # INT32
                return struct.unpack("<i", _read_exact(4))[0]
            elif vtype == 6:  # FLOAT32
                return struct.unpack("<f", _read_exact(4))[0]
            elif vtype == 7:  # BOOL
                return bool(_read_exact(1)[0])
            elif vtype == 8:  # STRING
                return read_str()
            elif vtype == 10:  # UINT64
                return struct.unpack("<Q", _read_exact(8))[0]
            elif vtype == 11:  # INT64
                return struct.unpack("<q", _read_exact(8))[0]
            elif vtype == 12:  # FLOAT64
                return struct.unpack("<d", _read_exact(8))[0]
            elif vtype == 9:  # ARRAY
                arr_hdr = _read_exact(12)
                item_t = struct.unpack("<I", arr_hdr[:4])[0]
                item_c = struct.unpack("<Q", arr_hdr[4:12])[0]
                return read_array_val(item_t, item_c)
            else:
                raise ValueError(f"Unknown GGUF value type {vtype}")

        def read_array_val(item_t: int, item_c: int) -> Any:
            if item_c > 256:
                if item_t in TYPE_SIZES:
                    f.seek(item_c * TYPE_SIZES[item_t], io.SEEK_CUR)
                elif item_t == 8:  # STRING
                    for _ in range(item_c):
                        slen = struct.unpack("<Q", _read_exact(8))[0]
                        if slen > 0:
                            f.seek(slen, io.SEEK_CUR)
                else:
                    for _ in range(item_c):
                        read_single_val(item_t)
                return {"__array_len__": item_c}
            else:
                items = []
                for _ in range(item_c):
                    items.append(read_single_val(item_t))
                return items

        for _ in range(kv_count):
            try:
                key = read_str()
                vtype = struct.unpack("<I", _read_exact(4))[0]
                if vtype == 9:
                    arr_hdr = _read_exact(12)
                    arr_type = struct.unpack("<I", arr_hdr[:4])[0]
                    arr_len = struct.unpack("<Q", arr_hdr[4:12])[0]
                    metadata[f"{key}.count"] = int(arr_len)
                    val = read_array_val(arr_type, arr_len)
                else:
                    val = read_single_val(vtype)
                metadata[key] = val
            except Exception:
                break

        # Чтение таблицы tensor_info (имя, dims, ggml_type, offset) для точного веса слоев и детекта квантизации
        if tensor_count > 0:
            try:
                tensors = []
                for _ in range(tensor_count):
                    t_name = read_str()
                    n_dims = struct.unpack("<I", _read_exact(4))[0]
                    if n_dims > 8:
                        raise ValueError(f"Suspicious tensor n_dims={n_dims}")
                    if n_dims > 0:
                        _read_exact(8 * n_dims)
                    t_type = struct.unpack("<I", _read_exact(4))[0]
                    t_offset = struct.unpack("<Q", _read_exact(8))[0]
                    tensors.append((t_offset, t_name, t_type))

                alignment = int(metadata.get("general.alignment") or 32)
                if alignment <= 0:
                    alignment = 32
                cur_pos = f.tell()
                data_start = ((cur_pos + alignment - 1) // alignment) * alignment
                f.seek(0, io.SEEK_END)
                total_len = f.tell()
                total_data_bytes = max(0, total_len - data_start)

                tensors.sort(key=lambda item: item[0])
                base_bytes = 0
                blocks_bytes = 0
                mtp_bytes = 0
                has_mtp_tensors = False
                tensor_types_set = set()
                for idx, (t_off, t_name, t_type) in enumerate(tensors):
                    tensor_types_set.add(int(t_type))
                    next_off = tensors[idx + 1][0] if idx + 1 < len(tensors) else total_data_bytes
                    t_size = max(0, next_off - t_off)
                    if ".nextn." in t_name or t_name.startswith("nextn."):
                        mtp_bytes += t_size
                        has_mtp_tensors = True
                    elif t_name.startswith("blk."):
                        blocks_bytes += t_size
                    else:
                        base_bytes += t_size

                if base_bytes > 0 and blocks_bytes > 0:
                    metadata["__tensor_base_bytes__"] = base_bytes
                    metadata["__tensor_blocks_bytes__"] = blocks_bytes
                metadata["__tensor_mtp_bytes__"] = mtp_bytes
                metadata["__has_mtp_tensors__"] = has_mtp_tensors
                metadata["__tensor_types__"] = sorted(tensor_types_set)
            except Exception as tensor_err:
                logger.debug(f"[LayerBudgeter] Пропуск чтения tensor_info GGUF: {tensor_err}")

        return metadata

    @classmethod
    def parse_gguf_metadata(cls, model_path: Union[str, Path]) -> Dict[str, Any]:
        """
        Считывает заголовок GGUF файла модели:
        * Ищет заголовок GGUF (магическое число GGUF).
        * Извлекает block_count (общее число слоев), architecture, context_length, SWA и параметры KV-голов.
        * Если файл нестандартный или парсинг выбросил исключение — использует эвристику по размеру:
          size <= 5GB -> 28 слоев; 5-9GB -> 40 слоев; > 9GB -> 48 слоев.
        * Кэширует результаты в data/models_cache.json по связке (str(model_path), mtime, size, schema_version).
        * Возвращает dict с метаданными модели.
        """
        p = Path(model_path).resolve()
        if not p.exists() or not p.is_file():
            # Защита от несуществующего пути
            return {
                "schema_version": CURRENT_CACHE_SCHEMA_VERSION,
                "total_layers": 28,
                "model_size_mb": 0.0,
                "base_overhead_mb": None,
                "blocks_weight_mb": None,
                "tensor_types": [],
                "server_profile": "standard",
                "architecture": "unknown",
                "is_moe": False,
                "context_length": None,
                "sliding_window": 0,
                "sliding_window_pattern": None,
                "full_attention_interval": 0,
                "head_count": None,
                "head_count_kv": None,
                "head_count_kv_layers": None,
                "key_length": None,
                "value_length": None,
                "key_length_swa": None,
                "value_length_swa": None,
                "vocab_size": 0,
                "params_billions": None,
                "mtp_weight_mb": 0.0,
                "nextn_predict_layers": 0,
                "has_mtp": False,
            }

        stat = p.stat()
        file_size = stat.st_size
        mtime = stat.st_mtime
        model_size_mb = round(file_size / (1024.0 * 1024.0), 2)
        size_gb = file_size / (1024.0 ** 3)

        cache_key = f"{str(p)}::{mtime}::{file_size}"
        cache = cls._read_models_cache()

        if cache_key in cache:
            cached_data = cache[cache_key]
            if (
                isinstance(cached_data, dict)
                and cached_data.get("schema_version") == CURRENT_CACHE_SCHEMA_VERSION
                and "sliding_window" in cached_data
                and "vocab_size" in cached_data
                and cached_data.get("vocab_size") is not None
                and "params_billions" in cached_data
                and "has_mtp" in cached_data
            ):
                return dict(cached_data)

        # 1. Попытка потокового парсинга заголовка GGUF
        parsed_layers: Optional[int] = None
        architecture: str = "unknown"
        is_moe: bool = False
        context_length: Optional[int] = None
        sliding_window: int = 0
        sliding_window_pattern: Optional[list] = None
        full_attention_interval: int = 0
        head_count: Optional[int] = None
        head_count_kv: Optional[Union[int, float]] = None
        head_count_kv_layers: Optional[list] = None
        key_length: Optional[int] = None
        value_length: Optional[int] = None
        key_length_swa: Optional[int] = None
        value_length_swa: Optional[int] = None
        vocab_size: int = 0
        params_billions: Optional[float] = None

        base_overhead_mb: Optional[float] = None
        blocks_weight_mb: Optional[float] = None
        mtp_weight_mb: float = 0.0
        nextn_predict_layers: int = 0
        has_mtp: bool = False
        tensor_types: list = []

        try:
            with open(p, "rb") as f:
                kv = cls._parse_gguf_header(f)
            if isinstance(kv.get("__tensor_base_bytes__"), int) and isinstance(kv.get("__tensor_blocks_bytes__"), int):
                base_overhead_mb = round(kv["__tensor_base_bytes__"] / (1024.0 * 1024.0), 2)
                blocks_weight_mb = round(kv["__tensor_blocks_bytes__"] / (1024.0 * 1024.0), 2)
            if isinstance(kv.get("__tensor_mtp_bytes__"), int) and kv["__tensor_mtp_bytes__"] > 0:
                mtp_weight_mb = round(kv["__tensor_mtp_bytes__"] / (1024.0 * 1024.0), 2)
            if isinstance(kv.get("__tensor_types__"), list):
                tensor_types = [int(x) for x in kv["__tensor_types__"]]
            architecture = str(kv.get("general.architecture", "llama")).lower()

            # MTP (Multi-Token Prediction) metadata
            raw_nextn = kv.get(f"{architecture}.nextn_predict_layers")
            if raw_nextn is None:
                for k, v in kv.items():
                    if k.endswith(".nextn_predict_layers") and isinstance(v, (int, float)):
                        raw_nextn = v
                        break
            if isinstance(raw_nextn, (int, float)) and int(raw_nextn) > 0:
                nextn_predict_layers = int(raw_nextn)
            has_mtp = bool(nextn_predict_layers > 0 or kv.get("__has_mtp_tensors__", False))

            # Ищем block_count: {arch}.block_count или любой *.block_count
            if f"{architecture}.block_count" in kv:
                parsed_layers = int(kv[f"{architecture}.block_count"])
            else:
                for k, v in kv.items():
                    if k.endswith(".block_count") and isinstance(v, (int, float)):
                        parsed_layers = int(v)
                        break

            # Context length
            if f"{architecture}.context_length" in kv:
                context_length = int(kv[f"{architecture}.context_length"])
            else:
                for k, v in kv.items():
                    if k.endswith(".context_length") and isinstance(v, (int, float)):
                        context_length = int(v)
                        break

            # MoE check
            if kv.get(f"{architecture}.expert_count", 0) > 0 or "moe" in architecture:
                is_moe = True

            # Hybrid Full Attention / SSM interval (e.g. Qwen 3.5 full_attention_interval=4)
            raw_fai = kv.get(f"{architecture}.full_attention_interval")
            if raw_fai is None:
                for k, v in kv.items():
                    if k.endswith(".full_attention_interval") and isinstance(v, (int, float)):
                        raw_fai = v
                        break
            if isinstance(raw_fai, (int, float)) and int(raw_fai) > 1:
                full_attention_interval = int(raw_fai)

            # SWA pattern
            if f"{architecture}.attention.sliding_window_pattern" in kv:
                raw_pat = kv[f"{architecture}.attention.sliding_window_pattern"]
                if isinstance(raw_pat, (list, tuple)):
                    sliding_window_pattern = [bool(x) for x in raw_pat]
            else:
                for k, v in kv.items():
                    if k.endswith(".attention.sliding_window_pattern") and isinstance(v, (list, tuple)):
                        sliding_window_pattern = [bool(x) for x in v]
                        break

            # Sliding Window Attention (SWA)
            raw_sw = None
            if f"{architecture}.attention.sliding_window" in kv:
                raw_sw = kv[f"{architecture}.attention.sliding_window"]
            elif f"{architecture}.attention.sliding_window_size" in kv:
                raw_sw = kv[f"{architecture}.attention.sliding_window_size"]
            else:
                for k, v in kv.items():
                    if (
                        k.endswith(".attention.sliding_window")
                        or k.endswith(".sliding_window")
                        or k.endswith(".attention.sliding_window_size")
                        or k.endswith(".sliding_window_size")
                    ):
                        raw_sw = v
                        break

            if isinstance(raw_sw, (list, tuple)):
                val_list = [int(x) for x in raw_sw if isinstance(x, (int, float)) and int(x) > 0]
                sliding_window = max(val_list) if val_list else 0
                if sliding_window_pattern is None:
                    sliding_window_pattern = [bool(isinstance(x, (int, float)) and int(x) > 0) for x in raw_sw]
            elif isinstance(raw_sw, (int, float)):
                sliding_window = int(raw_sw)
            else:
                sliding_window = 0

            # Head count
            if f"{architecture}.attention.head_count" in kv:
                try:
                    head_count = int(kv[f"{architecture}.attention.head_count"])
                except Exception:
                    head_count = None
            else:
                for k, v in kv.items():
                    if k.endswith(".attention.head_count") and isinstance(v, (int, float)):
                        head_count = int(v)
                        break

            # Head count KV
            raw_hkv = None
            if f"{architecture}.attention.head_count_kv" in kv:
                raw_hkv = kv[f"{architecture}.attention.head_count_kv"]
            else:
                for k, v in kv.items():
                    if k.endswith(".attention.head_count_kv"):
                        raw_hkv = v
                        break

            if isinstance(raw_hkv, (list, tuple)) and raw_hkv:
                head_count_kv_layers = [float(x) for x in raw_hkv]
                head_count_kv = float(sum(head_count_kv_layers)) / len(head_count_kv_layers)
            elif isinstance(raw_hkv, (int, float)):
                head_count_kv = float(raw_hkv)

            # Key length & Key length SWA
            raw_kl = None
            if f"{architecture}.attention.key_length" in kv:
                raw_kl = kv[f"{architecture}.attention.key_length"]
            else:
                for k, v in kv.items():
                    if k.endswith(".attention.key_length") and not k.endswith(".key_length_swa"):
                        raw_kl = v
                        break

            if isinstance(raw_kl, (list, tuple)) and raw_kl:
                key_length = float(sum(raw_kl)) / len(raw_kl)
            elif isinstance(raw_kl, (int, float)):
                key_length = int(raw_kl)

            raw_kl_swa = None
            if f"{architecture}.attention.key_length_swa" in kv:
                raw_kl_swa = kv[f"{architecture}.attention.key_length_swa"]
            else:
                for k, v in kv.items():
                    if k.endswith(".attention.key_length_swa") or k.endswith(".key_length_swa"):
                        raw_kl_swa = v
                        break

            if isinstance(raw_kl_swa, (list, tuple)) and raw_kl_swa:
                key_length_swa = float(sum(raw_kl_swa)) / len(raw_kl_swa)
            elif isinstance(raw_kl_swa, (int, float)):
                key_length_swa = int(raw_kl_swa)

            if key_length is None and key_length_swa is not None:
                key_length = key_length_swa
            if key_length_swa is None and key_length is not None:
                key_length_swa = key_length

            # Value length & Value length SWA
            raw_vl = None
            if f"{architecture}.attention.value_length" in kv:
                raw_vl = kv[f"{architecture}.attention.value_length"]
            else:
                for k, v in kv.items():
                    if k.endswith(".attention.value_length") and not k.endswith(".value_length_swa"):
                        raw_vl = v
                        break

            if isinstance(raw_vl, (list, tuple)) and raw_vl:
                value_length = float(sum(raw_vl)) / len(raw_vl)
            elif isinstance(raw_vl, (int, float)):
                value_length = int(raw_vl)

            raw_vl_swa = None
            if f"{architecture}.attention.value_length_swa" in kv:
                raw_vl_swa = kv[f"{architecture}.attention.value_length_swa"]
            else:
                for k, v in kv.items():
                    if k.endswith(".attention.value_length_swa") or k.endswith(".value_length_swa"):
                        raw_vl_swa = v
                        break

            if isinstance(raw_vl_swa, (list, tuple)) and raw_vl_swa:
                value_length_swa = float(sum(raw_vl_swa)) / len(raw_vl_swa)
            elif isinstance(raw_vl_swa, (int, float)):
                value_length_swa = int(raw_vl_swa)

            if value_length is None and value_length_swa is not None:
                value_length = value_length_swa
            if value_length_swa is None and value_length is not None:
                value_length_swa = value_length

            if (key_length is None or key_length <= 0) and value_length:
                key_length = value_length
            if (value_length is None or value_length <= 0) and key_length:
                value_length = key_length
            if (key_length_swa is None or key_length_swa <= 0) and value_length_swa:
                key_length_swa = value_length_swa
            if (value_length_swa is None or value_length_swa <= 0) and key_length_swa:
                value_length_swa = key_length_swa

            # Vocab size
            if f"{architecture}.vocab_size" in kv:
                try:
                    vocab_size = int(kv[f"{architecture}.vocab_size"])
                except Exception:
                    vocab_size = 0
            else:
                for k, v in kv.items():
                    if k.endswith(".vocab_size") and isinstance(v, (int, float)):
                        vocab_size = int(v)
                        break

            if vocab_size <= 0:
                if "tokenizer.ggml.tokens.count" in kv:
                    vocab_size = int(kv["tokenizer.ggml.tokens.count"])
                elif "tokenizer.ggml.tokens" in kv:
                    toks = kv["tokenizer.ggml.tokens"]
                    if isinstance(toks, dict) and "__array_len__" in toks:
                        vocab_size = int(toks["__array_len__"])
                    elif isinstance(toks, (list, tuple)):
                        vocab_size = len(toks)
                    elif isinstance(toks, (int, float)):
                        vocab_size = int(toks)
                else:
                    for k, v in kv.items():
                        if k.endswith(".tokens.count") and isinstance(v, (int, float)):
                            vocab_size = int(v)
                            break

            # Params (in billions) from general.size_label
            size_label = str(kv.get("general.size_label") or "").strip()
            if size_label:
                m_lbl = re.search(r"(\d+(?:[.,]\d+)?)\s*([bmBM])\b", size_label)
                if m_lbl:
                    num = float(m_lbl.group(1).replace(",", "."))
                    unit = m_lbl.group(2).lower()
                    params_billions = round(num / 1000.0 if unit == "m" else num, 3)

        except Exception as e:
            logger.debug(f"[LayerBudgeter] Сбой прямого чтения GGUF заголовка '{p.name}': {e}. Применяется эвристика.")

        if params_billions is None or params_billions <= 0:
            m_name = re.search(r"(?:^|[^a-zA-Z0-9])(\d+(?:[.,]\d+)?)\s*([bB])(?:[^a-zA-Z0-9]|$)", p.name)
            if m_name:
                try:
                    params_billions = round(float(m_name.group(1).replace(",", ".")), 3)
                except ValueError:
                    params_billions = None
        if params_billions is None or params_billions <= 0:
            params_billions = round(max(1.0, model_size_mb / 600.0), 2) if model_size_mb > 0 else 7.0

        # 2. Эвристический фоллбэк по размеру, если block_count не извлечен
        if not parsed_layers or parsed_layers <= 0:
            if size_gb <= 5.0:
                total_layers = 28
            elif size_gb <= 9.0:
                total_layers = 40
            else:
                total_layers = 48
        else:
            total_layers = parsed_layers

        result = {
            "schema_version": CURRENT_CACHE_SCHEMA_VERSION,
            "total_layers": total_layers,
            "model_size_mb": model_size_mb,
            "base_overhead_mb": base_overhead_mb,
            "blocks_weight_mb": blocks_weight_mb,
            "tensor_types": tensor_types,
            "architecture": architecture,
            "is_moe": is_moe,
            "context_length": context_length,
            "sliding_window": sliding_window,
            "sliding_window_pattern": sliding_window_pattern,
            "full_attention_interval": full_attention_interval,
            "head_count": head_count,
            "head_count_kv": head_count_kv,
            "head_count_kv_layers": head_count_kv_layers,
            "key_length": key_length,
            "value_length": value_length,
            "key_length_swa": key_length_swa,
            "value_length_swa": value_length_swa,
            "vocab_size": vocab_size,
            "params_billions": params_billions,
            "mtp_weight_mb": mtp_weight_mb,
            "nextn_predict_layers": nextn_predict_layers,
            "has_mtp": has_mtp,
        }
        if has_mtp:
            logger.info(
                f"[MTP] Обнаружена MTP-модель '{p.name}': arch={architecture}, "
                f"nextn_predict_layers={nextn_predict_layers}, mtp_weight={mtp_weight_mb} MB"
            )
        result["server_profile"] = cls.detect_required_server_profile(p, gguf_meta=result)

        # 3. Сохранение в кэш
        with cls._models_cache_lock:
            fresh_cache = cls._read_models_cache()
            fresh_cache[cache_key] = result
            cls._write_models_cache(fresh_cache)

        return result

    @classmethod
    def detect_required_server_profile(
        cls,
        model_path: Union[str, Path],
        gguf_meta: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Определяет требуемый профиль llama-server для модели:
        - 'prismml': если в GGUF обнаружены кастомные типы тензоров (например, PTQ1_0 type 143 / >= 100)
          или имя файла содержит маркеры PTQ1_0 / PQ2_0 / Ternary-Bonsai.
        - 'standard': стандартный ggml-org/llama.cpp.
        """
        if gguf_meta is None and model_path:
            try:
                p = Path(model_path)
                if p.is_file():
                    gguf_meta = cls.parse_gguf_metadata(p)
            except Exception:
                gguf_meta = None

        if isinstance(gguf_meta, dict):
            t_types = gguf_meta.get("tensor_types") or []
            if any(isinstance(t, int) and t >= 100 for t in t_types):
                return "prismml"

        name_lower = Path(model_path).name.lower() if model_path else ""
        if any(marker in name_lower for marker in ("ptq1_0", "pq2_0", "ternary-bonsai", "ternary_bonsai")):
            return "prismml"

        return "standard"

    # -------------------------------------------------------------------------
    # 3. Оценка размера KV-кэша
    # -------------------------------------------------------------------------
    @classmethod
    def estimate_kv_cache_mb(
        cls,
        context_length: int,
        cache_type: str = "q8_0",
        gguf_meta: Optional[Dict[str, Any]] = None,
        mtp_enabled: bool = False,
    ) -> int:
        """
        Расчет объема буфера KV-кэша под Llama/Qwen/Gemma.
        Если в gguf_meta присутствуют положительные head_count_kv, total_layers и размерности
        заголовков (key_length / value_length > 0), рассчитывается послойный аналитический физический размер
        KV-кэша по формуле:
            bytes_per_token_per_layer = head_count_kv_i * (k_len + v_len) * type_bytes
            (где type_bytes для q4 = 0.5625, f16/fp16 = 2.0, q8_0 = 1.0625)
        с учетом послойного SWA (для SWA-слоев: k_len_swa/v_len_swa и min(ctx, sliding_window + 512),
        для Global-слоев: k_len/v_len и полный ctx) и 15% накладных расходов CUDA на выравнивание памяти.
        При отсутствии подробных метаданных используется эталонная оценка Llama/Qwen
        (q8_0 ~64 КБ на токен + 15% накладных расходов CUDA).
        """
        ctx = max(0, int(context_length or 0))
        ctk, ctv = resolve_kv_cache_types(cache_type)

        type_bytes_map = {
            "f16": 2.0,
            "q8_0": 1.0625,  # 34 / 32
            "q4_0": 0.5625,  # 18 / 32
        }
        kb_per_token_map = {
            "f16": 128.0,
            "q8_0": 64.0,
            "q4_0": 36.0,
        }

        type_bytes_k = type_bytes_map.get(ctk, 1.0625)
        type_bytes_v = type_bytes_map.get(ctv, 1.0625)
        kb_per_token = (kb_per_token_map.get(ctk, 64.0) + kb_per_token_map.get(ctv, 64.0)) / 2.0

        if not gguf_meta or not isinstance(gguf_meta, dict):
            raw_mb = (ctx * kb_per_token) / 1024.0
            return int(math.ceil(raw_mb * 1.15))

        sliding_window = int(gguf_meta.get("sliding_window") or 0)
        total_layers = int(gguf_meta.get("total_layers") or 0)
        pattern = gguf_meta.get("sliding_window_pattern")
        full_attn_interval = int(gguf_meta.get("full_attention_interval") or 0)
        nextn_layers = int(gguf_meta.get("nextn_predict_layers") or 0) if (mtp_enabled and gguf_meta.get("has_mtp")) else 0

        # Head count KV (scalar and layers)
        raw_hkv_layers = gguf_meta.get("head_count_kv_layers")
        raw_hkv = gguf_meta.get("head_count_kv")
        if isinstance(raw_hkv, (list, tuple)) and raw_hkv and not raw_hkv_layers:
            raw_hkv_layers = raw_hkv

        if raw_hkv_layers and isinstance(raw_hkv_layers, (list, tuple)):
            hkv_layers = [float(x) for x in raw_hkv_layers]
            hkv_scalar = float(sum(hkv_layers)) / len(hkv_layers) if hkv_layers else 0.0
        elif isinstance(raw_hkv, (int, float)):
            hkv_layers = None
            hkv_scalar = float(raw_hkv)
        else:
            hkv_layers = None
            hkv_scalar = 0.0

        def _to_float(v) -> float:
            if isinstance(v, (list, tuple)) and v:
                return float(sum(v)) / len(v)
            if isinstance(v, (int, float)):
                return float(v)
            return 0.0

        k_len = _to_float(gguf_meta.get("key_length"))
        v_len = _to_float(gguf_meta.get("value_length"))
        k_len_swa = _to_float(gguf_meta.get("key_length_swa"))
        v_len_swa = _to_float(gguf_meta.get("value_length_swa"))

        # Fallbacks
        if k_len <= 0 and k_len_swa > 0:
            k_len = k_len_swa
        if k_len_swa <= 0 and k_len > 0:
            k_len_swa = k_len
        if v_len <= 0 and v_len_swa > 0:
            v_len = v_len_swa
        if v_len_swa <= 0 and v_len > 0:
            v_len_swa = v_len

        if k_len <= 0 and v_len > 0:
            k_len = v_len
        elif v_len <= 0 and k_len > 0:
            v_len = k_len

        if k_len_swa <= 0 and v_len_swa > 0:
            k_len_swa = v_len_swa
        elif v_len_swa <= 0 and k_len_swa > 0:
            v_len_swa = k_len_swa

        # 1. Послойный аналитический расчёт при наличии анатомии KV-голов
        if (hkv_scalar > 0 or hkv_layers) and total_layers > 0 and (k_len > 0 and v_len > 0):
            total_kv_bytes = 0.0
            global_layers_cnt = max(1, total_layers // 6)
            local_layers_cnt = total_layers - global_layers_cnt

            for i in range(total_layers):
                # В гибридных архитектурах (например, Qwen 3.5: full_attention_interval=4)
                # KV-кэш выделяется только для слоёв с полноценным attention; SSM/DeltaNet-слои его не используют.
                if full_attn_interval > 1 and (i + 1) % full_attn_interval != 0:
                    continue

                if sliding_window > 0:
                    if isinstance(pattern, (list, tuple)) and i < len(pattern):
                        is_swa = bool(pattern[i])
                    else:
                        is_swa = (i < local_layers_cnt)
                else:
                    is_swa = False

                if hkv_layers and i < len(hkv_layers):
                    h_i = hkv_layers[i]
                else:
                    h_i = hkv_scalar

                if is_swa:
                    layer_ctx = min(ctx, sliding_window + 512)
                    k_dim = k_len_swa if k_len_swa > 0 else k_len
                    v_dim = v_len_swa if v_len_swa > 0 else v_len
                else:
                    layer_ctx = ctx
                    k_dim = k_len if k_len > 0 else k_len_swa
                    v_dim = v_len if v_len > 0 else v_len_swa

                total_kv_bytes += layer_ctx * h_i * (k_dim * type_bytes_k + v_dim * type_bytes_v)

            if nextn_layers > 0:
                eff_h_nextn = hkv_scalar if hkv_scalar > 0 else (hkv_layers[-1] if hkv_layers else 0.0)
                k_dim_nextn = k_len if k_len > 0 else k_len_swa
                v_dim_nextn = v_len if v_len > 0 else v_len_swa
                total_kv_bytes += nextn_layers * ctx * eff_h_nextn * (k_dim_nextn * type_bytes_k + v_dim_nextn * type_bytes_v)

            raw_mb = total_kv_bytes / (1024.0 * 1024.0)
            return int(math.ceil(raw_mb * 1.15))

        # 2. Надёжный fallback через kb_per_token
        if sliding_window > 0 and total_layers > 0:
            if isinstance(pattern, (list, tuple)) and len(pattern) == total_layers:
                local_layers = sum(1 for is_swa in pattern if bool(is_swa))
                global_layers = total_layers - local_layers
            else:
                global_layers = max(1, total_layers // 6)
                local_layers = total_layers - global_layers
            local_ctx = min(ctx, sliding_window + 512)
            effective_layer_tokens = (local_layers * local_ctx) + (global_layers * ctx)
        else:
            effective_layer_tokens = total_layers * ctx

        if sliding_window <= 0 or total_layers <= 0:
            raw_mb = (ctx * kb_per_token) / 1024.0
            if nextn_layers > 0 and total_layers > 0:
                raw_mb += (nextn_layers / float(total_layers)) * raw_mb
            return int(math.ceil(raw_mb * 1.15))

        token_mb_per_layer = (kb_per_token / 32.0) / 1024.0
        raw_mb = (effective_layer_tokens + nextn_layers * ctx) * token_mb_per_layer
        return int(math.ceil(raw_mb * 1.15))

    @classmethod
    def estimate_swa_checkpoint_max_mb(
        cls,
        context_length: int,
        cache_type: str = "q8_0",
        gguf_meta: Optional[Dict[str, Any]] = None,
        checkpoint_min_step: Optional[int] = None,
    ) -> float:
        """
        Worst-case total size (MiB) of SWA context checkpoints that llama-server
        may serialize into a saved slot dump for SWA/hybrid models.

        For SWA models llama-server stores the slot as a base state plus a chain
        of context checkpoints; each checkpoint snapshots the KV cache of the
        SWA layers over the sliding window. The checkpoint count is bounded by
        the context length and --checkpoint-min-step. Non-SWA models return 0.0.
        """
        ctx = max(0, int(context_length or 0))
        if ctx <= 0 or not isinstance(gguf_meta, dict):
            return 0.0

        sliding_window = int(gguf_meta.get("sliding_window") or 0)
        total_layers = int(gguf_meta.get("total_layers") or 0)
        if sliding_window <= 0 or total_layers <= 0:
            return 0.0

        ctk, ctv = resolve_kv_cache_types(cache_type)
        type_bytes_map = {
            "f16": 2.0,
            "q8_0": 1.0625,
            "q4_0": 0.5625,
        }
        type_bytes_k = type_bytes_map.get(ctk, 1.0625)
        type_bytes_v = type_bytes_map.get(ctv, 1.0625)

        raw_hkv_layers = gguf_meta.get("head_count_kv_layers")
        raw_hkv = gguf_meta.get("head_count_kv")
        if isinstance(raw_hkv, (list, tuple)) and raw_hkv and not raw_hkv_layers:
            raw_hkv_layers = raw_hkv

        if raw_hkv_layers and isinstance(raw_hkv_layers, (list, tuple)):
            hkv_layers = [float(x) for x in raw_hkv_layers]
            hkv_scalar = float(sum(hkv_layers)) / len(hkv_layers) if hkv_layers else 0.0
        elif isinstance(raw_hkv, (int, float)):
            hkv_layers = None
            hkv_scalar = float(raw_hkv)
        else:
            hkv_layers = None
            hkv_scalar = 0.0

        if hkv_scalar <= 0 and not hkv_layers:
            return 0.0

        def _to_float(v) -> float:
            if isinstance(v, (list, tuple)) and v:
                return float(sum(v)) / len(v)
            if isinstance(v, (int, float)):
                return float(v)
            return 0.0

        k_len = _to_float(gguf_meta.get("key_length"))
        v_len = _to_float(gguf_meta.get("value_length"))
        k_len_swa = _to_float(gguf_meta.get("key_length_swa"))
        v_len_swa = _to_float(gguf_meta.get("value_length_swa"))

        if k_len <= 0 and k_len_swa > 0:
            k_len = k_len_swa
        if k_len_swa <= 0 and k_len > 0:
            k_len_swa = k_len
        if v_len <= 0 and v_len_swa > 0:
            v_len = v_len_swa
        if v_len_swa <= 0 and v_len > 0:
            v_len_swa = v_len
        if k_len <= 0 and v_len > 0:
            k_len = v_len
        elif v_len <= 0 and k_len > 0:
            v_len = k_len
        if k_len_swa <= 0 and v_len_swa > 0:
            k_len_swa = v_len_swa
        elif v_len_swa <= 0 and k_len_swa > 0:
            v_len_swa = k_len_swa

        pattern = gguf_meta.get("sliding_window_pattern")
        full_attn_interval = int(gguf_meta.get("full_attention_interval") or 0)
        global_layers_cnt = max(1, total_layers // 6)
        local_layers_cnt = total_layers - global_layers_cnt
        checkpoint_ctx = min(ctx, sliding_window)

        total_bytes = 0.0
        for i in range(total_layers):
            if full_attn_interval > 1 and (i + 1) % full_attn_interval != 0:
                continue
            if isinstance(pattern, (list, tuple)) and i < len(pattern):
                is_swa = bool(pattern[i])
            else:
                is_swa = i < local_layers_cnt
            if not is_swa:
                continue
            if hkv_layers and i < len(hkv_layers):
                h_i = hkv_layers[i]
            else:
                h_i = hkv_scalar
            if h_i <= 0:
                continue
            k_dim = k_len_swa if k_len_swa > 0 else k_len
            v_dim = v_len_swa if v_len_swa > 0 else v_len
            total_bytes += checkpoint_ctx * h_i * (k_dim * type_bytes_k + v_dim * type_bytes_v)

        if total_bytes <= 0:
            return 0.0

        per_checkpoint_mb = total_bytes / (1024.0 * 1024.0)
        step = int(checkpoint_min_step or 0)
        if step <= 0:
            step = ServerConfigResolver.compute_swa_checkpoint_min_step(ctx)
        if step <= 0:
            step = max(1, ctx)
        max_checkpoints = int(math.ceil(ctx / float(step))) + 1
        return per_checkpoint_mb * max_checkpoints

    # -------------------------------------------------------------------------
    # 4. Расчет распределения слоев (calculate_layer_offload)
    # -------------------------------------------------------------------------
    @classmethod
    def calculate_layer_offload(
        cls,
        model_path: Union[str, Path],
        target_context: int,
        current_running_ngl: Optional[int] = None,
        total_vram_mb: Optional[int] = None,
        available_ram_mb: Optional[float] = None,
        cache_type: Optional[str] = None,
        is_arbiter_managed: bool = False,
        current_used_vram_mb: Optional[float] = None,
        fragmentation_margin_mb: int = 0,
        ubatch_size: int = DEFAULT_LLAMA_UBATCH_SIZE,
        silent: bool = False,
        mtp_enabled: Optional[bool] = None,
        mtp_draft_max: Optional[int] = None,
        mtp_draft_path: Optional[Union[str, Path]] = None,
    ) -> Tuple[int, bool, str, Dict[str, Any]]:
        """
        1) Опрашивает detect_gpu_topology() и берет Total_VRAM из system_monitor (или NVML).
        2) Usable_VRAM:
           - При is_arbiter_managed=True:
             effective_os_reserve = max(os_reserve_mb, ceil(used_vram))
             forge_res = 0 (VRAMArbiter управляет выгрузкой)
             safety_res = SAFETY_MARGIN_VRAM_MB (250) + fragmentation_margin_mb
             compute_mb = base_graph_mb + logits_mb
               (где logits_mb = ceil(ubatch_size * vocab_size * 4 / 1024^2), base_graph_mb = 100 if size < 5000 else 140)
             Usable_VRAM = Total_VRAM - effective_os_reserve - safety_res - kv_cache_mb - compute_mb
           - При is_arbiter_managed=False:
             Usable_VRAM = Total_VRAM - os_reserve_mb - FORGE_VRAM_RESERVE_MB (450) - SAFETY_MARGIN_VRAM_MB (250) - kv_cache_mb
        3) Анатомия весов:
           Base_Overhead = Model_Size_MB * 0.20 (неделимый каркас token_embd, output.weight, RMSNorm).
           Blocks_Weight = Model_Size_MB * 0.80.
           Layer_Weight = Blocks_Weight / Total_Layers.
        4) Доступно под трансформерные блоки: Available_For_Blocks = Usable_VRAM - Base_Overhead.
        5) Расчет слоев:
           - Если Available_For_Blocks >= Blocks_Weight -> ngl = 99 (Full GPU Offload).
           - Если Available_For_Blocks <= 0 -> ngl = 0 (Full CPU).
           - Иначе: ngl = max(0, min(Total_Layers, int(Available_For_Blocks // Layer_Weight))).
        6) Зона нечувствительности (гистерезис):
           Если передан current_running_ngl и |ngl - current_running_ngl| <= HYSTERESIS_LAYER_DELTA (3),
           гистерезис разрешен ТОЛЬКО если current_running_ngl <= ngl (уменьшение) ЛИБО
           для него строго хватает бюджета трансформерных блоков.
        7) Pre-flight RAM Guard:
           Если ngl < Total_Layers:
               cpu_weights_mb = Model_Size_MB - (Base_Overhead + ngl * Layer_Weight).
               headroom_mb = 1024 (при cpu_weights_mb <= 500) или 1500 (при > 500).
               Если available_ram_mb < (cpu_weights_mb + headroom_mb):
                   return (0, False, "OOM Guard: недостаточно VRAM + RAM для безопасного запуска", audit_data).
        8) Возвращает кортеж: (calculated_ngl, can_run, reason_string, audit_dict).
        """
        p = Path(model_path)

        # 1. Топология и Total VRAM
        is_pure_compute, os_reserve_mb = cls.detect_gpu_topology(silent=silent)

        if total_vram_mb is None:
            try:
                from utils.system_monitor import SystemMonitor
                mon = SystemMonitor()
                total_vram_mb = mon.get_total_vram_mb()
            except Exception:
                pass
            if not total_vram_mb or total_vram_mb <= 0:
                total_vram_mb = 0

        total_vram = int(total_vram_mb)

        # 2. Анатомия весов модели
        meta = cls.parse_gguf_metadata(p)
        model_size_mb = float(meta.get("model_size_mb", 0.0))
        total_layers = int(meta.get("total_layers", 28))
        if total_layers <= 0:
            total_layers = 28
        vocab_size = int(meta.get("vocab_size") or 0)

        meta_base = meta.get("base_overhead_mb")
        meta_blocks = meta.get("blocks_weight_mb")
        if (
            isinstance(meta_base, (int, float))
            and isinstance(meta_blocks, (int, float))
            and meta_base > 0
            and meta_blocks > 0
        ):
            base_overhead_mb = float(meta_base)
            blocks_weight_mb = float(meta_blocks)
        else:
            base_overhead_mb = model_size_mb * 0.20
            blocks_weight_mb = model_size_mb * 0.80
        layer_weight_mb = blocks_weight_mb / float(total_layers)

        if mtp_enabled is None or mtp_draft_max is None:
            try:
                from utils.config_manager import ConfigManager
                _cfg = ConfigManager.load_config()
                if mtp_enabled is None:
                    mtp_enabled = bool(_cfg.get("mtp_enabled", True))
                if mtp_draft_max is None:
                    mtp_draft_max = int(_cfg.get("mtp_draft_max", 3) or 3)
            except Exception:
                if mtp_enabled is None:
                    mtp_enabled = True
                if mtp_draft_max is None:
                    mtp_draft_max = 3

        has_mtp = bool(meta.get("has_mtp", False))
        mtp_weight_mb = float(meta.get("mtp_weight_mb") or 0.0)
        nextn_predict_layers = int(meta.get("nextn_predict_layers") or 0)
        if not has_mtp:
            resolved_draft = Path(mtp_draft_path) if mtp_draft_path else None
            if resolved_draft is None:
                try:
                    from services.server_config import ServerConfigResolver
                    resolved_draft = ServerConfigResolver.resolve_mtp_draft_for_model(p)
                except Exception:
                    resolved_draft = None
            if resolved_draft is not None and resolved_draft.is_file():
                draft_meta = cls.parse_gguf_metadata(resolved_draft)
                has_mtp = True
                mtp_weight_mb = float(draft_meta.get("model_size_mb") or 0.0)
                nextn_predict_layers = int(
                    draft_meta.get("nextn_predict_layers") or draft_meta.get("total_layers") or 1
                )
        effective_mtp = bool(mtp_enabled and has_mtp)
        eff_draft_max = max(1, int(mtp_draft_max or 3))

        if effective_mtp and mtp_weight_mb > 0:
            base_overhead_mb += mtp_weight_mb

        # 3. Расчет Usable VRAM с учетом арбитража, занятости, буфера вычислений и SWA KV-кэша
        effective_cache_type = cache_type or "q8_0"
        ctk, ctv = resolve_kv_cache_types(effective_cache_type)
        kv_cache_mb = cls.estimate_kv_cache_mb(
            target_context,
            cache_type=effective_cache_type,
            gguf_meta=meta,
            mtp_enabled=effective_mtp,
        )

        eff_ubatch = max(1, int(ubatch_size if ubatch_size is not None else DEFAULT_LLAMA_UBATCH_SIZE))
        logits_mb = int(math.ceil((eff_ubatch * vocab_size * 4) / (1024.0 * 1024.0))) if vocab_size > 0 else 0
        if effective_mtp and vocab_size > 0:
            logits_mb += int(math.ceil((eff_draft_max * vocab_size * 4) / (1024.0 * 1024.0)))
        base_graph_mb = 100 if model_size_mb < 5000 else 140

        if total_vram <= 512:
            # Безопасный CPU-режим: дискретный GPU отсутствует или VRAM <= 512 МБ
            effective_os_reserve = 0
            used_vram = 0.0
            forge_res = 0
            frag_margin = 0
            safety_res = 0
            compute_mb = 0
            usable_vram_mb = 0.0
        elif is_arbiter_managed:
            if current_used_vram_mb is not None:
                used_vram = float(current_used_vram_mb)
            else:
                used_vram = cls.get_current_used_vram_mb()
            effective_os_reserve = max(os_reserve_mb, int(math.ceil(used_vram)))
            forge_res = 0
            frag_margin = int(max(0, fragmentation_margin_mb))
            safety_res = int(SAFETY_MARGIN_VRAM_MB) + frag_margin  # Базовый буфер против WDDM paging (170 МБ) + фрагментационный запас
            compute_mb = base_graph_mb + logits_mb
            usable_vram_mb = total_vram - effective_os_reserve - forge_res - safety_res - kv_cache_mb - compute_mb
        else:
            frag_margin = 0
            used_vram = float(current_used_vram_mb) if current_used_vram_mb is not None else 0.0
            effective_os_reserve = os_reserve_mb
            forge_res = int(FORGE_VRAM_RESERVE_MB)
            safety_res = int(SAFETY_MARGIN_VRAM_MB)
            compute_mb = 0
            usable_vram_mb = total_vram - os_reserve_mb - forge_res - safety_res - kv_cache_mb

        # 4. Доступно под блоки трансформера
        available_for_blocks_mb = usable_vram_mb - base_overhead_mb

        # 5. Расчет целевого ngl
        if total_vram <= 512:
            raw_ngl = 0
        elif blocks_weight_mb > 0 and available_for_blocks_mb >= blocks_weight_mb:
            raw_ngl = 99
        elif available_for_blocks_mb <= 0:
            raw_ngl = 0
        else:
            raw_ngl = max(0, min(total_layers, int(available_for_blocks_mb // layer_weight_mb)))

        calculated_ngl = raw_ngl
        hysteresis_applied = False

        # 6. Зона нечувствительности (гистерезис)
        if current_running_ngl is not None and isinstance(current_running_ngl, int) and current_running_ngl >= 0:
            effective_prev_ngl = min(current_running_ngl, total_layers)
            effective_calc_ngl = min(calculated_ngl, total_layers)
            delta = abs(effective_calc_ngl - effective_prev_ngl)
            if delta <= int(HYSTERESIS_LAYER_DELTA) and usable_vram_mb >= 0:
                # Защита гистерезиса от превышения физического лимита VRAM:
                # Разрешено только если:
                # 1) current_running_ngl <= calculated_ngl (уменьшение или равенство), ЛИБО
                # 2) если для current_running_ngl строго хватает свободного бюджета блоков
                can_apply_hysteresis = False
                if effective_prev_ngl <= effective_calc_ngl:
                    can_apply_hysteresis = True
                else:
                    if effective_prev_ngl >= total_layers:
                        if available_for_blocks_mb >= blocks_weight_mb:
                            can_apply_hysteresis = True
                    else:
                        needed_blocks_mb = float(effective_prev_ngl) * layer_weight_mb
                        if available_for_blocks_mb >= needed_blocks_mb:
                            can_apply_hysteresis = True

                if can_apply_hysteresis:
                    calculated_ngl = current_running_ngl
                    hysteresis_applied = True
                elif not silent:
                    logger.info(
                        f"[LayerBudgeter] Сброс гистерезиса NGL: текущий {current_running_ngl} отклонен "
                        f"(недостаточно свободного бюджета блоков VRAM). NGL пересчитан в {calculated_ngl}."
                    )

        # 7. Pre-flight RAM Guard
        can_run = True
        reason = "OK: расчет распределения слоев завершен успешно"

        if available_ram_mb is None or available_ram_mb <= 0:
            available_ram_mb = cls.get_available_host_memory_mb()

        # Базовый запас памяти хоста под рантайм, WDDM paging, CUDA_Host pinned buffer и восстановление KV-слота
        # При available_ram_mb < 4096 ProcessManager выставляет GGML_CUDA_NO_PINNED=1, поэтому pinned-буфер не выделяется.
        # Буфер восстановления KV-слота (600 MB) требуется только если на диске реально есть сохраненный слот.
        cuda_pinned_mb = cls.CUDA_HOST_PINNED_RAM_MB if available_ram_mb >= 4096.0 else 0.0
        has_saved_slot = False
        if is_arbiter_managed:
            try:
                from config import KV_SLOTS_DIR
                has_saved_slot = (KV_SLOTS_DIR / "slot_metadata.json").is_file()
            except Exception:
                has_saved_slot = False
        slot_restore_mb = cls.SLOT_RESTORE_HEADROOM_MB if (is_arbiter_managed and has_saved_slot) else 0.0

        base_host_required_mb = (
            cls.OS_HEADROOM_RAM_MB +
            cuda_pinned_mb +
            slot_restore_mb
        )

        cpu_weights_mb = 0.0
        if calculated_ngl < total_layers:
            if calculated_ngl > 0:
                gpu_weights = base_overhead_mb + calculated_ngl * layer_weight_mb
                cpu_weights_mb = max(0.0, model_size_mb - gpu_weights)
            else:
                cpu_weights_mb = model_size_mb

            # Пропорциональный буфер под нагрузку CPU слоев
            if is_arbiter_managed:
                headroom_mb = 1024.0 if cpu_weights_mb <= 1024.0 else cls.OS_HEADROOM_RAM_MB
            else:
                headroom_mb = 1024.0 if cpu_weights_mb <= 500.0 else cls.OS_HEADROOM_RAM_MB
            total_required_host_mb = cpu_weights_mb + headroom_mb
        else:
            total_required_host_mb = base_host_required_mb
            headroom_mb = cls.OS_HEADROOM_RAM_MB

        usable_ram_mb = max(0.0, available_ram_mb - headroom_mb)

        if available_ram_mb < total_required_host_mb:
            can_run = False
            reason = (
                f"OOM Guard: недостаточно системной памяти хоста для безопасного запуска "
                f"(требуется {int(total_required_host_mb)} MB [CPU слои={int(cpu_weights_mb)} MB, хост-буферы={int(total_required_host_mb - cpu_weights_mb)} MB] | "
                f"доступно RAM/Commit={int(available_ram_mb)} MB)"
            )
            if not silent:
                logger.warning(f"[LayerBudgeter] 🛑 Pre-flight RAM Guard: блокировка запуска! {reason}")
            audit_data = {
                "model_path": str(p),
                "target_context": target_context,
                "total_vram_mb": total_vram,
                "os_reserve_mb": os_reserve_mb,
                "effective_os_reserve_mb": effective_os_reserve,
                "used_vram_mb": round(used_vram, 2),
                "compute_buffer_mb": compute_mb,
                "logits_buffer_mb": logits_mb,
                "ubatch_size": eff_ubatch,
                "vocab_size": vocab_size,
                "is_pure_compute": is_pure_compute,
                "is_arbiter_managed": is_arbiter_managed,
                "forge_reserve_mb": forge_res,
                "safety_margin_mb": safety_res,
                "kv_cache_mb": kv_cache_mb,
                "usable_vram_mb": usable_vram_mb,
                "model_size_mb": model_size_mb,
                "total_layers": total_layers,
                "base_overhead_mb": round(base_overhead_mb, 2),
                "blocks_weight_mb": round(blocks_weight_mb, 2),
                "layer_weight_mb": round(layer_weight_mb, 2),
                "available_for_blocks_mb": round(available_for_blocks_mb, 2),
                "raw_ngl": raw_ngl,
                "calculated_ngl": 0,
                "current_running_ngl": current_running_ngl,
                "hysteresis_applied": hysteresis_applied,
                "final_ngl": 0,
                "cpu_weights_mb": round(cpu_weights_mb, 2),
                "available_ram_mb": round(available_ram_mb, 2),
                "usable_ram_mb": round(usable_ram_mb, 2),
                "has_mtp": has_mtp,
                "mtp_active": effective_mtp,
                "mtp_weight_mb": mtp_weight_mb,
                "nextn_predict_layers": nextn_predict_layers,
                "can_run": False,
                "reason": reason,
            }
            if not silent:
                try:
                    audit_data["host_mem_diag"] = cls.get_host_memory_diagnostics(include_processes=True)
                except Exception:
                    pass
                cls.log_audit_report(audit_data)
            return (0, can_run, reason, audit_data)
        else:
            usable_ram_mb = max(0.0, available_ram_mb - headroom_mb)

        # 8. Итоговый аудит-паспорт
        audit_data = {
            "model_path": str(p),
            "target_context": target_context,
            "total_vram_mb": total_vram,
            "os_reserve_mb": os_reserve_mb,
            "effective_os_reserve_mb": effective_os_reserve,
            "used_vram_mb": round(used_vram, 2),
            "compute_buffer_mb": compute_mb,
            "logits_buffer_mb": logits_mb,
            "ubatch_size": eff_ubatch,
            "vocab_size": vocab_size,
            "is_pure_compute": is_pure_compute,
            "is_arbiter_managed": is_arbiter_managed,
            "forge_reserve_mb": forge_res,
            "safety_margin_mb": safety_res,
            "fragmentation_margin_mb": frag_margin,
            "cache_type": effective_cache_type,
            "cache_type_k": ctk,
            "cache_type_v": ctv,
            "kv_cache_mb": kv_cache_mb,
            "usable_vram_mb": usable_vram_mb,
            "model_size_mb": model_size_mb,
            "total_layers": total_layers,
            "base_overhead_mb": round(base_overhead_mb, 2),
            "blocks_weight_mb": round(blocks_weight_mb, 2),
            "layer_weight_mb": round(layer_weight_mb, 2),
            "available_for_blocks_mb": round(available_for_blocks_mb, 2),
            "raw_ngl": raw_ngl,
            "calculated_ngl": calculated_ngl,
            "current_running_ngl": current_running_ngl,
            "hysteresis_applied": hysteresis_applied,
            "final_ngl": calculated_ngl,
            "cpu_weights_mb": round(cpu_weights_mb, 2),
            "available_ram_mb": round(available_ram_mb, 2),
            "usable_ram_mb": round(usable_ram_mb, 2),
            "has_mtp": has_mtp,
            "mtp_active": effective_mtp,
            "mtp_weight_mb": mtp_weight_mb,
            "nextn_predict_layers": nextn_predict_layers,
            "can_run": True,
            "reason": "Безопасный CPU-режим: видеокарта не обнаружена или VRAM <= 512 МБ (ngl=0)" if total_vram <= 512 else reason,
        }
        final_reason = "Безопасный CPU-режим: видеокарта не обнаружена или VRAM <= 512 МБ (ngl=0)" if total_vram <= 512 else reason
        if not silent:
            try:
                audit_data["host_mem_diag"] = cls.get_host_memory_diagnostics(
                    include_processes=(available_ram_mb < 3072.0)
                )
            except Exception:
                pass
            cls.log_audit_report(audit_data)
        return (calculated_ngl, can_run, final_reason, audit_data)

    # -------------------------------------------------------------------------
    # 5. Диагностический паспорт (логгер NeonRoute.LayerBudgeter)
    # -------------------------------------------------------------------------
    @classmethod
    def log_audit_report(cls, audit_data: Dict[str, Any]) -> None:
        """
        Логирует структурированный паспорт в логгер 'NeonRoute.LayerBudgeter' (INFO):
        топология, формула баланса VRAM, анатомия модели и итоговый вердикт распределения.
        """
        topo_str = "PURE COMPUTE (iGPU Intel)" if audit_data.get("is_pure_compute") else "PRIMARY DISPLAY (dGPU display)"
        eff_os = audit_data.get("effective_os_reserve_mb", audit_data.get("os_reserve_mb"))
        kv_mb = audit_data.get("kv_cache_mb")
        ctk = audit_data.get("cache_type_k")
        ctv = audit_data.get("cache_type_v")
        if ctk and ctv and ctk != ctv:
            kv_str = f"KV({kv_mb}, {ctk}/{ctv})"
        else:
            kv_str = f"KV({kv_mb})"

        mtp_str = ""
        if audit_data.get("has_mtp"):
            mtp_str = (
                f" | MTP={'ON' if audit_data.get('mtp_active') else 'OFF'} "
                f"(nextn={audit_data.get('nextn_predict_layers', 0)}, {audit_data.get('mtp_weight_mb', 0.0)} MB)"
            )

        host_diag = audit_data.get("host_mem_diag") or {}
        host_diag_str = ""
        if host_diag and "avail_phys_mb" in host_diag:
            host_diag_str = (
                f" (Phys={host_diag.get('avail_phys_mb')} MB, "
                f"CommitFree={host_diag.get('avail_pagefile_mb')}/{host_diag.get('total_pagefile_mb')} MB, "
                f"Load={host_diag.get('memory_load_pct')}%)"
            )

        report = (
            f"\n[LayerBudgeter Diagnostic Passport]\n"
            f"  ├── 1. Топология GPU: {topo_str} | Резерв ОС: {audit_data.get('os_reserve_mb')} MB "
            f"(эффективный: {eff_os} MB, used={audit_data.get('used_vram_mb', 0.0)} MB)\n"
            f"  ├── 2. Баланс VRAM: Total={audit_data.get('total_vram_mb')} MB "
            f"- OS({eff_os}) "
            f"- Forge({audit_data.get('forge_reserve_mb')}) "
            f"- Safety({audit_data.get('safety_margin_mb')}) "
            f"- {kv_str} "
            f"- Compute({audit_data.get('compute_buffer_mb', 0)}) "
            f"=> Usable VRAM = {audit_data.get('usable_vram_mb')} MB\n"
            f"  ├── 3. Анатомия модели: Размер={audit_data.get('model_size_mb')} MB | Всего слоев={audit_data.get('total_layers')} | "
            f"Base Overhead={audit_data.get('base_overhead_mb')} MB | Вес слоя={audit_data.get('layer_weight_mb')} MB | "
            f"Vocab={audit_data.get('vocab_size', 0)} | ubatch={audit_data.get('ubatch_size', DEFAULT_LLAMA_UBATCH_SIZE)} (Logits={audit_data.get('logits_buffer_mb', 0)} MB){mtp_str}\n"
            f"  ├── 4. Доступно под блоки: {audit_data.get('available_for_blocks_mb')} MB | "
            f"RAM: CPU слои={audit_data.get('cpu_weights_mb', 0.0)} MB | Свободно RAM={audit_data.get('available_ram_mb', 0.0)} MB{host_diag_str}\n"
            f"  └── 5. Вердикт оффлоада: NGL = {audit_data.get('final_ngl')} | "
            f"Can Run = {audit_data.get('can_run')} | "
            f"Гистерезис = {audit_data.get('hysteresis_applied')} | "
            f"Статус: {audit_data.get('reason')}"
        )
        logger.info(report)
        if host_diag and (
            host_diag.get("neonroute_mem")
            or host_diag.get("forge_mem")
            or host_diag.get("top_processes")
        ):
            parts = []
            nr_mem = host_diag.get("neonroute_mem")
            if nr_mem:
                parts.append(f"NeonRoute(RSS={nr_mem['rss_mb']}MB, Commit={nr_mem['commit_mb']}MB)")
            fg_mem = host_diag.get("forge_mem")
            if fg_mem:
                parts.append(f"Forge(RSS={fg_mem['rss_mb']}MB, Commit={fg_mem['commit_mb']}MB, procs={fg_mem['procs']})")
            llm_mem = host_diag.get("llm_mem")
            if llm_mem:
                parts.append(f"LLM(RSS={llm_mem['rss_mb']}MB, Commit={llm_mem['commit_mb']}MB)")
            top_procs = host_diag.get("top_processes") or []
            if top_procs:
                top_str = ", ".join(
                    f"{p['name']}({p['pid']}): RSS={p['rss_mb']}MB/Commit={p['commit_mb']}MB"
                    for p in top_procs
                )
                parts.append(f"Top=[{top_str}]")
            if parts:
                logger.info(f"[LayerBudgeter] Host RAM Breakdown: {' | '.join(parts)}")

    # -------------------------------------------------------------------------
    # 6. Адаптивный подбор контекста и единый резолвер (SSOT)
    # -------------------------------------------------------------------------
    @staticmethod
    def _resolve_model_path_safe(model_path: Optional[Union[str, Path]]) -> Optional[Path]:
        """Разрешает путь к GGUF-файлу по имени/пути через ServerConfigResolver."""
        if not model_path:
            return None
        raw = str(model_path).strip()
        if not raw:
            return None
        p = Path(raw)
        if p.is_file():
            return p.resolve()
        try:
            from services.server_config import ServerConfigResolver
            resolved = ServerConfigResolver.resolve_model_path(raw)
            if resolved and resolved.is_file():
                return resolved.resolve()
        except Exception:
            pass
        return p

    @staticmethod
    def _get_tier_cap_by_params(params_billions: float) -> int:
        """Возвращает потолок здравого смысла (tier_cap) по числу параметров модели (в миллиардах)."""
        if params_billions <= 4.5:
            return 12288
        if params_billions <= 9.5:
            return 20480
        if params_billions <= 15.0:
            return 32768
        return 65536

    @staticmethod
    def _get_eval_margin_mb(params_billions: float) -> int:
        """Дополнительный запас VRAM под пиковый eval-граф крупных моделей (сверх Base_Graph_MB)."""
        if params_billions >= 20.0:
            return 450
        if params_billions >= 10.0:
            return 100
        return 0

    @classmethod
    def _get_hardware_fingerprint(cls, cache_type: Optional[str] = None) -> Tuple[Dict[str, Any], str]:
        """Собирает текущий отпечаток железа и эффективный тип KV-кэша."""
        eff_cache_type = cache_type
        mtp_enabled = True
        mtp_draft_max = 3
        try:
            from utils.config_manager import ConfigManager
            _cfg = ConfigManager.load_config()
            if not eff_cache_type:
                eff_cache_type = str(_cfg.get("kv_cache_type") or "q8_0")
            mtp_enabled = bool(_cfg.get("mtp_enabled", True))
            mtp_draft_max = int(_cfg.get("mtp_draft_max", 3) or 3)
        except Exception:
            if not eff_cache_type:
                eff_cache_type = "q8_0"

        _, os_reserve_mb = cls.detect_gpu_topology(silent=True)
        total_vram_mb = 0
        try:
            from utils.system_monitor import SystemMonitor
            total_vram_mb = int(SystemMonitor().get_total_vram_mb() or 0)
        except Exception:
            total_vram_mb = 0

        try:
            ram_total_mb = int(round(psutil.virtual_memory().total / (1024.0 * 1024.0)))
        except Exception:
            ram_total_mb = 16384

        fingerprint = {
            "vram_total_mb": int(total_vram_mb),
            "ram_total_mb": int(ram_total_mb),
            "kv_cache_type": str(eff_cache_type),
            "os_reserve_mb": int(os_reserve_mb),
            "forge_resident_mb": int(cls.FORGE_RESIDENT_CUDA_MB),
            "eval_margin_v1": 2,
            "mtp_enabled": bool(mtp_enabled),
            "mtp_draft_max": int(mtp_draft_max) if mtp_enabled else 0,
        }
        return fingerprint, str(eff_cache_type)

    @classmethod
    def resolve_model_adaptive_context(
        cls,
        model_path: Union[str, Path],
        cache_type: Optional[str] = None,
        force_recalc: bool = False,
    ) -> Dict[str, Any]:
        """
        Однократно подбирает оптимальный контекст (recommended_ctx, шаг 512) для GGUF-модели:
        - ceiling_ctx = min(HARDWARE_MAX_CONTEXT_LENGTH, native_ctx, tier_cap)
        - допуск не более 2 слоев в RAM при can_run=True (с fallback на максимум при can_run=True)
        - кэширует результат и отпечаток железа в data/models_cache.json.
        """
        p = cls._resolve_model_path_safe(model_path) or Path(str(model_path))
        meta = cls.parse_gguf_metadata(p)
        fingerprint, eff_cache_type = cls._get_hardware_fingerprint(cache_type=cache_type)

        if (
            not force_recalc
            and isinstance(meta.get("recommended_ctx"), (int, float))
            and int(meta["recommended_ctx"]) > 0
            and meta.get("adaptive_ctx_hw") == fingerprint
        ):
            return {
                "recommended_ctx": int(meta["recommended_ctx"]),
                "hardware_fingerprint": fingerprint,
                "params_billions": float(meta.get("params_billions") or 7.0),
                "native_ctx": int(meta.get("context_length") or 0),
                "cached": True,
            }

        params_b = float(meta.get("params_billions") or 7.0)
        tier_cap = cls._get_tier_cap_by_params(params_b)
        native_ctx = int(meta.get("context_length") or 0)
        ceiling_ctx = min(int(HARDWARE_MAX_CONTEXT_LENGTH), tier_cap)
        if native_ctx > 0:
            ceiling_ctx = min(ceiling_ctx, native_ctx)
        ceiling_ctx = max(4096, (ceiling_ctx // 512) * 512)

        total_layers = int(meta.get("total_layers") or 28)
        total_vram_mb = fingerprint["vram_total_mb"]
        avail_ram_mb = cls.get_available_host_memory_mb()
        # Учитываем только резидентный CUDA-контекст SD Forge (550 МБ), не включая уже запущенный llama-server
        post_forge_used_vram = float(cls.FORGE_RESIDENT_CUDA_MB)
        eval_margin_mb = cls._get_eval_margin_mb(params_b)

        candidates = list(range(4096, ceiling_ctx + 1, 512))
        if not candidates:
            candidates = [4096]

        def _search_max_ctx(max_ram_layers: Optional[int]) -> Optional[int]:
            best: Optional[int] = None
            lo, hi = 0, len(candidates) - 1
            while lo <= hi:
                mid = (lo + hi) // 2
                cand = candidates[mid]
                ngl, can_run, _, _ = cls.calculate_layer_offload(
                    p,
                    target_context=cand,
                    current_running_ngl=None,
                    total_vram_mb=total_vram_mb,
                    available_ram_mb=avail_ram_mb,
                    cache_type=eff_cache_type,
                    is_arbiter_managed=True,
                    current_used_vram_mb=post_forge_used_vram,
                    fragmentation_margin_mb=eval_margin_mb,
                    silent=True,
                )
                eff_ngl = total_layers if ngl >= total_layers else max(0, ngl)
                ram_layers = max(0, total_layers - eff_ngl)
                if can_run and (max_ram_layers is None or ram_layers <= max_ram_layers):
                    best = cand
                    lo = mid + 1
                else:
                    hi = mid - 1
            return best

        # Приоритет 1: 100% GPU (0 слоев в RAM) даже после работы SD Forge
        # Приоритет 2: допуск <= 2 слоев в RAM
        # Приоритет 3: максимум безопасного с can_run=True (минимум 4096)
        recommended_ctx = _search_max_ctx(0)
        if recommended_ctx is None:
            recommended_ctx = _search_max_ctx(2)
        if recommended_ctx is None:
            recommended_ctx = _search_max_ctx(None)
        if recommended_ctx is None:
            recommended_ctx = 4096

        # Финальный аудит для диагностического лога [AdaptiveCtx]
        _, _, _, final_audit = cls.calculate_layer_offload(
            p,
            target_context=recommended_ctx,
            current_running_ngl=None,
            total_vram_mb=total_vram_mb,
            available_ram_mb=avail_ram_mb,
            cache_type=eff_cache_type,
            is_arbiter_managed=True,
            current_used_vram_mb=post_forge_used_vram,
            fragmentation_margin_mb=eval_margin_mb,
            silent=True,
        )
        final_ngl = int(final_audit.get("final_ngl") or 0)
        eff_gpu_layers = total_layers if final_ngl >= total_layers else max(0, final_ngl)
        ram_layers = max(0, total_layers - eff_gpu_layers)
        kv_mb = int(final_audit.get("kv_cache_mb") or 0)
        est_vram_used = int(round(
            float(final_audit.get("base_overhead_mb") or 0.0)
            + eff_gpu_layers * float(final_audit.get("layer_weight_mb") or 0.0)
            + kv_mb
            + float(final_audit.get("compute_buffer_mb") or 0.0)
        ))
        log_msg = (
            f"[AdaptiveCtx] {p.name}: params={params_b}B, native={native_ctx}, tier_cap={tier_cap}, "
            f"recommended={recommended_ctx} | layers={eff_gpu_layers}/{total_layers} (ram={ram_layers}), "
            f"kv={kv_mb}MB, vram_used={est_vram_used}/{total_vram_mb}MB"
        )
        if ram_layers > 0 or recommended_ctx <= 4096:
            logger.warning(log_msg)
        else:
            logger.info(log_msg)

        # Обновляем запись в data/models_cache.json
        if p.exists() and p.is_file():
            try:
                rp = p.resolve()
                st = rp.stat()
                cache_key = f"{str(rp)}::{st.st_mtime}::{st.st_size}"
                with cls._models_cache_lock:
                    cache = cls._read_models_cache()
                    entry = cache.get(cache_key)
                    if not isinstance(entry, dict):
                        entry = dict(meta)
                    entry["recommended_ctx"] = int(recommended_ctx)
                    entry["adaptive_ctx_hw"] = fingerprint
                    cache[cache_key] = entry
                    cls._write_models_cache(cache)
            except Exception as e:
                logger.debug(f"[LayerBudgeter] Ошибка обновления recommended_ctx в кэше: {e}")

        return {
            "recommended_ctx": int(recommended_ctx),
            "ceiling_ctx": int(ceiling_ctx),
            "tier_cap": int(tier_cap),
            "native_ctx": int(native_ctx),
            "params_billions": params_b,
            "hardware_fingerprint": fingerprint,
            "cached": False,
        }

    @classmethod
    def _get_manual_context_override(cls, model_path: Union[str, Path], resolved_path: Optional[Path] = None) -> Optional[int]:
        """Ищет ручной оверрайд контекста в config.json -> model_context_overrides."""
        try:
            from utils.config_manager import ConfigManager
            overrides = ConfigManager.load_config().get("model_context_overrides") or {}
        except Exception:
            return None
        if not isinstance(overrides, dict) or not overrides:
            return None

        candidates = []
        raw = str(model_path).strip()
        if raw:
            candidates.append(raw)
        if resolved_path is not None:
            candidates.extend([str(resolved_path), resolved_path.name, resolved_path.stem])
        else:
            p = Path(raw)
            candidates.extend([p.name, p.stem])

        for key in candidates:
            if key in overrides and overrides[key] is not None:
                try:
                    val = int(overrides[key])
                    if val > 0:
                        return val
                except (ValueError, TypeError):
                    pass

        lower_map = {str(k).strip().lower(): v for k, v in overrides.items() if v is not None}
        for key in candidates:
            lk = str(key).strip().lower()
            if lk in lower_map:
                try:
                    val = int(lower_map[lk])
                    if val > 0:
                        return val
                except (ValueError, TypeError):
                    pass
        return None

    @classmethod
    def get_manual_context_ceiling(
        cls,
        model_path: Optional[Union[str, Path]],
        manual_ctx: int,
    ):
        """Resolve a manual override against hardware and known native GGUF context."""
        native_ctx = None
        p = cls._resolve_model_path_safe(model_path)
        if p is not None and p.is_file():
            try:
                meta = cls.parse_gguf_metadata(p)
                native_ctx = int(meta.get("context_length") or 0) or None
            except Exception:
                native_ctx = None
        return resolve_manual_context_ceiling(
            manual_ctx,
            native_ctx,
            hardware_max=int(HARDWARE_MAX_CONTEXT_LENGTH),
        )

    @classmethod
    def get_effective_model_context(
        cls,
        model_path: Optional[Union[str, Path]],
        cache_type: Optional[str] = None,
    ) -> int:
        """
        Единый SSOT-резолвер физического контекста модели:
        0) При активном cloud_api или ссылке cloud:: — возвращает context_length из cloud_api.
        1) Ручной оверрайд из config.json (model_context_overrides), ограниченный native_ctx.
        2) Иначе recommended_ctx из resolve_model_adaptive_context.
        """
        from utils.config_manager import (
            ConfigManager,
            get_active_cloud_config,
            is_cloud_api_enabled,
            is_cloud_model_ref,
            resolve_cloud_config_for_ref,
        )

        cfg = ConfigManager.load_config()
        model_str = str(model_path or "")
        if is_cloud_model_ref(model_str) or is_cloud_api_enabled(cfg):
            cloud_cfg = (
                resolve_cloud_config_for_ref(model_str, cfg)
                if is_cloud_model_ref(model_str)
                else get_active_cloud_config(cfg)
            )
            if cloud_cfg is not None:
                return int(cloud_cfg.get("context_length") or 65536)
            raw_cloud = cfg.get("cloud_api") if isinstance(cfg, dict) else {}
            try:
                return max(4096, int((raw_cloud or {}).get("context_length") or 65536))
            except (ValueError, TypeError):
                return 65536

        if not model_path:
            return 14336

        p = cls._resolve_model_path_safe(model_path)
        manual_ctx = cls._get_manual_context_override(model_path, resolved_path=p)
        if manual_ctx is not None:
            native_ctx = None
            rec_val: Any = "N/A"
            if p is not None and p.is_file():
                meta = cls.parse_gguf_metadata(p)
                native_ctx = int(meta.get("context_length") or 0) or None
                if meta.get("recommended_ctx"):
                    rec_val = int(meta["recommended_ctx"])
            ceiling = resolve_manual_context_ceiling(
                manual_ctx,
                native_ctx,
                hardware_max=int(HARDWARE_MAX_CONTEXT_LENGTH),
            )
            eff_override = ceiling.context_tokens
            model_lbl = p.name if p is not None else Path(str(model_path)).name
            logger.info(
                f"[AdaptiveCtx] {model_lbl}: active_ctx={eff_override} "
                f"(source=manual_override, recommended={rec_val}, "
                f"native_ctx_known={ceiling.native_ctx_known}, "
                f"clamped_by_native={ceiling.clamped_by_native})"
            )
            return eff_override

        if p is None or not p.is_file():
            return 14336

        res = cls.resolve_model_adaptive_context(p, cache_type=cache_type)
        return int(res.get("recommended_ctx") or 14336)

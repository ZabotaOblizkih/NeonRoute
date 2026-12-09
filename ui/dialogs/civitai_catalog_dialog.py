"""
Civitai / Civitai Red Catalog Browser & Chunked Downloader for NeonRoute.
Provides responsive grid browsing, tag/architecture filtering (SD 1.5 / SDXL / Pony),
and safe background streaming downloads directly into SD Forge models directory.
"""

import collections
import hashlib
import io
import json
import logging
import shutil
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple
from concurrent.futures import ThreadPoolExecutor, FIRST_COMPLETED, wait as futures_wait

import requests
from PIL import Image

from PyQt6.QtCore import QObject, Qt, QThread, pyqtSignal, QSize, QUrl
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QPainterPath, QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QComboBox, QCheckBox, QListWidget, QListWidgetItem,
    QTextEdit, QFrame, QSplitter, QMessageBox, QProgressBar, QWidget,
    QStackedWidget
)
from qframelesswindow import FramelessDialog
from qfluentwidgets import FluentTitleBar, SmoothScrollDelegate, FluentIcon as FIF

from ui.common.palette_utils import extract_adaptive_palette

from config import DATA_DIR, FORGE_ROOT_DIR
from services.bug_report_service import sanitize_text
from services.civitai_service import clean_civitai_description
from services.llama_downloader import _AdaptiveConcurrencyController, _parse_content_range
from services.model_catalog_service import parse_civitai_meta
from utils.file_utils import atomic_write_json

logger = logging.getLogger("NeonRoute.CivitaiCatalog")

CIVITAI_CACHE_DIR = DATA_DIR / "cache" / "civitai_thumbs"
CIVITAI_CACHE_DIR.mkdir(parents=True, exist_ok=True)
CIVITAI_DOWNLOADS_HISTORY_PATH = DATA_DIR / "civitai_downloads.json"

CIVITAI_API_BASE = "https://civitai.com/api/v1"
_CIVITAI_ORPHANED_WORKERS: List[QThread] = []


def resolve_civitai_target_dir(
    model_type: str = "Checkpoint",
    custom_target_dir: Optional[Path] = None
) -> Path:
    """
    Разрешает целевую директорию для скачивания ресурса с Civitai по его типу:
    - Checkpoint -> models/Stable-diffusion (или custom_target_dir)
    - LORA -> models/Lora
    - VAE -> models/VAE
    - TextualInversion / Embedding -> embeddings (или models/embeddings)
    Динамически считывает актуальные пути из config/лаунчера с раскрытием (.resolve()).
    """
    import config

    # 1. Базовая папка чекпоинтов
    base_ckpt: Optional[Path] = None
    if custom_target_dir is not None:
        try:
            p = Path(custom_target_dir)
            if p.is_absolute() and p != Path("."):
                base_ckpt = p.resolve()
        except Exception:
            pass

    if base_ckpt is None:
        if hasattr(config, "get_forge_models_dir"):
            try:
                base_ckpt = config.get_forge_models_dir().resolve()
            except Exception:
                pass
        if base_ckpt is None:
            curr_root = getattr(config, "FORGE_ROOT_DIR", FORGE_ROOT_DIR)
            base_ckpt = (Path(curr_root).resolve() / "models" / "Stable-diffusion")

    m_type = str(model_type or "").strip().upper()

    # Чекпоинты
    if m_type in ("CHECKPOINT", "CHECKPOINTS", "MODEL", ""):
        return base_ckpt

    # LoRA
    if m_type in ("LORA", "LOCON", "DORA"):
        if hasattr(config, "DEFAULT_FORGE_LORA_DIR") and config.DEFAULT_FORGE_LORA_DIR:
            return Path(config.DEFAULT_FORGE_LORA_DIR).resolve()
        models_root = base_ckpt.parent
        return (models_root / "Lora").resolve()

    # VAE
    if m_type == "VAE":
        models_root = base_ckpt.parent
        return (models_root / "VAE").resolve()

    # Textual Inversion / Embeddings
    if m_type in ("TEXTUALINVERSION", "EMBEDDING", "EMBEDDINGS"):
        from core.forge_locator import resolve_forge_embeddings_directory
        import core.forge_locator as fl
        curr_root = getattr(config, "FORGE_ROOT_DIR", FORGE_ROOT_DIR)
        launcher = getattr(config, "FORGE_LAUNCHER_PATH", None)
        if custom_target_dir is not None and base_ckpt != Path(curr_root):
            models_root = base_ckpt.parent
            for cand in (models_root / "embeddings", models_root.parent / "embeddings", models_root / "TextualInversion"):
                if cand.exists():
                    return cand.resolve()
            return (models_root.parent / "embeddings").resolve() if (models_root.parent / "webui.py").exists() else (models_root / "embeddings").resolve()
        return resolve_forge_embeddings_directory(forge_root=curr_root, launcher_path=launcher)

    # Фоллбек для прочих типов
    return base_ckpt


def _dpapi_protect(raw_bytes: bytes) -> Optional[bytes]:
    import ctypes
    import ctypes.wintypes as wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
    in_blob = DATA_BLOB(len(raw_bytes), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
        return None
    try:
        out_buf = ctypes.create_string_buffer(out_blob.cbData)
        ctypes.memmove(out_buf, out_blob.pbData, out_blob.cbData)
        return out_buf.raw
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(enc_bytes: bytes) -> Optional[bytes]:
    import ctypes
    import ctypes.wintypes as wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(enc_bytes, len(enc_bytes))
    in_blob = DATA_BLOB(len(enc_bytes), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
        return None
    try:
        out_buf = ctypes.create_string_buffer(out_blob.cbData)
        ctypes.memmove(out_buf, out_blob.pbData, out_blob.cbData)
        return out_buf.raw
    finally:
        kernel32.LocalFree(out_blob.pbData)


def encrypt_civitai_token(plain: str) -> str:
    """Шифрует API-ключ Civitai через Windows DPAPI (привязка к текущему пользователю ОС)."""
    import base64

    clean = (plain or "").strip()
    if not clean:
        return ""
    try:
        protected = _dpapi_protect(clean.encode("utf-8"))
        if protected:
            return "dpapi:" + base64.b64encode(protected).decode("ascii")
    except Exception:
        pass
    return clean


def decrypt_civitai_token(stored: str) -> str:
    """Расшифровывает API-ключ Civitai (поддерживает префикс dpapi: и legacy plain)."""
    import base64

    raw = str(stored or "").strip()
    if not raw:
        return ""
    if raw.startswith("dpapi:"):
        try:
            enc_bytes = base64.b64decode(raw[6:].encode("ascii"))
            plain_bytes = _dpapi_unprotect(enc_bytes)
            if plain_bytes is not None:
                return plain_bytes.decode("utf-8").strip()
        except Exception:
            return ""
    return raw


def load_civitai_downloads_history(history_path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    path = history_path or CIVITAI_DOWNLOADS_HISTORY_PATH
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def record_civitai_download_entry(
    card: Dict[str, Any],
    dest_file: Path,
    history_path: Optional[Path] = None,
) -> None:
    path = history_path or CIVITAI_DOWNLOADS_HISTORY_PATH
    history = load_civitai_downloads_history(path)
    key = str(Path(dest_file).resolve())
    history[key] = {
        "id": str(card.get("id", "")),
        "name": str(card.get("name") or dest_file.stem),
        "type": str(card.get("type") or "Checkpoint"),
        "version_name": str(card.get("version_name") or ""),
        "base_model": str(card.get("base_model") or ""),
        "size_mb": float(card.get("size_mb") or 0.0),
        "filename": dest_file.name,
        "dest_path": key,
        "download_url": str(card.get("download_url") or ""),
        "sha256": card.get("sha256"),
        "trained_words": card.get("trained_words") or [],
        "meta": card.get("meta") or {},
        "description": str(card.get("description") or ""),
        "updated_at": time.time(),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, history)
    except Exception as e:
        logger.debug("[CivitaiCatalog] Не удалось записать историю загрузок: %s", e)


def collect_recent_civitai_downloads(
    custom_target_dir: Optional[Path] = None,
    active_dest: Optional[Path] = None,
    history_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """
    Собирает список последних загрузок с реальной проверкой наличия файлов в папках Forge:
    - status='downloading': активно скачивается сейчас
    - status='incomplete': найден *.part файл (пауза / обрыв)
    - status='downloaded': файл реально присутствует в папке Forge
    """
    history = load_civitai_downloads_history(history_path)
    active_resolved = str(Path(active_dest).resolve()) if active_dest else None
    seen_paths: set[str] = set()
    entries: List[Dict[str, Any]] = []

    def _add_entry(dest_file: Path, m_type: str, hist_meta: Optional[Dict[str, Any]] = None) -> None:
        key = str(dest_file.resolve())
        if key in seen_paths:
            return
        part_file = dest_file.with_name(f"{dest_file.name}.part")
        is_active = active_resolved is not None and key == active_resolved

        if is_active:
            status = "downloading"
            disk_bytes = part_file.stat().st_size if part_file.is_file() else (dest_file.stat().st_size if dest_file.is_file() else 0)
            mtime = part_file.stat().st_mtime if part_file.is_file() else time.time()
        elif part_file.is_file():
            status = "incomplete"
            disk_bytes = part_file.stat().st_size
            mtime = part_file.stat().st_mtime
        elif dest_file.is_file():
            status = "downloaded"
            disk_bytes = dest_file.stat().st_size
            mtime = dest_file.stat().st_mtime
        else:
            return

        seen_paths.add(key)
        meta = dict(hist_meta or {})
        disk_mb = disk_bytes / (1024 * 1024)
        total_mb = float(meta.get("size_mb") or 0.0)
        if status == "downloaded" and total_mb <= 0:
            total_mb = disk_mb

        entries.append({
            "id": str(meta.get("id", "")),
            "name": str(meta.get("name") or dest_file.stem),
            "type": str(meta.get("type") or m_type),
            "version_name": str(meta.get("version_name") or ""),
            "base_model": str(meta.get("base_model") or ""),
            "size_mb": total_mb,
            "disk_mb": disk_mb,
            "filename": dest_file.name,
            "dest_path": key,
            "download_url": str(meta.get("download_url") or ""),
            "sha256": meta.get("sha256"),
            "trained_words": meta.get("trained_words") or [],
            "meta": meta.get("meta") or {},
            "description": str(meta.get("description") or ""),
            "status": status,
            "updated_at": max(float(meta.get("updated_at") or 0.0), float(mtime)),
        })

    # 1. Проверяем записи из истории по их реальным путям
    for key, hist_meta in history.items():
        if not isinstance(hist_meta, dict):
            continue
        dp_raw = hist_meta.get("dest_path") or key
        if dp_raw:
            _add_entry(Path(dp_raw), str(hist_meta.get("type") or "Checkpoint"), hist_meta)

    # 2. Дополнительно сканируем папки Forge на наличие *.part и моделей
    for m_type, exts in (
        ("Checkpoint", (".safetensors",)),
        ("LORA", (".safetensors",)),
        ("VAE", (".safetensors",)),
        ("TextualInversion", (".safetensors", ".pt")),
    ):
        try:
            target_dir = resolve_civitai_target_dir(m_type, custom_target_dir=custom_target_dir)
            if not target_dir.is_dir():
                continue
            for item in target_dir.iterdir():
                if not item.is_file():
                    continue
                if item.name.endswith(".part"):
                    base_name = item.name[:-5]
                    cand = target_dir / base_name
                    if cand.suffix.lower() in exts:
                        _add_entry(cand, m_type, history.get(str(cand.resolve())))
                elif item.suffix.lower() in exts:
                    _add_entry(item, m_type, history.get(str(item.resolve())))
        except Exception:
            continue

    prio = {"downloading": 0, "incomplete": 1, "downloaded": 2}
    entries.sort(key=lambda e: (prio.get(e["status"], 9), -e["updated_at"]))
    return entries


def render_civitai_poster(
    image_path: Optional[str] = None,
    name: str = "?",
    width: int = 130,
    height: int = 150,
    radius: int = 8
) -> QPixmap:
    """Генерирует вертикальный постер модели со скругленными углами."""
    pix = QPixmap(width, height)
    pix.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    path = QPainterPath()
    path.addRoundedRect(0.0, 0.0, float(width), float(height), float(radius), float(radius))
    painter.setClipPath(path)

    loaded = False
    if image_path:
        p = Path(image_path)
        if p.exists() and p.is_file():
            src_pix = QPixmap(str(p))
            if not src_pix.isNull():
                scaled = src_pix.scaled(
                    width, height,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation
                )
                x = (scaled.width() - width) // 2
                y = (scaled.height() - height) // 2
                painter.drawPixmap(0, 0, scaled, x, y, width, height)
                loaded = True

    if not loaded:
        painter.fillRect(0, 0, width, height, QColor("#121826"))
        initials = (name[:2] if name else "?").upper().strip()
        painter.setPen(QColor("#00F0FF"))
        font = painter.font()
        font.setPointSize(max(13, int(height * 0.18)))
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(0, 0, width, height, Qt.AlignmentFlag.AlignCenter, initials)

    painter.setClipping(False)
    painter.setPen(QColor("rgba(0, 240, 255, 0.35)"))
    painter.drawRoundedRect(0, 0, width - 1, height - 1, radius, radius)
    painter.end()
    return pix


class CivitaiSearchWorker(QThread):
    results_ready = pyqtSignal(list, int, int, object)  # cards, total_pages, total_items, next_cursor
    error_occurred = pyqtSignal(str)

    def __init__(self, query: str, model_type: Optional[str], base_model: Optional[str], sort: str, nsfw: bool, page: int, cursor: Optional[Any] = None, parent=None):
        super().__init__(parent)
        self.query = query.strip()
        self.model_type = model_type
        self.base_model = base_model
        self.sort = sort
        self.nsfw = nsfw
        self.page = max(1, page)
        self.cursor = cursor
        self._is_aborted = False
        self._session: Optional[requests.Session] = None

    def abort(self):
        self._is_aborted = True
        self.requestInterruption()
        if self._session:
            try:
                self._session.close()
            except Exception:
                pass

    def run(self):
        if self._is_aborted or self.isInterruptionRequested():
            return

        url = f"{CIVITAI_API_BASE}/models"
        params: Dict[str, Any] = {
            "limit": 20,
        }
        if self.sort:
            params["sort"] = self.sort
            if self.sort in ("Most Downloaded", "Highest Rated"):
                params["period"] = "AllTime"

        # Civitai строго запрещает 'page' при наличии 'query':
        if self.query:
            params["query"] = self.query
            if self.cursor is not None:
                params["cursor"] = self.cursor
        else:
            params["page"] = self.page

        if self.model_type:
            params["types"] = self.model_type
        if self.base_model:
            params["baseModels"] = self.base_model

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "application/json"
        }

        if self._is_aborted or self.isInterruptionRequested():
            return

        self._session = requests.Session()
        try:
            resp = self._session.get(url, params=params, headers=headers, timeout=14.0)
            if self._is_aborted or self.isInterruptionRequested():
                return
            if resp.status_code != 200:
                err_detail = ""
                try:
                    err_json = resp.json()
                    err_detail = err_json.get("message") or err_json.get("error") or str(err_json)
                except Exception:
                    err_detail = resp.text[:200]
                raise RuntimeError(f"Civitai вернул HTTP {resp.status_code}: {err_detail}")
            data = resp.json()
        except requests.exceptions.RequestException as e:
            if not (self._is_aborted or self.isInterruptionRequested()):
                self.error_occurred.emit(f"Ошибка подключения: {e}")
            return
        except Exception as e:
            if not (self._is_aborted or self.isInterruptionRequested()):
                self.error_occurred.emit(f"Ошибка API Civitai: {e}")
            return
        finally:
            if self._session:
                try:
                    self._session.close()
                except Exception:
                    pass
                self._session = None

        if self._is_aborted or self.isInterruptionRequested():
            return

        items = data.get("items") or []
        meta = data.get("metadata") or {}
        next_cursor = meta.get("nextCursor")
        total_pages = meta.get("totalPages", 1) if not self.query else 0
        total_items = meta.get("totalItems", len(items)) if not self.query else len(items)

        cards = []
        for it in items:
            if self._is_aborted or self.isInterruptionRequested():
                return
            if not isinstance(it, dict):
                continue

            # Клиентский фильтр 18+: если чекбокс выключен, скрываем NSFW
            if not self.nsfw and it.get("nsfw", False):
                continue

            versions = it.get("modelVersions") or []
            if self.base_model and versions:
                primary_ver = next(
                    (v for v in versions if isinstance(v, dict) and v.get("baseModel") == self.base_model),
                    versions[0],
                )
            else:
                primary_ver = versions[0] if versions else {}
            files = primary_ver.get("files") or []
            primary_file = next((f for f in files if f.get("primary")), files[0] if files else {})

            images = primary_ver.get("images") or []
            img_url = images[0].get("url") if images else None
            gen_meta = images[0].get("meta") if (images and isinstance(images[0].get("meta"), dict)) else {}

            size_kb = primary_file.get("sizeKB") or 0
            size_mb = size_kb / 1024.0

            file_hashes = primary_file.get("hashes") if isinstance(primary_file.get("hashes"), dict) else {}
            expected_sha256 = file_hashes.get("SHA256") or file_hashes.get("sha256")

            cards.append({
                "id": str(it.get("id", "")),
                "name": it.get("name", "Без названия").strip(),
                "type": it.get("type", "Checkpoint"),
                "nsfw": it.get("nsfw", False),
                "tags": it.get("tags") or [],
                "version_name": primary_ver.get("name", "v1.0"),
                "version_id": str(primary_ver.get("id", "")),
                "base_model": primary_ver.get("baseModel", "SD 1.5"),
                "trained_words": primary_ver.get("trainedWords") or [],
                "filename": primary_file.get("name", f"model_{it.get('id')}.safetensors"),
                "size_mb": size_mb,
                "download_url": primary_file.get("downloadUrl", ""),
                "sha256": expected_sha256,
                "preview_url": img_url,
                "meta": gen_meta,
                "description": it.get("description") or ""
            })

        if not (self._is_aborted or self.isInterruptionRequested()):
            self.results_ready.emit(cards, total_pages, total_items, next_cursor)


class CivitaiThumbnailsBatchWorker(QThread):
    thumb_loaded = pyqtSignal(int, str)

    def __init__(self, cards: List[Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.cards = list(cards)
        self._is_aborted = False
        self._executor: Optional[ThreadPoolExecutor] = None
        self._session: Optional[requests.Session] = None

    def abort(self):
        self._is_aborted = True
        self.requestInterruption()
        if self._session:
            try:
                self._session.close()
            except Exception:
                pass
        if self._executor:
            try:
                self._executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    def _fetch_single(self, idx: int, url: Optional[str]):
        if self._is_aborted or self.isInterruptionRequested() or not url:
            return
        cache_key = hashlib.md5(url.encode("utf-8")).hexdigest()
        cache_path = CIVITAI_CACHE_DIR / f"{cache_key}.png"

        if not cache_path.exists():
            try:
                headers = {"User-Agent": "Mozilla/5.0"}
                if self._session:
                    resp = self._session.get(url, headers=headers, timeout=6.0)
                else:
                    resp = requests.get(url, headers=headers, timeout=6.0)
                if self._is_aborted or self.isInterruptionRequested():
                    return
                if resp.status_code == 200 and len(resp.content) > 300:
                    img = Image.open(io.BytesIO(resp.content))
                    img.save(cache_path, format="PNG")
            except Exception:
                return

        if cache_path.exists() and not (self._is_aborted or self.isInterruptionRequested()):
            self.thumb_loaded.emit(idx, str(cache_path))

    def run(self):
        if self._is_aborted or self.isInterruptionRequested():
            return
        self._session = requests.Session()
        try:
            from utils.concurrency import get_io_workers
            self._executor = ThreadPoolExecutor(max_workers=get_io_workers(), thread_name_prefix="CivitaiThumb")
            futures = []
            for idx, c in enumerate(self.cards):
                if self._is_aborted or self.isInterruptionRequested():
                    break
                futures.append(self._executor.submit(self._fetch_single, idx, c.get("preview_url")))

            for f in futures:
                if self._is_aborted or self.isInterruptionRequested():
                    break
                try:
                    f.result()
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            if self._executor:
                try:
                    self._executor.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                self._executor = None
            if self._session:
                try:
                    self._session.close()
                except Exception:
                    pass
                self._session = None



class CivitaiDownloadWorker(QThread):
    progress_updated = pyqtSignal(int, float, float, int)  # (percent, downloaded_mb, speed_mbps, eta_seconds)
    paused = pyqtSignal(int, float)  # (percent, downloaded_mb)
    finished_successfully = pyqtSignal(Path)
    error_occurred = pyqtSignal(str)

    def __init__(
        self,
        download_url: str,
        dest_path: Path,
        api_token: Optional[str] = None,
        expected_sha256: Optional[str] = None,
        allowed_extensions: tuple = (".safetensors",),
        parent=None,
        adaptive_multipart: Optional[bool] = None,
        max_connections: int = 6,
        multipart_threshold_bytes: int = 16 * 1024 * 1024,
        chunk_size_bytes: int = 8 * 1024 * 1024,
    ):
        super().__init__(parent)
        self.download_url = download_url
        self.dest_path = dest_path
        self.api_token = api_token.strip() if api_token else None
        self.expected_sha256 = expected_sha256.strip().lower() if expected_sha256 else None
        self.allowed_extensions = tuple(ext.lower() for ext in allowed_extensions)
        self.adaptive_multipart = adaptive_multipart
        self.max_connections = max(1, int(max_connections))
        self.multipart_threshold_bytes = max(1024, int(multipart_threshold_bytes))
        self.chunk_size_bytes = max(1024, int(chunk_size_bytes))
        self._is_aborted = False
        self._is_paused = False
        self._cancel_event = threading.Event()
        self._session: Optional[requests.Session] = None
        self._active_resp: Optional[Any] = None

    def _close_active_io(self):
        resp = self._active_resp
        if resp is not None:
            try:
                raw = getattr(resp, "raw", None)
                fp = getattr(raw, "_fp", None) if raw is not None else None
                fp_raw = getattr(fp, "raw", None) if fp is not None else None
                sock = getattr(fp_raw, "_sock", None) if fp_raw is not None else None
                if sock is not None:
                    sock.close()
            except Exception:
                pass
            try:
                resp.close()
            except Exception:
                pass
        if self._session:
            try:
                self._session.close()
            except Exception:
                pass

    def pause(self):
        self._is_paused = True
        self._cancel_event.set()
        self.requestInterruption()
        self._close_active_io()

    def abort(self):
        self._is_aborted = True
        self._cancel_event.set()
        self.requestInterruption()
        self._close_active_io()

    @staticmethod
    def _part_meta_path(temp_part: Path) -> Path:
        return temp_part.with_name(f"{temp_part.name}.meta.json")

    @staticmethod
    def _cleanup_temp_files(temp_part: Path, meta_path: Path) -> None:
        for p in (temp_part, meta_path):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass

    @staticmethod
    def _save_meta_atomic(meta_path: Path, payload: Dict[str, Any]) -> None:
        try:
            tmp_meta = meta_path.with_name(f"{meta_path.name}.tmp")
            tmp_meta.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp_meta.replace(meta_path)
        except Exception as e:
            logger.debug("[CivitaiDownload] Failed to save .meta.json (%s): %s", meta_path.name, e)

    def _validate_redirect_response(self, resp: Any, initial_hostname: str) -> str:
        final_parsed = urllib.parse.urlparse(resp.url)
        final_hostname = (final_parsed.hostname or "").lower()
        is_allowed_cdn = (
            final_hostname == "civitai.com"
            or final_hostname.endswith(".civitai.com")
            or final_hostname.endswith(".r2.cloudflarestorage.com")
        )
        if final_parsed.scheme.lower() != "https" or not is_allowed_cdn:
            logger.warning(
                "[CivitaiDownload] SSRF blocked redirect target: initial_host=%s final_scheme=%s final_host=%s",
                initial_hostname,
                final_parsed.scheme,
                final_hostname or "<empty>",
            )
            raise ValueError(
                f"SSRF защита: итоговый хост '{final_hostname}' не входит в белый список "
                f"(*.civitai.com, *.r2.cloudflarestorage.com)."
            )

        if resp.status_code in (401, 403):
            logger.warning(
                "[CivitaiDownload] Auth rejected: status=%s final_host=%s has_token=%s target=%s",
                resp.status_code,
                final_hostname or "<empty>",
                bool(self.api_token),
                self.dest_path.name,
            )
            raise RuntimeError("Требуется авторизация Civitai. Укажите API-токен.")

        ctype = (resp.headers.get("content-type") or "").lower()
        if "text/html" in ctype:
            logger.warning(
                "[CivitaiDownload] HTML response instead of model: status=%s final_host=%s has_token=%s target=%s",
                resp.status_code,
                final_hostname or "<empty>",
                bool(self.api_token),
                self.dest_path.name,
            )
            raise RuntimeError("Сервер Civitai вернул HTML-страницу вместо файла модели (возможно, требуется API-токен).")

        return final_hostname

    def _probe_multipart(self, url: str, initial_hostname: str, base_headers: Dict[str, str]) -> Optional[Dict[str, Any]]:
        req_headers = dict(base_headers)
        req_headers["Range"] = "bytes=0-0"
        try:
            with self._session.get(url, headers=req_headers, stream=True, timeout=(10.0, 15.0), allow_redirects=True) as resp:
                self._active_resp = resp
                self._validate_redirect_response(resp, initial_hostname)
                if resp.status_code != 206:
                    logger.info(
                        "[CivitaiDownload] Режим: однопоточный (сервер вернул %s на Range-пробу) | %s",
                        resp.status_code,
                        self.dest_path.name,
                    )
                    return None
                cr_raw = resp.headers.get("content-range", "")
                parsed_cr = _parse_content_range(cr_raw)
                if parsed_cr is None or parsed_cr[0] != 0 or parsed_cr[2] is None:
                    logger.warning("[CivitaiDownload] Range-проба: некорректный Content-Range=%r -> 1 поток", cr_raw)
                    return None
                total = int(parsed_cr[2])
                if total < self.multipart_threshold_bytes:
                    logger.info(
                        "[CivitaiDownload] Режим: однопоточный (размер %.1f МБ < порога %.1f МБ) | %s",
                        total / (1024 * 1024),
                        self.multipart_threshold_bytes / (1024 * 1024),
                        self.dest_path.name,
                    )
                    return None
                return {
                    "total_bytes": total,
                    "etag": str(resp.headers.get("etag") or "").strip(),
                    "resolved_url": str(resp.url or url),
                }
        except (ValueError, RuntimeError):
            raise
        except Exception as e:
            logger.warning("[CivitaiDownload] Ошибка Range-пробы (откат на 1 поток): %s", sanitize_text(str(e)))
            return None

    def _run_multipart(
        self,
        initial_url: str,
        initial_hostname: str,
        base_headers: Dict[str, str],
        temp_part: Path,
        meta_path: Path,
        probe_info: Dict[str, Any],
    ) -> bool:
        """
        Умная многопоточная загрузка (AIMD) с проверкой SSRF/Content-Range и сохранением
        прогресса чанков в .part.meta.json. Возвращает True при завершении файла, False при паузе/отмене.
        """
        total = int(probe_info["total_bytes"])
        probe_etag = str(probe_info.get("etag") or "")
        resolved_url = str(probe_info.get("resolved_url") or initial_url)
        chunk_size = self.chunk_size_bytes

        part_meta: Optional[Dict[str, Any]] = None
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    part_meta = loaded
            except Exception:
                part_meta = None

        can_resume = (
            temp_part.is_file()
            and temp_part.stat().st_size == total
            and part_meta is not None
            and part_meta.get("total_bytes") == total
            and isinstance(part_meta.get("completed_chunks"), list)
            and int(part_meta.get("chunk_size") or 0) == chunk_size
            and (not probe_etag or not part_meta.get("etag") or part_meta.get("etag") == probe_etag)
        )

        if can_resume:
            completed_set = {int(i) for i in part_meta["completed_chunks"]}
        else:
            self._cleanup_temp_files(temp_part, meta_path)
            completed_set = set()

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

        # Проверка свободного места на диске с запасом 100 МБ
        needed_bytes = max(0, total - completed_bytes)
        if not can_resume or not temp_part.is_file():
            free_bytes = shutil.disk_usage(self.dest_path.parent).free
            margin_bytes = 100 * 1024 * 1024
            if free_bytes < needed_bytes + margin_bytes:
                need_gb = needed_bytes / (1024 ** 3)
                free_gb = free_bytes / (1024 ** 3)
                raise ValueError(
                    f"Недостаточно места на диске для загрузки:\n"
                    f"Требуется: {need_gb:.2f} ГБ (+100 МБ запас), доступно: {free_gb:.2f} ГБ."
                )

        if not can_resume:
            try:
                with open(temp_part, "wb") as f:
                    if total > 0:
                        f.seek(total - 1)
                        f.write(b"\x00")
            except OSError as disk_err:
                logger.error(
                    "[CivitaiDownload] Ошибка диска при предвыделении %s (%d байт): %s",
                    temp_part.name,
                    total,
                    disk_err,
                )
                self._cleanup_temp_files(temp_part, meta_path)
                raise

        def _meta_payload(chunks: List[int]) -> Dict[str, Any]:
            return {
                "etag": probe_etag,
                "total_bytes": total,
                "sha256": self.expected_sha256 or "",
                "chunk_size": chunk_size,
                "completed_chunks": chunks,
            }

        self._save_meta_atomic(meta_path, _meta_payload(sorted(completed_set)))
        if not pending_queue:
            return True

        controller = _AdaptiveConcurrencyController(
            max_workers=self.max_connections,
            initial_workers=min(2, self.max_connections),
        )
        logger.info(
            "[CivitaiDownload] Режим: многопоточный (AIMD старт=%d, макс=%d) | %s | %.1f МБ | чанков=%d/%d | resume=%s | sha256=%s",
            controller.current_workers,
            self.max_connections,
            self.dest_path.name,
            total / (1024 * 1024),
            len(pending_queue),
            len(all_chunks),
            can_resume,
            "да" if self.expected_sha256 else "нет",
        )

        state_lock = threading.Lock()
        in_flight_bytes: Dict[int, int] = {}
        url_holder = {"url": resolved_url}
        last_progress_ts = time.time()
        last_progress_bytes = completed_bytes
        ema_speed_mbps = 0.0
        last_meta_save = time.monotonic()
        last_logged_workers = controller.current_workers
        max_chunk_retries = 5
        last_error: Optional[Exception] = None
        fatal_error: Optional[Exception] = None

        def _emit_progress(force: bool = False) -> None:
            nonlocal last_progress_ts, last_progress_bytes, ema_speed_mbps
            if self._is_aborted or self._is_paused or self.isInterruptionRequested():
                return
            now = time.time()
            with state_lock:
                cur_bytes = min(total, completed_bytes + sum(in_flight_bytes.values()))
                if not force and (now - last_progress_ts) < 0.4:
                    return
                duration = max(0.01, now - last_progress_ts)
                delta_mb = max(0.0, (cur_bytes - last_progress_bytes) / (1024 * 1024))
                speed_mbps = delta_mb / duration
                ema_speed_mbps = speed_mbps if ema_speed_mbps <= 0 else (0.35 * speed_mbps + 0.65 * ema_speed_mbps)
                last_progress_ts = now
                last_progress_bytes = cur_bytes

            percent = int((cur_bytes / total) * 100) if total > 0 else 0
            eta_sec = -1
            if total > cur_bytes and ema_speed_mbps > 0.01:
                rem_mb = (total - cur_bytes) / (1024 * 1024)
                eta_sec = max(1, int(rem_mb / ema_speed_mbps))
            self.progress_updated.emit(percent, cur_bytes / (1024 * 1024), speed_mbps, eta_sec)

        def _download_chunk(c_idx: int, c_start: int, c_end: int) -> int:
            if self._is_paused or self._is_aborted or self.isInterruptionRequested():
                raise InterruptedError("cancelled")
            expected_len = c_end - c_start + 1
            req_headers = dict(base_headers)
            req_headers["Range"] = f"bytes={c_start}-{c_end}"
            if probe_etag:
                req_headers["If-Range"] = probe_etag

            target_url = url_holder["url"]
            written = 0
            with self._session.get(target_url, headers=req_headers, stream=True, timeout=(15.0, 60.0), allow_redirects=True) as resp:
                if resp.status_code == 403 and target_url != initial_url:
                    # Подписанный R2 URL мог истечь — перерезолвим через исходный URL Civitai
                    with self._session.get(initial_url, headers=req_headers, stream=True, timeout=(15.0, 60.0), allow_redirects=True) as fresh_resp:
                        self._validate_redirect_response(fresh_resp, initial_hostname)
                        url_holder["url"] = str(fresh_resp.url or initial_url)
                        return _consume_chunk_resp(fresh_resp, c_idx, c_start, c_end, expected_len)
                self._validate_redirect_response(resp, initial_hostname)
                return _consume_chunk_resp(resp, c_idx, c_start, c_end, expected_len)

        def _consume_chunk_resp(resp: Any, c_idx: int, c_start: int, c_end: int, expected_len: int) -> int:
            if resp.status_code != 206:
                raise RuntimeError(f"Сервер вернул {resp.status_code} вместо 206 для чанка {c_idx}")
            cr_raw = resp.headers.get("content-range", "")
            parsed_cr = _parse_content_range(cr_raw)
            if parsed_cr is None or parsed_cr[0] != c_start or (parsed_cr[2] is not None and parsed_cr[2] != total):
                raise RuntimeError(f"Некорректный Content-Range для чанка {c_idx}: {cr_raw!r}")

            written = 0
            with open(temp_part, "r+b") as out_f:
                out_f.seek(c_start)
                for chunk in resp.iter_content(chunk_size=65536):
                    if self._is_paused or self._is_aborted or self.isInterruptionRequested():
                        raise InterruptedError("cancelled")
                    if chunk:
                        rem = expected_len - written
                        if rem <= 0:
                            break
                        piece = chunk[:rem]
                        out_f.write(piece)
                        written += len(piece)
                        controller.record_bytes(len(piece))
                        with state_lock:
                            in_flight_bytes[c_idx] = written
                        _emit_progress()
            if written != expected_len:
                raise requests.exceptions.ChunkedEncodingError(
                    f"Чанк {c_idx} оборван: {written}/{expected_len} байт"
                )
            return written

        active_futures: Dict[Any, Tuple[int, int, int, int]] = {}
        with ThreadPoolExecutor(max_workers=self.max_connections) as executor:
            while pending_queue or active_futures:
                if self._is_paused or self._is_aborted or self.isInterruptionRequested():
                    break
                if fatal_error is not None:
                    break

                target_workers = controller.maybe_adjust()
                if target_workers != last_logged_workers:
                    if target_workers > last_logged_workers:
                        logger.info(
                            "[CivitaiDownload] AIMD: потоки %d -> %d (скорость %.1f МБ/с) | %s",
                            last_logged_workers,
                            target_workers,
                            controller.last_speed_bps / (1024 * 1024),
                            self.dest_path.name,
                        )
                    last_logged_workers = target_workers

                while pending_queue and len(active_futures) < target_workers:
                    if self._is_paused or self._is_aborted or self.isInterruptionRequested():
                        break
                    c_idx, c_start, c_end, attempt_no = pending_queue.popleft()
                    fut = executor.submit(_download_chunk, c_idx, c_start, c_end)
                    active_futures[fut] = (c_idx, c_start, c_end, attempt_no)

                if not active_futures:
                    break

                done, _ = futures_wait(active_futures.keys(), timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    c_idx, c_start, c_end, attempt_no = active_futures.pop(fut)
                    with state_lock:
                        in_flight_bytes.pop(c_idx, None)
                    try:
                        c_len = fut.result()
                        with state_lock:
                            completed_set.add(c_idx)
                            completed_bytes += c_len
                        now_mono = time.monotonic()
                        if now_mono - last_meta_save >= 0.5 or not pending_queue:
                            self._save_meta_atomic(meta_path, _meta_payload(sorted(completed_set)))
                            last_meta_save = now_mono
                        _emit_progress(force=not pending_queue)
                    except InterruptedError:
                        pending_queue.appendleft((c_idx, c_start, c_end, attempt_no))
                    except Exception as exc:
                        last_error = exc
                        if isinstance(exc, ValueError) or "SSRF защита" in str(exc) or "Требуется авторизация" in str(exc):
                            fatal_error = exc
                            break
                        new_w = controller.record_error()
                        last_logged_workers = new_w
                        next_attempt = attempt_no + 1
                        logger.warning(
                            "[CivitaiDownload] Ошибка чанка %d (%s, попытка %d/%d, потоки->%d): %s",
                            c_idx,
                            self.dest_path.name,
                            next_attempt,
                            max_chunk_retries,
                            new_w,
                            sanitize_text(str(exc)),
                        )
                        if next_attempt < max_chunk_retries:
                            backoff = min(8.0, 1.0 * (2 ** attempt_no))
                            if self._cancel_event.wait(backoff):
                                break
                            pending_queue.append((c_idx, c_start, c_end, next_attempt))
                        else:
                            logger.error(
                                "[CivitaiDownload] Критическая ошибка чанка %d (%s): исчерпаны %d попытки",
                                c_idx,
                                self.dest_path.name,
                                max_chunk_retries,
                            )
                            fatal_error = exc
                            break

        self._save_meta_atomic(meta_path, _meta_payload(sorted(completed_set)))

        if self._is_paused:
            pct = int((completed_bytes / total) * 100) if total > 0 else 0
            logger.info(
                "[CivitaiDownload] Загрузка приостановлена (%d%%, чанков=%d/%d) | %s",
                pct,
                len(completed_set),
                len(all_chunks),
                self.dest_path.name,
            )
            self.paused.emit(pct, completed_bytes / (1024 * 1024))
            return False

        if self._is_aborted or self.isInterruptionRequested():
            self._cleanup_temp_files(temp_part, meta_path)
            logger.info("[CivitaiDownload] Загрузка отменена, кэш удалён | %s", self.dest_path.name)
            return False

        if fatal_error is not None:
            raise fatal_error
        if last_error is not None and len(completed_set) < len(all_chunks):
            raise last_error

        return True

    @staticmethod
    def _parse_total_from_content_range(content_range: str) -> int:
        if not content_range or "/" not in content_range:
            return 0
        total_part = content_range.rsplit("/", 1)[-1].strip()
        return int(total_part) if total_part.isdigit() else 0

    def run(self):
        if self._is_aborted or self._is_paused or self.isInterruptionRequested():
            return

        url = self.download_url
        if self.api_token:
            delim = "&" if "?" in url else "?"
            url = f"{url}{delim}token={self.api_token}"

        temp_part = self.dest_path.with_name(f"{self.dest_path.name}.part")
        base_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }

        self._session = requests.Session()
        try:
            # 1. Проверка расширения файла
            if self.dest_path.suffix.lower() not in self.allowed_extensions:
                raise ValueError(
                    f"Запрещенное расширение файла: {self.dest_path.suffix}. "
                    f"Разрешены: {', '.join(self.allowed_extensions)}."
                )

            # 2. Проверка домена URL по белому списку (*.civitai.com) для защиты от SSRF
            parsed_url = urllib.parse.urlparse(url)
            hostname = (parsed_url.hostname or "").lower()
            if parsed_url.scheme.lower() != "https" or not (hostname == "civitai.com" or hostname.endswith(".civitai.com")):
                logger.warning(
                    "[CivitaiDownload] SSRF blocked initial URL: scheme=%s host=%s",
                    parsed_url.scheme,
                    hostname or "<empty>",
                )
                raise ValueError(f"SSRF защита: домен '{hostname}' не входит в белый список разрешенных хостов (*.civitai.com).")

            self.dest_path.parent.mkdir(parents=True, exist_ok=True)
            meta_path = self._part_meta_path(temp_part)

            logger.info(
                "[CivitaiDownload] Старт загрузки %s | host=%s | expected_sha256=%s",
                self.dest_path.name,
                hostname,
                "да" if self.expected_sha256 else "нет",
            )

            use_multipart = (
                self.adaptive_multipart
                if self.adaptive_multipart is not None
                else (getattr(requests.Session.get, "__module__", "") == "requests.sessions")
            )
            multipart_done = False
            if use_multipart and self.max_connections > 1 and (not temp_part.exists() or meta_path.is_file()):
                probe_info = self._probe_multipart(url, hostname, base_headers)
                if probe_info is not None:
                    completed = self._run_multipart(url, hostname, base_headers, temp_part, meta_path, probe_info)
                    if not completed:
                        return
                    multipart_done = True

            max_consecutive_errors = 5
            max_total_retries = 25
            consecutive_errors = 0
            total_retries = 0
            total_size = 0
            downloaded = 0

            while not multipart_done:
                if self._is_paused:
                    pct = int((downloaded / total_size) * 100) if total_size > 0 else 0
                    self.paused.emit(pct, downloaded / (1024 * 1024))
                    return
                if self._is_aborted or self.isInterruptionRequested():
                    temp_part.unlink(missing_ok=True)
                    return

                existing_size = temp_part.stat().st_size if temp_part.is_file() else 0
                req_headers = dict(base_headers)
                if existing_size > 0:
                    req_headers["Range"] = f"bytes={existing_size}-"

                try:
                    with self._session.get(url, headers=req_headers, stream=True, timeout=(10.0, 15.0), allow_redirects=True) as resp:
                        self._active_resp = resp
                        if self._is_paused:
                            pct = int((existing_size / total_size) * 100) if total_size > 0 else 0
                            self.paused.emit(pct, existing_size / (1024 * 1024))
                            return
                        if self._is_aborted or self.isInterruptionRequested():
                            temp_part.unlink(missing_ok=True)
                            return

                        # Валидация хоста после перенаправлений (включая официальный CDN Civitai на Cloudflare R2)
                        final_parsed = urllib.parse.urlparse(resp.url)
                        final_hostname = (final_parsed.hostname or "").lower()
                        is_allowed_cdn = (
                            final_hostname == "civitai.com"
                            or final_hostname.endswith(".civitai.com")
                            or final_hostname.endswith(".r2.cloudflarestorage.com")
                        )
                        if final_parsed.scheme.lower() != "https" or not is_allowed_cdn:
                            logger.warning(
                                "[CivitaiDownload] SSRF blocked redirect target: initial_host=%s final_scheme=%s final_host=%s",
                                hostname,
                                final_parsed.scheme,
                                final_hostname or "<empty>",
                            )
                            raise ValueError(
                                f"SSRF защита: итоговый хост '{final_hostname}' не входит в белый список "
                                f"(*.civitai.com, *.r2.cloudflarestorage.com)."
                            )

                        if resp.status_code in (401, 403):
                            logger.warning(
                                "[CivitaiDownload] Auth rejected: status=%s final_host=%s has_token=%s target=%s",
                                resp.status_code,
                                final_hostname or "<empty>",
                                bool(self.api_token),
                                self.dest_path.name,
                            )
                            raise RuntimeError("Требуется авторизация Civitai. Укажите API-токен.")

                        ctype = (resp.headers.get("content-type") or "").lower()
                        if "text/html" in ctype:
                            logger.warning(
                                "[CivitaiDownload] HTML response instead of model: status=%s final_host=%s has_token=%s target=%s",
                                resp.status_code,
                                final_hostname or "<empty>",
                                bool(self.api_token),
                                self.dest_path.name,
                            )
                            raise RuntimeError("Сервер Civitai вернул HTML-страницу вместо файла модели (возможно, требуется API-токен).")

                        if resp.status_code == 416 and existing_size > 0:
                            downloaded = existing_size
                            total_size = existing_size
                            break

                        resp.raise_for_status()
                        content_range = resp.headers.get("content-range", "")
                        valid_range = (
                            resp.status_code == 206
                            and existing_size > 0
                            and content_range.lower().startswith(f"bytes {existing_size}-")
                        )
                        if valid_range:
                            total_size = self._parse_total_from_content_range(content_range)
                            if total_size <= 0:
                                total_size = existing_size + int(resp.headers.get("content-length", 0))
                            downloaded = existing_size
                            file_mode = "ab"
                        else:
                            total_size = int(resp.headers.get("content-length", 0))
                            downloaded = 0
                            file_mode = "wb"

                        logger.info(
                            "[CivitaiDownload] Stream start: target=%s status=%s existing=%d total=%d mode=%s",
                            self.dest_path.name,
                            resp.status_code,
                            existing_size,
                            total_size,
                            file_mode,
                        )

                        # Проверка свободного места на диске с запасом 100 МБ
                        if total_size > downloaded:
                            needed_bytes = total_size - downloaded
                            free_bytes = shutil.disk_usage(self.dest_path.parent).free
                            margin_bytes = 100 * 1024 * 1024
                            if free_bytes < needed_bytes + margin_bytes:
                                need_gb = needed_bytes / (1024 ** 3)
                                free_gb = free_bytes / (1024 ** 3)
                                raise ValueError(
                                    f"Недостаточно места на диске для загрузки:\n"
                                    f"Требуется: {need_gb:.2f} ГБ (+100 МБ запас), доступно: {free_gb:.2f} ГБ."
                                )

                        chunk_size = 1024 * 1024  # 1 MB chunk (zero RAM bloating)
                        start_time = time.time()
                        last_time = start_time
                        last_downloaded = downloaded
                        ema_speed_mbps = 0.0

                        with open(temp_part, file_mode) as f:
                            for chunk in resp.iter_content(chunk_size=chunk_size):
                                if self._is_paused:
                                    f.flush()
                                    pct = int((downloaded / total_size) * 100) if total_size > 0 else 0
                                    self.paused.emit(pct, downloaded / (1024 * 1024))
                                    return
                                if self._is_aborted or self.isInterruptionRequested():
                                    f.close()
                                    temp_part.unlink(missing_ok=True)
                                    return

                                if chunk:
                                    f.write(chunk)
                                    downloaded += len(chunk)

                                    now = time.time()
                                    if now - last_time >= 0.4:
                                        duration = now - last_time
                                        speed_mbps = ((downloaded - last_downloaded) / (1024 * 1024)) / max(0.01, duration)
                                        ema_speed_mbps = speed_mbps if ema_speed_mbps <= 0 else (0.35 * speed_mbps + 0.65 * ema_speed_mbps)
                                        percent = int((downloaded / total_size) * 100) if total_size > 0 else 0
                                        eta_sec = -1
                                        if total_size > downloaded and ema_speed_mbps > 0.01:
                                            rem_mb = (total_size - downloaded) / (1024 * 1024)
                                            eta_sec = max(1, int(rem_mb / ema_speed_mbps))
                                        if not (self._is_aborted or self._is_paused or self.isInterruptionRequested()):
                                            self.progress_updated.emit(percent, downloaded / (1024 * 1024), speed_mbps, eta_sec)
                                        last_time = now
                                        last_downloaded = downloaded

                    actual_size = temp_part.stat().st_size if temp_part.is_file() else 0
                    if total_size <= 0 or actual_size >= total_size:
                        break

                    if actual_size > existing_size:
                        consecutive_errors = 0
                    else:
                        consecutive_errors += 1
                    total_retries += 1
                    if consecutive_errors >= max_consecutive_errors or total_retries > max_total_retries:
                        raise RuntimeError(
                            f"Соединение прервано на {actual_size / (1024 * 1024):.1f} / "
                            f"{total_size / (1024 * 1024):.1f} MB. Нажмите «Продолжить» для докачки."
                        )
                except (
                    requests.exceptions.ChunkedEncodingError,
                    requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout,
                ) as net_err:
                    if self._is_paused:
                        cur_sz = temp_part.stat().st_size if temp_part.is_file() else 0
                        pct = int((cur_sz / total_size) * 100) if total_size > 0 else 0
                        self.paused.emit(pct, cur_sz / (1024 * 1024))
                        return
                    if self._is_aborted or self.isInterruptionRequested():
                        temp_part.unlink(missing_ok=True)
                        return

                    new_size = temp_part.stat().st_size if temp_part.is_file() else 0
                    if new_size > existing_size:
                        consecutive_errors = 0
                    else:
                        consecutive_errors += 1
                    total_retries += 1
                    if consecutive_errors >= max_consecutive_errors or total_retries > max_total_retries:
                        raise net_err

                    logger.info(
                        "[CivitaiDownload] Connection dropped (%s), auto-resuming from %d bytes (retry %d/%d)...",
                        type(net_err).__name__,
                        new_size,
                        total_retries,
                        max_total_retries,
                    )

                # Небольшая пауза перед авто-докачкой с проверкой паузы/отмены
                wait_sec = min(5.0, 1.5 * max(1, consecutive_errors))
                slept = 0.0
                while slept < wait_sec:
                    if self._is_paused:
                        cur_sz = temp_part.stat().st_size if temp_part.is_file() else 0
                        pct = int((cur_sz / total_size) * 100) if total_size > 0 else 0
                        self.paused.emit(pct, cur_sz / (1024 * 1024))
                        return
                    if self._is_aborted or self.isInterruptionRequested():
                        temp_part.unlink(missing_ok=True)
                        return
                    time.sleep(0.2)
                    slept += 0.2

            # 3. Верификация SHA-256 хеша по всему файлу (надёжно и после докачки)
            if self.expected_sha256:
                hasher = hashlib.sha256()
                with open(temp_part, "rb") as hf:
                    while True:
                        buf = hf.read(1024 * 1024)
                        if not buf:
                            break
                        hasher.update(buf)
                actual_hash = hasher.hexdigest().lower()
                if actual_hash != self.expected_sha256:
                    logger.error(
                        "[CivitaiDownload] Ошибка проверки SHA-256 для %s: ожидалось %s…, получено %s…. .part-файл удалён.",
                        self.dest_path.name,
                        self.expected_sha256[:12],
                        actual_hash[:12],
                    )
                    self._cleanup_temp_files(temp_part, meta_path)
                    raise ValueError(f"Контрольная сумма SHA-256 повреждена!\nОжидалось: {self.expected_sha256}\nПолучено: {actual_hash}")
                logger.info(
                    "[CivitaiDownload] SHA-256 подтверждён (%s…) | %s",
                    self.expected_sha256[:12],
                    self.dest_path.name,
                )

            # 4. Атомарное переименование .part -> целевое имя
            temp_part.replace(self.dest_path)
            try:
                meta_path.unlink(missing_ok=True)
            except Exception:
                pass
            if not (self._is_aborted or self._is_paused or self.isInterruptionRequested()):
                logger.info("[CivitaiDownload] Загрузка завершена: %s", self.dest_path.name)
                self.finished_successfully.emit(self.dest_path)

        except Exception as e:
            if self._is_paused:
                return
            if self._is_aborted or self.isInterruptionRequested():
                temp_part.unlink(missing_ok=True)
                return
            safe_err = sanitize_text(str(e))
            logger.error(
                "[CivitaiDownload] Download failed (host=%s, target=%s): %s",
                (urllib.parse.urlparse(self.download_url).hostname or "<empty>").lower(),
                self.dest_path.name,
                safe_err,
            )
            self.error_occurred.emit(safe_err)
        finally:
            if self._session:
                try:
                    self._session.close()
                except Exception:
                    pass
                self._session = None


class CivitaiDownloadManager(QObject):
    """
    Менеджер фоновой загрузки моделей Civitai уровня приложения.
    Позволяет закрывать CivitaiCatalogDialog без прерывания загрузки и ставит
    загрузку на паузу (с сохранением .part) только при полном выходе из приложения.
    """

    progress_updated = pyqtSignal(int, float, float, int)
    paused = pyqtSignal(int, float)
    finished_successfully = pyqtSignal(Path, dict)
    error_occurred = pyqtSignal(str)

    _instance: Optional["CivitaiDownloadManager"] = None

    @classmethod
    def get_instance(cls) -> "CivitaiDownloadManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker: Optional[CivitaiDownloadWorker] = None
        self.active_card: Optional[Dict[str, Any]] = None
        self.active_dest: Optional[Path] = None
        self.last_percent: int = 0
        self.last_downloaded_mb: float = 0.0
        self.last_speed_mbps: float = 0.0
        self.last_eta_sec: int = -1

    def is_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def start_download(
        self,
        card: Dict[str, Any],
        download_url: str,
        dest_path: Path,
        api_token: Optional[str] = None,
        expected_sha256: Optional[str] = None,
        allowed_extensions: tuple = (".safetensors",),
    ) -> None:
        if self.is_running():
            return

        self.active_card = dict(card)
        self.active_dest = Path(dest_path)
        self.last_speed_mbps = 0.0
        self.last_eta_sec = -1

        w = CivitaiDownloadWorker(
            download_url=download_url,
            dest_path=dest_path,
            api_token=api_token,
            expected_sha256=expected_sha256,
            allowed_extensions=allowed_extensions,
            parent=None,
        )
        w.progress_updated.connect(self._on_worker_progress)
        w.paused.connect(self._on_worker_paused)
        w.finished_successfully.connect(self._on_worker_finished)
        w.error_occurred.connect(self._on_worker_error)
        w.finished.connect(w.deleteLater)
        self.worker = w
        w.start()

    def pause_active(self, wait_ms: int = 1500) -> None:
        if self.worker is not None and self.worker.isRunning():
            try:
                self.worker.pause()
                self.worker.wait(wait_ms)
            except Exception:
                pass

    def cancel_active(self, part_candidates: Optional[List[Path]] = None) -> None:
        extra_parts = list(part_candidates or [])
        if self.active_dest is not None:
            extra_parts.append(self.active_dest.with_name(f"{self.active_dest.name}.part"))

        if self.worker is not None and self.worker.isRunning():
            for sig_name in ("progress_updated", "paused", "finished_successfully", "error_occurred"):
                sig = getattr(self.worker, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect()
                    except Exception:
                        pass
            self.worker.abort()
            self.worker.quit()
            self.worker.wait(500)
            if self.worker.isRunning():
                _CIVITAI_ORPHANED_WORKERS.append(self.worker)
                self.worker.finished.connect(
                    lambda w=self.worker: _CIVITAI_ORPHANED_WORKERS.remove(w) if w in _CIVITAI_ORPHANED_WORKERS else None
                )
        self.worker = None
        self.active_card = None
        self.active_dest = None
        self.last_percent = 0
        self.last_downloaded_mb = 0.0
        self.last_speed_mbps = 0.0
        self.last_eta_sec = -1

        for part_path in extra_parts:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _on_worker_progress(self, percent: int, downloaded_mb: float, speed_mbps: float, eta_seconds: int) -> None:
        self.last_percent = percent
        self.last_downloaded_mb = downloaded_mb
        self.last_speed_mbps = speed_mbps
        self.last_eta_sec = eta_seconds
        self.progress_updated.emit(percent, downloaded_mb, speed_mbps, eta_seconds)

    def _on_worker_paused(self, percent: int, downloaded_mb: float) -> None:
        self.last_percent = percent
        self.last_downloaded_mb = downloaded_mb
        self.worker = None
        self.paused.emit(percent, downloaded_mb)

    def _on_worker_finished(self, saved_path: Path) -> None:
        card = dict(self.active_card or {})
        self.worker = None
        self.active_card = None
        self.active_dest = None
        self.last_percent = 100
        payload = build_civitai_model_payload(saved_path, card)

        # Если диалог CivitaiCatalogDialog закрыт — используем существующие toast_success и ModelsManagerDialog
        has_open_dialog = any(
            isinstance(w, CivitaiCatalogDialog) and w.isVisible()
            for w in QApplication.topLevelWidgets()
        )
        self.finished_successfully.emit(saved_path, payload)
        if not has_open_dialog:
            _notify_background_completion(saved_path, payload)

    def _on_worker_error(self, err: str) -> None:
        self.worker = None
        self.error_occurred.emit(err)
        has_open_dialog = any(
            isinstance(w, CivitaiCatalogDialog) and w.isVisible()
            for w in QApplication.topLevelWidgets()
        )
        if not has_open_dialog:
            try:
                from ui.common.toast_helper import toast_error

                toast_error(None, "Ошибка фоновой загрузки Civitai", err, duration=5500)
            except Exception:
                pass


def build_civitai_model_payload(saved_path: Path, card: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    c = card or {}
    meta = c.get("meta") or {}
    triggers = c.get("trained_words") or []
    parsed_meta = parse_civitai_meta(
        meta=meta,
        model_title=c.get("name", ""),
        checkpoint_name=saved_path.name,
        base_model=c.get("base_model", ""),
        trained_words=triggers,
    )
    desc_text = f"{c.get('name', '')}. Теги: {', '.join(triggers[:8])}" if triggers else c.get("name", "")
    cleaned_c_desc = clean_civitai_description(c.get("description", ""))
    final_desc = cleaned_c_desc if cleaned_c_desc else desc_text

    return {
        "id": c.get("id"),
        "name": c.get("name") or saved_path.stem,
        "filename": saved_path.name,
        "path": str(saved_path),
        "type": c.get("type", "Checkpoint"),
        "architecture": parsed_meta.get("architecture"),
        "triggers": triggers,
        "trained_words": parsed_meta.get("trained_words", triggers),
        "description": final_desc,
        "guidance": f"Trigger words: {', '.join(triggers[:5])}" if triggers else "",
        "sampler": parsed_meta.get("sampler", "DPM++ 2M"),
        "scheduler": parsed_meta.get("scheduler", "Karras"),
        "steps": parsed_meta.get("steps", 25),
        "cfg_scale": parsed_meta.get("cfg_scale", 6.0),
        "clip_skip": parsed_meta.get("clip_skip", 1),
        "hires_upscaler": parsed_meta.get("hires_upscaler", "4x-UltraSharp"),
        "hires_denoise": parsed_meta.get("hires_denoise", 0.32),
        "negative_prompt": parsed_meta.get("negative_prompt", ""),
    }


def _notify_background_completion(saved_path: Path, payload: Dict[str, Any]) -> None:
    """Подвязывается к существующим toast_helper и открытому ModelsManagerDialog при закрытом каталоге."""
    try:
        for w in QApplication.topLevelWidgets():
            if w.objectName() == "ModelsManagerDialog" and hasattr(w, "_on_civitai_model_installed"):
                try:
                    w._on_civitai_model_installed(payload)
                except Exception as reg_err:
                    logger.warning("[CivitaiCatalog] Background router registration failed: %s", reg_err, exc_info=True)
    except Exception as e:
        logger.warning("[CivitaiCatalog] Background topLevelWidgets lookup failed: %s", e)
    try:
        from ui.common.toast_helper import toast_success

        toast_success(
            None,
            "Загрузка Civitai завершена",
            f"Модель {saved_path.name} сохранена в папку Forge.",
            duration=4500,
        )
    except Exception as toast_err:
        logger.warning("[CivitaiCatalog] Background toast failed: %s", toast_err)


def pause_active_civitai_download(wait_ms: int = 1500) -> None:
    """Глобальный хук для ShutdownWorker: ставит фоновую загрузку Civitai на паузу при выходе из приложения."""
    if CivitaiDownloadManager._instance is not None:
        CivitaiDownloadManager._instance.pause_active(wait_ms=wait_ms)


class CivitaiCatalogDialog(FramelessDialog):
    model_installed = pyqtSignal(dict)  # emitted when file is saved and ready for router

    def __init__(
        self,
        target_dir: Optional[Path] = None,
        parent=None,
        initial_query: str = "",
        initial_type: Optional[str] = None,
    ):
        super().__init__(parent)
        self.setObjectName("CivitaiCatalogDialog")
        self.setWindowTitle("Каталог Civitai / Civitai Red — Модели и LoRA")
        self.resize(1200, 750)
        self.setMinimumSize(980, 600)

        title_bar = FluentTitleBar(self)
        self.setTitleBar(title_bar)
        self.titleBar.setFixedHeight(46)
        if hasattr(self.titleBar, "minBtn") and self.titleBar.minBtn:
            self.titleBar.minBtn.hide()
        if hasattr(self.titleBar, "maxBtn") and self.titleBar.maxBtn:
            self.titleBar.maxBtn.hide()
        if hasattr(self.titleBar, "closeBtn") and self.titleBar.closeBtn:
            self.titleBar.closeBtn.setVisible(True)
            try:
                self.titleBar.closeBtn.clicked.disconnect()
            except Exception:
                pass
            self.titleBar.closeBtn.clicked.connect(self.close)

        import config
        valid_target = None
        if target_dir is not None:
            try:
                p = Path(target_dir)
                if p.is_absolute() and p != Path("."):
                    valid_target = p
            except Exception:
                pass
        self.target_dir = valid_target if valid_target is not None else getattr(
            config, "get_forge_models_dir", lambda: FORGE_ROOT_DIR / "models" / "Stable-diffusion"
        )()
        self.cards_data: List[Dict[str, Any]] = []
        self.current_page: int = 1
        self.total_pages: int = 1
        self.current_cursor: Optional[Any] = None
        self.next_cursor: Optional[Any] = None
        self.cursor_stack: List[Optional[Any]] = []

        self._search_worker: Optional[CivitaiSearchWorker] = None
        self._thumb_worker: Optional[CivitaiThumbnailsBatchWorker] = None
        self._dl_manager: CivitaiDownloadManager = CivitaiDownloadManager.get_instance()
        self._cached_thumb_paths: Dict[int, str] = {}
        self._last_dl_percent: int = 0
        self._civitai_api_token: str = self._load_civitai_api_token()
        self._recent_downloads: List[Dict[str, Any]] = []
        self._active_recent_entry: Optional[Dict[str, Any]] = None

        self._setup_ui()
        if initial_query:
            self.input_search.setText(str(initial_query).strip())
        if initial_type:
            type_idx = self.combo_type.findData(initial_type)
            if type_idx >= 0:
                self.combo_type.blockSignals(True)
                self.combo_type.setCurrentIndex(type_idx)
                self.combo_type.blockSignals(False)
        self._connect_dl_manager()
        self._restore_active_download_ui()
        self._on_search_clicked(reset_page=True)

    def _resolve_pixmap(self) -> Optional[QPixmap]:
        p = self.logical_parent() if hasattr(self, "logical_parent") else self.parent()
        while p:
            for attr in ("_session_bg_pixmap", "background_pixmap"):
                pix = getattr(p, attr, None)
                if pix and not pix.isNull():
                    return pix
            win = getattr(p, "window", None)
            if win is not None:
                for attr in ("_session_bg_pixmap", "background_pixmap"):
                    pix = getattr(win, attr, None)
                    if pix and not pix.isNull():
                        return pix
            p = p.logical_parent() if hasattr(p, "logical_parent") else (p.parent() if callable(getattr(p, "parent", None)) else None)
        return None

    def _setup_ui(self):
        palette = extract_adaptive_palette(self._resolve_pixmap())
        self.setStyleSheet(f"""
            CivitaiCatalogDialog#CivitaiCatalogDialog {{
                background-color: {palette['bg']};
                color: #CBD5E1;
                border: 1px solid {palette['border']};
                border-radius: 14px;
            }}
            FluentTitleBar {{
                background-color: {palette['bg']};
                border-top-left-radius: 14px;
                border-top-right-radius: 14px;
            }}
            FluentTitleBar QLabel {{
                color: #F8FAFC;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-weight: 600;
                font-size: 13px;
            }}
            QWidget#CivitaiCatalogBody {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            QLabel {{ color: #94A3B8; font-size: 11px; font-weight: bold; background: transparent; }}
            QCheckBox {{
                color: {palette['text_primary']}; spacing: 6px; font-size: 12px; background: transparent;
            }}
            QLineEdit, QComboBox, QTextEdit {{
                background-color: #0A0D14; color: #F8FAFC; border: 1px solid #1E2B42;
                border-radius: 6px; padding: 6px; font-size: 12px;
            }}
            QLineEdit:focus, QComboBox:focus, QTextEdit:focus {{ border: 1px solid #00F0FF; }}
            QComboBox QAbstractItemView {{
                background-color: {palette['card']}; color: {palette['text_primary']};
                border: 1px solid {palette['border']};
                selection-background-color: {palette['card_hover']}; selection-color: {palette['accent']};
                outline: none;
            }}
            QComboBox QAbstractItemView::item {{
                padding: 6px 10px; color: {palette['text_primary']}; background-color: transparent;
            }}
            QComboBox QAbstractItemView::item:hover, QComboBox QAbstractItemView::item:selected {{
                background-color: {palette['card_hover']}; color: {palette['accent']};
            }}
            QListWidget {{
                background-color: #0A0D15; border: 1px solid #1E283D; border-radius: 8px;
                padding: 6px; outline: none;
            }}
            QListWidget::item {{
                background-color: #121826; color: #E2E8F0; border: 1px solid #1E293B;
                border-radius: 8px; padding: 4px; font-size: 11px; text-align: center;
            }}
            QListWidget::item:hover {{ background-color: #182236; border-color: #00F0FF; }}
            QListWidget::item:selected {{
                background-color: #16253D; border: 1.5px solid #00F0FF; color: #00F0FF; font-weight: bold;
            }}
            QPushButton {{
                background-color: #172133; color: #E2E8F0; border: 1px solid #283954;
                border-radius: 6px; padding: 7px 14px; font-size: 12px; font-weight: 600;
            }}
            QPushButton:hover {{ background-color: #202D45; border-color: #00F0FF; color: #00F0FF; }}
            QPushButton:checked {{ background-color: #16253D; border-color: #00F0FF; color: #00F0FF; }}
            QPushButton#btn_download {{
                background-color: #004D54; border: 1px solid #00F0FF; color: #00F0FF; font-weight: bold; font-size: 13px;
            }}
            QPushButton#btn_download:hover {{ background-color: #00737D; color: #FFFFFF; }}
            QPushButton#btn_cancel_dl {{
                background-color: #3F1419; border: 1px solid #EF4444; color: #FCA5A5; font-weight: bold;
            }}
            QPushButton#btn_cancel_dl:hover {{ background-color: #5C1D24; color: #FFFFFF; }}
        """)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 46, 0, 0)
        root_layout.setSpacing(0)

        body = QWidget(self)
        body.setObjectName("CivitaiCatalogBody")
        root_layout.addWidget(body)

        layout = QVBoxLayout(body)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(10)

        # 1. Верхняя панель фильтров
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)

        self.input_search = QLineEdit()
        self.input_search.setPlaceholderText("Поиск модели (например: realistic, cyber, anime, pony)...")
        self.input_search.returnPressed.connect(lambda: self._on_search_clicked(reset_page=True))
        filter_bar.addWidget(self.input_search, stretch=3)

        self.combo_type = QComboBox()
        self.combo_type.addItem("Все типы", None)
        self.combo_type.addItem("📦 Чекпоинты (Checkpoint)", "Checkpoint")
        self.combo_type.addItem("⚡ LoRA", "LORA")
        self.combo_type.currentIndexChanged.connect(lambda: self._on_search_clicked(reset_page=True))
        filter_bar.addWidget(self.combo_type, stretch=1)

        self.combo_arch = QComboBox()
        self.combo_arch.addItem("Все архитектуры", None)
        self.combo_arch.addItem("🟢 SD 1.5 (Оптимально)", "SD 1.5")
        self.combo_arch.addItem("🟣 SDXL 1.0", "SDXL 1.0")
        self.combo_arch.addItem("⚡ SDXL Lightning", "SDXL Lightning")
        self.combo_arch.addItem("🚀 SDXL Hyper", "SDXL Hyper")
        self.combo_arch.addItem("🐴 Pony", "Pony")
        self.combo_arch.currentIndexChanged.connect(lambda: self._on_search_clicked(reset_page=True))
        filter_bar.addWidget(self.combo_arch, stretch=1)

        self.combo_sort = QComboBox()
        self.combo_sort.addItem("🔥 Популярные", "Most Downloaded")
        self.combo_sort.addItem("⭐ Рейтинг", "Highest Rated")
        self.combo_sort.addItem("🕒 Новые", "Newest")
        self.combo_sort.currentIndexChanged.connect(lambda: self._on_search_clicked(reset_page=True))
        filter_bar.addWidget(self.combo_sort, stretch=1)

        self.chk_nsfw = QCheckBox("🔞 18+ (Civitai Red)")
        self.chk_nsfw.setChecked(True)
        self.chk_nsfw.toggled.connect(lambda: self._on_search_clicked(reset_page=True))
        filter_bar.addWidget(self.chk_nsfw)

        self.btn_search = QPushButton("🔍 Найти")
        self.btn_search.clicked.connect(lambda: self._on_search_clicked(reset_page=True))
        filter_bar.addWidget(self.btn_search)

        self.btn_api_key = QPushButton("🔑 Войти")
        self.btn_api_key.clicked.connect(self._on_api_key_clicked)
        self._refresh_api_key_btn()
        filter_bar.addWidget(self.btn_api_key)

        layout.addLayout(filter_bar)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(3)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        # 2. Основная рабочая область
        splitter = QSplitter(Qt.Orientation.Horizontal, self)

        # Сетка карточек и вкладка «Последние загрузки» слева
        left_container = QWidget()
        left_layout = QVBoxLayout(left_container)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)

        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(6)
        self.btn_tab_catalog = QPushButton("🌐 Каталог")
        self.btn_tab_catalog.setCheckable(True)
        self.btn_tab_catalog.setChecked(True)
        self.btn_tab_catalog.clicked.connect(lambda: self._switch_left_tab(0))
        tabs_row.addWidget(self.btn_tab_catalog)

        self.btn_tab_recent = QPushButton("📥 Последние загрузки")
        self.btn_tab_recent.setCheckable(True)
        self.btn_tab_recent.clicked.connect(lambda: self._switch_left_tab(1))
        tabs_row.addWidget(self.btn_tab_recent)
        tabs_row.addStretch(1)
        left_layout.addLayout(tabs_row)

        self.left_stack = QStackedWidget()

        # Страница 0: Каталог Civitai
        catalog_page = QWidget()
        cat_layout = QVBoxLayout(catalog_page)
        cat_layout.setContentsMargins(0, 0, 0, 0)
        cat_layout.setSpacing(6)

        self.list_results = QListWidget()
        self.list_results.setViewMode(QListWidget.ViewMode.IconMode)
        self.list_results.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list_results.setMovement(QListWidget.Movement.Static)
        self.list_results.setSpacing(8)
        self.list_results.setIconSize(QSize(130, 150))
        self.list_results.setGridSize(QSize(150, 205))
        self.list_results.setWordWrap(True)
        self.list_results.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self._results_scroll_delegate = SmoothScrollDelegate(self.list_results)
        self.list_results.currentItemChanged.connect(self._on_card_selected)
        cat_layout.addWidget(self.list_results, stretch=1)

        # Панель страниц
        pag_layout = QHBoxLayout()
        pag_layout.setSpacing(8)

        self.btn_prev_page = QPushButton("◀ Назад")
        self.btn_prev_page.setFixedWidth(90)
        self.btn_prev_page.setEnabled(False)
        self.btn_prev_page.clicked.connect(self._on_prev_page_clicked)
        pag_layout.addWidget(self.btn_prev_page)

        self.lbl_page_info = QLabel("Стр. 1 из 1")
        self.lbl_page_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_page_info.setStyleSheet("color: #38BDF8; font-size: 11px; font-weight: bold;")
        pag_layout.addWidget(self.lbl_page_info, stretch=1)

        self.btn_next_page = QPushButton("Вперёд ▶")
        self.btn_next_page.setFixedWidth(90)
        self.btn_next_page.setEnabled(False)
        self.btn_next_page.clicked.connect(self._on_next_page_clicked)
        pag_layout.addWidget(self.btn_next_page)

        cat_layout.addLayout(pag_layout)
        self.left_stack.addWidget(catalog_page)

        # Страница 1: Последние загрузки (проверка в папке Forge)
        recent_page = QWidget()
        rec_layout = QVBoxLayout(recent_page)
        rec_layout.setContentsMargins(0, 0, 0, 0)
        rec_layout.setSpacing(6)

        rec_filter_row = QHBoxLayout()
        rec_filter_row.setSpacing(8)
        self.combo_dl_filter = QComboBox()
        self.combo_dl_filter.addItem("Все загрузки", "all")
        self.combo_dl_filter.addItem("✅ Скачано (в папке Forge)", "downloaded")
        self.combo_dl_filter.addItem("⏸ Скачивается / Недокачано", "incomplete")
        self.combo_dl_filter.currentIndexChanged.connect(lambda: self._refresh_recent_downloads())
        rec_filter_row.addWidget(self.combo_dl_filter, stretch=1)

        self.btn_refresh_recent = QPushButton("🔄 Проверить папку Forge")
        self.btn_refresh_recent.clicked.connect(lambda: self._refresh_recent_downloads())
        rec_filter_row.addWidget(self.btn_refresh_recent)
        rec_layout.addLayout(rec_filter_row)

        self.list_downloads = QListWidget()
        self.list_downloads.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self._downloads_scroll_delegate = SmoothScrollDelegate(self.list_downloads)
        self.list_downloads.currentItemChanged.connect(self._on_recent_download_selected)
        rec_layout.addWidget(self.list_downloads, stretch=1)

        self.left_stack.addWidget(recent_page)
        left_layout.addWidget(self.left_stack, stretch=1)
        splitter.addWidget(left_container)

        # Правая панель информации и скачивания
        right_panel = QFrame()
        rp_layout = QVBoxLayout(right_panel)
        rp_layout.setContentsMargins(12, 12, 12, 12)
        rp_layout.setSpacing(8)

        preview_header = QHBoxLayout()
        preview_header.setSpacing(10)

        self.poster_preview_lbl = QLabel()
        self.poster_preview_lbl.setFixedSize(90, 110)
        preview_header.addWidget(self.poster_preview_lbl)

        header_text_box = QVBoxLayout()
        header_text_box.setSpacing(4)

        self.lbl_title = QLabel("Выберите модель")
        self.lbl_title.setStyleSheet("color: #00F0FF; font-size: 14px; font-weight: bold;")
        self.lbl_title.setWordWrap(True)
        header_text_box.addWidget(self.lbl_title)

        self.lbl_meta = QLabel("Архитектура: -- | Размер: --")
        self.lbl_meta.setStyleSheet("color: #38BDF8; font-size: 11px;")
        header_text_box.addWidget(self.lbl_meta)

        self.lbl_triggers = QLabel("Триггеры: нет")
        self.lbl_triggers.setStyleSheet("color: #A78BFA; font-size: 11px;")
        self.lbl_triggers.setWordWrap(True)
        header_text_box.addWidget(self.lbl_triggers)

        preview_header.addLayout(header_text_box, stretch=1)
        rp_layout.addLayout(preview_header)

        self.text_preview = QTextEdit()
        self.text_preview.setReadOnly(True)
        self.text_preview.setPlaceholderText("Описание модели, рекомендованные параметры и промпты...")
        self._preview_scroll_delegate = SmoothScrollDelegate(self.text_preview)
        rp_layout.addWidget(self.text_preview, stretch=1)

        # Блок прогресса скачивания
        self.download_box = QWidget()
        dl_layout = QVBoxLayout(self.download_box)
        dl_layout.setContentsMargins(0, 0, 0, 0)
        dl_layout.setSpacing(4)

        self.dl_status_lbl = QLabel("Готов к скачиванию")
        self.dl_status_lbl.setStyleSheet("color: #38BDF8; font-size: 11px;")
        dl_layout.addWidget(self.dl_status_lbl)

        self.dl_progress_bar = QProgressBar()
        self.dl_progress_bar.setFixedHeight(8)
        self.dl_progress_bar.setRange(0, 100)
        self.dl_progress_bar.setValue(0)
        self.dl_progress_bar.setTextVisible(False)
        dl_layout.addWidget(self.dl_progress_bar)

        self.download_box.setVisible(False)
        rp_layout.addWidget(self.download_box)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_download = QPushButton("Скачать модель в Forge")
        self.btn_download.setObjectName("btn_download")
        self.btn_download.setIcon(FIF.DOWNLOAD.icon())
        self.btn_download.setIconSize(QSize(16, 16))
        self.btn_download.setFixedHeight(38)
        self.btn_download.setEnabled(False)
        self.btn_download.clicked.connect(self._on_download_clicked)
        btn_row.addWidget(self.btn_download, stretch=3)

        self.btn_cancel_dl = QPushButton("✕ Отмена")
        self.btn_cancel_dl.setObjectName("btn_cancel_dl")
        self.btn_cancel_dl.setFixedHeight(38)
        self.btn_cancel_dl.setToolTip("Полная отмена скачивания и удаление недокачанного файла (.part)")
        self.btn_cancel_dl.setVisible(False)
        self.btn_cancel_dl.clicked.connect(self._on_cancel_download_clicked)
        btn_row.addWidget(self.btn_cancel_dl, stretch=1)

        rp_layout.addLayout(btn_row)

        splitter.addWidget(right_panel)
        splitter.setSizes([636, 532])
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 4)

        layout.addWidget(splitter, stretch=1)

    def _on_search_clicked(self, reset_page: bool = True):
        if reset_page:
            self.current_page = 1
            self.current_cursor = None
            self.next_cursor = None
            self.cursor_stack.clear()

        query = self.input_search.text().strip()
        m_type = self.combo_type.currentData()
        base_arch = self.combo_arch.currentData()
        sort = self.combo_sort.currentData()
        nsfw = self.chk_nsfw.isChecked()

        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(True)
        self.btn_search.setEnabled(False)
        self.btn_prev_page.setEnabled(False)
        self.btn_next_page.setEnabled(False)

        if self._search_worker and self._search_worker.isRunning():
            try:
                self._search_worker.results_ready.disconnect()
                self._search_worker.error_occurred.disconnect()
            except Exception:
                pass
            self._search_worker.abort()
            self._search_worker.quit()
            self._search_worker.wait(300)
            if self._search_worker.isRunning():
                try:
                    self._search_worker.setParent(None)
                    _CIVITAI_ORPHANED_WORKERS.append(self._search_worker)
                    self._search_worker.finished.connect(
                        lambda w=self._search_worker: _CIVITAI_ORPHANED_WORKERS.remove(w) if w in _CIVITAI_ORPHANED_WORKERS else None
                    )
                except Exception:
                    pass

        self._search_worker = CivitaiSearchWorker(
            query=query,
            model_type=m_type,
            base_model=base_arch,
            sort=sort,
            nsfw=nsfw,
            page=self.current_page,
            cursor=self.current_cursor,
            parent=self
        )
        self._search_worker.results_ready.connect(self._on_results_ready)
        self._search_worker.error_occurred.connect(self._on_search_error)
        self._search_worker.start()

    def _on_prev_page_clicked(self):
        query = self.input_search.text().strip()
        if query:
            if self.cursor_stack:
                self.current_cursor = self.cursor_stack.pop()
                self.current_page = max(1, self.current_page - 1)
                self._on_search_clicked(reset_page=False)
        else:
            if self.current_page > 1:
                self.current_page -= 1
                self._on_search_clicked(reset_page=False)

    def _on_next_page_clicked(self):
        query = self.input_search.text().strip()
        if query:
            if self.next_cursor is not None:
                self.cursor_stack.append(self.current_cursor)
                self.current_cursor = self.next_cursor
                self.current_page += 1
                self._on_search_clicked(reset_page=False)
        else:
            if self.current_page < self.total_pages:
                self.current_page += 1
                self._on_search_clicked(reset_page=False)

    def _on_results_ready(self, cards: list, total_pages: int, total_items: int, next_cursor: Optional[Any]):
        self.progress_bar.setVisible(False)
        self.btn_search.setEnabled(True)
        self.cards_data = cards
        self.list_results.clear()
        self._cached_thumb_paths.clear()

        self.next_cursor = next_cursor
        query = self.input_search.text().strip()

        if query:
            self.lbl_page_info.setText(f"Стр. {self.current_page}")
            self.btn_prev_page.setEnabled(len(self.cursor_stack) > 0)
            self.btn_next_page.setEnabled(bool(self.next_cursor))
        else:
            self.total_pages = max(1, total_pages)
            self.lbl_page_info.setText(f"Стр. {self.current_page} из {self.total_pages} (найдено: {total_items})")
            self.btn_prev_page.setEnabled(self.current_page > 1)
            self.btn_next_page.setEnabled(self.current_page < self.total_pages or bool(self.next_cursor))

        if self._thumb_worker and self._thumb_worker.isRunning():
            try:
                self._thumb_worker.thumb_loaded.disconnect()
            except Exception:
                pass
            self._thumb_worker.abort()
            self._thumb_worker.quit()
            self._thumb_worker.wait(300)
            if self._thumb_worker.isRunning():
                try:
                    self._thumb_worker.setParent(None)
                    _CIVITAI_ORPHANED_WORKERS.append(self._thumb_worker)
                    self._thumb_worker.finished.connect(
                        lambda w=self._thumb_worker: _CIVITAI_ORPHANED_WORKERS.remove(w) if w in _CIVITAI_ORPHANED_WORKERS else None
                    )
                except Exception:
                    pass

        for c in cards:
            c_name = c["name"]
            short_name = c_name[:15] + ("…" if len(c_name) > 15 else "")
            sz_str = f"{c['size_mb'] / 1024.0:.1f} GB" if c['size_mb'] > 1024 else f"{c['size_mb']:.0f} MB"
            type_tag = "📦" if c["type"] == "Checkpoint" else "⚡"

            item_text = f"{short_name}\n{type_tag} {c['base_model']} • {sz_str}"
            placeholder = render_civitai_poster(None, name=c_name, width=130, height=150)
            item = QListWidgetItem(QIcon(placeholder), item_text)
            self.list_results.addItem(item)

        if cards:
            self._thumb_worker = CivitaiThumbnailsBatchWorker(cards, parent=self)
            self._thumb_worker.thumb_loaded.connect(self._on_thumb_loaded)
            self._thumb_worker.start()

            self.lbl_title.setStyleSheet("color: #00F0FF; font-size: 14px; font-weight: bold;")
            self.list_results.setCurrentRow(0)
        else:
            self.lbl_title.setText("Ничего не найдено")
            self.lbl_title.setStyleSheet("color: #94A3B8; font-size: 14px; font-weight: bold;")
            self.lbl_meta.setText("Попробуйте изменить запрос или фильтры архитектуры.")
            self.poster_preview_lbl.setPixmap(render_civitai_poster(None, name="?", width=90, height=110))
            self.text_preview.clear()
            self.btn_download.setEnabled(False)

    def _on_thumb_loaded(self, row_idx: int, img_path: str):
        self._cached_thumb_paths[row_idx] = img_path
        item = self.list_results.item(row_idx)
        if item and row_idx < len(self.cards_data):
            c_name = self.cards_data[row_idx]["name"]
            poster = render_civitai_poster(img_path, name=c_name, width=130, height=150)
            item.setIcon(QIcon(poster))

        if self.list_results.currentRow() == row_idx and row_idx < len(self.cards_data):
            c_name = self.cards_data[row_idx]["name"]
            preview_pix = render_civitai_poster(img_path, name=c_name, width=90, height=110)
            self.poster_preview_lbl.setPixmap(preview_pix)

    def _on_search_error(self, err: str):
        self.progress_bar.setVisible(False)
        self.btn_search.setEnabled(True)
        self.list_results.clear()
        self.lbl_title.setText("🔌 Ошибка загрузки каталога")
        self.lbl_title.setStyleSheet("color: #FF007F; font-size: 14px; font-weight: bold;")
        self.lbl_meta.setText("Сбой запроса")
        self.text_preview.setPlainText(f"Не удалось получить данные с Civitai:\n{err}")
        self.btn_download.setEnabled(False)

    def _on_card_selected(self, current: Optional[QListWidgetItem]):
        row = self.list_results.currentRow()
        if row < 0 or row >= len(self.cards_data):
            return

        c = self.cards_data[row]
        self.lbl_title.setText(f"{c['name']} ({c['version_name']})")
        self.lbl_title.setStyleSheet("color: #00F0FF; font-size: 14px; font-weight: bold;")

        sz_str = f"{c['size_mb'] / 1024.0:.2f} GB" if c['size_mb'] > 1024 else f"{c['size_mb']:.0f} MB"
        self.lbl_meta.setText(f"Тип: {c['type']} | Архитектура: {c['base_model']} | Размер: {sz_str}")

        triggers = c.get("trained_words") or []
        if triggers:
            self.lbl_triggers.setText(f"🏷️ Триггер-слова: {', '.join(triggers[:6])}")
        else:
            self.lbl_triggers.setText("🏷️ Триггер-слова: не требуются (стандартный чекпоинт)")

        # Рекомендованные параметры из метаданных превью (единый безопасный парсер)
        meta = c.get("meta") or {}
        parsed_meta = parse_civitai_meta(
            meta=meta,
            model_title=c.get("name", ""),
            checkpoint_name=c.get("filename", ""),
            base_model=c.get("base_model", ""),
            trained_words=c.get("trained_words") or [],
        )
        sampler = parsed_meta.get("sampler") or "DPM++ 2M"
        scheduler = parsed_meta.get("scheduler") or "Karras"
        steps = parsed_meta.get("steps") or 25
        cfg = parsed_meta.get("cfg_scale") or 6.0

        clean_desc = clean_civitai_description(c.get("description", ""))
        desc_parts = [
            f"⚙️ Рекомендованные автором параметры:\n• Сэмплер: {sampler} ({scheduler})\n• Шаги: {steps}\n• CFG Scale: {cfg}",
            f"📄 Имя файла: {c['filename']}",
            f"📖 Описание:\n{clean_desc}" if clean_desc else "📖 Описание:\n(описание не указано автором)"
        ]
        self.text_preview.setPlainText("\n\n".join(desc_parts).strip())

        cached_path = self._cached_thumb_paths.get(row)
        pix = render_civitai_poster(cached_path, name=c["name"], width=90, height=110)
        self.poster_preview_lbl.setPixmap(pix)

        self.btn_download.setEnabled(bool(c.get("download_url")))
        save_dir = resolve_civitai_target_dir(c.get("type", "Checkpoint"), custom_target_dir=self.target_dir)
        dest_file = (save_dir / c["filename"]).resolve()
        part_file = dest_file.with_name(f"{c['filename']}.part")

        if self._dl_manager.is_running():
            if self._dl_manager.active_dest and self._dl_manager.active_dest.resolve() == dest_file:
                pct = self._dl_manager.last_percent
                dl_mb = self._dl_manager.last_downloaded_mb
                spd = self._dl_manager.last_speed_mbps
                self.btn_download.setEnabled(True)
                self.btn_download.setIcon(FIF.PAUSE.icon())
                self.btn_download.setText(f" {pct}% • {dl_mb:.1f} MB ({spd:.1f} MB/s)")
                self._set_download_btn_progress(pct)
                self.btn_cancel_dl.setVisible(True)
            else:
                active_name = (self._dl_manager.active_card or {}).get("name") or "другой модели"
                self.btn_download.setEnabled(False)
                self.btn_download.setIcon(FIF.DOWNLOAD.icon())
                self.btn_download.setText(f"Идёт загрузка: {active_name[:28]}")
                self._set_download_btn_progress(None)
                self.btn_cancel_dl.setVisible(False)
            return
        if part_file.is_file() and part_file.stat().st_size > 0:
            part_mb = part_file.stat().st_size / (1024 * 1024)
            total_mb = float(c.get("size_mb") or 0)
            pct = min(99, int((part_mb / total_mb) * 100)) if total_mb > 0 else 0
            self._last_dl_percent = pct
            self.btn_download.setEnabled(bool(c.get("download_url")))
            self.btn_download.setIcon(FIF.PLAY.icon())
            self.btn_download.setText(f"Продолжить ({part_mb:.0f} MB / {sz_str})")
            self._set_download_btn_progress(pct)
            self.btn_cancel_dl.setVisible(True)
        elif dest_file.is_file():
            self._last_dl_percent = 100
            self.btn_download.setEnabled(False)
            self.btn_download.setIcon(FIF.ACCEPT.icon() if hasattr(FIF, "ACCEPT") else FIF.DOWNLOAD.icon())
            self.btn_download.setText(f"✅ Скачано в Forge ({sz_str})")
            self._set_download_btn_progress(None)
            self.btn_cancel_dl.setVisible(False)
        else:
            self._last_dl_percent = 0
            self.btn_download.setEnabled(bool(c.get("download_url")))
            self.btn_download.setIcon(FIF.DOWNLOAD.icon())
            self.btn_download.setText(f"Скачать {c['type']} ({sz_str})")
            self._set_download_btn_progress(None)
            self.btn_cancel_dl.setVisible(False)

    def _switch_left_tab(self, index: int):
        self.left_stack.setCurrentIndex(index)
        self.btn_tab_catalog.setChecked(index == 0)
        self.btn_tab_recent.setChecked(index == 1)
        if index == 1:
            self._refresh_recent_downloads()

    def _refresh_recent_downloads(self):
        active_dest = self._dl_manager.active_dest if self._dl_manager.is_running() else None
        all_entries = collect_recent_civitai_downloads(
            custom_target_dir=self.target_dir,
            active_dest=active_dest,
        )
        flt = self.combo_dl_filter.currentData() if hasattr(self, "combo_dl_filter") else "all"
        if flt == "downloaded":
            filtered = [e for e in all_entries if e["status"] == "downloaded"]
        elif flt == "incomplete":
            filtered = [e for e in all_entries if e["status"] in ("downloading", "incomplete")]
        else:
            filtered = all_entries

        self._recent_downloads = filtered
        self.list_downloads.clear()
        for entry in filtered:
            sz_disk = f"{entry['disk_mb']:.1f} MB"
            if entry["status"] == "downloading":
                badge = "⬇️ Скачивается"
            elif entry["status"] == "incomplete":
                total_str = f" / {entry['size_mb']:.0f} MB" if entry["size_mb"] > 0 else ""
                badge = f"⏸ Недокачано ({sz_disk}{total_str})"
            else:
                badge = f"✅ Скачано ({sz_disk})"
            label = f"{badge}  •  {entry['name']}  [{entry['type']}]  —  {entry['filename']}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self.list_downloads.addItem(item)

        if not filtered:
            empty_item = QListWidgetItem("Список загрузок пуст (в папке Forge ничего не найдено по фильтру).")
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_downloads.addItem(empty_item)

    def _on_recent_download_selected(self, current, previous=None):
        if current is None:
            return
        entry = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, dict):
            return
        self._active_recent_entry = entry

        ver_str = f" ({entry['version_name']})" if entry.get("version_name") else ""
        self.lbl_title.setText(f"{entry['name']}{ver_str}")
        self.lbl_title.setStyleSheet("color: #00F0FF; font-size: 14px; font-weight: bold;")
        total_mb = entry["size_mb"] or entry["disk_mb"]
        sz_str = f"{total_mb / 1024.0:.2f} GB" if total_mb > 1024 else f"{total_mb:.0f} MB"
        self.lbl_meta.setText(f"Тип: {entry['type']} | Архитектура: {entry.get('base_model') or '--'} | Размер: {sz_str}")
        self.lbl_triggers.setText(f"📂 Файл: {entry['dest_path']}")

        status_map = {
            "downloaded": "✅ Скачано и проверено в папке Forge",
            "downloading": "⬇️ Идёт загрузка...",
            "incomplete": "⏸ Недокачано (есть .part в папке Forge — можно продолжить или удалить)",
        }
        self.text_preview.setPlainText(
            f"Статус: {status_map.get(entry['status'], entry['status'])}\n"
            f"На диске: {entry['disk_mb']:.1f} MB\n"
            f"Путь: {entry['dest_path']}\n"
            f"URL загрузки: {'доступен' if entry.get('download_url') else 'не сохранён (найдено напрямую в папке Forge)'}"
        )
        self.poster_preview_lbl.setPixmap(render_civitai_poster(None, name=entry["name"], width=90, height=110))

        dest_resolved = Path(entry["dest_path"]).resolve()
        if self._dl_manager.is_running():
            if self._dl_manager.active_dest and self._dl_manager.active_dest.resolve() == dest_resolved:
                pct = self._dl_manager.last_percent
                dl_mb = self._dl_manager.last_downloaded_mb
                spd = self._dl_manager.last_speed_mbps
                self.btn_download.setEnabled(True)
                self.btn_download.setIcon(FIF.PAUSE.icon())
                self.btn_download.setText(f" {pct}% • {dl_mb:.1f} MB ({spd:.1f} MB/s)")
                self._set_download_btn_progress(pct)
                self.btn_cancel_dl.setVisible(True)
            else:
                active_name = (self._dl_manager.active_card or {}).get("name") or "другой модели"
                self.btn_download.setEnabled(False)
                self.btn_download.setIcon(FIF.DOWNLOAD.icon())
                self.btn_download.setText(f"Идёт загрузка: {active_name[:28]}")
                self._set_download_btn_progress(None)
                self.btn_cancel_dl.setVisible(False)
            return

        if entry["status"] == "downloaded":
            self._last_dl_percent = 100
            self.btn_download.setEnabled(False)
            self.btn_download.setIcon(FIF.ACCEPT.icon() if hasattr(FIF, "ACCEPT") else FIF.DOWNLOAD.icon())
            self.btn_download.setText(f"✅ Скачано в Forge ({sz_str})")
            self._set_download_btn_progress(None)
            self.btn_cancel_dl.setVisible(False)
        else:
            can_resume = bool(entry.get("download_url"))
            pct = min(99, int((entry["disk_mb"] / total_mb) * 100)) if total_mb > 0 else 0
            self._last_dl_percent = pct
            self.btn_download.setEnabled(can_resume)
            self.btn_download.setIcon(FIF.PLAY.icon())
            self.btn_download.setText(
                f"Продолжить ({entry['disk_mb']:.0f} MB / {sz_str})" if can_resume else "Нет ссылки для докачки"
            )
            self._set_download_btn_progress(pct if can_resume else None)
            self.btn_cancel_dl.setVisible(True)

    def _get_active_card(self) -> Optional[Dict[str, Any]]:
        if hasattr(self, "left_stack") and self.left_stack.currentIndex() == 1:
            return self._active_recent_entry
        row = self.list_results.currentRow()
        if 0 <= row < len(self.cards_data):
            return self.cards_data[row]
        return None

    def _set_download_btn_progress(self, percent: Optional[int]):
        """Отрисовывает прогресс-заполнение прямо на фоне кнопки скачивания."""
        if percent is None:
            self.btn_download.setStyleSheet("")
            return
        pct = max(0, min(100, int(percent)))
        stop1 = max(0.001, min(0.998, pct / 100.0))
        stop2 = min(0.999, stop1 + 0.001)
        self.btn_download.setStyleSheet(f"""
            QPushButton#btn_download {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(0, 240, 255, 0.42),
                    stop:{stop1:.3f} rgba(0, 240, 255, 0.35),
                    stop:{stop2:.3f} #00353B,
                    stop:1 #00353B
                );
                border: 1px solid #00F0FF;
                color: #FFFFFF;
                font-weight: bold;
                font-size: 13px;
            }}
            QPushButton#btn_download:hover {{
                border-color: #67E8F9;
            }}
        """)

    def _on_download_clicked(self):
        # Если загрузка уже идёт — ставим на паузу (сохраняя .part для докачки)
        if self._dl_manager.is_running():
            self.btn_download.setEnabled(False)
            self._dl_manager.pause_active(wait_ms=1500)
            self.btn_download.setEnabled(True)
            self.btn_download.setIcon(FIF.PLAY.icon())
            self.btn_download.setText(f"Продолжить ({self._last_dl_percent}%)")
            self.dl_status_lbl.setText("Пауза. Нажмите кнопку для продолжения загрузки.")
            return

        c = self._get_active_card()
        if not c or not c.get("download_url"):
            return
        filename = c["filename"]

        # Папка назначения определяется динамически по типу модели (или берётся сохранённый dest_path для докачки .part)
        existing_dest_raw = c.get("dest_path")
        if existing_dest_raw:
            cand_dest = Path(existing_dest_raw).resolve()
            if cand_dest.with_name(f"{cand_dest.name}.part").is_file():
                dest_file = cand_dest
                save_dir = dest_file.parent
                save_dir.mkdir(parents=True, exist_ok=True)
            else:
                save_dir = resolve_civitai_target_dir(c.get("type", "Checkpoint"), custom_target_dir=self.target_dir)
                save_dir.mkdir(parents=True, exist_ok=True)
                dest_file = (save_dir / filename).resolve()
        else:
            save_dir = resolve_civitai_target_dir(c.get("type", "Checkpoint"), custom_target_dir=self.target_dir)
            save_dir.mkdir(parents=True, exist_ok=True)
            dest_file = (save_dir / filename).resolve()

        m_type_upper = str(c.get("type", "Checkpoint")).strip().upper()
        allowed_exts = (".safetensors", ".pt") if m_type_upper in ("TEXTUALINVERSION", "EMBEDDING", "EMBEDDINGS") else (".safetensors",)
        if dest_file.suffix.lower() not in allowed_exts:
            QMessageBox.critical(
                self,
                "Запрещенный формат модели",
                f"Загрузка файлов с расширением '{dest_file.suffix}' заблокирована в целях безопасности.\n\n"
                f"Разрешенные форматы: {', '.join(allowed_exts)}."
            )
            return

        part_file = dest_file.with_name(f"{filename}.part")
        is_resume = part_file.is_file() and part_file.stat().st_size > 0

        # Предварительная проверка свободного места на диске
        try:
            est_total_bytes = int(float(c.get("size_mb") or 0) * 1024 * 1024)
            existing_bytes = part_file.stat().st_size if is_resume else 0
            if est_total_bytes > existing_bytes:
                needed_bytes = est_total_bytes - existing_bytes
                free_bytes = shutil.disk_usage(save_dir).free
                if free_bytes < needed_bytes + 100 * 1024 * 1024:
                    QMessageBox.warning(
                        self,
                        "Недостаточно места на диске",
                        f"Для загрузки «{c.get('name', filename)}» требуется "
                        f"{needed_bytes / (1024 ** 3):.2f} ГБ (+100 МБ запас), "
                        f"но на диске доступно только {free_bytes / (1024 ** 3):.2f} ГБ.",
                    )
                    return
        except OSError:
            pass

        self.btn_download.setEnabled(True)
        self.btn_download.setIcon(FIF.PAUSE.icon())
        self.btn_download.setText(f"{self._last_dl_percent}% • Докачка..." if is_resume else "0% • Подключение...")
        self._set_download_btn_progress(self._last_dl_percent if is_resume else 0)
        self.btn_cancel_dl.setVisible(True)
        self.download_box.setVisible(True)
        self.dl_status_lbl.setText("Возобновление загрузки..." if is_resume else "Подключение к серверу загрузки...")
        self.dl_progress_bar.setValue(self._last_dl_percent if is_resume else 0)

        record_civitai_download_entry(c, dest_file)
        self._dl_manager.start_download(
            card=c,
            download_url=c["download_url"],
            dest_path=dest_file,
            api_token=self._civitai_api_token or None,
            expected_sha256=c.get("sha256"),
            allowed_extensions=allowed_exts,
        )

    @staticmethod
    def _format_eta(eta_seconds: int) -> str:
        if eta_seconds < 0:
            return ""
        if eta_seconds < 60:
            return f"~{eta_seconds} с"
        if eta_seconds < 3600:
            mins, secs = divmod(eta_seconds, 60)
            return f"~{mins} мин {secs:02d} с"
        hours, rem = divmod(eta_seconds, 3600)
        mins = rem // 60
        return f"~{hours} ч {mins:02d} мин"

    def _on_download_progress(self, percent: int, downloaded_mb: float, speed_mbps: float, eta_seconds: int = -1):
        self._last_dl_percent = percent
        self.dl_progress_bar.setValue(percent)
        eta_str = self._format_eta(eta_seconds)
        eta_suffix = f" • Осталось {eta_str}" if eta_str else ""
        active_name = (self._dl_manager.active_card or {}).get("name") or ""
        name_prefix = f"[{active_name[:26]}] " if active_name else ""
        self.dl_status_lbl.setText(f"{name_prefix}Загрузка: {percent}% • {downloaded_mb:.1f} MB ({speed_mbps:.1f} MB/s){eta_suffix}")
        # Обновляем кнопку паузы, только если пользователь смотрит на ту же модель (или ничего не выбрано)
        cur_card = self._get_active_card()
        is_same_card = True
        if cur_card and self._dl_manager.active_dest is not None:
            cur_dir = resolve_civitai_target_dir(cur_card.get("type", "Checkpoint"), custom_target_dir=self.target_dir)
            cur_dest = (cur_dir / cur_card["filename"]).resolve()
            is_same_card = (cur_dest == self._dl_manager.active_dest.resolve())
        if is_same_card:
            self.btn_download.setIcon(FIF.PAUSE.icon())
            self.btn_download.setText(f" {percent}% • {downloaded_mb:.1f} MB ({speed_mbps:.1f} MB/s)")
            self._set_download_btn_progress(percent)
        if hasattr(self, "left_stack") and self.left_stack.currentIndex() == 1:
            self._refresh_recent_downloads()

    def _on_download_paused(self, percent: int, downloaded_mb: float):
        self._last_dl_percent = percent
        self.dl_progress_bar.setValue(percent)
        self.dl_status_lbl.setText(f"Пауза: {percent}% ({downloaded_mb:.1f} MB сохранено)")
        self.btn_download.setEnabled(True)
        self.btn_download.setIcon(FIF.PLAY.icon())
        self.btn_download.setText(f"Продолжить ({percent}% • {downloaded_mb:.1f} MB)")
        self._set_download_btn_progress(percent)
        if hasattr(self, "left_stack") and self.left_stack.currentIndex() == 1:
            self._refresh_recent_downloads()

    def _connect_dl_manager(self) -> None:
        self._dl_manager.progress_updated.connect(self._on_download_progress)
        self._dl_manager.paused.connect(self._on_download_paused)
        self._dl_manager.finished_successfully.connect(self._on_download_success)
        self._dl_manager.error_occurred.connect(self._on_download_error)

    def _disconnect_dl_manager(self) -> None:
        for sig, slot in (
            (self._dl_manager.progress_updated, self._on_download_progress),
            (self._dl_manager.paused, self._on_download_paused),
            (self._dl_manager.finished_successfully, self._on_download_success),
            (self._dl_manager.error_occurred, self._on_download_error),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass

    def _restore_active_download_ui(self) -> None:
        if not self._dl_manager.is_running():
            return
        pct = self._dl_manager.last_percent
        dl_mb = self._dl_manager.last_downloaded_mb
        spd = self._dl_manager.last_speed_mbps
        eta = self._dl_manager.last_eta_sec
        self._last_dl_percent = pct

        # Восстанавливаем правую карточку активной загрузки, чтобы окно не открывалось с "Выберите модель"
        c = self._dl_manager.active_card
        if isinstance(c, dict) and c:
            ver_str = f" ({c['version_name']})" if c.get("version_name") else ""
            self.lbl_title.setText(f"{c.get('name', 'Загрузка')}{ver_str}")
            self.lbl_title.setStyleSheet("color: #00F0FF; font-size: 14px; font-weight: bold;")
            total_mb = float(c.get("size_mb") or 0)
            sz_str = f"{total_mb / 1024.0:.2f} GB" if total_mb > 1024 else f"{total_mb:.0f} MB"
            self.lbl_meta.setText(f"Тип: {c.get('type', 'Checkpoint')} | Архитектура: {c.get('base_model') or '--'} | Размер: {sz_str}")
            triggers = c.get("trained_words") or []
            if triggers:
                self.lbl_triggers.setText(f"🏷️ Триггер-слова: {', '.join(triggers[:6])}")
            else:
                self.lbl_triggers.setText(f"📄 Файл: {c.get('filename', '')}")
            clean_desc = clean_civitai_description(c.get("description", ""))
            self.text_preview.setPlainText(clean_desc or f"📄 Файл: {c.get('filename', '')}\n⏳ Идёт фоновая загрузка...")
            self.poster_preview_lbl.setPixmap(render_civitai_poster(None, name=c.get("name", "?"), width=90, height=110))

        self.download_box.setVisible(True)
        self.btn_cancel_dl.setVisible(True)
        self.btn_download.setEnabled(True)
        self.dl_progress_bar.setValue(pct)
        eta_str = self._format_eta(eta)
        eta_suffix = f" • Осталось {eta_str}" if eta_str else ""
        active_name = (c or {}).get("name") or ""
        name_prefix = f"[{active_name[:26]}] " if active_name else ""
        self.dl_status_lbl.setText(f"{name_prefix}Загрузка: {pct}% • {dl_mb:.1f} MB ({spd:.1f} MB/s){eta_suffix}")
        self.btn_download.setIcon(FIF.PAUSE.icon())
        self.btn_download.setText(f" {pct}% • {dl_mb:.1f} MB ({spd:.1f} MB/s)")
        self._set_download_btn_progress(pct)

    def _on_cancel_download_clicked(self):
        part_candidates = []
        row = self.list_results.currentRow()
        if 0 <= row < len(self.cards_data):
            c = self.cards_data[row]
            save_dir = resolve_civitai_target_dir(c.get("type", "Checkpoint"), custom_target_dir=self.target_dir)
            part_candidates.append(save_dir / f"{c['filename']}.part")
        if self._active_recent_entry and self._active_recent_entry.get("dest_path"):
            dp_rec = Path(self._active_recent_entry["dest_path"])
            part_candidates.append(dp_rec.with_name(f"{dp_rec.name}.part"))

        self._dl_manager.cancel_active(part_candidates)
        self._last_dl_percent = 0
        self._reset_dl_ui()

    def _on_download_success(self, saved_path: Path, payload: Optional[Dict[str, Any]] = None):
        self._reset_dl_ui()
        if isinstance(payload, dict) and "filename" in payload and "path" in payload:
            model_payload = payload
        else:
            row = self.list_results.currentRow()
            c = payload if isinstance(payload, dict) and payload else (self.cards_data[row] if (0 <= row < len(self.cards_data)) else {})
            model_payload = build_civitai_model_payload(saved_path, c)

        self.model_installed.emit(model_payload)
        try:
            from ui.common.toast_helper import toast_success

            toast_success(
                self,
                "Загрузка завершена",
                f"Модель {saved_path.name} сохранена в папку Forge и добавлена в роутер.",
                duration=4500,
            )
        except Exception:
            pass

    def _load_civitai_api_token(self) -> str:
        try:
            from utils.config_manager import ConfigManager

            cfg = ConfigManager.load_config()
            if isinstance(cfg, dict):
                return decrypt_civitai_token(str(cfg.get("civitai_api_key", "") or ""))
        except Exception:
            pass
        return ""

    def _save_civitai_api_token(self, token: str) -> None:
        clean = (token or "").strip()
        self._civitai_api_token = clean
        stored_val = encrypt_civitai_token(clean) if clean else ""
        try:
            from utils.config_manager import ConfigManager

            ConfigManager.update_setting("civitai_api_key", stored_val)
        except Exception as e:
            logger.warning("[CivitaiCatalog] Не удалось сохранить API-ключ: %s", e)

        # Синхронизируем app_config в памяти (MainWindow / родительских окон),
        # чтобы ShutdownWorker при закрытии приложения не перезатёр config.json старым словарём.
        try:
            from PyQt6.QtWidgets import QApplication

            seen_objs = set()
            candidates = []
            cur = self.parent()
            while cur is not None and id(cur) not in seen_objs:
                seen_objs.add(id(cur))
                candidates.append(cur)
                cur = cur.parent() if hasattr(cur, "parent") else None
            for w in QApplication.topLevelWidgets():
                if id(w) not in seen_objs:
                    candidates.append(w)
            for obj in candidates:
                app_cfg = getattr(obj, "app_config", None)
                if isinstance(app_cfg, dict):
                    app_cfg["civitai_api_key"] = stored_val
        except Exception:
            pass

        self._refresh_api_key_btn()

    def _refresh_api_key_btn(self) -> None:
        if not hasattr(self, "btn_api_key"):
            return
        if self._civitai_api_token:
            self.btn_api_key.setText("🔑 Подключён")
            self.btn_api_key.setToolTip("Аккаунт Civitai подключён (API-ключ сохранён). Нажмите для изменения или удаления.")
            self.btn_api_key.setStyleSheet(
                "QPushButton { background-color: #0B3B3E; border: 1px solid #00F0FF; color: #00F0FF; }"
                "QPushButton:hover { background-color: #115357; color: #FFFFFF; }"
            )
        else:
            self.btn_api_key.setText("🔑 Войти")
            self.btn_api_key.setToolTip("Подключить аккаунт Civitai для скачивания закрытых и 18+ моделей")
            self.btn_api_key.setStyleSheet("")

    def _on_api_key_clicked(self) -> None:
        palette = extract_adaptive_palette(self._resolve_pixmap())
        dlg = FramelessDialog(self)
        dlg.setObjectName("CivitaiAuthDialog")
        dlg.setWindowTitle("Подключение аккаунта Civitai")
        dlg.resize(480, 290)

        tbar = FluentTitleBar(dlg)
        dlg.setTitleBar(tbar)
        dlg.titleBar.setFixedHeight(42)
        if hasattr(dlg.titleBar, "minBtn") and dlg.titleBar.minBtn:
            dlg.titleBar.minBtn.hide()
        if hasattr(dlg.titleBar, "maxBtn") and dlg.titleBar.maxBtn:
            dlg.titleBar.maxBtn.hide()
        if hasattr(dlg.titleBar, "closeBtn") and dlg.titleBar.closeBtn:
            dlg.titleBar.closeBtn.clicked.connect(dlg.reject)

        dlg.setStyleSheet(f"""
            FramelessDialog#CivitaiAuthDialog {{
                background-color: {palette['bg']};
                border: 1px solid {palette['border']};
                border-radius: 12px;
            }}
            FluentTitleBar {{
                background-color: {palette['bg']};
                border-top-left-radius: 12px;
                border-top-right-radius: 12px;
            }}
            FluentTitleBar QLabel {{ color: #F8FAFC; font-weight: 600; font-size: 13px; }}
            QLabel {{ color: #CBD5E1; font-size: 12px; background: transparent; }}
            QLineEdit {{
                background-color: #0A0D14; color: #F8FAFC; border: 1px solid #1E2B42;
                border-radius: 6px; padding: 8px; font-size: 12px;
            }}
            QLineEdit:focus {{ border: 1px solid #00F0FF; }}
            QPushButton {{
                background-color: #172133; color: #E2E8F0; border: 1px solid #283954;
                border-radius: 6px; padding: 7px 14px; font-size: 12px; font-weight: 600;
            }}
            QPushButton:hover {{ background-color: #202D45; border-color: #00F0FF; color: #00F0FF; }}
            QPushButton:checked {{ background-color: #16253D; border-color: #00F0FF; color: #00F0FF; }}
        """)

        root = QVBoxLayout(dlg)
        root.setContentsMargins(20, 52, 20, 18)
        root.setSpacing(12)

        info = QLabel(
            "1. Нажмите «Открыть настройки Civitai» — откроется ваш профиль в браузере.\n"
            "2. Пролистайте вниз до раздела API Keys и нажмите «+ Add API key».\n"
            "3. Вставьте ключ ниже — он сохранится для всех будущих загрузок.",
            dlg,
        )
        info.setWordWrap(True)
        root.addWidget(info)

        btn_open = QPushButton("🌐 Открыть настройки аккаунта Civitai", dlg)
        btn_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://civitai.com/user/account")))
        root.addWidget(btn_open)

        token_edit = QLineEdit(dlg)
        token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        token_edit.setPlaceholderText("Вставьте API-ключ Civitai...")
        token_edit.setText(self._civitai_api_token)
        token_edit.returnPressed.connect(lambda: (self._save_civitai_api_token(token_edit.text()), dlg.accept()))
        root.addWidget(token_edit)

        btn_row = QHBoxLayout()
        btn_clear = QPushButton("Очистить", dlg)
        btn_clear.clicked.connect(lambda: (self._save_civitai_api_token(""), dlg.accept()))
        btn_row.addWidget(btn_clear)
        btn_row.addStretch(1)

        btn_cancel = QPushButton("Отмена", dlg)
        btn_cancel.clicked.connect(dlg.reject)
        btn_row.addWidget(btn_cancel)

        btn_save = QPushButton("Сохранить", dlg)
        btn_save.setDefault(True)
        btn_save.setStyleSheet(
            "QPushButton { background-color: #004D54; border: 1px solid #00F0FF; color: #00F0FF; }"
            "QPushButton:hover { background-color: #00737D; color: #FFFFFF; }"
        )
        btn_save.clicked.connect(lambda: (self._save_civitai_api_token(token_edit.text()), dlg.accept()))
        btn_row.addWidget(btn_save)
        root.addLayout(btn_row)

        dlg.exec()

    def _on_download_error(self, err: str):
        self._reset_dl_ui()
        if "API-токен" in err or "авторизация" in err.lower():
            reply = QMessageBox.question(
                self,
                "Требуется аккаунт Civitai",
                f"{err}\n\nОткрыть окно подключения аккаунта Civitai сейчас?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._on_api_key_clicked()
            return
        QMessageBox.critical(self, "Ошибка загрузки", f"Не удалось завершить загрузку файла:\n{err}")

    def _reset_dl_ui(self):
        self.btn_download.setEnabled(True)
        self.btn_download.setIcon(FIF.DOWNLOAD.icon())
        self._set_download_btn_progress(None)
        self.btn_cancel_dl.setVisible(False)
        self.download_box.setVisible(False)
        self.dl_progress_bar.setValue(0)
        if hasattr(self, "left_stack") and self.left_stack.currentIndex() == 1:
            self._refresh_recent_downloads()
        else:
            row = self.list_results.currentRow()
            if 0 <= row < len(self.cards_data):
                self._on_card_selected(self.list_results.item(row))

    def _stop_all_workers(self):
        """Безопасная остановка поисковых воркеров диалога Civitai. Фоновая загрузка продолжает работать."""
        self._disconnect_dl_manager()
        workers = [self._search_worker, self._thumb_worker]
        for worker in workers:
            if worker is None:
                continue

            # 1) Отключение сигналов от UI
            for sig_name in (
                "results_ready", "error_occurred",
                "thumb_loaded",
            ):
                sig = getattr(worker, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect()
                    except Exception:
                        pass

            # 2) Вызов abort() и quit()
            if hasattr(worker, "abort"):
                try:
                    worker.abort()
                except Exception:
                    pass
            try:
                worker.requestInterruption()
            except Exception:
                pass
            try:
                worker.quit()
            except Exception:
                pass

            # 3) Если поток все еще isRunning(), wait(300). Если не успел — отвязать parent (setParent(None))
            try:
                if worker.isRunning():
                    worker.wait(300)
            except Exception:
                pass

            try:
                if worker.isRunning():
                    worker.setParent(None)
                    _CIVITAI_ORPHANED_WORKERS.append(worker)
                    worker.finished.connect(
                        lambda w=worker: _CIVITAI_ORPHANED_WORKERS.remove(w) if w in _CIVITAI_ORPHANED_WORKERS else None
                    )
            except Exception:
                pass

        self._search_worker = None
        self._thumb_worker = None

    def closeEvent(self, event):
        self._stop_all_workers()
        super().closeEvent(event)

    def reject(self):
        self._stop_all_workers()
        super().reject()

    def accept(self):
        self._stop_all_workers()
        super().accept()

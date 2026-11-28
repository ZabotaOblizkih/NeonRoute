"""
Civitai / Civitai Red Catalog Browser & Chunked Downloader for NeonRoute.
Provides responsive grid browsing, tag/architecture filtering (SD 1.5 / SDXL / Pony),
and safe background streaming downloads directly into SD Forge models directory.
"""

import hashlib
import io
import logging
import time
import urllib.parse
from pathlib import Path
from typing import Optional, List, Dict, Any
from concurrent.futures import ThreadPoolExecutor

import requests
from PIL import Image

from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QPainterPath, QColor
from PyQt6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QComboBox, QCheckBox, QListWidget, QListWidgetItem,
    QTextEdit, QFrame, QSplitter, QMessageBox, QProgressBar, QWidget
)
from qframelesswindow import FramelessDialog
from qfluentwidgets import FluentTitleBar, SmoothScrollDelegate, FluentIcon as FIF

from ui.common.palette_utils import extract_adaptive_palette

from config import DATA_DIR, FORGE_ROOT_DIR
from services.bug_report_service import sanitize_text
from services.civitai_service import clean_civitai_description
from services.model_catalog_service import parse_civitai_meta

logger = logging.getLogger("NeonRoute.CivitaiCatalog")

CIVITAI_CACHE_DIR = DATA_DIR / "cache" / "civitai_thumbs"
CIVITAI_CACHE_DIR.mkdir(parents=True, exist_ok=True)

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
            self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="CivitaiThumb")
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
    progress_updated = pyqtSignal(int, float, float)  # (percent, downloaded_mb, speed_mbps)
    paused = pyqtSignal(int, float)  # (percent, downloaded_mb)
    finished_successfully = pyqtSignal(Path)
    error_occurred = pyqtSignal(str)

    def __init__(self, download_url: str, dest_path: Path, api_token: Optional[str] = None, expected_sha256: Optional[str] = None, allowed_extensions: tuple = (".safetensors",), parent=None):
        super().__init__(parent)
        self.download_url = download_url
        self.dest_path = dest_path
        self.api_token = api_token.strip() if api_token else None
        self.expected_sha256 = expected_sha256.strip().lower() if expected_sha256 else None
        self.allowed_extensions = tuple(ext.lower() for ext in allowed_extensions)
        self._is_aborted = False
        self._is_paused = False
        self._session: Optional[requests.Session] = None

    def pause(self):
        self._is_paused = True
        self.requestInterruption()
        if self._session:
            try:
                self._session.close()
            except Exception:
                pass

    def abort(self):
        self._is_aborted = True
        self.requestInterruption()
        if self._session:
            try:
                self._session.close()
            except Exception:
                pass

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
        existing_size = temp_part.stat().st_size if temp_part.is_file() else 0

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        if existing_size > 0:
            headers["Range"] = f"bytes={existing_size}-"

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
            with self._session.get(url, headers=headers, stream=True, timeout=20.0, allow_redirects=True) as resp:
                if self._is_paused:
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
                    raise RuntimeError("Требуется авторизация Civitai. Укажите API-токен.")

                ctype = (resp.headers.get("content-type") or "").lower()
                if "text/html" in ctype:
                    raise RuntimeError("Сервер Civitai вернул HTML-страницу вместо файла модели (возможно, требуется API-токен).")

                if resp.status_code == 416 and existing_size > 0:
                    downloaded = existing_size
                    total_size = existing_size
                else:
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

                    chunk_size = 1024 * 1024  # 1 MB chunk (zero RAM bloating)
                    start_time = time.time()
                    last_time = start_time
                    last_downloaded = downloaded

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
                                    percent = int((downloaded / total_size) * 100) if total_size > 0 else 0
                                    if not (self._is_aborted or self._is_paused or self.isInterruptionRequested()):
                                        self.progress_updated.emit(percent, downloaded / (1024 * 1024), speed_mbps)
                                    last_time = now
                                    last_downloaded = downloaded

            if self._is_paused:
                pct = int((downloaded / total_size) * 100) if total_size > 0 else 0
                self.paused.emit(pct, downloaded / (1024 * 1024))
                return
            if self._is_aborted or self.isInterruptionRequested():
                temp_part.unlink(missing_ok=True)
                return

            # Проверяем полноту скачивания до SHA-256 (при обрыве связи сохраняем .part для докачки)
            actual_size = temp_part.stat().st_size if temp_part.is_file() else 0
            if total_size > 0 and actual_size < total_size:
                raise RuntimeError(
                    f"Соединение прервано на {actual_size / (1024 * 1024):.1f} / "
                    f"{total_size / (1024 * 1024):.1f} MB. Нажмите «Продолжить» для докачки."
                )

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
                    temp_part.unlink(missing_ok=True)
                    raise ValueError(f"Контрольная сумма SHA-256 повреждена!\nОжидалось: {self.expected_sha256}\nПолучено: {actual_hash}")

            # 4. Атомарное переименование .part -> целевое имя
            temp_part.replace(self.dest_path)
            if not (self._is_aborted or self._is_paused or self.isInterruptionRequested()):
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


class CivitaiCatalogDialog(FramelessDialog):
    model_installed = pyqtSignal(dict)  # emitted when file is saved and ready for router

    def __init__(self, target_dir: Optional[Path] = None, parent=None):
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
        self._download_worker: Optional[CivitaiDownloadWorker] = None
        self._cached_thumb_paths: Dict[int, str] = {}
        self._last_dl_percent: int = 0

        self._setup_ui()
        self._on_search_clicked(reset_page=True)

    def _resolve_pixmap(self) -> Optional[QPixmap]:
        p = self.parent()
        while p:
            if hasattr(p, "background_pixmap") and p.background_pixmap and not p.background_pixmap.isNull():
                return p.background_pixmap
            if hasattr(p, "window") and hasattr(p.window, "background_pixmap") and p.window.background_pixmap:
                return p.window.background_pixmap
            p = p.parent()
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
            QLineEdit, QComboBox, QTextEdit {{
                background-color: #0A0D14; color: #F8FAFC; border: 1px solid #1E2B42;
                border-radius: 6px; padding: 6px; font-size: 12px;
            }}
            QLineEdit:focus, QComboBox:focus, QTextEdit:focus {{ border: 1px solid #00F0FF; }}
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

        layout.addLayout(filter_bar)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(3)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        # 2. Основная рабочая область
        splitter = QSplitter(Qt.Orientation.Horizontal, self)

        # Сетка карточек слева
        left_container = QWidget()
        left_layout = QVBoxLayout(left_container)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)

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
        left_layout.addWidget(self.list_results, stretch=1)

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

        left_layout.addLayout(pag_layout)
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
        splitter.setSizes([760, 420])
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)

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
        if self._download_worker and self._download_worker.isRunning():
            return

        save_dir = resolve_civitai_target_dir(c.get("type", "Checkpoint"), custom_target_dir=self.target_dir)
        part_file = (save_dir / c["filename"]).with_name(f"{c['filename']}.part")
        if part_file.is_file() and part_file.stat().st_size > 0:
            part_mb = part_file.stat().st_size / (1024 * 1024)
            total_mb = float(c.get("size_mb") or 0)
            pct = min(99, int((part_mb / total_mb) * 100)) if total_mb > 0 else 0
            self._last_dl_percent = pct
            self.btn_download.setIcon(FIF.PLAY.icon())
            self.btn_download.setText(f"Продолжить ({part_mb:.0f} MB / {sz_str})")
            self._set_download_btn_progress(pct)
            self.btn_cancel_dl.setVisible(True)
        else:
            self._last_dl_percent = 0
            self.btn_download.setIcon(FIF.DOWNLOAD.icon())
            self.btn_download.setText(f"Скачать {c['type']} ({sz_str})")
            self._set_download_btn_progress(None)
            self.btn_cancel_dl.setVisible(False)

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
        if self._download_worker and self._download_worker.isRunning():
            self.btn_download.setEnabled(False)
            self._download_worker.pause()
            self._download_worker.wait(1500)
            self.btn_download.setEnabled(True)
            self.btn_download.setIcon(FIF.PLAY.icon())
            self.btn_download.setText(f"Продолжить ({self._last_dl_percent}%)")
            self.dl_status_lbl.setText("Пауза. Нажмите кнопку для продолжения загрузки.")
            return

        row = self.list_results.currentRow()
        if row < 0 or row >= len(self.cards_data):
            return

        c = self.cards_data[row]
        filename = c["filename"]

        # Папка назначения определяется динамически по типу модели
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
        self.btn_download.setEnabled(True)
        self.btn_download.setIcon(FIF.PAUSE.icon())
        self.btn_download.setText(f"{self._last_dl_percent}% • Докачка..." if is_resume else "0% • Подключение...")
        self._set_download_btn_progress(self._last_dl_percent if is_resume else 0)
        self.btn_cancel_dl.setVisible(True)
        self.download_box.setVisible(True)
        self.dl_status_lbl.setText("Возобновление загрузки..." if is_resume else "Подключение к серверу загрузки...")
        self.dl_progress_bar.setValue(self._last_dl_percent if is_resume else 0)

        self._download_worker = CivitaiDownloadWorker(
            download_url=c["download_url"],
            dest_path=dest_file,
            expected_sha256=c.get("sha256"),
            allowed_extensions=allowed_exts,
            parent=self
        )
        self._download_worker.progress_updated.connect(self._on_download_progress)
        self._download_worker.paused.connect(self._on_download_paused)
        self._download_worker.finished_successfully.connect(self._on_download_success)
        self._download_worker.error_occurred.connect(self._on_download_error)
        self._download_worker.start()

    def _on_download_progress(self, percent: int, downloaded_mb: float, speed_mbps: float):
        self._last_dl_percent = percent
        self.dl_progress_bar.setValue(percent)
        self.dl_status_lbl.setText(f"Загрузка: {percent}% • {downloaded_mb:.1f} MB ({speed_mbps:.1f} MB/s)")
        self.btn_download.setIcon(FIF.PAUSE.icon())
        self.btn_download.setText(f"{percent}% • {downloaded_mb:.1f} MB ({speed_mbps:.1f} MB/s)")
        self._set_download_btn_progress(percent)

    def _on_download_paused(self, percent: int, downloaded_mb: float):
        self._last_dl_percent = percent
        self.dl_progress_bar.setValue(percent)
        self.dl_status_lbl.setText(f"Пауза: {percent}% ({downloaded_mb:.1f} MB сохранено)")
        self.btn_download.setEnabled(True)
        self.btn_download.setIcon(FIF.PLAY.icon())
        self.btn_download.setText(f"Продолжить ({percent}% • {downloaded_mb:.1f} MB)")
        self._set_download_btn_progress(percent)

    def _on_cancel_download_clicked(self):
        part_candidates = []
        if self._download_worker is not None and getattr(self._download_worker, "dest_path", None):
            dp = Path(self._download_worker.dest_path)
            part_candidates.append(dp.with_name(f"{dp.name}.part"))

        row = self.list_results.currentRow()
        if 0 <= row < len(self.cards_data):
            c = self.cards_data[row]
            save_dir = resolve_civitai_target_dir(c.get("type", "Checkpoint"), custom_target_dir=self.target_dir)
            part_candidates.append(save_dir / f"{c['filename']}.part")

        if self._download_worker and self._download_worker.isRunning():
            for sig_name in ("progress_updated", "paused", "finished_successfully", "error_occurred"):
                sig = getattr(self._download_worker, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect()
                    except Exception:
                        pass
            self._download_worker.abort()
            self._download_worker.quit()
            self._download_worker.wait(500)
            if self._download_worker.isRunning():
                try:
                    self._download_worker.setParent(None)
                    _CIVITAI_ORPHANED_WORKERS.append(self._download_worker)
                    self._download_worker.finished.connect(
                        lambda w=self._download_worker: _CIVITAI_ORPHANED_WORKERS.remove(w) if w in _CIVITAI_ORPHANED_WORKERS else None
                    )
                except Exception:
                    pass
        self._download_worker = None
        self._last_dl_percent = 0

        for part_path in part_candidates:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass

        self._reset_dl_ui()

    def _on_download_success(self, saved_path: Path):
        self._reset_dl_ui()
        row = self.list_results.currentRow()
        c = self.cards_data[row] if (0 <= row < len(self.cards_data)) else {}

        meta = c.get("meta") or {}
        triggers = c.get("trained_words") or []
        parsed_meta = parse_civitai_meta(
            meta=meta,
            model_title=c.get("name", ""),
            checkpoint_name=saved_path.name,
            base_model=c.get("base_model", ""),
            trained_words=triggers,
        )
        desc_text = f"{c.get('name', '')}. Теги: {', '.join(triggers[:8])}" if triggers else c.get('name', '')

        cleaned_c_desc = clean_civitai_description(c.get("description", ""))
        final_desc = cleaned_c_desc if cleaned_c_desc else desc_text

        model_payload = {
            "id": c.get("id"),
            "name": c.get("name"),
            "filename": saved_path.name,
            "path": str(saved_path),
            "type": c.get("type"),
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

        self.model_installed.emit(model_payload)
        QMessageBox.information(
            self,
            "Загрузка завершена",
            f"Модель успешно сохранена в папку Forge:\n{saved_path.name}\n\nОна автоматически зарегистрирована в роутере!"
        )
        self.accept()

    def _on_download_error(self, err: str):
        self._reset_dl_ui()
        QMessageBox.critical(self, "Ошибка загрузки", f"Не удалось завершить загрузку файла:\n{err}")

    def _reset_dl_ui(self):
        self.btn_download.setEnabled(True)
        self.btn_download.setIcon(FIF.DOWNLOAD.icon())
        self._set_download_btn_progress(None)
        self.btn_cancel_dl.setVisible(False)
        self.download_box.setVisible(False)
        self.dl_progress_bar.setValue(0)
        row = self.list_results.currentRow()
        if 0 <= row < len(self.cards_data):
            self._on_card_selected(self.list_results.item(row))

    def _stop_all_workers(self):
        """Безопасная остановка всех рабочих потоков диалога Civitai."""
        workers = [self._search_worker, self._thumb_worker, self._download_worker]
        for worker in workers:
            if worker is None:
                continue

            # 1) Отключение сигналов от UI
            for sig_name in (
                "results_ready", "error_occurred",
                "thumb_loaded",
                "progress_updated", "paused", "finished_successfully"
            ):
                sig = getattr(worker, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect()
                    except Exception:
                        pass

            # 2) Для загрузчика при закрытии окна вызываем pause(), чтобы сохранить .part для докачки
            if worker is self._download_worker and hasattr(worker, "pause"):
                try:
                    worker.pause()
                except Exception:
                    pass
            elif hasattr(worker, "abort"):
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
        self._download_worker = None

    def closeEvent(self, event):
        self._stop_all_workers()
        super().closeEvent(event)

    def reject(self):
        self._stop_all_workers()
        super().reject()

    def accept(self):
        self._stop_all_workers()
        super().accept()

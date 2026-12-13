"""
Settings Dialog for NeonRoute.
Modern PyQt-Fluent-Widgets (qfluentwidgets) multi-page settings window.
Refactored from legacy cascade popup menu into a unified Windows 11 Fluent Design window:
- Left-side collapsible NavigationInterface with smooth animation (48px <-> 210px)
- Top-right standard FluentTitleBar close button (min/max buttons hidden for dialog)
- Right-side QStackedWidget with SettingCardGroup and SettingCard components
- FontZoomCard inheriting from SettingCard for seamless visual consistency
- Dynamic Adaptive Palette (Material You / Fluent Tint): automatically adjusts window,
  card, and button colors to match the active wallpaper of MainWindow
- Complete CSS isolation preventing global QWidget {#0A0D14} color leaks
- Seamless delegation to MainWindow methods
"""

import os
from typing import TYPE_CHECKING, Optional, Dict, Any

from PyQt6.QtCore import Qt, QPoint, QSize, QThread, pyqtSignal
from PyQt6.QtGui import QFont, QCursor, QColor, QPixmap, QImage
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QStackedWidget,
    QLabel,
    QFrame,
    QSizePolicy,
)
from qframelesswindow import FramelessDialog
from qfluentwidgets import (
    FluentTitleBar,
    NavigationInterface,
    NavigationItemPosition,
    SingleDirectionScrollArea,
    SettingCardGroup,
    SettingCard,
    PushSettingCard,
    SwitchSettingCard,
    ComboBox,
    EditableComboBox,
    LineEdit,
    PasswordLineEdit,
    SearchLineEdit,
    SegmentedWidget,
    PushButton,
    PrimaryPushButton,
    TitleLabel,
    SubtitleLabel,
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    IconWidget,
)

from ui.common.icon_utils import SafeFIF
from ui.common.palette_utils import extract_adaptive_palette
from ui.common.toast_helper import show_toast
from config import HISTORY_DIR, APP_VERSION

if TYPE_CHECKING:
    from ui.main_window import MainWindow


CLOUD_PROVIDER_PRESETS = [
    ("openrouter", "OpenRouter", "https://openrouter.ai/api/v1"),
    ("openai", "OpenAI", "https://api.openai.com/v1"),
    ("deepseek", "DeepSeek", "https://api.deepseek.com/v1"),
    ("groq", "Groq", "https://api.groq.com/openai/v1"),
    ("gemini", "Google Gemini AI Studio", "https://generativelanguage.googleapis.com/v1beta/openai"),
    ("mistral", "Mistral AI", "https://api.mistral.ai/v1"),
    ("custom", "Custom (OpenAI-compatible)", ""),
]

CLOUD_CONTEXT_PRESETS = [
    ("16K (16 384)", 16384),
    ("32K (32 768)", 32768),
    ("64K (65 536)", 65536),
    ("128K (131 072)", 131072),
    ("200K (200 000)", 200000),
    ("1M (1 048 576)", 1048576),
]

CURATED_FREE_CLOUD_MODELS = [
    {
        "model_id": "gemini-3.5-flash-lite",
        "display_name": "Google: Gemini 3.5 Flash-Lite (AI Studio Free Tier)",
        "context_length": 1048576,
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "gemini-flash-latest",
        "display_name": "Google: Gemini Flash Latest (AI Studio Free Tier)",
        "context_length": 1048576,
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "gemini-3.8-flash",
        "display_name": "Google: Gemini 3.8 Flash (AI Studio Free Tier)",
        "context_length": 1048576,
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "gemma-4-26b-a4b-it",
        "display_name": "Google: Gemma 4 26B A4B IT (AI Studio Free Tier)",
        "context_length": 262144,
        "provider_label": "Google Gemini AI Studio",
        "preset": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "llama-3.3-70b-versatile",
        "display_name": "Meta: Llama 3.3 70B Versatile (Groq Free Tier)",
        "context_length": 131072,
        "provider_label": "Groq",
        "preset": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "qwen/qwen3-32b",
        "display_name": "Qwen: Qwen3 32B (Groq Free Tier)",
        "context_length": 131072,
        "provider_label": "Groq",
        "preset": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "requires_key": True,
        "is_free": True,
    },
    {
        "model_id": "mistral-small-latest",
        "display_name": "Mistral: Mistral Small Latest (Free Tier)",
        "context_length": 128000,
        "provider_label": "Mistral AI",
        "preset": "mistral",
        "base_url": "https://api.mistral.ai/v1",
        "requires_key": True,
        "is_free": True,
    },
]


def _detect_cloud_key_provider_mismatch(base_url: str, api_key: str) -> Optional[str]:
    """Проверяет явное несоответствие формата API-ключа и выбранного Base URL."""
    url = (base_url or "").strip().lower()
    key = (api_key or "").strip()
    if not url or not key:
        return None
    if key.startswith(("AQ.", "AIza")) and "generativelanguage.googleapis.com" not in url:
        return (
            "Введён ключ Google AI Studio (AQ./AIza...), но выбран другой провайдер/URL "
            f"({base_url}). Переключите провайдера на «Google Gemini AI Studio» или введите ключ выбранного сервиса."
        )
    if key.startswith("sk-or-") and "openrouter.ai" not in url:
        return (
            "Введён ключ OpenRouter (sk-or-...), но выбран другой провайдер/URL "
            f"({base_url}). Переключите провайдера на «OpenRouter» или введите ключ выбранного сервиса."
        )
    if key.startswith("gsk_") and "groq.com" not in url:
        return (
            "Введён ключ Groq (gsk_...), но выбран другой провайдер/URL "
            f"({base_url}). Переключите провайдера на «Groq» или введите ключ выбранного сервиса."
        )
    return None


def _is_zero_price(val) -> bool:
    if val is None or val == "":
        return False
    try:
        return float(val) == 0.0
    except (ValueError, TypeError):
        return str(val).strip() == "0"


def parse_openrouter_free_models(payload: Any) -> list:
    """
    Извлекает бесплатные модели из ответа OpenRouter GET /api/v1/models:
    фильтр: id.endswith(':free') ИЛИ (pricing.prompt == 0 и pricing.completion == 0).
    """
    raw_list = payload.get("data", []) if isinstance(payload, dict) else []
    results = []
    seen = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
        is_free_id = mid.endswith(":free")
        is_zero_pricing = bool(
            pricing
            and _is_zero_price(pricing.get("prompt"))
            and _is_zero_price(pricing.get("completion"))
        )
        if not (is_free_id or is_zero_pricing):
            continue

        seen.add(mid)
        display_name = str(item.get("name") or mid).strip() or mid
        try:
            ctx_len = max(4096, int(item.get("context_length") or 32768))
        except (ValueError, TypeError):
            ctx_len = 32768

        results.append({
            "model_id": mid,
            "display_name": display_name,
            "context_length": ctx_len,
            "provider_label": "OpenRouter",
            "preset": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "requires_key": True,
            "is_free": True,
        })
    return results


class FreeCloudModelsWorker(QThread):
    """Фоновый QThread(parent=None) для поиска бесплатных моделей OpenRouter и других free-tier API."""

    finished_sig = pyqtSignal(bool, list, str)

    def __init__(
        self,
        preset: str = "openrouter",
        base_url: str = "",
        api_key: str = "",
        timeout: float = 10.0,
    ):
        super().__init__(parent=None)
        self._preset = (preset or "openrouter").strip().lower()
        self._base_url = (base_url or "").strip().rstrip("/")
        self._api_key = (api_key or "").strip()
        self._timeout = float(timeout)

    def run(self):
        if self.isInterruptionRequested():
            return

        import requests
        collected = []
        seen_keys = set()
        notes = []
        openrouter_ok = False

        def _append_entry(entry: dict):
            key = (str(entry.get("preset") or "").lower(), str(entry.get("model_id") or "").strip())
            if key[1] and key not in seen_keys:
                seen_keys.add(key)
                collected.append(dict(entry))

        # 1. Публичный каталог OpenRouter (работает без ключа и с ключом)
        try:
            or_headers = {"Accept": "application/json"}
            if self._preset == "openrouter" and self._api_key:
                or_headers["Authorization"] = f"Bearer {self._api_key}"
            resp = requests.get(
                "https://openrouter.ai/api/v1/models",
                headers=or_headers,
                timeout=self._timeout,
            )
            if self.isInterruptionRequested():
                return
            if resp.status_code == 200:
                or_models = parse_openrouter_free_models(resp.json())
                for entry in or_models:
                    _append_entry(entry)
                openrouter_ok = True
                notes.append(f"OpenRouter: {len(or_models)}")
            else:
                notes.append(f"OpenRouter HTTP {resp.status_code}")
        except Exception:
            notes.append("OpenRouter недоступен")

        if self.isInterruptionRequested():
            return

        curated_by_id = {m["model_id"]: m for m in CURATED_FREE_CLOUD_MODELS}

        # 2. Доп. опрос активного free-tier провайдера при наличии ключа
        if self._preset in ("groq", "gemini", "mistral", "custom") and self._api_key and self._base_url:
            try:
                prov_resp = requests.get(
                    f"{self._base_url}/models",
                    headers={"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"},
                    timeout=self._timeout,
                )
                if self.isInterruptionRequested():
                    return
                if prov_resp.status_code == 200:
                    pdata = prov_resp.json()
                    raw_items = pdata.get("data", []) if isinstance(pdata, dict) else []
                    added_prov = 0
                    for item in raw_items:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        raw_id = str(item["id"]).strip()
                        clean_id = raw_id.removeprefix("models/")
                        cur_meta = curated_by_id.get(clean_id) or curated_by_id.get(raw_id)
                        disp = (
                            str(item.get("displayName") or item.get("name") or "").strip()
                            or (cur_meta["display_name"] if cur_meta else clean_id)
                        )
                        try:
                            ctx_val = int(
                                item.get("context_window")
                                or item.get("inputTokenLimit")
                                or item.get("context_length")
                                or (cur_meta["context_length"] if cur_meta else 65536)
                            )
                        except (ValueError, TypeError):
                            ctx_val = 65536
                        prov_lbl = (
                            cur_meta["provider_label"]
                            if cur_meta
                            else next(
                                (lbl for pid, lbl, _ in CLOUD_PROVIDER_PRESETS if pid == self._preset),
                                self._preset.upper(),
                            )
                        )
                        _append_entry({
                            "model_id": clean_id,
                            "display_name": disp,
                            "context_length": max(4096, ctx_val),
                            "provider_label": prov_lbl,
                            "preset": self._preset,
                            "base_url": self._base_url,
                            "requires_key": True,
                            "is_free": True,
                        })
                        added_prov += 1
                    notes.append(f"{self._preset}: {added_prov}")
            except Exception:
                pass

        # 3. Курируемый справочник бесплатных эндпоинтов (Gemini AI Studio, Groq, Mistral)
        for cur in CURATED_FREE_CLOUD_MODELS:
            _append_entry(cur)

        summary = f"Найдено бесплатных моделей: {len(collected)} ({', '.join(notes)})" if notes else f"Бесплатных моделей: {len(collected)}"
        self.finished_sig.emit(openrouter_ok or bool(collected), collected, summary)


class _CloudModelsFetchWorker(QThread):
    """Фоновый QThread(parent=None) для проверки подключения и загрузки списка моделей /models."""

    finished_sig = pyqtSignal(bool, list, str)

    def __init__(self, base_url: str, api_key: str, timeout: float = 10.0):
        super().__init__(parent=None)
        self._base_url = (base_url or "").strip().rstrip("/")
        self._api_key = (api_key or "").strip()
        self._timeout = float(timeout)
        self.fetched_meta: Dict[str, Dict[str, Any]] = {}

    def run(self):
        if self.isInterruptionRequested():
            return
        if not self._base_url or not (
            self._base_url.startswith("https://") or self._base_url.startswith("http://")
        ):
            self.finished_sig.emit(False, [], "Укажите корректный Base URL (http:// или https://).")
            return
        if not self._api_key:
            self.finished_sig.emit(False, [], "Введите API-ключ для проверки подключения.")
            return

        import requests
        endpoint = f"{self._base_url}/models"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        try:
            resp = requests.get(endpoint, headers=headers, timeout=self._timeout)
            if self.isInterruptionRequested():
                return
            if resp.status_code in (401, 403):
                self.finished_sig.emit(
                    False,
                    [],
                    f"Ошибка авторизации (HTTP {resp.status_code}): проверьте API-ключ.",
                )
                return
            if resp.status_code == 429:
                self.finished_sig.emit(False, [], "Превышен лимит запросов (HTTP 429). Повторите позже.")
                return
            if resp.status_code != 200:
                self.finished_sig.emit(
                    False,
                    [],
                    f"Сервер вернул HTTP {resp.status_code}. Вы можете указать Model ID вручную.",
                )
                return

            payload = resp.json()
            raw_list = payload.get("data", []) if isinstance(payload, dict) else []
            models = []
            for item in raw_list:
                if isinstance(item, dict) and item.get("id"):
                    raw_mid = str(item["id"]).strip()
                    mid = raw_mid[7:] if raw_mid.startswith("models/") else raw_mid
                    if mid and mid not in models:
                        models.append(mid)
                        disp = str(item.get("name") or item.get("displayName") or mid).strip() or mid
                        try:
                            ctx_v = int(item.get("context_length") or item.get("context_window") or 0)
                        except (ValueError, TypeError):
                            ctx_v = 0
                        self.fetched_meta[mid] = {"display_name": disp, "context_length": ctx_v}
            if not models:
                self.finished_sig.emit(
                    True,
                    [],
                    "Подключение успешно, но список /models пуст. Введите Model ID вручную.",
                )
                return
            self.finished_sig.emit(True, models, f"Подключение успешно: загружено моделей — {len(models)}.")
        except requests.exceptions.Timeout:
            self.finished_sig.emit(False, [], "Таймаут подключения к облачному API (10 с).")
        except requests.exceptions.ConnectionError:
            self.finished_sig.emit(False, [], "Не удалось подключиться к указанному Base URL.")
        except Exception as exc:
            msg = str(exc)
            try:
                from services.bug_report_service import sanitize_text
                msg = sanitize_text(msg)
            except Exception:
                pass
            self.finished_sig.emit(False, [], f"Ошибка проверки подключения: {msg[:180]}")


class FontZoomCard(SettingCard):
    """
    Полноценная карточка настройки масштаба шрифта чата.
    Наследуется от SettingCard для идеального визуального единообразия с остальными карточками.
    """

    def __init__(self, parent=None):
        super().__init__(
            icon=FIF.ZOOM if hasattr(FIF, "ZOOM") else FIF.FONT,
            title="Масштаб шрифта чата",
            content="Быстрое масштабирование текста сообщений (Ctrl +, Ctrl -, Ctrl 0)",
            parent=parent,
        )
        self.btn_zoom_out = PushButton("Мельче (Ctrl -)", self)
        self.btn_zoom_out.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        self.btn_zoom_reset = PushButton("Сброс (13 pt)", self)
        self.btn_zoom_reset.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        self.btn_zoom_in = PushButton("Крупнее (Ctrl +)", self)
        self.btn_zoom_in.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        self.hBoxLayout.addWidget(self.btn_zoom_out)
        self.hBoxLayout.addSpacing(6)
        self.hBoxLayout.addWidget(self.btn_zoom_reset)
        self.hBoxLayout.addSpacing(6)
        self.hBoxLayout.addWidget(self.btn_zoom_in)
        self.hBoxLayout.addSpacing(16)


class SettingsDialog(FramelessDialog):
    """
    Современное окно параметров и настроек NeonRoute в стиле Fluent Design.
    """

    ROUTE_SYSTEM = "system"
    ROUTE_APPEARANCE = "appearance"
    ROUTE_DIALOGS = "dialogs"
    ROUTE_HELP = "help"
    ROUTE_CLOUD = "cloud"

    def __init__(self, parent: Optional[QWidget] = None):
        # Изолируем owner HWND от MainWindow (как в ImagePreviewDialog), чтобы
        # FramelessDialog не ломал DWM-композицию главного окна при сворачивании.
        super().__init__(parent=None)
        self.window = parent
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowTitle("Параметры и настройки")
        self.resize(920, 640)
        self.setMinimumSize(780, 520)

        # 1. Custom Fluent TitleBar (кнопка закрытия [X] в правом верхнем углу)
        title_bar = FluentTitleBar(self)
        self.setTitleBar(title_bar)
        self.titleBar.setFixedHeight(46)
        # Для модального диалога скрываем свертывание и развертывание, оставляем только [X] справа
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
            self.titleBar.closeBtn.clicked.connect(self.reject)

        # 2. Мягкая и гармоничная эстетика Fluent Soft Slate / Dark Mica с адаптивной палитрой
        self.setObjectName("SettingsDialog")
        self._current_palette: Dict[str, str] = {}
        self.update_adaptive_palette()

        self._setup_ui()

    def update_adaptive_palette(self):
        """
        Адаптирует цветовую палитру окна, карточек и кнопок под активные обои главного окна.
        """
        pixmap = getattr(self.window, "background_pixmap", None)
        if not pixmap and hasattr(self.window, "_bg_render_cache"):
            pixmap = getattr(self.window, "_bg_render_cache", None)

        palette = extract_adaptive_palette(pixmap)
        self._current_palette = palette

        self.setStyleSheet(f"""
            SettingsDialog#SettingsDialog {{
                background-color: {palette['bg']};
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
            QWidget#SettingsBodyWidget {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            NavigationInterface, NavigationPanel {{
                background-color: {palette['nav']};
                border: none;
                border-right: 1px solid {palette['border']};
                border-bottom-left-radius: 14px;
            }}
            #SettingsDialog QWidget {{
                background-color: transparent;
                color: #E2E8F0;
            }}
            #SettingsDialog QScrollArea,
            #SettingsDialog SingleDirectionScrollArea,
            #SettingsDialog QStackedWidget {{
                background-color: transparent;
                border: none;
            }}
            SettingCardGroup {{
                background-color: transparent;
            }}
            SettingCardGroup > QLabel {{
                color: {palette['group_title']};
                font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
                font-size: 14px;
                font-weight: 600;
                margin-top: 6px;
                margin-bottom: 6px;
            }}
            SettingCard, PushSettingCard, SwitchSettingCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            SettingCard:hover, PushSettingCard:hover, SwitchSettingCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            SettingCard QLabel#titleLabel, PushSettingCard QLabel#titleLabel, SwitchSettingCard QLabel#titleLabel {{
                color: {palette['text_primary']};
                font-weight: 600;
                font-size: 13px;
            }}
            SettingCard QLabel#contentLabel, PushSettingCard QLabel#contentLabel, SwitchSettingCard QLabel#contentLabel {{
                color: {palette['text_secondary']};
                font-size: 12px;
            }}
            SettingCard QPushButton, PushSettingCard QPushButton, PushButton, PrimaryPushButton {{
                background-color: {palette['btn']};
                border: 1px solid {palette['btn_border']};
                border-radius: 6px;
                color: #F8FAFC;
                font-weight: 500;
                font-size: 12px;
                padding: 4px 14px;
            }}
            SettingCard QPushButton:hover, PushSettingCard QPushButton:hover, PushButton:hover, PrimaryPushButton:hover {{
                background-color: {palette['btn_hover']};
                border-color: {palette['btn_hover']};
                color: {palette['btn_hover_text']};
                font-weight: 600;
            }}
            SettingCard QPushButton:pressed, PushSettingCard QPushButton:pressed, PushButton:pressed, PrimaryPushButton:pressed {{
                background-color: {palette['card_hover']};
                border-color: {palette['border']};
                color: #F8FAFC;
            }}
            #SettingsDialog LineEdit,
            #SettingsDialog PasswordLineEdit,
            #SettingsDialog SearchLineEdit,
            #SettingsDialog ComboBox,
            #SettingsDialog EditableComboBox {{
                background-color: {palette['bg']};
                color: {palette['text_primary']};
                border: 1px solid {palette['card_border']};
                border-radius: 6px;
                padding: 4px 10px;
                min-height: 28px;
                font-size: 12px;
            }}
            #SettingsDialog LineEdit:focus,
            #SettingsDialog PasswordLineEdit:focus,
            #SettingsDialog SearchLineEdit:focus,
            #SettingsDialog ComboBox:focus,
            #SettingsDialog EditableComboBox:focus {{
                border-color: {palette['accent']};
            }}
            #SettingsDialog QFrame.FreeModelCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
            }}
            #SettingsDialog QFrame.FreeModelCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['accent']};
            }}
            NavigationToolButton {{
                background-color: transparent;
                border: none;
                border-radius: 5px;
            }}
            NavigationToolButton:hover {{
                background-color: {palette['card_hover']};
            }}
        """)

    def _setup_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Контейнер содержимого под шапкой FluentTitleBar
        body_widget = QWidget(self)
        body_widget.setObjectName("SettingsBodyWidget")
        body_layout = QHBoxLayout(body_widget)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        # --- 1. Левая панель навигации (NavigationInterface со складной анимацией) ---
        self.nav_panel = NavigationInterface(
            body_widget,
            showMenuButton=True,
            showReturnButton=False,
            collapsible=True
        )
        self.nav_panel.setExpandWidth(210)
        self.nav_panel.setMinimumExpandWidth(500)
        self.nav_panel.panel.expand(useAni=False)
        body_layout.addWidget(self.nav_panel)

        # --- 2. Правая рабочая область (QStackedWidget со скроллами) ---
        self.stacked_widget = QStackedWidget(body_widget)
        body_layout.addWidget(self.stacked_widget, 1)

        root_layout.addWidget(self.titleBar)
        root_layout.addWidget(body_widget, 1)

        # Построение 5 разделов
        self._build_system_page()
        self._build_appearance_page()
        self._build_dialogs_page()
        self._build_help_page()
        self._build_cloud_page()

        # Регистрация элементов навигации
        self.nav_panel.addItem(
            routeKey=self.ROUTE_SYSTEM,
            icon=FIF.SETTING,
            text="Система",
            onClick=lambda: self.switch_to_page(0)
        )
        self.nav_panel.addItem(
            routeKey=self.ROUTE_APPEARANCE,
            icon=FIF.BRUSH,
            text="Оформление",
            onClick=lambda: self.switch_to_page(1)
        )
        self.nav_panel.addItem(
            routeKey=self.ROUTE_DIALOGS,
            icon=FIF.CHAT,
            text="Диалоги",
            onClick=lambda: self.switch_to_page(2)
        )
        self.nav_panel.addItem(
            routeKey=self.ROUTE_HELP,
            icon=FIF.HELP,
            text="Справка",
            onClick=lambda: self.switch_to_page(3)
        )
        self.nav_panel.addItem(
            routeKey=self.ROUTE_CLOUD,
            icon=FIF.CLOUD if hasattr(FIF, "CLOUD") else FIF.GLOBE,
            text="Настройка облачных моделей",
            onClick=lambda: self.switch_to_page(4)
        )

        # Выбираем первую категорию по умолчанию
        self.switch_to_page(0)

    def switch_to_page(self, index: int):
        """Переключает стек страниц и активный пункт навигации."""
        if 0 <= index < self.stacked_widget.count():
            self.stacked_widget.setCurrentIndex(index)
            keys = [
                self.ROUTE_SYSTEM,
                self.ROUTE_APPEARANCE,
                self.ROUTE_DIALOGS,
                self.ROUTE_HELP,
                self.ROUTE_CLOUD,
            ]
            if index < len(keys):
                self.nav_panel.setCurrentItem(keys[index])

    def showEvent(self, event):
        super().showEvent(event)
        # Гарантируем видимость кнопки закрытия в правом верхнем углу
        if hasattr(self, "titleBar") and self.titleBar:
            if hasattr(self.titleBar, "minBtn") and self.titleBar.minBtn:
                self.titleBar.minBtn.hide()
            if hasattr(self.titleBar, "maxBtn") and self.titleBar.maxBtn:
                self.titleBar.maxBtn.hide()
            if hasattr(self.titleBar, "closeBtn") and self.titleBar.closeBtn:
                self.titleBar.closeBtn.setVisible(True)

        # Актуализируем адаптивную палитру при показе
        self.update_adaptive_palette()

        if not getattr(self, "_shown_once", False):
            self._shown_once = True
            ref_win = self.window
            if ref_win is not None:
                try:
                    parent_geom = ref_win.geometry()
                    x = parent_geom.x() + (parent_geom.width() - self.width()) // 2
                    y = parent_geom.y() + (parent_geom.height() - self.height()) // 2
                    self.move(max(20, x), max(20, y))
                except Exception:
                    pass
            else:
                from PyQt6.QtWidgets import QApplication
                screen = self.screen() or QApplication.primaryScreen()
                if screen:
                    avail = screen.availableGeometry()
                    geo = self.frameGeometry()
                    geo.moveCenter(avail.center())
                    self.move(geo.topLeft())

    def _stop_cloud_worker(self):
        for attr in ("_cloud_fetch_worker", "_free_models_worker"):
            worker = getattr(self, attr, None)
            if worker is not None:
                try:
                    if worker.isRunning():
                        worker.requestInterruption()
                        worker.quit()
                        worker.wait(1500)
                except RuntimeError:
                    pass
                setattr(self, attr, None)

    def reject(self):
        self._stop_cloud_worker()
        from PyQt6.QtWidgets import QApplication
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        super().reject()

    def accept(self):
        self._stop_cloud_worker()
        from PyQt6.QtWidgets import QApplication
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        super().accept()

    def closeEvent(self, event):
        self._stop_cloud_worker()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
        else:
            super().keyPressEvent(event)

    # =========================================================================
    # Страница 1: Система (Модели, ядро и базы знаний)
    # =========================================================================
    def _build_system_page(self):
        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(16)

        hdr = SubtitleLabel("⚙️ Параметры системы и моделей", container)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        layout.addWidget(hdr)

        desc = CaptionLabel("Управление моделями инференса, профилями пользователей, базой знаний и скиллами", container)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 4px;")
        layout.addWidget(desc)

        # Группа 1: Нейросетевые модели и инференс
        group_models = SettingCardGroup("🧠 Нейросетевые модели и инференс", container)

        self.card_engineer_settings = PushSettingCard(
            text="Выбрать",
            icon=FIF.DEVELOPER_TOOLS,
            title="Выбор моделей по режимам...",
            content="Настройка постоянных LLM моделей для Ассистента, РП и Инженера",
            parent=group_models
        )
        self.card_engineer_settings.clicked.connect(
            lambda: self.window._open_mode_model_settings_dialog() if hasattr(self.window, "_open_mode_model_settings_dialog") else None
        )
        group_models.addSettingCard(self.card_engineer_settings)

        self.card_llm_engine = PushSettingCard(
            text="Настроить",
            icon=FIF.SETTING,
            title="Настройки движка LLM...",
            content="Параметры квантования KV-кэша (Q8/Q4/FP16) и Flash Attention",
            parent=group_models
        )
        self.card_llm_engine.clicked.connect(
            lambda: self.window._open_llm_engine_settings_dialog() if hasattr(self.window, "_open_llm_engine_settings_dialog") else None
        )
        group_models.addSettingCard(self.card_llm_engine)

        self.card_cloud_models = PushSettingCard(
            text="Настроить",
            icon=FIF.CLOUD if hasattr(FIF, "CLOUD") else FIF.GLOBE,
            title="Настройка облачных моделей",
            content="Подключение OpenRouter, OpenAI, DeepSeek, Groq и других OpenAI-compatible API",
            parent=group_models
        )
        self.card_cloud_models.clicked.connect(lambda: self.switch_to_page(4))
        group_models.addSettingCard(self.card_cloud_models)

        self.card_forge_settings = PushSettingCard(
            text="Настроить",
            icon=FIF.PHOTO,
            title="SD Forge...",
            content="Путь установки Forge, лаунчер, FP8-квантование SDXL и совместимость",
            parent=group_models
        )
        self.card_forge_settings.clicked.connect(
            lambda: self.window._open_forge_settings_dialog() if hasattr(self.window, "_open_forge_settings_dialog") else None
        )
        group_models.addSettingCard(self.card_forge_settings)

        self.card_models_manager = PushSettingCard(
            text="Управление",
            icon=FIF.PALETTE,
            title="Модели генерации...",
            content="Настройка чекпоинтов SD Forge, Civitai AutoFill и параметров пайплайна",
            parent=group_models
        )
        self.card_models_manager.clicked.connect(
            lambda: self.window._open_models_manager_dialog() if hasattr(self.window, "_open_models_manager_dialog") else None
        )
        group_models.addSettingCard(self.card_models_manager)

        layout.addWidget(group_models)

        # Группа 2: Базы знаний и персонализация
        group_knowledge = SettingCardGroup("📚 Базы знаний и персонализация", container)

        self.card_asst_settings = PushSettingCard(
            text="Настроить",
            icon=FIF.ROBOT,
            title="Настройки Эларии...",
            content="Параметры профиля пользователя, персоны и поведения ассистента",
            parent=group_knowledge
        )
        self.card_asst_settings.clicked.connect(
            lambda: self.window._open_user_settings_dialog(0) if hasattr(self.window, "_open_user_settings_dialog") else None
        )
        group_knowledge.addSettingCard(self.card_asst_settings)

        self.card_knowledge = PushSettingCard(
            text="Открыть",
            icon=SafeFIF.BOOK_SHELF,
            title="Знания Эларии...",
            content="Управление документами RAG, ключевыми триггерами и системным промптом",
            parent=group_knowledge
        )
        self.card_knowledge.clicked.connect(
            lambda: self.window._open_knowledge_manager_dialog() if hasattr(self.window, "_open_knowledge_manager_dialog") else None
        )
        group_knowledge.addSettingCard(self.card_knowledge)

        self.card_engineer_skills = PushSettingCard(
            text="Открыть",
            icon=FIF.CODE,
            title="Знания инженера...",
            content="Управление архитектурными скиллами (Skills Hub), TDD и тест-роутером",
            parent=group_knowledge
        )
        self.card_engineer_skills.clicked.connect(
            lambda: self.window._open_engineer_skills_dialog() if hasattr(self.window, "_open_engineer_skills_dialog") else None
        )
        group_knowledge.addSettingCard(self.card_engineer_skills)

        self.card_gallery = PushSettingCard(
            text="Открыть",
            icon=FIF.PEOPLE,
            title="Галерея персонажей...",
            content="Каталог карточек Tavern/Chub, создание сопартийцев и пошаговый перевод",
            parent=group_knowledge
        )
        self.card_gallery.clicked.connect(self._on_open_characters_gallery)
        group_knowledge.addSettingCard(self.card_gallery)

        self.card_clean_cache = PushSettingCard(
            text="Очистить",
            icon=FIF.DELETE,
            title="Очистить кэш и временные файлы",
            content="Фоновый подсчет и удаление кэша Forge, превью аватаров и компактизация памяти",
            parent=group_knowledge
        )
        self.card_clean_cache.clicked.connect(
            lambda: self.window._open_clean_cache_dialog() if hasattr(self.window, "_open_clean_cache_dialog") else None
        )
        group_knowledge.addSettingCard(self.card_clean_cache)

        layout.addWidget(group_knowledge)
        layout.addStretch(1)

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    # =========================================================================
    # Страница 2: Оформление (Визуальный стиль и масштабирование)
    # =========================================================================
    def _build_appearance_page(self):
        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(16)

        hdr = SubtitleLabel("🎨 Внешний вид и оформление", container)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        layout.addWidget(hdr)

        desc = CaptionLabel("Настройка фонового изображения, затемнения обоев и масштабирования текста", container)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 4px;")
        layout.addWidget(desc)

        group = SettingCardGroup("Визуальный стиль и масштабирование", container)

        self.card_bg = PushSettingCard(
            text="Выбрать",
            icon=FIF.BRUSH,
            title="Обои рабочего пространства...",
            content="Выбор пользовательского фонового изображения главного окна (backgrounds/)",
            parent=group
        )

        def _open_background_dialog():
            if hasattr(self.window, "_open_background_settings_dialog"):
                self.window._open_background_settings_dialog()
            self.update_adaptive_palette()

        self.card_bg.clicked.connect(_open_background_dialog)
        group.addSettingCard(self.card_bg)

        self.card_dim = PushSettingCard(
            text="Настроить",
            icon=FIF.VIEW,
            title="Регулировка затемнения фона...",
            content="Уровень затемнения фоновых обоев от 0% до 90% для комфортного чтения",
            parent=group
        )

        def _open_dimming_dialog():
            if hasattr(self.window, "_open_background_settings_dialog"):
                self.window._open_background_settings_dialog()
            self.update_adaptive_palette()

        self.card_dim.clicked.connect(_open_dimming_dialog)
        group.addSettingCard(self.card_dim)

        self.card_reset_theme = PushSettingCard(
            text="Сбросить",
            icon=FIF.SYNC,
            title="Сбросить тему к стандартной",
            content="Сброс пользовательских обоев и возврат темы Windows 11 Mica/Acrylic",
            parent=group
        )

        def _reset_theme():
            if hasattr(self.window, "_on_background_reset"):
                self.window._on_background_reset()
            self.update_adaptive_palette()

        self.card_reset_theme.clicked.connect(_reset_theme)
        group.addSettingCard(self.card_reset_theme)

        # Карточка масштаба шрифта (на базе SettingCard для безупречного визуального стиля)
        font_card = FontZoomCard(group)
        self.btn_zoom_out = font_card.btn_zoom_out
        self.btn_zoom_reset = font_card.btn_zoom_reset
        self.btn_zoom_in = font_card.btn_zoom_in

        self.btn_zoom_out.clicked.connect(
            lambda: self.window._change_chat_font_size(-1) if hasattr(self.window, "_change_chat_font_size") else None
        )
        self.btn_zoom_reset.clicked.connect(
            lambda: self.window._reset_chat_font_size() if hasattr(self.window, "_reset_chat_font_size") else None
        )
        self.btn_zoom_in.clicked.connect(
            lambda: self.window._change_chat_font_size(1) if hasattr(self.window, "_change_chat_font_size") else None
        )

        group.addSettingCard(font_card)

        layout.addWidget(group)
        layout.addStretch(1)

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    # =========================================================================
    # Страница 3: Диалоги (Сессии, сэмплинг и история)
    # =========================================================================
    def _build_dialogs_page(self):
        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(16)

        hdr = SubtitleLabel("💬 Диалоги и управление сессиями", container)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        layout.addWidget(hdr)

        desc = CaptionLabel("Управление сессиями, глобальными параметрами генерации и медиа архивами", container)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 4px;")
        layout.addWidget(desc)

        group = SettingCardGroup("Сессии и инференс", container)

        self.card_new_chat = PushSettingCard(
            text="Создать",
            icon=FIF.CHAT,
            title="Новый диалог (Ctrl+N)",
            content="Начать новую диалоговую сессию с выбором активного режима",
            parent=group
        )
        self.card_new_chat.clicked.connect(
            lambda: self.window._on_new_chat_clicked() if hasattr(self.window, "_on_new_chat_clicked") else None
        )
        group.addSettingCard(self.card_new_chat)

        self.card_sampling = PushSettingCard(
            text="Настроить",
            icon=FIF.SETTING,
            title="Настройка текстовой модели (по умолчанию)...",
            content="Глобальные параметры сэмплирования: температура, Top-P, Min-P, DRY, XTC",
            parent=group
        )
        self.card_sampling.clicked.connect(
            lambda: self.window._open_global_model_sampling_dialog(parent=self) if hasattr(self.window, "_open_global_model_sampling_dialog") else None
        )
        group.addSettingCard(self.card_sampling)

        self.card_media_gallery = PushSettingCard(
            text="Открыть",
            icon=FIF.PHOTO,
            title="Медиа галерея",
            content="Сводная сетка всех сгенерированных изображений из outputs/ и сессий",
            parent=group
        )
        self.card_media_gallery.clicked.connect(
            lambda: self.window._open_chat_media_gallery(parent=self) if hasattr(self.window, "_open_chat_media_gallery") else None
        )
        group.addSettingCard(self.card_media_gallery)

        def _open_history():
            HISTORY_DIR.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(str(HISTORY_DIR))
            else:
                import subprocess
                subprocess.Popen(["explorer", str(HISTORY_DIR)])

        self.card_history_dir = PushSettingCard(
            text="Открыть",
            icon=FIF.FOLDER,
            title="Папка истории сессий",
            content="Открыть каталог history/ с файлами диалогов chat_<id>.json в Проводнике",
            parent=group
        )
        self.card_history_dir.clicked.connect(_open_history)
        group.addSettingCard(self.card_history_dir)

        self.switch_auto_art = SwitchSettingCard(
            icon=FIF.PALETTE,
            title="Автоматическая генерация иллюстраций",
            content="Автоматически отправлять арт-запросы в Forge сразу при получении промпта",
            parent=group
        )
        is_auto = False
        if hasattr(self.window, "app_config") and isinstance(self.window.app_config, dict):
            is_auto = self.window.app_config.get("auto_generate_art", False)
        self.switch_auto_art.setChecked(is_auto)

        def _on_auto_art_changed(checked: bool):
            if hasattr(self.window, "app_config") and isinstance(self.window.app_config, dict):
                self.window.app_config["auto_generate_art"] = checked
                try:
                    from utils.config_manager import ConfigManager
                    ConfigManager.save_config(self.window.app_config)
                except Exception:
                    pass
            if hasattr(self.window, "statusBar") and self.window.statusBar():
                mode_str = "Автоматический" if checked else "По кнопке (Вручную)"
                try:
                    self.window.statusBar().showMessage(f"Режим генерации иллюстраций: {mode_str}", 3000)
                except Exception:
                    pass

        self.switch_auto_art.checkedChanged.connect(_on_auto_art_changed)
        group.addSettingCard(self.switch_auto_art)

        self.card_export = PushSettingCard(
            text="Экспорт",
            icon=FIF.DOWNLOAD,
            title="Экспорт текущей истории...",
            content="Сохранить текущую ветку диалога в файл JSON в каталог exports/",
            parent=group
        )
        self.card_export.clicked.connect(
            lambda: self.window._on_action_export_clicked() if hasattr(self.window, "_on_action_export_clicked") else None
        )
        group.addSettingCard(self.card_export)

        layout.addWidget(group)
        layout.addStretch(1)

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    # =========================================================================
    # Страница 4: Справка (Диагностика и система)
    # =========================================================================
    def _build_help_page(self):
        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(16)

        hdr = SubtitleLabel("❓ Справка и системная информация", container)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        layout.addWidget(hdr)

        desc = CaptionLabel("Аудит зависимостей окружения, справочник горячих клавиш и сведения о системе", container)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 4px;")
        layout.addWidget(desc)

        group = SettingCardGroup("Справка и поддержка", container)

        self.card_check_deps = PushSettingCard(
            text="Проверить",
            icon=FIF.ACCEPT,
            title="Проверка компонентов...",
            content="Диагностика Git, CUDA, PyTorch и пакетов режима Инженер (pygame, openpyxl)",
            parent=group
        )
        self.card_check_deps.clicked.connect(
            lambda: self.window.open_dependency_dialog() if hasattr(self.window, "open_dependency_dialog") else None
        )
        group.addSettingCard(self.card_check_deps)

        self.card_log_console = PushSettingCard(
            text="Открыть",
            icon=FIF.COMMAND_PROMPT,
            title="Консоль логов и отладки",
            content="Просмотр сообщений рантайма, диагностических логов и копирование трейсов",
            parent=group
        )
        self.card_log_console.clicked.connect(
            lambda: self.window._open_log_console_dialog(parent=self) if hasattr(self.window, "_open_log_console_dialog") else None
        )
        group.addSettingCard(self.card_log_console)

        self.card_help = PushSettingCard(
            text="Открыть",
            icon=FIF.HELP,
            title="Руководство пользователя",
            content="Справочник по возможностям, настройке моделей и горячим клавишам",
            parent=group
        )
        self.card_help.clicked.connect(
            lambda: self.window._open_help_dialog() if hasattr(self.window, "_open_help_dialog") else None
        )
        group.addSettingCard(self.card_help)

        self.card_about = PushSettingCard(
            text="О программе",
            icon=FIF.INFO,
            title="О программе NeonRoute",
            content=f"Сведения о версии v{APP_VERSION}, лицензии и аппаратном профиле 8 ГБ VRAM",
            parent=group
        )
        self.card_about.clicked.connect(
            lambda: self.window._open_about_dialog() if hasattr(self.window, "_open_about_dialog") else None
        )
        group.addSettingCard(self.card_about)

        self.card_updates = PushSettingCard(
            text="Проверить",
            icon=FIF.SYNC,
            title="Обновления",
            content="Проверка целостности файлов и выборочное обновление из GitHub Releases",
            parent=group
        )
        self.card_updates.clicked.connect(
            lambda: self.window._open_updates_dialog() if hasattr(self.window, "_open_updates_dialog") else None
        )
        group.addSettingCard(self.card_updates)

        self.card_bug_report = PushSettingCard(
            text="Сообщить",
            icon=FIF.FEEDBACK if hasattr(FIF, "FEEDBACK") else FIF.SEND,
            title="Сообщить об ошибке",
            content="Сформировать диагностический отчёт с предпросмотром и отправкой разработчику",
            parent=group
        )
        self.card_bug_report.clicked.connect(self._on_open_bug_report)
        group.addSettingCard(self.card_bug_report)

        self.card_exit = PushSettingCard(
            text="Выход",
            icon=FIF.POWER_BUTTON,
            title="Выход из программы",
            content="Грациозное завершение фоновых воркеров, выгрузка VRAM и выход (Ctrl+Q)",
            parent=group
        )
        self.card_exit.clicked.connect(self._on_exit_clicked)
        group.addSettingCard(self.card_exit)

        layout.addWidget(group)
        layout.addStretch(1)

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    # =========================================================================
    # Страница 5: Настройка облачных моделей (OpenAI-compatible API + Бесплатные)
    # =========================================================================
    def _build_cloud_page(self):
        from utils.config_manager import (
            ConfigManager,
            dpapi_decrypt,
            get_cloud_model_display_name,
            make_cloud_model_ref,
        )

        page = SingleDirectionScrollArea(self)
        page.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(14)

        hdr = SubtitleLabel("☁️ Настройка облачных моделей", container)
        hdr.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 20px;")
        layout.addWidget(hdr)

        desc = CaptionLabel(
            "Подключение внешних OpenAI-compatible API (OpenRouter, OpenAI, DeepSeek, Groq, Gemini, Mistral) и каталог бесплатных моделей",
            container,
        )
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; margin-bottom: 2px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        cfg = ConfigManager.load_config()
        cloud_cfg = dict(cfg.get("cloud_api") or {})
        self._cloud_saved_enc_key = str(cloud_cfg.get("api_key") or "").strip()
        self._cloud_model_meta: Dict[str, Dict[str, Any]] = {}
        self._free_models_catalog: list = list(CURATED_FREE_CLOUD_MODELS)
        self._free_model_cards: list = []
        self._free_tab_auto_fetched: bool = False
        has_saved_key = bool(dpapi_decrypt(self._cloud_saved_enc_key))

        # Индикатор текущей активной облачной модели
        self.lbl_active_cloud_model = QLabel(container)
        self.lbl_active_cloud_model.setObjectName("ActiveCloudModelLabel")
        self.lbl_active_cloud_model.setWordWrap(True)
        self.lbl_active_cloud_model.setStyleSheet(
            "background-color: rgba(0, 240, 255, 0.08); "
            "border: 1px solid rgba(0, 240, 255, 0.25); "
            "border-radius: 8px; padding: 8px 12px; "
            "color: #E2E8F0; font-size: 12px; font-weight: 600;"
        )
        init_mid = str(cloud_cfg.get("model_id") or "").strip()
        init_disp = str(cloud_cfg.get("model_display_name") or "").strip()
        if init_mid and not init_disp:
            init_disp = get_cloud_model_display_name(
                make_cloud_model_ref(str(cloud_cfg.get("preset") or "openrouter"), init_mid),
                cfg,
            )
        self._update_active_cloud_model_label(init_disp or init_mid, init_mid)
        layout.addWidget(self.lbl_active_cloud_model)

        # Группа 1: Глобальный переключатель режима API
        group_mode = SettingCardGroup("Режим работы", container)
        self.switch_cloud_enabled = SwitchSettingCard(
            icon=FIF.CLOUD if hasattr(FIF, "CLOUD") else FIF.GLOBE,
            title="Режим работы по API (облачные модели)",
            content="При включении все режимы и чаты работают только через выбранную облачную модель по API, а локальный движок не используется.",
            parent=group_mode,
        )
        self.switch_cloud_enabled.blockSignals(True)
        self.switch_cloud_enabled.setChecked(bool(cloud_cfg.get("enabled", False)))
        self.switch_cloud_enabled.blockSignals(False)
        self.switch_cloud_enabled.checkedChanged.connect(self._on_cloud_enabled_toggled)
        group_mode.addSettingCard(self.switch_cloud_enabled)
        layout.addWidget(group_mode)

        # Подвкладки: «Подключение и модель» | «Бесплатные модели»
        self.cloud_sub_nav = SegmentedWidget(container)
        self.cloud_sub_stack = QStackedWidget(container)

        self.cloud_sub_nav.addItem(
            routeKey="connection",
            text="Подключение и модель",
            onClick=lambda: self._switch_cloud_subtab(0),
        )
        self.cloud_sub_nav.addItem(
            routeKey="free",
            text="Бесплатные модели",
            onClick=lambda: self._switch_cloud_subtab(1),
        )
        self.cloud_sub_nav.setCurrentItem("connection")
        layout.addWidget(self.cloud_sub_nav)
        layout.addWidget(self.cloud_sub_stack, 1)

        # --- Подвкладка 0: Подключение и модель ---
        conn_widget = QWidget(container)
        conn_layout = QVBoxLayout(conn_widget)
        conn_layout.setContentsMargins(0, 4, 0, 0)
        conn_layout.setSpacing(12)

        group_conn = SettingCardGroup("Подключение провайдера и модель", conn_widget)

        def _make_field_card(icon, title: str, content: str, widget: QWidget) -> SettingCard:
            card = SettingCard(icon=icon, title=title, content=content, parent=group_conn)
            widget.setMinimumWidth(270)
            card.hBoxLayout.addWidget(widget)
            card.hBoxLayout.addSpacing(16)
            return card

        self.combo_cloud_preset = ComboBox(conn_widget)
        for _pid, label, _url in CLOUD_PROVIDER_PRESETS:
            self.combo_cloud_preset.addItem(label, userData=_pid)
        cur_preset = str(cloud_cfg.get("preset") or "openrouter").strip().lower()
        preset_idx = next(
            (i for i, (pid, _, _) in enumerate(CLOUD_PROVIDER_PRESETS) if pid == cur_preset),
            0,
        )
        self.combo_cloud_preset.blockSignals(True)
        self.combo_cloud_preset.setCurrentIndex(preset_idx)
        self.combo_cloud_preset.blockSignals(False)
        self.combo_cloud_preset.currentIndexChanged.connect(self._on_cloud_preset_changed)
        group_conn.addSettingCard(
            _make_field_card(
                FIF.GLOBE,
                "Провайдер",
                "Выберите готовый пресет или Custom для произвольного OpenAI-compatible сервера",
                self.combo_cloud_preset,
            )
        )

        self.edit_cloud_url = LineEdit(conn_widget)
        self.edit_cloud_url.setPlaceholderText("https://openrouter.ai/api/v1")
        self.edit_cloud_url.setText(str(cloud_cfg.get("base_url") or "https://openrouter.ai/api/v1"))
        group_conn.addSettingCard(
            _make_field_card(
                FIF.LINK if hasattr(FIF, "LINK") else FIF.GLOBE,
                "Base URL",
                "Базовый URL OpenAI-compatible API (без /chat/completions)",
                self.edit_cloud_url,
            )
        )

        self.edit_cloud_api_key = PasswordLineEdit(conn_widget)
        self.edit_cloud_api_key.setPlaceholderText(
            "Ключ сохранён в DPAPI (введите новый для замены)" if has_saved_key else "sk-..."
        )
        group_conn.addSettingCard(
            _make_field_card(
                FIF.CERTIFICATE if hasattr(FIF, "CERTIFICATE") else FIF.VPN,
                "API Key",
                "Шифруется через Windows DPAPI и не записывается в логи или баг-репорты",
                self.edit_cloud_api_key,
            )
        )

        self.combo_cloud_model = EditableComboBox(conn_widget)
        self.combo_cloud_model.setPlaceholderText("Например: anthropic/claude-3.5-sonnet")
        cached_models = cloud_cfg.get("cached_models") or []
        saved_models = cloud_cfg.get("saved_models") or []
        saved_model_id = str(cloud_cfg.get("model_id") or "").strip()
        seen_models = []
        if saved_model_id:
            seen_models.append(saved_model_id)
        for item in saved_models:
            if isinstance(item, dict) and item.get("model_id"):
                sm_id = str(item["model_id"]).strip()
                if sm_id:
                    self._cloud_model_meta[sm_id] = {
                        "display_name": str(item.get("display_name") or sm_id).strip(),
                        "context_length": int(item.get("context_length") or 65536),
                    }
                    if sm_id not in seen_models:
                        seen_models.append(sm_id)
        for m in cached_models:
            ms = str(m or "").strip()
            if ms and ms not in seen_models:
                seen_models.append(ms)
        if seen_models:
            self.combo_cloud_model.addItems(seen_models)
        if saved_model_id:
            self.combo_cloud_model.setText(saved_model_id)
        group_conn.addSettingCard(
            _make_field_card(
                FIF.ROBOT,
                "Model ID",
                "Выберите модель из загруженного списка /models или введите идентификатор вручную",
                self.combo_cloud_model,
            )
        )

        self.combo_cloud_ctx = ComboBox(conn_widget)
        for label, val in CLOUD_CONTEXT_PRESETS:
            self.combo_cloud_ctx.addItem(label, userData=val)
        try:
            saved_ctx = int(cloud_cfg.get("context_length") or 65536)
        except (ValueError, TypeError):
            saved_ctx = 65536
        self._set_cloud_context_value(saved_ctx)
        group_conn.addSettingCard(
            _make_field_card(
                FIF.ALIGNMENT if hasattr(FIF, "ALIGNMENT") else FIF.SETTING,
                "Лимит контекста",
                "Бюджет контекстного окна для облачной модели (не ограничивается 8 ГБ VRAM)",
                self.combo_cloud_ctx,
            )
        )

        conn_layout.addWidget(group_conn)

        # Панель действий: Проверить и загрузить модели + Сохранить
        action_row = QHBoxLayout()
        action_row.setSpacing(10)

        self.btn_cloud_test = PushButton(FIF.SYNC, "Проверить и загрузить модели", conn_widget)
        self.btn_cloud_test.clicked.connect(self._on_cloud_test_clicked)
        action_row.addWidget(self.btn_cloud_test)

        self.lbl_cloud_status = CaptionLabel("", conn_widget)
        self.lbl_cloud_status.setStyleSheet("color: #94A3B8; font-size: 12px;")
        self.lbl_cloud_status.setWordWrap(True)
        action_row.addWidget(self.lbl_cloud_status, 1)

        self.btn_cloud_save = PrimaryPushButton(FIF.ACCEPT, "Сохранить", conn_widget)
        self.btn_cloud_save.clicked.connect(self._on_cloud_save_clicked)
        action_row.addWidget(self.btn_cloud_save)

        conn_layout.addLayout(action_row)
        conn_layout.addStretch(1)
        self.cloud_sub_stack.addWidget(conn_widget)

        # --- Подвкладка 1: Бесплатные модели ---
        free_widget = QWidget(container)
        free_layout = QVBoxLayout(free_widget)
        free_layout.setContentsMargins(0, 4, 0, 0)
        free_layout.setSpacing(10)

        free_toolbar = QHBoxLayout()
        free_toolbar.setSpacing(8)

        self.edit_free_search = SearchLineEdit(free_widget)
        self.edit_free_search.setPlaceholderText("Поиск бесплатной модели по названию или провайдеру...")
        self.edit_free_search.textChanged.connect(self._filter_free_models_list)
        free_toolbar.addWidget(self.edit_free_search, 1)

        self.btn_refresh_free_models = PushButton(FIF.SYNC, "Обновить список бесплатных моделей", free_widget)
        self.btn_refresh_free_models.clicked.connect(self._on_refresh_free_models_clicked)
        free_toolbar.addWidget(self.btn_refresh_free_models)
        free_layout.addLayout(free_toolbar)

        self.lbl_free_status = CaptionLabel(
            "Каталог бесплатных моделей OpenRouter (:free / $0) и провайдеров с бесплатным API-тиром",
            free_widget,
        )
        self.lbl_free_status.setStyleSheet("color: #94A3B8; font-size: 12px;")
        self.lbl_free_status.setWordWrap(True)
        free_layout.addWidget(self.lbl_free_status)

        self.free_models_container = QWidget(free_widget)
        self.free_models_list_layout = QVBoxLayout(self.free_models_container)
        self.free_models_list_layout.setContentsMargins(0, 0, 0, 0)
        self.free_models_list_layout.setSpacing(8)
        self.free_models_list_layout.addStretch(1)
        free_layout.addWidget(self.free_models_container, 1)

        self.cloud_sub_stack.addWidget(free_widget)
        self._render_free_models_list(self._free_models_catalog)

        page.setWidget(container)
        self.stacked_widget.addWidget(page)

    def _update_active_cloud_model_label(self, display_name: str, model_id: str = ""):
        if not hasattr(self, "lbl_active_cloud_model"):
            return
        name = (display_name or model_id or "").strip()
        if name:
            suffix = f" ({model_id})" if model_id and model_id != name else ""
            self.lbl_active_cloud_model.setText(f"☁️ Текущая активная облачная модель: {name}{suffix}")
        else:
            self.lbl_active_cloud_model.setText("☁️ Текущая активная облачная модель: не выбрана")

    def _set_cloud_context_value(self, ctx_val: int):
        best_idx = 2
        best_diff = float("inf")
        for i, (_, v) in enumerate(CLOUD_CONTEXT_PRESETS):
            if v == ctx_val:
                best_idx = i
                break
            diff = abs(v - ctx_val)
            if diff < best_diff:
                best_diff = diff
                best_idx = i
        self.combo_cloud_ctx.setCurrentIndex(best_idx)

    def _switch_cloud_subtab(self, index: int):
        if not hasattr(self, "cloud_sub_stack"):
            return
        self.cloud_sub_stack.setCurrentIndex(index)
        key = "connection" if index == 0 else "free"
        if hasattr(self, "cloud_sub_nav"):
            self.cloud_sub_nav.setCurrentItem(key)
        if index == 1 and not getattr(self, "_free_tab_auto_fetched", False):
            self._free_tab_auto_fetched = True
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                self._on_refresh_free_models_clicked()

    def _on_refresh_free_models_clicked(self):
        if getattr(self, "_free_models_worker", None) and self._free_models_worker.isRunning():
            return
        idx_preset = self.combo_cloud_preset.currentIndex()
        preset_id = (
            CLOUD_PROVIDER_PRESETS[idx_preset][0]
            if 0 <= idx_preset < len(CLOUD_PROVIDER_PRESETS)
            else "openrouter"
        )
        base_url = self.edit_cloud_url.text().strip()
        api_key = self._resolve_effective_cloud_key()

        self.btn_refresh_free_models.setEnabled(False)
        self.lbl_free_status.setText("⏳ Загрузка каталога бесплатных моделей OpenRouter и free-tier API...")
        self.lbl_free_status.setStyleSheet("color: #38BDF8; font-size: 12px;")

        worker = FreeCloudModelsWorker(
            preset=preset_id,
            base_url=base_url,
            api_key=api_key,
            timeout=10.0,
        )
        self._free_models_worker = worker
        worker.finished_sig.connect(self._on_free_models_fetched)
        worker.start()

    def _on_free_models_fetched(self, ok: bool, models: list, message: str):
        self.btn_refresh_free_models.setEnabled(True)
        if getattr(self, "_free_models_worker", None) is not None:
            try:
                self._free_models_worker.deleteLater()
            except Exception:
                pass
            self._free_models_worker = None

        if models:
            self._free_models_catalog = list(models)
            self._render_free_models_list(self._free_models_catalog)
        if ok:
            self.lbl_free_status.setText(f"✅ {message}")
            self.lbl_free_status.setStyleSheet("color: #10B981; font-size: 12px;")
        else:
            self.lbl_free_status.setText(f"⚠️ {message}")
            self.lbl_free_status.setStyleSheet("color: #F59E0B; font-size: 12px;")

    def _render_free_models_list(self, entries: list):
        layout = self.free_models_list_layout
        while layout.count() > 0:
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._free_model_cards = []

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            model_id = str(entry.get("model_id") or "").strip()
            display_name = str(entry.get("display_name") or model_id).strip()
            provider_label = str(entry.get("provider_label") or entry.get("preset") or "API").strip()
            ctx_len = int(entry.get("context_length") or 32768)
            ctx_k = f"{ctx_len // 1024}K" if ctx_len >= 1024 else str(ctx_len)

            card = QFrame(self.free_models_container)
            card.setProperty("class", "FreeModelCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 10, 14, 10)
            row.setSpacing(10)

            info_col = QVBoxLayout()
            info_col.setSpacing(3)

            title_row = QHBoxLayout()
            title_row.setSpacing(8)
            lbl_name = BodyLabel(display_name, card)
            lbl_name.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 13px;")
            lbl_name.setWordWrap(True)
            title_row.addWidget(lbl_name)

            badge = CaptionLabel("FREE", card)
            badge.setStyleSheet(
                "background-color: rgba(16, 185, 129, 0.18); color: #10B981; "
                "border: 1px solid rgba(16, 185, 129, 0.45); border-radius: 4px; "
                "padding: 1px 6px; font-weight: 700; font-size: 10px;"
            )
            title_row.addWidget(badge)
            title_row.addStretch(1)
            info_col.addLayout(title_row)

            key_hint = "бесплатный API-ключ" if entry.get("requires_key", True) else "без ключа"
            lbl_meta = CaptionLabel(f"{provider_label} • {ctx_k} ctx • {model_id} ({key_hint})", card)
            lbl_meta.setStyleSheet("color: #94A3B8; font-size: 11px;")
            lbl_meta.setWordWrap(True)
            info_col.addWidget(lbl_meta)

            row.addLayout(info_col, 1)

            btn_pick = PushButton("Выбрать и сделать активной", card)
            btn_pick.clicked.connect(lambda _=False, e=dict(entry): self._select_free_cloud_model(e))
            row.addWidget(btn_pick)

            card._search_blob = f"{display_name} {model_id} {provider_label}".lower()
            card._model_entry = dict(entry)
            self._free_model_cards.append(card)
            layout.addWidget(card)

        layout.addStretch(1)
        self._filter_free_models_list(self.edit_free_search.text() if hasattr(self, "edit_free_search") else "")

    def _filter_free_models_list(self, query: str):
        q = (query or "").strip().lower()
        for card in getattr(self, "_free_model_cards", []):
            blob = getattr(card, "_search_blob", "")
            card.setVisible(not q or q in blob)

    def _select_free_cloud_model(self, entry: Dict[str, Any]):
        from utils.config_manager import (
            CLOUD_PRESET_BASE_URLS,
            ConfigManager,
            make_cloud_model_ref,
            upsert_saved_cloud_model,
        )

        model_id = str(entry.get("model_id") or "").strip()
        if not model_id:
            return
        display_name = str(entry.get("display_name") or model_id).strip() or model_id
        preset = str(entry.get("preset") or "openrouter").strip().lower() or "openrouter"
        base_url = str(entry.get("base_url") or CLOUD_PRESET_BASE_URLS.get(preset) or "").strip().rstrip("/")
        try:
            ctx_len = max(4096, int(entry.get("context_length") or 65536))
        except (ValueError, TypeError):
            ctx_len = 65536

        # Подставляем значения в контролы вкладки «Подключение и модель»
        preset_idx = next(
            (i for i, (pid, _, _) in enumerate(CLOUD_PROVIDER_PRESETS) if pid == preset),
            -1,
        )
        if preset_idx >= 0:
            self.combo_cloud_preset.blockSignals(True)
            self.combo_cloud_preset.setCurrentIndex(preset_idx)
            self.combo_cloud_preset.blockSignals(False)
        if base_url:
            self.edit_cloud_url.setText(base_url)

        self._cloud_model_meta[model_id] = {
            "display_name": display_name,
            "context_length": ctx_len,
        }
        existing_items = [self.combo_cloud_model.itemText(i).strip() for i in range(self.combo_cloud_model.count())]
        if model_id not in existing_items:
            self.combo_cloud_model.addItem(model_id)
        self.combo_cloud_model.setText(model_id)
        self._set_cloud_context_value(ctx_len)

        cfg = ConfigManager.load_config()
        cloud_cfg = dict(cfg.get("cloud_api") or {})
        cloud_cfg["preset"] = preset
        if base_url:
            cloud_cfg["base_url"] = base_url
        cloud_cfg["model_id"] = model_id
        cloud_cfg["model_display_name"] = display_name
        cloud_cfg["context_length"] = ctx_len

        cached = list(cloud_cfg.get("cached_models") or [])
        if model_id not in cached:
            cached.insert(0, model_id)
        cloud_cfg["cached_models"] = cached[:200]

        upsert_saved_cloud_model(
            cloud_cfg,
            {
                "ref": make_cloud_model_ref(preset, model_id),
                "model_id": model_id,
                "display_name": display_name,
                "preset": preset,
                "base_url": base_url or str(cloud_cfg.get("base_url") or ""),
                "context_length": ctx_len,
                "is_free": True,
            },
        )

        ConfigManager.update_setting("cloud_api", cloud_cfg)
        self._sync_cloud_config_to_window(cloud_cfg)
        self._update_active_cloud_model_label(display_name, model_id)

        mismatch = _detect_cloud_key_provider_mismatch(
            str(cloud_cfg.get("base_url") or ""),
            self._resolve_effective_cloud_key(),
        )
        if mismatch:
            show_toast(
                self,
                "Проверьте API-ключ",
                f"Выбрана модель {display_name}, но ключ не совпадает с провайдером: {mismatch}",
                kind="warning",
            )
            return

        show_toast(
            self,
            "Облачная модель выбрана",
            f"Выбрана облачная модель: {display_name}",
            kind="success",
        )

    def _on_cloud_preset_changed(self, index: int):
        if 0 <= index < len(CLOUD_PROVIDER_PRESETS):
            pid, _label, default_url = CLOUD_PROVIDER_PRESETS[index]
            if pid != "custom" and default_url:
                self.edit_cloud_url.setText(default_url)

    def _resolve_effective_cloud_key(self) -> str:
        from utils.config_manager import dpapi_decrypt
        entered = self.edit_cloud_api_key.text().strip()
        if entered:
            return entered
        return dpapi_decrypt(getattr(self, "_cloud_saved_enc_key", ""))

    def _on_cloud_test_clicked(self):
        if getattr(self, "_cloud_fetch_worker", None) and self._cloud_fetch_worker.isRunning():
            return
        base_url = self.edit_cloud_url.text().strip()
        api_key = self._resolve_effective_cloud_key()
        self.btn_cloud_test.setEnabled(False)
        self.lbl_cloud_status.setText("⏳ Проверка подключения и загрузка /models...")
        self.lbl_cloud_status.setStyleSheet("color: #38BDF8; font-size: 12px;")

        worker = _CloudModelsFetchWorker(base_url=base_url, api_key=api_key, timeout=10.0)
        self._cloud_fetch_worker = worker
        worker.finished_sig.connect(self._on_cloud_fetch_finished)
        worker.start()

    def _on_cloud_fetch_finished(self, ok: bool, models: list, message: str):
        self.btn_cloud_test.setEnabled(True)
        worker = getattr(self, "_cloud_fetch_worker", None)
        if worker is not None:
            fetched_meta = getattr(worker, "fetched_meta", None)
            if isinstance(fetched_meta, dict):
                self._cloud_model_meta.update(fetched_meta)
            try:
                worker.deleteLater()
            except Exception:
                pass
            self._cloud_fetch_worker = None

        if ok:
            self.lbl_cloud_status.setText(f"✅ {message}")
            self.lbl_cloud_status.setStyleSheet("color: #10B981; font-size: 12px;")
            if models:
                current_text = self.combo_cloud_model.currentText().strip()
                self.combo_cloud_model.blockSignals(True)
                self.combo_cloud_model.clear()
                self.combo_cloud_model.addItems(models)
                if current_text:
                    if current_text not in models:
                        self.combo_cloud_model.addItem(current_text)
                    self.combo_cloud_model.setText(current_text)
                else:
                    self.combo_cloud_model.setText(models[0])
                self.combo_cloud_model.blockSignals(False)
            show_toast(self, "Облачные модели", message, kind="success")
        else:
            self.lbl_cloud_status.setText(f"⚠️ {message}")
            self.lbl_cloud_status.setStyleSheet("color: #F59E0B; font-size: 12px;")
            show_toast(self, "Ошибка подключения", message, kind="error")

    def _sync_cloud_config_to_window(self, new_cloud_cfg: Dict[str, Any]):
        if self.window is not None:
            if hasattr(self.window, "app_config") and isinstance(self.window.app_config, dict):
                self.window.app_config["cloud_api"] = dict(new_cloud_cfg)
            if hasattr(self.window, "statusBar") and callable(self.window.statusBar):
                sb = self.window.statusBar()
                if sb and hasattr(sb, "refresh_llm_cloud_status"):
                    sb.refresh_llm_cloud_status(getattr(self.window, "app_config", None))

    def _on_cloud_enabled_toggled(self, checked: bool):
        from utils.config_manager import ConfigManager, dpapi_decrypt
        try:
            cfg = ConfigManager.load_config()
            cloud_cfg = dict(cfg.get("cloud_api") or {})
            cloud_cfg["enabled"] = bool(checked)
            ConfigManager.update_setting("cloud_api", cloud_cfg)
            self._sync_cloud_config_to_window(cloud_cfg)
            if checked:
                has_key = bool(self.edit_cloud_api_key.text().strip() or dpapi_decrypt(cloud_cfg.get("api_key", "")))
                has_url = bool(self.edit_cloud_url.text().strip())
                has_model = bool(self.combo_cloud_model.currentText().strip())
                if not (has_key and has_url and has_model):
                    show_toast(
                        self,
                        "Режим API включён",
                        "Заполните Base URL, API Key, Model ID и нажмите «Сохранить».",
                        kind="warning",
                    )
                else:
                    show_toast(self, "Режим API включён", "Запросы LLM направлены в облачный API.", kind="info")
            else:
                show_toast(self, "Локальный режим", "Переключено на локальный движок llama-server.", kind="info")
        except Exception as exc:
            show_toast(self, "Ошибка", f"Не удалось обновить режим API: {exc}", kind="error")

    def _on_cloud_save_clicked(self):
        from utils.config_manager import (
            ConfigManager,
            dpapi_decrypt,
            dpapi_encrypt,
            get_cloud_model_display_name,
            make_cloud_model_ref,
            upsert_saved_cloud_model,
        )

        idx_preset = self.combo_cloud_preset.currentIndex()
        preset_id = (
            CLOUD_PROVIDER_PRESETS[idx_preset][0]
            if 0 <= idx_preset < len(CLOUD_PROVIDER_PRESETS)
            else "custom"
        )
        base_url = self.edit_cloud_url.text().strip().rstrip("/")
        model_id = self.combo_cloud_model.currentText().strip()
        raw_new_key = self.edit_cloud_api_key.text().strip()

        if raw_new_key:
            try:
                stored_enc_key = dpapi_encrypt(raw_new_key, allow_plaintext_fallback=False)
            except Exception as exc:
                show_toast(self, "Ошибка шифрования", str(exc), kind="error")
                return
            self._cloud_saved_enc_key = stored_enc_key
            self.edit_cloud_api_key.clear()
            self.edit_cloud_api_key.setPlaceholderText("Ключ сохранён в DPAPI (введите новый для замены)")
        else:
            stored_enc_key = getattr(self, "_cloud_saved_enc_key", "")

        ctx_idx = self.combo_cloud_ctx.currentIndex()
        ctx_val = (
            CLOUD_CONTEXT_PRESETS[ctx_idx][1]
            if 0 <= ctx_idx < len(CLOUD_CONTEXT_PRESETS)
            else 65536
        )

        cached_models = [
            self.combo_cloud_model.itemText(i).strip()
            for i in range(self.combo_cloud_model.count())
            if self.combo_cloud_model.itemText(i).strip()
        ]
        if model_id and model_id not in cached_models:
            cached_models.insert(0, model_id)

        existing_cfg = ConfigManager.load_config()
        existing_cloud = dict(existing_cfg.get("cloud_api") or {})

        meta_entry = self._cloud_model_meta.get(model_id, {})
        ref = make_cloud_model_ref(preset_id, model_id) if model_id else ""
        resolved_disp = (
            str(meta_entry.get("display_name") or "").strip()
            or (get_cloud_model_display_name(ref, existing_cfg) if ref else "")
            or model_id
        )

        enabled = bool(self.switch_cloud_enabled.isChecked())
        new_cloud_cfg = {
            "enabled": enabled,
            "preset": preset_id,
            "base_url": base_url,
            "api_key": stored_enc_key,
            "model_id": model_id,
            "model_display_name": resolved_disp,
            "context_length": int(ctx_val),
            "cached_models": cached_models[:200],
            "saved_models": list(existing_cloud.get("saved_models") or []),
        }
        if model_id:
            upsert_saved_cloud_model(
                new_cloud_cfg,
                {
                    "ref": ref,
                    "model_id": model_id,
                    "display_name": resolved_disp,
                    "preset": preset_id,
                    "base_url": base_url,
                    "context_length": int(ctx_val),
                    "is_free": model_id.endswith(":free"),
                },
            )

        ConfigManager.update_setting("cloud_api", new_cloud_cfg)
        self._sync_cloud_config_to_window(new_cloud_cfg)
        self._update_active_cloud_model_label(resolved_disp, model_id)

        plain_key = dpapi_decrypt(stored_enc_key)
        has_plain_key = bool(plain_key)
        mismatch = _detect_cloud_key_provider_mismatch(base_url, plain_key) if has_plain_key else None
        if enabled and not (base_url and has_plain_key and model_id):
            show_toast(
                self,
                "Сохранено с предупреждением",
                "Профиль сохранён, но для работы по API заполните Base URL, API Key и Model ID.",
                kind="warning",
            )
        elif mismatch:
            self.lbl_cloud_status.setText(f"⚠️ {mismatch}")
            self.lbl_cloud_status.setStyleSheet("color: #F59E0B; font-size: 12px;")
            show_toast(self, "Несоответствие ключа и провайдера", mismatch, kind="warning")
        else:
            self.lbl_cloud_status.setText("✅ Настройки облачных моделей сохранены.")
            self.lbl_cloud_status.setStyleSheet("color: #10B981; font-size: 12px;")
            show_toast(self, "Настройка облачных моделей", "Настройки успешно сохранены.", kind="success")

    def _on_open_characters_gallery(self):
        """Закрывает окно настроек перед открытием галереи, предотвращая наслоение DWM-слоев."""
        self._requested_open_gallery = True
        was_visible = self.isVisible()
        self.accept()
        # Для unit-тестов без модального event loop передаем синхронный вызов
        if not was_visible and hasattr(self.window, "_open_characters_gallery_dialog"):
            self.window._open_characters_gallery_dialog()

    def _on_open_bug_report(self):
        """Закрывает окно настроек перед открытием диалога отчёта об ошибке, избегая вложенной модальности."""
        self._requested_open_bug_report = True
        was_visible = self.isVisible()
        self.accept()
        if not was_visible and hasattr(self.window, "open_bug_report_dialog"):
            self.window.open_bug_report_dialog(source="settings")

    def _on_exit_clicked(self):
        """Безопасно закрывает диалог настроек и главное окно."""
        self.close()
        if hasattr(self.window, "close"):
            self.window.close()

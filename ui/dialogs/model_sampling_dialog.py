"""
Model Sampling Parameters Dialog for NeonRoute.
Configures LLM sampling parameters:
Temperature, Min-P, Top-P, Repetition Penalty, DRY, XTC, and Max Tokens.
Refactored to Windows 11 Fluent Design (FramelessDialog, FluentTitleBar, Adaptive Palette).
"""

import logging
from typing import Dict, Any, Optional
from PyQt6.QtCore import Qt, QEvent
from PyQt6.QtGui import QColor, QMouseEvent, QPixmap, QCursor
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QFrame,
    QScrollArea,
    QApplication,
)
from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog
from qfluentwidgets import (
    FluentTitleBar,
    Slider,
    DoubleSpinBox,
    SpinBox,
    PushButton,
    PrimaryPushButton,
    SmoothScrollDelegate,
    FluentIcon as FIF,
    IconWidget,
    ToolTipPosition,
)

from services.session_manager import get_default_sampling_params
from ui.common.palette_utils import extract_adaptive_palette
from ui.common.spinbox_utils import (
    SamplingDoubleSpinBox,
    SamplingSpinBox,
    sync_spinbox_lineedit_geometry,
)
from ui.common.tooltip_utils import StatusToolTipFilter

logger = logging.getLogger("NeonRoute.ModelSamplingDialog")


class SamplingSlider(Slider):
    """
    Кастомный слайдер для параметров сэмплинга:
    - Плавное и естественное перетаскивание бегунка зажатой ЛКМ (нативная логика Slider)
    - Включен трекинг реального времени self.setTracking(True)
    - Защита от смещения значения при простом движении мыши (hover) без нажатия
    - ClickFocus и отключение wheelEvent
    """
    def __init__(self, orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent=parent)
        self.setTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.handle.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched == self.handle:
            if event.type() == QEvent.Type.MouseButtonPress:
                if event.button() != Qt.MouseButton.LeftButton:
                    return True
                self._pressedPos = self.handle.mapToParent(event.pos())
            elif event.type() == QEvent.Type.MouseMove:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    slider_pos = self.handle.mapToParent(event.pos())
                    self.setValue(self._posToValue(slider_pos))
                    self._pressedPos = slider_pos
                    self.sliderMoved.emit(self.value())
                    return True
                return True
            elif event.type() == QEvent.Type.MouseButtonRelease:
                if event.button() != Qt.MouseButton.LeftButton:
                    return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, e: QMouseEvent):
        if e.button() != Qt.MouseButton.LeftButton:
            e.ignore()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e: QMouseEvent):
        # Реагируем на перемещение СТРОГО при зажатой левой кнопке мыши
        if not (e.buttons() & Qt.MouseButton.LeftButton):
            e.ignore()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e: QMouseEvent):
        if e.button() != Qt.MouseButton.LeftButton:
            e.ignore()
            return
        super().mouseReleaseEvent(e)

    def setValue(self, value: int):
        super().setValue(value)
        self._adjustHandlePos()

    def setRange(self, min_val: int, max_val: int):
        super().setRange(min_val, max_val)
        self._adjustHandlePos()

    def showEvent(self, event):
        super().showEvent(event)
        self._adjustHandlePos()

    def wheelEvent(self, e):
        # Отключаем случайное изменение значений колесиком мыши
        e.ignore()


class ModelSamplingDialog(IsolatedFramelessDialog):
    """
    Диалоговое окно настройки параметров сэмплинга текстовой модели NeonRoute
    в стиле Windows 11 Fluent Design (FramelessDialog, FluentTitleBar, Adaptive Palette):
    - Температура (Temperature: 0.10 - 2.00, шаг 0.05)
    - Min-P Sampling (0.00 - 0.20, шаг 0.01)
    - Ядерная выборка (Top-P: 0.10 - 1.00, шаг 0.01)
    - Штраф за повторы (Repetition Penalty: 1.00 - 1.30, шаг 0.01)
    - Штраф шаблонов DRY (0.00 - 1.50, шаг 0.05)
    - Срез клише XTC (Вероятность: 0.00 - 1.00, шаг 0.05)
    - Порог уверенности XTC (0.00 - 0.50, шаг 0.01)
    - Макс. токенов (Max Tokens: 256 - 12288, шаг 64)
    """

    def __init__(
        self,
        current_params: Dict[str, Any],
        mode: str = "assistant",
        is_engineer_mode: bool = False,
        is_global_defaults: bool = False,
        model_name: Optional[str] = None,
        parent=None
    ):
        super().__init__(parent=parent)
        self.window = parent
        self.mode = mode
        self.is_engineer_mode = is_engineer_mode
        self.is_global_defaults = is_global_defaults
        self.model_name = (model_name or "").strip()
        self.current_params = dict(current_params or {})
        self.was_reset_to_defaults = False
        self._is_resetting = False
        self._current_palette: Dict[str, str] = {}
        self.is_context_auto = True
        self._recommended_ctx = 14336
        self._max_ctx_limit = 28672
        self._resolved_model_path = None
        self._hw_snapshot: Dict[str, Any] = {}
        self._initial_effective_ctx = 14336
        self._autofill_worker = None
        self._autofill_request_id: int = 0
        self._context_changed_by_autofill = False
        self._init_context_hardware_info()

        title_prefix = "Глобальные параметры по умолчанию" if is_global_defaults else "Настройки модели"
        self.setWindowTitle(f"{title_prefix} — Сэмплинг")
        self.resize(540, 680)
        self.setMinimumSize(480, 560)
        self.setModal(True)
        self.setObjectName("ModelSamplingDialog")

        # 1. Custom Fluent TitleBar с [X] в правом верхнем углу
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
            self.titleBar.closeBtn.clicked.connect(self.reject)

        self._setup_ui()
        self._init_values_and_locks()
        self._connect_signals()
        self.update_adaptive_palette()

    def _init_context_hardware_info(self) -> None:
        """Кэширует метаданные модели и аппаратный профиль для мгновенного прогноза при движении ползунка."""
        from config import HARDWARE_MAX_CONTEXT_LENGTH
        from utils.config_manager import (
            ConfigManager,
            get_active_cloud_config,
            is_cloud_api_enabled,
            is_cloud_model_ref,
            resolve_cloud_config_for_ref,
        )

        self._max_ctx_limit = int(HARDWARE_MAX_CONTEXT_LENGTH)
        self._recommended_ctx = 14336
        self._is_cloud_model = False

        try:
            cfg = ConfigManager.load_config()
            if is_cloud_api_enabled(cfg) or is_cloud_model_ref(self.model_name):
                self._is_cloud_model = True
                self._resolved_model_path = None
                resolved_cloud = (
                    resolve_cloud_config_for_ref(self.model_name, cfg)
                    if is_cloud_model_ref(self.model_name)
                    else get_active_cloud_config(cfg)
                )
                cloud_ctx = int((resolved_cloud or {}).get("context_length") or (cfg.get("cloud_api") or {}).get("context_length") or 65536)
                cloud_ctx = max(4096, cloud_ctx)
                self._max_ctx_limit = cloud_ctx
                self._recommended_ctx = cloud_ctx
                return
        except Exception:
            pass

        if not self.model_name:
            return
        try:
            from services.layer_budgeter import LayerBudgeter
            p = LayerBudgeter._resolve_model_path_safe(self.model_name)
            self._resolved_model_path = p if (p is not None and p.is_file()) else None
            cfg = ConfigManager.load_config()
            kv_type = str(cfg.get("kv_cache_type") or "q8_0")

            total_vram_mb = 0
            try:
                from utils.system_monitor import SystemMonitor
                total_vram_mb = int(SystemMonitor().get_total_vram_mb() or 0)
            except Exception:
                total_vram_mb = 0

            self._hw_snapshot = {
                "total_vram_mb": total_vram_mb,
                "available_ram_mb": LayerBudgeter.get_available_host_memory_mb(),
                "cache_type": kv_type,
            }

            if self._resolved_model_path is not None:
                meta = LayerBudgeter.parse_gguf_metadata(self._resolved_model_path)
                self._hw_snapshot["params_billions"] = float(meta.get("params_billions") or 7.0)
                native_ctx = int(meta.get("context_length") or 0)
                if native_ctx > 0:
                    self._max_ctx_limit = max(4096, min(int(HARDWARE_MAX_CONTEXT_LENGTH), native_ctx))
                res = LayerBudgeter.resolve_model_adaptive_context(self._resolved_model_path, cache_type=kv_type)
                self._recommended_ctx = int(res.get("recommended_ctx") or 14336)
        except Exception:
            pass

    def _resolve_pixmap(self) -> Optional[QPixmap]:
        """Ищет активные обои в иерархии родительских окон для адаптивной палитры."""
        p = self.logical_parent()
        while p:
            if hasattr(p, "background_pixmap") and p.background_pixmap:
                return p.background_pixmap
            if hasattr(p, "window") and hasattr(p.window, "background_pixmap") and p.window.background_pixmap:
                return p.window.background_pixmap
            if hasattr(p, "_bg_render_cache") and p._bg_render_cache:
                return p._bg_render_cache
            p = p.parent()
        return None

    def update_adaptive_palette(self):
        """
        Адаптирует цветовую палитру окна, карточек параметров и кнопок под активные обои.
        """
        pixmap = self._resolve_pixmap()
        palette = extract_adaptive_palette(pixmap)
        self._current_palette = palette

        self.setStyleSheet(f"""
            ModelSamplingDialog#ModelSamplingDialog {{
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
            QWidget#SamplingBodyWidget {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            #ModelSamplingDialog QWidget {{
                background-color: transparent;
                color: #CBD5E1;
            }}
            #ModelSamplingDialog QScrollArea {{
                background-color: transparent;
                border: none;
            }}
            QFrame.ParamCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 8px;
                padding: 10px 14px;
            }}
            QFrame.ParamCard:hover {{
                background-color: {palette['card_hover']};
                border-color: {palette['card_border']};
            }}
            QLabel#header_title {{
                color: {palette['group_title']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 15px;
                font-weight: 700;
            }}
            QLabel#header_sub {{
                color: {palette['text_secondary']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 11px;
            }}
            QLabel.param_label {{
                color: {palette['text_primary']};
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 12px;
                font-weight: 600;
            }}
            DoubleSpinBox, SpinBox, SamplingDoubleSpinBox, SamplingSpinBox {{
                background-color: {palette['btn']};
                color: {palette['accent']};
                border: 1px solid {palette['btn_border']};
                border-radius: 6px;
                padding: 3px 8px;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-size: 12px;
                font-weight: 600;
                min-width: 105px;
            }}
            DoubleSpinBox:focus, SpinBox:focus, SamplingDoubleSpinBox:focus, SamplingSpinBox:focus {{
                border-color: {palette['accent']};
                background-color: {palette['card_hover']};
            }}
            DoubleSpinBox:disabled, SpinBox:disabled, SamplingDoubleSpinBox:disabled, SamplingSpinBox:disabled {{
                background-color: rgba(15, 23, 42, 0.40);
                border-color: rgba(148, 163, 184, 0.20);
                color: #64748B;
            }}
            PushButton {{
                background-color: {palette['btn']};
                border: 1px solid {palette['btn_border']};
                border-radius: 6px;
                color: #F8FAFC;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-weight: 500;
                font-size: 12px;
                padding: 6px 16px;
            }}
            PushButton:hover {{
                background-color: {palette['btn_hover']};
                border-color: {palette['btn_hover']};
                color: {palette['btn_hover_text']};
                font-weight: 600;
            }}
            PushButton:pressed {{
                background-color: {palette['card_hover']};
                border-color: {palette['border']};
                color: #F8FAFC;
            }}
            PrimaryPushButton {{
                background-color: {palette['accent']};
                border: 1px solid {palette['accent']};
                border-radius: 6px;
                color: #0A0D14;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-weight: 600;
                font-size: 12px;
                padding: 6px 20px;
            }}
            PrimaryPushButton:hover {{
                background-color: {palette['group_title']};
                border-color: {palette['group_title']};
            }}
        """)

    def _setup_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        def bind_tooltip(text: str, *widgets: QWidget) -> None:
            for widget in widgets:
                widget.setToolTip(text)
                widget.installEventFilter(
                    StatusToolTipFilter(
                        widget,
                        showDelay=250,
                        position=ToolTipPosition.TOP,
                    )
                )

        body_widget = QWidget(self)
        body_widget.setObjectName("SamplingBodyWidget")
        body_layout = QVBoxLayout(body_widget)
        body_layout.setContentsMargins(20, 14, 20, 16)
        body_layout.setSpacing(12)

        # Header Title, Autofill Button & Subtitle
        header_top_row = QHBoxLayout()
        header_top_row.setSpacing(8)
        header_box = QVBoxLayout()
        header_box.setSpacing(3)
        if self.mode == "roleplay":
            mode_desc = "Ролевой чат"
            mode_icon = FIF.MESSAGE
        elif self.is_engineer_mode:
            mode_desc = "Инженер"
            mode_icon = FIF.DEVELOPER_TOOLS
        else:
            mode_desc = "Ассистент"
            mode_icon = FIF.CHAT
        main_title = f"Параметры по умолчанию ({mode_desc})" if self.is_global_defaults else f"Параметры сэмплинга ({mode_desc})"
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        title_icon = IconWidget(mode_icon, body_widget)
        title_icon.setFixedSize(20, 20)
        title_row.addWidget(title_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.lbl_title = QLabel(main_title, body_widget)
        self.lbl_title.setObjectName("header_title")
        title_row.addWidget(self.lbl_title, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        header_box.addLayout(title_row)

        sub_msg = (
            "Будут применяться ко всем новым создаваемым диалогам в этом режиме."
            if self.is_global_defaults else
            "Индивидуальная тонкая настройка генерации для активного диалога."
        )
        self.lbl_sub = QLabel(sub_msg, body_widget)
        self.lbl_sub.setObjectName("header_sub")
        header_box.addWidget(self.lbl_sub)

        self.lbl_autofill_source = QLabel("", body_widget)
        self.lbl_autofill_source.setObjectName("lbl_autofill_source")
        self.lbl_autofill_source.setStyleSheet("font-size: 11px; color: #38BDF8; font-weight: 500;")
        self.lbl_autofill_source.setWordWrap(True)
        self.lbl_autofill_source.setVisible(False)
        header_box.addWidget(self.lbl_autofill_source)

        self.btn_autofill = PushButton("✨ Автонастройка", body_widget)
        self.btn_autofill.setObjectName("btn_autofill")
        self.btn_autofill.setFixedHeight(32)
        if not self.model_name:
            self.btn_autofill.setEnabled(False)
            autofill_tip = "Сначала выберите локальную модель для автонастройки."
        else:
            autofill_tip = "Автоматически подобрать параметры под выбранную модель и режим."
        bind_tooltip(autofill_tip, self.btn_autofill)

        header_top_row.addLayout(header_box, 1)
        header_top_row.addWidget(self.btn_autofill, 0, Qt.AlignmentFlag.AlignTop)
        body_layout.addLayout(header_top_row)

        sep = QFrame(body_widget)
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("background-color: rgba(255, 255, 255, 0.08);")
        sep.setFixedHeight(1)
        body_layout.addWidget(sep)

        # Scroll Area for Parameter Cards
        scroll = QScrollArea(body_widget)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._sampling_scroll_delegate = SmoothScrollDelegate(scroll)

        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(0, 4, 10, 4)
        scroll_layout.setSpacing(8)

        # 1. Temperature Card
        card_temp = QFrame(scroll_content)
        card_temp.setProperty("class", "ParamCard")
        lay_temp = QVBoxLayout(card_temp)
        lay_temp.setContentsMargins(12, 10, 12, 10)
        lay_temp.setSpacing(6)

        hdr_temp = QHBoxLayout()
        self.lbl_temp = QLabel("Температура (Temperature):", card_temp)
        self.lbl_temp.setProperty("class", "param_label")
        self.spin_temp = SamplingDoubleSpinBox(card_temp)
        self.spin_temp.setRange(0.10, 2.00)
        self.spin_temp.setSingleStep(0.05)
        self.spin_temp.setDecimals(2)
        hdr_temp.addWidget(self.lbl_temp)
        hdr_temp.addStretch()
        hdr_temp.addWidget(self.spin_temp)
        lay_temp.addLayout(hdr_temp)

        self.slider_temp = SamplingSlider(Qt.Orientation.Horizontal, card_temp)
        self.slider_temp.setRange(10, 200)
        self.slider_temp.setSingleStep(5)
        self.slider_temp.setPageStep(10)
        lay_temp.addWidget(self.slider_temp)
        bind_tooltip(
            "Насколько разнообразным будет ответ. Меньше — стабильнее и сдержаннее, "
            "больше — креативнее и неожиданнее.",
            self.lbl_temp,
            self.spin_temp,
            self.slider_temp,
        )
        scroll_layout.addWidget(card_temp)

        # 2. Min-P Card
        card_min_p = QFrame(scroll_content)
        card_min_p.setProperty("class", "ParamCard")
        lay_min_p = QVBoxLayout(card_min_p)
        lay_min_p.setContentsMargins(12, 10, 12, 10)
        lay_min_p.setSpacing(6)

        hdr_min_p = QHBoxLayout()
        self.lbl_min_p = QLabel("Min-P Sampling:", card_min_p)
        self.lbl_min_p.setProperty("class", "param_label")
        self.spin_min_p = SamplingDoubleSpinBox(card_min_p)
        self.spin_min_p.setRange(0.00, 0.20)
        self.spin_min_p.setSingleStep(0.01)
        self.spin_min_p.setDecimals(2)
        hdr_min_p.addWidget(self.lbl_min_p)
        hdr_min_p.addStretch()
        hdr_min_p.addWidget(self.spin_min_p)
        lay_min_p.addLayout(hdr_min_p)

        self.slider_min_p = SamplingSlider(Qt.Orientation.Horizontal, card_min_p)
        self.slider_min_p.setRange(0, 20)
        self.slider_min_p.setSingleStep(1)
        self.slider_min_p.setPageStep(2)
        lay_min_p.addWidget(self.slider_min_p)
        bind_tooltip(
            "Отбрасывает совсем маловероятные продолжения. Чем выше значение, "
            "тем осторожнее и однообразнее речь; 0 — без фильтра.",
            self.lbl_min_p,
            self.spin_min_p,
            self.slider_min_p,
        )
        scroll_layout.addWidget(card_min_p)

        # 3. Top-P Card
        card_top_p = QFrame(scroll_content)
        card_top_p.setProperty("class", "ParamCard")
        lay_top_p = QVBoxLayout(card_top_p)
        lay_top_p.setContentsMargins(12, 10, 12, 10)
        lay_top_p.setSpacing(6)

        hdr_top_p = QHBoxLayout()
        self.lbl_top_p = QLabel("Ядерная выборка (Top-P):", card_top_p)
        self.lbl_top_p.setProperty("class", "param_label")
        top_p_tip = (
            "Оставляет только достаточно вероятные продолжения. Чем ниже значение, "
            "тем меньше случайных отступлений; 1.00 — фильтр выключен."
        )

        self.spin_top_p = SamplingDoubleSpinBox(card_top_p)
        self.spin_top_p.setRange(0.10, 1.00)
        self.spin_top_p.setSingleStep(0.01)
        self.spin_top_p.setDecimals(2)
        hdr_top_p.addWidget(self.lbl_top_p)
        hdr_top_p.addStretch()
        hdr_top_p.addWidget(self.spin_top_p)
        lay_top_p.addLayout(hdr_top_p)

        self.slider_top_p = SamplingSlider(Qt.Orientation.Horizontal, card_top_p)
        self.slider_top_p.setRange(10, 100)
        self.slider_top_p.setSingleStep(1)
        self.slider_top_p.setPageStep(5)
        lay_top_p.addWidget(self.slider_top_p)
        bind_tooltip(top_p_tip, self.lbl_top_p, self.spin_top_p, self.slider_top_p)
        scroll_layout.addWidget(card_top_p)

        # 4. Repetition Penalty Card
        card_rep = QFrame(scroll_content)
        card_rep.setProperty("class", "ParamCard")
        lay_rep = QVBoxLayout(card_rep)
        lay_rep.setContentsMargins(12, 10, 12, 10)
        lay_rep.setSpacing(6)

        hdr_rep = QHBoxLayout()
        self.lbl_rep_pen = QLabel("Штраф за повторы (Repetition Penalty):", card_rep)
        self.lbl_rep_pen.setProperty("class", "param_label")
        self.spin_rep_pen = SamplingDoubleSpinBox(card_rep)
        self.spin_rep_pen.setRange(1.00, 1.30)
        self.spin_rep_pen.setSingleStep(0.01)
        self.spin_rep_pen.setDecimals(2)
        hdr_rep.addWidget(self.lbl_rep_pen)
        hdr_rep.addStretch()
        hdr_rep.addWidget(self.spin_rep_pen)
        lay_rep.addLayout(hdr_rep)

        self.slider_rep_pen = SamplingSlider(Qt.Orientation.Horizontal, card_rep)
        self.slider_rep_pen.setRange(100, 130)
        self.slider_rep_pen.setSingleStep(1)
        self.slider_rep_pen.setPageStep(5)
        lay_rep.addWidget(self.slider_rep_pen)
        bind_tooltip(
            "Заставляет модель реже повторять уже использованные слова. Чем выше значение, "
            "тем сильнее штраф; слишком большое значение делает речь неестественной.",
            self.lbl_rep_pen,
            self.spin_rep_pen,
            self.slider_rep_pen,
        )
        scroll_layout.addWidget(card_rep)

        # 5. DRY Multiplier Card
        card_dry = QFrame(scroll_content)
        card_dry.setProperty("class", "ParamCard")
        lay_dry = QVBoxLayout(card_dry)
        lay_dry.setContentsMargins(12, 10, 12, 10)
        lay_dry.setSpacing(6)

        hdr_dry = QHBoxLayout()
        self.lbl_dry = QLabel("Штраф шаблонов DRY (Don't Repeat Yourself):", card_dry)
        self.lbl_dry.setProperty("class", "param_label")
        dry_tip = "Не даёт модели зацикливаться на повторяющихся фразах и шаблонах. 0 — выключено."

        self.spin_dry = SamplingDoubleSpinBox(card_dry)
        self.spin_dry.setRange(0.00, 1.50)
        self.spin_dry.setSingleStep(0.05)
        self.spin_dry.setDecimals(2)
        hdr_dry.addWidget(self.lbl_dry)
        hdr_dry.addStretch()
        hdr_dry.addWidget(self.spin_dry)
        lay_dry.addLayout(hdr_dry)

        self.slider_dry = SamplingSlider(Qt.Orientation.Horizontal, card_dry)
        self.slider_dry.setRange(0, 150)
        self.slider_dry.setSingleStep(5)
        self.slider_dry.setPageStep(10)
        lay_dry.addWidget(self.slider_dry)
        bind_tooltip(dry_tip, self.lbl_dry, self.spin_dry, self.slider_dry)
        scroll_layout.addWidget(card_dry)

        # 6. XTC Probability Card
        card_xtc_prob = QFrame(scroll_content)
        card_xtc_prob.setProperty("class", "ParamCard")
        lay_xtc_prob = QVBoxLayout(card_xtc_prob)
        lay_xtc_prob.setContentsMargins(12, 10, 12, 10)
        lay_xtc_prob.setSpacing(6)

        hdr_xtc_prob = QHBoxLayout()
        self.lbl_xtc_prob = QLabel("Срез клише XTC (Вероятность):", card_xtc_prob)
        self.lbl_xtc_prob.setProperty("class", "param_label")
        xtc_prob_tip = (
            "Как часто модель пропускает самое очевидное продолжение ради более живого варианта. "
            "0 — выключено."
        )

        self.spin_xtc_prob = SamplingDoubleSpinBox(card_xtc_prob)
        self.spin_xtc_prob.setRange(0.00, 1.00)
        self.spin_xtc_prob.setSingleStep(0.05)
        self.spin_xtc_prob.setDecimals(2)
        hdr_xtc_prob.addWidget(self.lbl_xtc_prob)
        hdr_xtc_prob.addStretch()
        hdr_xtc_prob.addWidget(self.spin_xtc_prob)
        lay_xtc_prob.addLayout(hdr_xtc_prob)

        self.slider_xtc_prob = SamplingSlider(Qt.Orientation.Horizontal, card_xtc_prob)
        self.slider_xtc_prob.setRange(0, 100)
        self.slider_xtc_prob.setSingleStep(5)
        self.slider_xtc_prob.setPageStep(10)
        lay_xtc_prob.addWidget(self.slider_xtc_prob)
        bind_tooltip(xtc_prob_tip, self.lbl_xtc_prob, self.spin_xtc_prob, self.slider_xtc_prob)
        scroll_layout.addWidget(card_xtc_prob)

        # 7. XTC Threshold Card
        card_xtc_thresh = QFrame(scroll_content)
        card_xtc_thresh.setProperty("class", "ParamCard")
        lay_xtc_thresh = QVBoxLayout(card_xtc_thresh)
        lay_xtc_thresh.setContentsMargins(12, 10, 12, 10)
        lay_xtc_thresh.setSpacing(6)

        hdr_xtc_thresh = QHBoxLayout()
        self.lbl_xtc_thresh = QLabel("Порог уверенности XTC:", card_xtc_thresh)
        self.lbl_xtc_thresh.setProperty("class", "param_label")
        xtc_thresh_tip = (
            "Насколько уверенной должна быть модель в слове, чтобы XTC его не трогал. "
            "Чем выше значение, тем больше таких слов."
        )

        self.spin_xtc_thresh = SamplingDoubleSpinBox(card_xtc_thresh)
        self.spin_xtc_thresh.setRange(0.00, 0.50)
        self.spin_xtc_thresh.setSingleStep(0.01)
        self.spin_xtc_thresh.setDecimals(2)
        hdr_xtc_thresh.addWidget(self.lbl_xtc_thresh)
        hdr_xtc_thresh.addStretch()
        hdr_xtc_thresh.addWidget(self.spin_xtc_thresh)
        lay_xtc_thresh.addLayout(hdr_xtc_thresh)

        self.slider_xtc_thresh = SamplingSlider(Qt.Orientation.Horizontal, card_xtc_thresh)
        self.slider_xtc_thresh.setRange(0, 50)
        self.slider_xtc_thresh.setSingleStep(1)
        self.slider_xtc_thresh.setPageStep(5)
        lay_xtc_thresh.addWidget(self.slider_xtc_thresh)
        bind_tooltip(
            xtc_thresh_tip,
            self.lbl_xtc_thresh,
            self.spin_xtc_thresh,
            self.slider_xtc_thresh,
        )
        scroll_layout.addWidget(card_xtc_thresh)

        # 8. Max Tokens Card
        card_tokens = QFrame(scroll_content)
        card_tokens.setProperty("class", "ParamCard")
        lay_tokens = QVBoxLayout(card_tokens)
        lay_tokens.setContentsMargins(12, 10, 12, 10)
        lay_tokens.setSpacing(6)

        hdr_tok = QHBoxLayout()
        self.lbl_tok = QLabel("Макс. токенов (Max Tokens):", card_tokens)
        self.lbl_tok.setProperty("class", "param_label")
        self.spin_max_tokens = SamplingSpinBox(card_tokens)
        self.spin_max_tokens.setRange(256, 12288)
        self.spin_max_tokens.setSingleStep(64)
        hdr_tok.addWidget(self.lbl_tok)
        hdr_tok.addStretch()
        hdr_tok.addWidget(self.spin_max_tokens)
        lay_tokens.addLayout(hdr_tok)

        self.slider_max_tokens = SamplingSlider(Qt.Orientation.Horizontal, card_tokens)
        self.slider_max_tokens.setRange(256, 12288)
        self.slider_max_tokens.setSingleStep(64)
        self.slider_max_tokens.setPageStep(256)
        lay_tokens.addWidget(self.slider_max_tokens)
        bind_tooltip(
            "Максимальная длина одного ответа. Чем больше значение, тем длиннее может быть ответ "
            "и тем дольше идёт генерация.",
            self.lbl_tok,
            self.spin_max_tokens,
            self.slider_max_tokens,
        )
        scroll_layout.addWidget(card_tokens)

        # 9. Context Length Card (Adaptive + Manual Override)
        card_ctx = QFrame(scroll_content)
        card_ctx.setProperty("class", "ParamCard")
        lay_ctx = QVBoxLayout(card_ctx)
        lay_ctx.setContentsMargins(12, 10, 12, 10)
        lay_ctx.setSpacing(6)

        hdr_ctx = QHBoxLayout()
        ctx_title = f"Контекстное окно ({self.model_name}):" if self.model_name else "Контекстное окно (Context Length):"
        self.lbl_ctx = QLabel(ctx_title, card_ctx)
        self.lbl_ctx.setProperty("class", "param_label")
        self.lbl_ctx.setWordWrap(True)

        self.btn_ctx_auto = PushButton("Авто", card_ctx)
        self.btn_ctx_auto.setObjectName("btn_ctx_auto")
        self.btn_ctx_auto.setFixedHeight(28)
        bind_tooltip(
            "Вернуть автоматический размер контекста, подобранный под вашу видеокарту и память.",
            self.btn_ctx_auto,
        )

        self.spin_ctx = SamplingSpinBox(card_ctx)
        self.spin_ctx.setRange(4096, max(4096, self._max_ctx_limit))
        self.spin_ctx.setSingleStep(512)

        hdr_ctx.addWidget(self.lbl_ctx, 1)
        hdr_ctx.addWidget(self.btn_ctx_auto)
        hdr_ctx.addWidget(self.spin_ctx)
        lay_ctx.addLayout(hdr_ctx)

        self.slider_ctx = SamplingSlider(Qt.Orientation.Horizontal, card_ctx)
        self.slider_ctx.setRange(4096, max(4096, self._max_ctx_limit))
        self.slider_ctx.setSingleStep(512)
        self.slider_ctx.setPageStep(2048)
        lay_ctx.addWidget(self.slider_ctx)
        bind_tooltip(
            "Сколько последних сообщений и текста модель помнит при ответе. Чем больше контекст, "
            "тем больше диалога она учитывает, но тем больше памяти требуется.",
            self.lbl_ctx,
            self.spin_ctx,
            self.slider_ctx,
        )

        self.lbl_ctx_forecast = QLabel("", card_ctx)
        self.lbl_ctx_forecast.setObjectName("lbl_ctx_forecast")
        self.lbl_ctx_forecast.setStyleSheet("font-size: 11px; color: #94A3B8;")
        self.lbl_ctx_forecast.setWordWrap(True)
        lay_ctx.addWidget(self.lbl_ctx_forecast)

        scroll_layout.addWidget(card_ctx)

        scroll.setWidget(scroll_content)
        body_layout.addWidget(scroll, 1)

        # Bottom Control Buttons
        btn_box = QHBoxLayout()
        btn_box.setSpacing(10)

        self.btn_reset = PushButton(FIF.SYNC, "Сбросить по умолчанию", body_widget)
        self.btn_reset.setObjectName("btn_reset")
        self.btn_reset.clicked.connect(self._reset_defaults)
        bind_tooltip("Вернуть значения по умолчанию для этого режима.", self.btn_reset)
        btn_box.addWidget(self.btn_reset)

        btn_box.addStretch()

        self.btn_cancel = PushButton("Отмена", body_widget)
        self.btn_cancel.clicked.connect(self.reject)
        bind_tooltip("Закрыть окно без сохранения изменений.", self.btn_cancel)
        btn_box.addWidget(self.btn_cancel)

        self.btn_save = PrimaryPushButton("Сохранить", body_widget)
        self.btn_save.setObjectName("btn_save")
        self.btn_save.clicked.connect(self.accept)
        bind_tooltip("Сохранить выбранные параметры.", self.btn_save)
        btn_box.addWidget(self.btn_save)

        body_layout.addLayout(btn_box)

        root_layout.addWidget(self.titleBar)
        root_layout.addWidget(body_widget, 1)

    def _init_values_and_locks(self):
        active_mode = "engineer" if self.is_engineer_mode else self.mode
        ref_params = get_default_sampling_params(active_mode)
        ref_temp = ref_params["temperature"]
        ref_min_p = ref_params["min_p"]
        ref_top_p = ref_params.get("top_p", 1.00 if self.is_engineer_mode else 0.95)
        ref_rep_pen = ref_params["repeat_penalty"]
        ref_dry = ref_params.get("dry_multiplier", 0.00 if self.is_engineer_mode else 0.80)
        ref_xtc_prob = ref_params.get("xtc_probability", 0.00 if self.is_engineer_mode else 0.20)
        ref_xtc_thresh = ref_params.get("xtc_threshold", 0.10)
        ref_max_tok = ref_params["max_tokens"]

        init_temp = float(self.current_params.get("temperature", ref_temp))
        init_min_p = float(self.current_params.get("min_p", ref_min_p))
        init_top_p = float(self.current_params.get("top_p", ref_top_p))
        init_rep_pen = float(self.current_params.get("repeat_penalty", ref_rep_pen))
        init_dry = float(self.current_params.get("dry_multiplier", ref_dry))
        init_xtc_prob = float(self.current_params.get("xtc_probability", ref_xtc_prob))
        init_xtc_thresh = float(self.current_params.get("xtc_threshold", ref_xtc_thresh))
        init_max_tokens = int(self.current_params.get("max_tokens", ref_max_tok))

        self.spin_temp.setValue(init_temp)
        self._on_temp_spin_changed(init_temp)

        if self.is_engineer_mode:
            # Температура разблокирована для свободного управления креативностью генерации кода
            self.spin_temp.setEnabled(True)
            self.slider_temp.setEnabled(True)

            self.spin_dry.setValue(0.00)
            self._on_dry_spin_changed(0.00)
            self.spin_dry.setEnabled(False)
            self.slider_dry.setEnabled(False)
            self.lbl_dry.setText("Штраф шаблонов DRY: 🔒 0.00 (Режим «⚡ Инженер»)")
            self.lbl_dry.setStyleSheet("color: #00F0FF; font-weight: bold;")
            dry_eng_tip = (
                "В режиме «Инженер» DRY выключен, чтобы не искажать повторы "
                "и точные команды в коде."
            )
            self.spin_dry.setToolTip(dry_eng_tip)
            self.slider_dry.setToolTip(dry_eng_tip)
            self.lbl_dry.setToolTip(dry_eng_tip)

            self.spin_xtc_prob.setValue(0.00)
            self._on_xtc_prob_spin_changed(0.00)
            self.spin_xtc_prob.setEnabled(False)
            self.slider_xtc_prob.setEnabled(False)
            self.lbl_xtc_prob.setText("Срез клише XTC: 🔒 0.00 (Режим «⚡ Инженер»)")
            self.lbl_xtc_prob.setStyleSheet("color: #00F0FF; font-weight: bold;")
            xtc_eng_tip = (
                "В режиме «Инженер» XTC выключен, чтобы не менять самые вероятные "
                "слова в коде и командах."
            )
            self.spin_xtc_prob.setToolTip(xtc_eng_tip)
            self.slider_xtc_prob.setToolTip(xtc_eng_tip)
            self.lbl_xtc_prob.setToolTip(xtc_eng_tip)
        else:
            self.spin_dry.setValue(init_dry)
            self._on_dry_spin_changed(init_dry)
            self.spin_xtc_prob.setValue(init_xtc_prob)
            self._on_xtc_prob_spin_changed(init_xtc_prob)

        self.spin_xtc_thresh.setValue(init_xtc_thresh)
        self._on_xtc_thresh_spin_changed(init_xtc_thresh)

        self.spin_min_p.setValue(init_min_p)
        self._on_min_p_spin_changed(init_min_p)

        self.spin_top_p.setValue(init_top_p)
        self._on_top_p_spin_changed(init_top_p)

        self.spin_rep_pen.setValue(init_rep_pen)
        self._on_rep_pen_spin_changed(init_rep_pen)

        self.spin_max_tokens.setValue(init_max_tokens)
        self._on_max_tokens_spin_changed(init_max_tokens)

        if getattr(self, "_is_cloud_model", False):
            cloud_tip = (
                "Параметр действует только для локальной модели. "
                "Облачный API его не использует."
            )
            for spin_w, slider_w, lbl_w, base_lbl in (
                (self.spin_min_p, self.slider_min_p, self.lbl_min_p, "Min-P Sampling:"),
                (self.spin_rep_pen, self.slider_rep_pen, self.lbl_rep_pen, "Штраф повторов (Repetition Penalty):"),
                (self.spin_dry, self.slider_dry, self.lbl_dry, "Штраф шаблонов DRY:"),
                (self.spin_xtc_prob, self.slider_xtc_prob, self.lbl_xtc_prob, "Срез клише XTC (Вероятность):"),
                (self.spin_xtc_thresh, self.slider_xtc_thresh, self.lbl_xtc_thresh, "Порог среза XTC (Threshold):"),
            ):
                spin_w.setEnabled(False)
                slider_w.setEnabled(False)
                lbl_w.setText(f"{base_lbl} ☁️ только для локального llama-server")
                lbl_w.setStyleSheet("color: #64748B;")
                spin_w.setToolTip(cloud_tip)
                slider_w.setToolTip(cloud_tip)
                lbl_w.setToolTip(cloud_tip)
            if hasattr(self, "btn_autofill"):
                self.btn_autofill.setEnabled(False)
                self.btn_autofill.setToolTip("Для облачной модели автонастройка недоступна.")

        # Инициализация контекста: для сессии — из current_params["context_length"], для глобальных — из model_context_overrides
        init_override = None
        if not self.is_global_defaults and self.current_params.get("context_length"):
            try:
                init_override = int(self.current_params["context_length"])
            except (ValueError, TypeError):
                init_override = None
        elif self.model_name:
            try:
                from services.layer_budgeter import LayerBudgeter
                init_override = LayerBudgeter._get_manual_context_override(
                    self.model_name, resolved_path=self._resolved_model_path
                )
            except Exception:
                init_override = None

        if init_override is not None and init_override > 0:
            self.is_context_auto = False
            init_ctx = max(4096, min(self._max_ctx_limit, int(init_override)))
        else:
            self.is_context_auto = True
            init_ctx = max(4096, min(self._max_ctx_limit, int(self._recommended_ctx)))

        self._initial_effective_ctx = init_ctx
        self._initial_is_context_auto = self.is_context_auto
        self._set_ctx_widgets(init_ctx)
        self._update_ctx_forecast(init_ctx)

    def _connect_signals(self):
        """Connect signals for real-time dynamic synchronization on the fly."""
        self.slider_temp.valueChanged.connect(self._on_temp_slider_changed)
        self.slider_temp.sliderMoved.connect(self._on_temp_slider_changed)
        self.spin_temp.valueChanged.connect(self._on_temp_spin_changed)

        self.slider_min_p.valueChanged.connect(self._on_min_p_slider_changed)
        self.slider_min_p.sliderMoved.connect(self._on_min_p_slider_changed)
        self.spin_min_p.valueChanged.connect(self._on_min_p_spin_changed)

        self.slider_top_p.valueChanged.connect(self._on_top_p_slider_changed)
        self.slider_top_p.sliderMoved.connect(self._on_top_p_slider_changed)
        self.spin_top_p.valueChanged.connect(self._on_top_p_spin_changed)

        self.slider_rep_pen.valueChanged.connect(self._on_rep_pen_slider_changed)
        self.slider_rep_pen.sliderMoved.connect(self._on_rep_pen_slider_changed)
        self.spin_rep_pen.valueChanged.connect(self._on_rep_pen_spin_changed)

        self.slider_dry.valueChanged.connect(self._on_dry_slider_changed)
        self.slider_dry.sliderMoved.connect(self._on_dry_slider_changed)
        self.spin_dry.valueChanged.connect(self._on_dry_spin_changed)

        self.slider_xtc_prob.valueChanged.connect(self._on_xtc_prob_slider_changed)
        self.slider_xtc_prob.sliderMoved.connect(self._on_xtc_prob_slider_changed)
        self.spin_xtc_prob.valueChanged.connect(self._on_xtc_prob_spin_changed)

        self.slider_xtc_thresh.valueChanged.connect(self._on_xtc_thresh_slider_changed)
        self.slider_xtc_thresh.sliderMoved.connect(self._on_xtc_thresh_slider_changed)
        self.spin_xtc_thresh.valueChanged.connect(self._on_xtc_thresh_spin_changed)

        self.slider_max_tokens.valueChanged.connect(self._on_max_tokens_slider_changed)
        self.slider_max_tokens.sliderMoved.connect(self._on_max_tokens_slider_changed)
        self.spin_max_tokens.valueChanged.connect(self._on_max_tokens_spin_changed)

        self.slider_ctx.valueChanged.connect(self._on_ctx_slider_changed)
        self.slider_ctx.sliderMoved.connect(self._on_ctx_slider_changed)
        self.spin_ctx.valueChanged.connect(self._on_ctx_spin_changed)
        self.btn_ctx_auto.clicked.connect(self._on_ctx_auto_clicked)
        self.btn_autofill.clicked.connect(self._on_autofill_clicked)

    def _on_user_input_changed(self):
        if not getattr(self, "_is_resetting", False):
            self.was_reset_to_defaults = False
            self._autofill_request_id = getattr(self, "_autofill_request_id", 0) + 1
            if getattr(self, "_autofill_worker", None) is not None:
                self._cleanup_autofill_worker()
                if hasattr(self, "btn_autofill"):
                    self.btn_autofill.setEnabled(bool(self.model_name))
                    self.btn_autofill.setText("✨ Автонастройка")

    def _on_temp_slider_changed(self, val: int):
        self._on_user_input_changed()
        target = round(val / 100.0, 2)
        if abs(self.spin_temp.value() - target) > 0.001:
            self.spin_temp.blockSignals(True)
            self.spin_temp.setValue(target)
            self.spin_temp.blockSignals(False)

    def _on_temp_spin_changed(self, val: float):
        self._on_user_input_changed()
        target = int(round(val * 100))
        if self.slider_temp.value() != target:
            self.slider_temp.blockSignals(True)
            self.slider_temp.setValue(target)
            self.slider_temp.blockSignals(False)

    def _on_min_p_slider_changed(self, val: int):
        self._on_user_input_changed()
        target = round(val / 100.0, 2)
        if abs(self.spin_min_p.value() - target) > 0.001:
            self.spin_min_p.blockSignals(True)
            self.spin_min_p.setValue(target)
            self.spin_min_p.blockSignals(False)

    def _on_min_p_spin_changed(self, val: float):
        self._on_user_input_changed()
        target = int(round(val * 100))
        if self.slider_min_p.value() != target:
            self.slider_min_p.blockSignals(True)
            self.slider_min_p.setValue(target)
            self.slider_min_p.blockSignals(False)

    def _on_top_p_slider_changed(self, val: int):
        target = round(val / 100.0, 2)
        if abs(self.spin_top_p.value() - target) > 0.001:
            self.spin_top_p.blockSignals(True)
            self.spin_top_p.setValue(target)
            self.spin_top_p.blockSignals(False)
        self._on_user_input_changed()

    def _on_top_p_spin_changed(self, val: float):
        target = int(round(val * 100))
        if self.slider_top_p.value() != target:
            self.slider_top_p.blockSignals(True)
            self.slider_top_p.setValue(target)
            self.slider_top_p.blockSignals(False)
        self._on_user_input_changed()

    def _on_rep_pen_slider_changed(self, val: int):
        self._on_user_input_changed()
        target = round(val / 100.0, 2)
        if abs(self.spin_rep_pen.value() - target) > 0.001:
            self.spin_rep_pen.blockSignals(True)
            self.spin_rep_pen.setValue(target)
            self.spin_rep_pen.blockSignals(False)

    def _on_rep_pen_spin_changed(self, val: float):
        self._on_user_input_changed()
        target = int(round(val * 100))
        if self.slider_rep_pen.value() != target:
            self.slider_rep_pen.blockSignals(True)
            self.slider_rep_pen.setValue(target)
            self.slider_rep_pen.blockSignals(False)

    def _on_dry_slider_changed(self, val: int):
        self._on_user_input_changed()
        target = round(val / 100.0, 2)
        if abs(self.spin_dry.value() - target) > 0.001:
            self.spin_dry.blockSignals(True)
            self.spin_dry.setValue(target)
            self.spin_dry.blockSignals(False)

    def _on_dry_spin_changed(self, val: float):
        self._on_user_input_changed()
        target = int(round(val * 100))
        if self.slider_dry.value() != target:
            self.slider_dry.blockSignals(True)
            self.slider_dry.setValue(target)
            self.slider_dry.blockSignals(False)

    def _on_xtc_prob_slider_changed(self, val: int):
        self._on_user_input_changed()
        target = round(val / 100.0, 2)
        if abs(self.spin_xtc_prob.value() - target) > 0.001:
            self.spin_xtc_prob.blockSignals(True)
            self.spin_xtc_prob.setValue(target)
            self.spin_xtc_prob.blockSignals(False)

    def _on_xtc_prob_spin_changed(self, val: float):
        self._on_user_input_changed()
        target = int(round(val * 100))
        if self.slider_xtc_prob.value() != target:
            self.slider_xtc_prob.blockSignals(True)
            self.slider_xtc_prob.setValue(target)
            self.slider_xtc_prob.blockSignals(False)

    def _on_xtc_thresh_slider_changed(self, val: int):
        self._on_user_input_changed()
        target = round(val / 100.0, 2)
        if abs(self.spin_xtc_thresh.value() - target) > 0.001:
            self.spin_xtc_thresh.blockSignals(True)
            self.spin_xtc_thresh.setValue(target)
            self.spin_xtc_thresh.blockSignals(False)

    def _on_xtc_thresh_spin_changed(self, val: float):
        self._on_user_input_changed()
        target = int(round(val * 100))
        if self.slider_xtc_thresh.value() != target:
            self.slider_xtc_thresh.blockSignals(True)
            self.slider_xtc_thresh.setValue(target)
            self.slider_xtc_thresh.blockSignals(False)

    def _on_max_tokens_slider_changed(self, val: int):
        self._on_user_input_changed()
        snapped = round(val / 64) * 64
        snapped = max(256, min(12288, snapped))
        if self.spin_max_tokens.value() != snapped:
            self.spin_max_tokens.blockSignals(True)
            self.spin_max_tokens.setValue(snapped)
            self.spin_max_tokens.blockSignals(False)

    def _on_max_tokens_spin_changed(self, val: int):
        self._on_user_input_changed()
        if self.slider_max_tokens.value() != val:
            self.slider_max_tokens.blockSignals(True)
            self.slider_max_tokens.setValue(val)
            self.slider_max_tokens.blockSignals(False)

    def _set_ctx_widgets(self, val: int) -> None:
        clamped = max(4096, min(self._max_ctx_limit, int(val)))
        self.spin_ctx.blockSignals(True)
        self.spin_ctx.setValue(clamped)
        self.spin_ctx.blockSignals(False)
        self.slider_ctx.blockSignals(True)
        self.slider_ctx.setValue(clamped)
        self.slider_ctx.blockSignals(False)

    def _on_ctx_slider_changed(self, val: int) -> None:
        self._on_user_input_changed()
        self.is_context_auto = False
        snapped = round(val / 512) * 512
        snapped = max(4096, min(self._max_ctx_limit, snapped))
        if self.spin_ctx.value() != snapped:
            self.spin_ctx.blockSignals(True)
            self.spin_ctx.setValue(snapped)
            self.spin_ctx.blockSignals(False)
        self._update_ctx_forecast(snapped)

    def _on_ctx_spin_changed(self, val: int) -> None:
        self._on_user_input_changed()
        self.is_context_auto = False
        clamped = max(4096, min(self._max_ctx_limit, int(val)))
        if self.slider_ctx.value() != clamped:
            self.slider_ctx.blockSignals(True)
            self.slider_ctx.setValue(clamped)
            self.slider_ctx.blockSignals(False)
        self._update_ctx_forecast(clamped)

    def _on_ctx_auto_clicked(self) -> None:
        self.is_context_auto = True
        rec = max(4096, min(self._max_ctx_limit, int(self._recommended_ctx)))
        self._set_ctx_widgets(rec)
        self._update_ctx_forecast(rec)

    def _update_ctx_forecast(self, ctx_val: int) -> None:
        mode_tag = f"Авто ({self._recommended_ctx})" if self.is_context_auto else "Ручной"
        if getattr(self, "_is_cloud_model", False):
            self.lbl_ctx_forecast.setText(
                f"☁️ Cloud API: лимит {int(ctx_val)} из {self._max_ctx_limit} токенов (локальная VRAM не расходуется)"
            )
            self.lbl_ctx_forecast.setStyleSheet("font-size: 11px; color: #38BDF8;")
            return
        if self._resolved_model_path is None:
            self.lbl_ctx_forecast.setText(f"Режим: {mode_tag} • Прогноз VRAM недоступен (GGUF-файл не выбран)")
            self.lbl_ctx_forecast.setStyleSheet("font-size: 11px; color: #94A3B8;")
            return
        try:
            from services.layer_budgeter import LayerBudgeter
            post_forge_used = float(LayerBudgeter.FORGE_RESIDENT_CUDA_MB)
            eval_margin = LayerBudgeter._get_eval_margin_mb(float(self._hw_snapshot.get("params_billions") or 7.0))
            ngl, can_run, _, audit = LayerBudgeter.calculate_layer_offload(
                self._resolved_model_path,
                target_context=int(ctx_val),
                total_vram_mb=self._hw_snapshot.get("total_vram_mb"),
                available_ram_mb=self._hw_snapshot.get("available_ram_mb"),
                cache_type=self._hw_snapshot.get("cache_type"),
                is_arbiter_managed=True,
                current_used_vram_mb=post_forge_used,
                fragmentation_margin_mb=eval_margin,
                silent=True,
            )
            tot_layers = int(audit.get("total_layers") or 28)
            eff_gpu = tot_layers if ngl >= tot_layers else max(0, int(ngl))
            ram_layers = max(0, tot_layers - eff_gpu)
            kv_mb = int(audit.get("kv_cache_mb") or 0)
            tot_vram = int(audit.get("total_vram_mb") or 0)
            est_used_mb = (
                float(audit.get("base_overhead_mb") or 0.0)
                + eff_gpu * float(audit.get("layer_weight_mb") or 0.0)
                + kv_mb
                + float(audit.get("compute_buffer_mb") or 0.0)
            )
            vram_str = f"{est_used_mb / 1024.0:.1f} / {tot_vram / 1024.0:.1f} ГБ" if tot_vram > 0 else "CPU"
            status_txt = f"{mode_tag} • GPU: {eff_gpu}/{tot_layers} слоёв • RAM: {ram_layers} • KV: {kv_mb} МБ • VRAM: ~{vram_str}"
            if not can_run:
                color = "#EF4444"
                status_txt += " (Недостаточно RAM/VRAM!)"
            elif ram_layers > 0:
                color = "#F59E0B"
            else:
                color = "#10B981"
            self.lbl_ctx_forecast.setText(status_txt)
            self.lbl_ctx_forecast.setStyleSheet(f"font-size: 11px; color: {color};")
        except Exception:
            self.lbl_ctx_forecast.setText(f"Режим: {mode_tag} • Контекст: {ctx_val}")
            self.lbl_ctx_forecast.setStyleSheet("font-size: 11px; color: #94A3B8;")

    def _reset_defaults(self):
        self._is_resetting = True
        self._autofill_request_id = getattr(self, "_autofill_request_id", 0) + 1
        self._cleanup_autofill_worker()
        if hasattr(self, "btn_autofill"):
            self.btn_autofill.setEnabled(bool(self.model_name))
            self.btn_autofill.setText("✨ Автонастройка")
        try:
            active_mode = "engineer" if self.is_engineer_mode else self.mode
            if self.is_global_defaults:
                import copy
                from config import MODE_PROFILES
                from utils.config_manager import ConfigManager
                defaults = copy.deepcopy(MODE_PROFILES.get(active_mode, MODE_PROFILES["assistant"]).get("sampling", {}))
                cfg_defaults = ConfigManager.load_config().get(f"default_sampling_{active_mode}")
                if isinstance(cfg_defaults, dict):
                    defaults.update(cfg_defaults)
            else:
                from services.session_manager import get_effective_sampling_params
                defaults = get_effective_sampling_params(active_mode, model_name=self.model_name)

            if self.is_engineer_mode:
                self.spin_temp.setValue(defaults["temperature"])
                self.slider_temp.setValue(int(round(defaults["temperature"] * 100)))
                self.spin_dry.setValue(0.00)
                self.slider_dry.setValue(0)
                self.spin_xtc_prob.setValue(0.00)
                self.slider_xtc_prob.setValue(0)
            else:
                self.spin_temp.setValue(defaults["temperature"])
                self.slider_temp.setValue(int(round(defaults["temperature"] * 100)))
                dry_val = float(defaults.get("dry_multiplier", 0.80 if not self.is_engineer_mode else 0.00))
                self.spin_dry.setValue(dry_val)
                self.slider_dry.setValue(int(round(dry_val * 100)))
                xtc_p_val = float(defaults.get("xtc_probability", 0.20 if self.mode == "assistant" else 0.30))
                self.spin_xtc_prob.setValue(xtc_p_val)
                self.slider_xtc_prob.setValue(int(round(xtc_p_val * 100)))

            self.spin_min_p.setValue(defaults["min_p"])
            self.slider_min_p.setValue(int(round(defaults["min_p"] * 100)))
            top_p_def = float(defaults.get("top_p", 1.00 if self.is_engineer_mode else 0.95))
            self.spin_top_p.setValue(top_p_def)
            self.slider_top_p.setValue(int(round(top_p_def * 100)))

            xtc_t_val = float(defaults.get("xtc_threshold", 0.10))
            self.spin_xtc_thresh.setValue(xtc_t_val)
            self.slider_xtc_thresh.setValue(int(round(xtc_t_val * 100)))

            self.spin_rep_pen.setValue(defaults["repeat_penalty"])
            self.slider_rep_pen.setValue(int(round(defaults["repeat_penalty"] * 100)))
            self.spin_max_tokens.setValue(defaults["max_tokens"])
            self.slider_max_tokens.setValue(defaults["max_tokens"])

            self.is_context_auto = True
            self._context_changed_by_autofill = False
            rec = max(4096, min(self._max_ctx_limit, int(self._recommended_ctx)))
            self._set_ctx_widgets(rec)
            self._update_ctx_forecast(rec)

            if hasattr(self, "lbl_autofill_source"):
                self.lbl_autofill_source.clear()
                self.lbl_autofill_source.setVisible(False)

            self.current_params["top_p"] = top_p_def
        finally:
            self._is_resetting = False
            self.was_reset_to_defaults = True

    _on_reset_clicked = _reset_defaults

    def get_sampling_params(self) -> Dict[str, Any]:
        params = {
            "temperature": round(self.spin_temp.value(), 2),
            "min_p": round(self.spin_min_p.value(), 2),
            "top_p": round(self.spin_top_p.value(), 2),
            "repeat_penalty": round(self.spin_rep_pen.value(), 2),
            "dry_multiplier": round(self.spin_dry.value(), 2),
            "xtc_probability": 0.00 if self.is_engineer_mode else round(self.spin_xtc_prob.value(), 2),
            "xtc_threshold": round(self.spin_xtc_thresh.value(), 2),
            "max_tokens": int(self.spin_max_tokens.value())
        }
        if self.is_engineer_mode:
            params["dry_multiplier"] = 0.00
            params["xtc_probability"] = 0.00
        # Аккуратно сохраняем флаг is_dm_mode, если он уже присутствовал в параметрах
        if "is_dm_mode" in self.current_params:
            params["is_dm_mode"] = self.current_params["is_dm_mode"]
        if not self.is_global_defaults and not self.is_context_auto:
            params["context_length"] = int(self.spin_ctx.value())
        return params

    def get_context_override(self) -> Optional[int]:
        """Возвращает ручной оверрайд контекста или None при режиме 'Авто'."""
        if self.is_context_auto:
            return None
        return int(self.spin_ctx.value())

    @property
    def context_changed(self) -> bool:
        """True, если пользователь или автонастройка изменили значение контекста или режим Авто/Ручной."""
        return (
            bool(getattr(self, "_context_changed_by_autofill", False))
            or int(self.spin_ctx.value()) != int(getattr(self, "_initial_effective_ctx", 0))
            or bool(self.is_context_auto) != bool(getattr(self, "_initial_is_context_auto", True))
        )

    def _cleanup_autofill_worker(self) -> None:
        worker = getattr(self, "_autofill_worker", None)
        if worker is not None:
            logger.debug("[SamplingAutoFill] Прерывание активного воркера при закрытии/сбросе диалога")
            try:
                if hasattr(worker, "abort"):
                    worker.abort()
                for sig_name in ("preset_ready", "error_occurred"):
                    sig = getattr(worker, sig_name, None)
                    if sig is not None:
                        try:
                            sig.disconnect()
                        except Exception:
                            pass
            except Exception:
                pass
            self._autofill_worker = None

    def _on_autofill_clicked(self) -> None:
        if not self.model_name:
            return
        self._cleanup_autofill_worker()
        self._autofill_request_id = getattr(self, "_autofill_request_id", 0) + 1
        req_id = self._autofill_request_id
        active_mode = "engineer" if self.is_engineer_mode else self.mode
        logger.info(
            f"[SamplingAutoFill] Запрос автонастройки: model='{self.model_name}', "
            f"mode='{active_mode}', is_global={self.is_global_defaults}, req_id={req_id}"
        )
        self.btn_autofill.setEnabled(False)
        self.btn_autofill.setText("Поиск...")

        from ui.workers.llm_sampling_worker import LLMSamplingAutoFillWorker
        worker = LLMSamplingAutoFillWorker(self.model_name, mode=active_mode)
        worker.preset_ready.connect(lambda res, rid=req_id: self._on_autofill_ready(res, request_id=rid))
        worker.error_occurred.connect(lambda err, rid=req_id: self._on_autofill_error(err, request_id=rid))
        worker.finished.connect(worker.deleteLater)
        self._autofill_worker = worker
        worker.start()

    def _on_autofill_ready(self, result: Dict[str, Any], request_id: Optional[int] = None) -> None:
        if request_id is not None and request_id != getattr(self, "_autofill_request_id", 0):
            logger.debug(
                f"[SamplingAutoFill] Игнорирован устаревший ответ воркера "
                f"(req_id={request_id}, current={getattr(self, '_autofill_request_id', 0)})"
            )
            return
        self._autofill_worker = None
        if hasattr(self, "btn_autofill"):
            self.btn_autofill.setEnabled(bool(self.model_name))
            self.btn_autofill.setText("✨ Автонастройка")

        if not isinstance(result, dict):
            return
        params = result.get("params")
        source = str(result.get("source") or "").strip()
        required_keys = (
            "temperature",
            "min_p",
            "top_p",
            "repeat_penalty",
            "dry_multiplier",
            "xtc_probability",
            "xtc_threshold",
        )
        if not isinstance(params, dict) or not all(k in params for k in required_keys):
            logger.warning(f"[SamplingAutoFill] Некорректный или неполный набор параметров: {result!r}")
            if hasattr(self, "lbl_autofill_source"):
                self.lbl_autofill_source.setText("Ошибка: некорректные параметры автонастройки")
                self.lbl_autofill_source.setVisible(True)
            try:
                from ui.common.toast_helper import show_toast
                show_toast(
                    self,
                    "Некорректные параметры",
                    "Обнаружено некорректное значение в параметрах автонастройки. Попробуйте ещё раз.",
                    kind="warning",
                )
            except Exception:
                pass
            return

        has_invalid = bool(result.get("has_invalid_values", False))
        from services.llm_catalog_service import _sanitize_sampling_params
        fallback_safe = {
            "temperature": self.spin_temp.value(),
            "min_p": self.spin_min_p.value(),
            "top_p": self.spin_top_p.value(),
            "repeat_penalty": self.spin_rep_pen.value(),
            "dry_multiplier": self.spin_dry.value(),
            "xtc_probability": self.spin_xtc_prob.value(),
            "xtc_threshold": self.spin_xtc_thresh.value(),
        }
        params, dialog_invalid = _sanitize_sampling_params(params, fallback_safe)
        if dialog_invalid:
            has_invalid = True

        widgets_to_block = [
            self.spin_temp, self.slider_temp,
            self.spin_min_p, self.slider_min_p,
            self.spin_top_p, self.slider_top_p,
            self.spin_rep_pen, self.slider_rep_pen,
            self.spin_dry, self.slider_dry,
            self.spin_xtc_prob, self.slider_xtc_prob,
            self.spin_xtc_thresh, self.slider_xtc_thresh,
            self.spin_ctx, self.slider_ctx,
        ]
        for w in widgets_to_block:
            w.blockSignals(True)
        try:
            if "temperature" in params and params["temperature"] is not None:
                val = float(params["temperature"])
                self.spin_temp.setValue(val)
                self.slider_temp.setValue(int(round(val * 100)))
            if "min_p" in params and params["min_p"] is not None:
                val = float(params["min_p"])
                self.spin_min_p.setValue(val)
                self.slider_min_p.setValue(int(round(val * 100)))
            if "top_p" in params and params["top_p"] is not None:
                val = float(params["top_p"])
                self.spin_top_p.setValue(val)
                self.slider_top_p.setValue(int(round(val * 100)))
            if "repeat_penalty" in params and params["repeat_penalty"] is not None:
                val = float(params["repeat_penalty"])
                self.spin_rep_pen.setValue(val)
                self.slider_rep_pen.setValue(int(round(val * 100)))

            if self.is_engineer_mode:
                self.spin_dry.setValue(0.00)
                self.slider_dry.setValue(0)
                self.spin_xtc_prob.setValue(0.00)
                self.slider_xtc_prob.setValue(0)
            else:
                if "dry_multiplier" in params and params["dry_multiplier"] is not None:
                    val = float(params["dry_multiplier"])
                    self.spin_dry.setValue(val)
                    self.slider_dry.setValue(int(round(val * 100)))
                if "xtc_probability" in params and params["xtc_probability"] is not None:
                    val = float(params["xtc_probability"])
                    self.spin_xtc_prob.setValue(val)
                    self.slider_xtc_prob.setValue(int(round(val * 100)))

            if "xtc_threshold" in params and params["xtc_threshold"] is not None:
                val = float(params["xtc_threshold"])
                self.spin_xtc_thresh.setValue(val)
                self.slider_xtc_thresh.setValue(int(round(val * 100)))

            rec_ctx = params.get("context_length")
            if rec_ctx is not None:
                try:
                    raw_ctx = int(rec_ctx)
                    snapped_ctx = round(raw_ctx / 512) * 512
                    snapped_ctx = max(4096, min(self._max_ctx_limit, snapped_ctx))
                    if snapped_ctx != int(self.spin_ctx.value()):
                        self.spin_ctx.setValue(snapped_ctx)
                        self.slider_ctx.setValue(snapped_ctx)
                        self.is_context_auto = False
                        self._context_changed_by_autofill = True
                        self._update_ctx_forecast(snapped_ctx)
                except (TypeError, ValueError):
                    pass
        finally:
            for w in widgets_to_block:
                w.blockSignals(False)

        for sb in (
            self.spin_temp, self.spin_min_p, self.spin_top_p,
            self.spin_rep_pen, self.spin_dry, self.spin_xtc_prob,
            self.spin_xtc_thresh, self.spin_ctx,
        ):
            sync_spinbox_lineedit_geometry(sb)

        self.was_reset_to_defaults = False
        if hasattr(self, "lbl_autofill_source"):
            if has_invalid:
                src_text = f"Источник: {source} (скорректировано)" if source else "Источник: параметры скорректированы"
            else:
                src_text = f"Источник: {source}" if source else ""
            self.lbl_autofill_source.setText(src_text)
            self.lbl_autofill_source.setVisible(bool(src_text))

        logger.info(
            f"[SamplingAutoFill] Применено ({source or 'N/A'}, quant_guard={result.get('quant_guard_applied', False)}, has_invalid={has_invalid}): "
            f"temp={self.spin_temp.value():.2f}, min_p={self.spin_min_p.value():.2f}, "
            f"top_p={self.spin_top_p.value():.2f}, rep={self.spin_rep_pen.value():.2f}, "
            f"dry={self.spin_dry.value():.2f}, xtc={self.spin_xtc_prob.value():.2f}, "
            f"n_ctx={self.spin_ctx.value()} (ctx_changed={self.context_changed})"
        )

        try:
            from ui.common.toast_helper import show_toast
            if has_invalid:
                show_toast(
                    self,
                    "Параметры скорректированы",
                    "Обнаружено некорректное значение в профиле модели — параметры скорректированы до безопасных. При необходимости попробуйте ещё раз.",
                    kind="warning",
                )
            else:
                show_toast(self, "Автонастройка применена", source or "Параметры обновлены", kind="success")
        except Exception as exc:
            logger.warning(f"[SamplingAutoFill] Ошибка показа toast: {exc}", exc_info=True)

    def _on_autofill_error(self, err: str, request_id: Optional[int] = None) -> None:
        if request_id is not None and request_id != getattr(self, "_autofill_request_id", 0):
            logger.debug(
                f"[SamplingAutoFill] Игнорирована устаревшая ошибка воркера "
                f"(req_id={request_id}, current={getattr(self, '_autofill_request_id', 0)})"
            )
            return
        self._autofill_worker = None
        logger.warning(f"[SamplingAutoFill] Ошибка воркера автонастройки: {err}")
        if hasattr(self, "btn_autofill"):
            self.btn_autofill.setEnabled(bool(self.model_name))
            self.btn_autofill.setText("✨ Автонастройка")
        try:
            from ui.common.toast_helper import show_toast
            show_toast(self, "Ошибка автонастройки", str(err or "Не удалось подобрать параметры"), kind="warning")
        except Exception as exc:
            logger.warning(f"[SamplingAutoFill] Ошибка показа toast об ошибке: {exc}", exc_info=True)

    def reject(self):
        self._cleanup_autofill_worker()
        super().reject()

    def closeEvent(self, event):
        self._cleanup_autofill_worker()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        parent = self.logical_parent()
        if parent and hasattr(parent, "geometry"):
            geo = parent.geometry()
            self.move(
                geo.x() + (geo.width() - self.width()) // 2,
                geo.y() + (geo.height() - self.height()) // 2,
            )

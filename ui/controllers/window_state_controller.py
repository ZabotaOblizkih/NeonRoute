import logging
from typing import Optional

from PyQt6.QtCore import Qt, QEvent
from PyQt6.QtGui import QPainter, QColor, QPixmap
from PyQt6.QtWidgets import QWidget, QMainWindow

from ui.common.image_utils import create_hidpi_background_buffer

logger = logging.getLogger("NeonRoute.WindowState")


class WindowStateMixin:
    """Миксин для отрисовки фона окна, переключения полноэкранного режима и обработки геометрии."""

    def _update_background_cache(self):
        active_pix = getattr(self, "_session_bg_pixmap", None)
        if not active_pix or active_pix.isNull():
            active_pix = getattr(self, "background_pixmap", None)
        if active_pix and not active_pix.isNull():
            dpr = self.devicePixelRatioF() if hasattr(self, 'devicePixelRatioF') else self.devicePixelRatio()
            dim_alpha = getattr(self, 'background_dim_opacity', 140)
            self._bg_render_cache = create_hidpi_background_buffer(
                active_pix,
                self.size(),
                dpr=dpr,
                dim_alpha=dim_alpha,
                bg_tint=QColor(0, 0, 0)
            )
        else:
            self._bg_render_cache = None
        panel = getattr(self, "input_panel", None)
        if panel is not None and hasattr(panel, "apply_adaptive_palette"):
            try:
                panel.apply_adaptive_palette(active_pix)
            except Exception:
                logger.debug("Failed to apply adaptive palette to input_panel", exc_info=True)

    def paintEvent(self, event):
        if hasattr(super(), "paintEvent"):
            try:
                super().paintEvent(event)
            except Exception:
                pass
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if getattr(self, '_bg_render_cache', None) and not self._bg_render_cache.isNull():
            painter.drawPixmap(0, 0, self._bg_render_cache)
        else:
            painter.fillRect(self.rect(), QColor(18, 18, 20))
        painter.end()

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            was_maximized = getattr(self, "_was_maximized_before_fullscreen", False)
            if was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
                pre_geom = getattr(self, "_pre_fullscreen_geometry", None)
                if pre_geom and hasattr(pre_geom, "isValid") and pre_geom.isValid():
                    self.setGeometry(pre_geom)
            if hasattr(self, "sidebar"):
                self.sidebar.setVisible(True)
            bar = getattr(self, "bottom_status_bar", None)
            if bar is not None:
                bar.setVisible(True)
            if getattr(self, '_menu_bar', None):
                self._menu_bar.setVisible(True)
            if hasattr(self, "btn_fullscreen"):
                self.btn_fullscreen.setText("⛶")
            if hasattr(self, "_sync_splitter_layout") and hasattr(self, "is_engineer_mode_active"):
                from PyQt6.QtCore import QTimer
                QTimer.singleShot(0, lambda: self._sync_splitter_layout(self.is_engineer_mode_active()))
        else:
            self._was_maximized_before_fullscreen = self.isMaximized()
            if not self.isMaximized():
                self._pre_fullscreen_geometry = self.geometry()
            if hasattr(self, "sidebar"):
                self.sidebar.setVisible(False)
            bar = getattr(self, "bottom_status_bar", None)
            if bar is not None:
                bar.close_popovers()
                bar.setVisible(False)
            if getattr(self, '_menu_bar', None):
                self._menu_bar.setVisible(False)
            self.showFullScreen()
            if hasattr(self, "btn_fullscreen"):
                self.btn_fullscreen.setText("⛶")

    def _position_floating_close_btn(self):
        if hasattr(self, "floating_close_btn"):
            self.floating_close_btn.move(self.width() - 48, 12)
            self.floating_close_btn.raise_()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_F11:
            self._toggle_fullscreen()
            event.accept()
            return
        elif event.key() == Qt.Key.Key_Escape:
            if self.isFullScreen():
                self._toggle_fullscreen()
                event.accept()
                return
        if isinstance(self, QMainWindow):
            QMainWindow.keyPressEvent(self, event)

    def _schedule_background_cache_update(self, delay_ms: int = 60):
        """Дебаунсит пересчёт HiDPI-буфера фона при серии resizeEvent()."""
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        from PyQt6.QtCore import QTimer
        timer = getattr(self, "_bg_resize_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._on_bg_resize_debounce_timeout)
            self._bg_resize_timer = timer
        timer.start(delay_ms)

    def _on_bg_resize_debounce_timeout(self):
        if getattr(self, "_is_closing", False) or getattr(self, "_shutdown_started", False):
            return
        try:
            from PyQt6 import sip
            if sip.isdeleted(self):
                return
        except Exception:
            pass
        self._update_background_cache()
        self.update()

    def resizeEvent(self, event):
        if hasattr(super(), "resizeEvent"):
            try:
                super().resizeEvent(event)
            except Exception:
                pass
        self._schedule_background_cache_update(60)

    def changeEvent(self, event):
        if hasattr(super(), "changeEvent"):
            try:
                super().changeEvent(event)
            except Exception:
                pass
        if event.type() == QEvent.Type.WindowStateChange:
            if self.isFullScreen():
                if hasattr(self, "sidebar"):
                    self.sidebar.setVisible(False)
                bar = getattr(self, "bottom_status_bar", None)
                if bar is not None:
                    bar.close_popovers()
                    bar.setVisible(False)
                if getattr(self, '_menu_bar', None):
                    self._menu_bar.setVisible(False)
                if hasattr(self, "btn_fullscreen"):
                    self.btn_fullscreen.setText("⛶")
                    self.btn_fullscreen.setToolTip("Выйти из полноэкранного режима (Esc / F11)")
            else:
                if hasattr(self, "sidebar"):
                    self.sidebar.setVisible(True)
                bar = getattr(self, "bottom_status_bar", None)
                if bar is not None:
                    bar.setVisible(True)
                if getattr(self, '_menu_bar', None):
                    self._menu_bar.setVisible(True)
                if hasattr(self, "btn_fullscreen"):
                    self.btn_fullscreen.setText("⛶")
                    self.btn_fullscreen.setToolTip("Полноэкранный режим чата (F11)")
                if hasattr(self, "_sync_splitter_layout") and hasattr(self, "is_engineer_mode_active"):
                    from PyQt6.QtCore import QTimer
                    QTimer.singleShot(0, lambda: self._sync_splitter_layout(self.is_engineer_mode_active()))

    def nativeEvent(self, eventType, message):
        if hasattr(super(), "nativeEvent"):
            try:
                return super().nativeEvent(eventType, message)
            except Exception:
                pass
        return False, 0


__all__ = ["WindowStateMixin"]

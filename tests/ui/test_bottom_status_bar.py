"""UI contracts for BottomStatusBar, responsive width and lazy Flyout cleanup."""

from __future__ import annotations

import logging
import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMainWindow, QVBoxLayout, QWidget

from services.telemetry import (
    ContextSnapshot,
    ServiceStateSnapshot,
    SessionMetrics,
    TurnMetrics,
    build_cache_state,
)
from ui.components.bottom_status_bar import (
    AdaptiveActionButton,
    BottomStatusBar,
    ContextUsageBar,
    MetricFlyoutView,
    StatusToolTip,
    StatusToolTipFilter,
)
from ui.controllers.window_state_controller import WindowStateMixin


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication(["-platform", "offscreen"])
    return app


@pytest.fixture
def status_window(qapp):
    windows = []

    def _make(width=1280, height=700):
        win = QMainWindow()
        central = QWidget(win)
        win.setCentralWidget(central)
        bar = BottomStatusBar(window=win)
        layout = QVBoxLayout(central)
        layout.addStretch(1)
        layout.addWidget(bar)
        win.resize(width, height)
        win.show()
        qapp.processEvents()
        windows.append((win, bar))
        return win, bar

    yield _make
    for win, bar in windows:
        try:
            bar.close_popovers()
            win.close()
            bar.deleteLater()
            win.deleteLater()
        except Exception:
            pass
    qapp.processEvents()


@pytest.mark.parametrize("width", [960, 1280, 1536, 1920])
def test_bottom_bar_fits_logical_widths(status_window, width):
    win, bar = status_window(width=width, height=700)
    app = QApplication.instance()
    win.resize(width, 700)
    app.processEvents()

    assert bar.minimumSizeHint().width() == 0
    assert bar.width() <= win.width()
    assert bar._root_layout.geometry().right() <= bar.rect().right() + 1

    visible_widgets = [
        bar.hardware_chip,
        bar.session_btn,
        bar.tokens_btn,
        bar.context_btn,
        bar.service_cluster,
    ]
    for widget in visible_widgets:
        assert widget.isVisible()
        assert widget.geometry().left() >= 0
        assert widget.geometry().right() <= bar.width() + 1


def test_left_group_is_flat_without_borders_and_keeps_geometry(status_window):
    _win, bar = status_window(width=1280)
    chip_style = bar.hardware_chip.styleSheet()
    assert bar.objectName() == "BottomStatusBar"
    assert bar.hardware_chip.objectName() == "HardwareChip"
    assert "background-color: transparent" in chip_style
    assert "border: none" in chip_style
    assert "border-radius: 0px" in chip_style
    assert "1px solid" not in chip_style
    assert bar.hardware_chip.height() == 26

    for button in (bar.session_btn, bar.tokens_btn, bar.context_btn):
        style = button.styleSheet()
        assert button.isCheckable() is True
        assert button.height() == 26
        assert "PillPushButton {" in style
        assert "background-color: transparent" in style
        assert "border: none" in style
        assert "PillPushButton:hover" in style
        assert "PillPushButton:checked" in style
        assert "PillPushButton:checked:hover" in style
        assert "PillPushButton:pressed" in style
        assert "rgba(0, 240, 255" not in style
        assert "gradient" not in style.lower()

    # The right-side service cluster follows the same flat, borderless language.
    for button in (bar.btn_update_available, bar.btn_lms_toggle, bar.btn_forge_toggle):
        style = button.styleSheet()
        assert button.height() == 24
        assert "background-color: transparent" in style
        assert "border: none" in style
        assert ":hover" in style
        assert ":pressed" in style
        assert ":checked" in style
        assert "1px solid" not in style

    assert not hasattr(bar, "pill_tts")
    for badge in (bar.pill_lm, bar.pill_forge):
        style = badge.styleSheet()
        assert badge.height() == 24
        assert "background-color: transparent" in style
        assert "border: none" in style
        assert "ServiceStatusBadge:hover" in style
        assert "border-radius: 12px" in style
        assert "1px solid" not in style


def test_update_button_hidden_by_default_and_shows_tooltip(status_window):
    _win, bar = status_window(width=1280)
    assert bar.btn_update_available.isHidden()

    # Order: update button sits to the left of LLM toggle; Forge badge sits at the right edge.
    idx_update = bar._service_layout.indexOf(bar.btn_update_available)
    idx_lms = bar._service_layout.indexOf(bar.btn_lms_toggle)
    idx_forge_pill = bar._service_layout.indexOf(bar.pill_forge)
    assert 0 <= idx_update < idx_lms < idx_forge_pill

    bar.set_update_available(True, "1.2.3-beta")
    assert not bar.btn_update_available.isHidden()
    assert "v1.2.3-beta" in bar.btn_update_available.toolTip()
    assert "Доступно обновление" in bar.btn_update_available.toolTip()

    bar.set_update_available(False)
    assert bar.btn_update_available.isHidden()


def test_popovers_are_lazy_single_instance_and_cleanup(status_window):
    win, bar = status_window(width=1280)
    app = QApplication.instance()
    try:
        assert bar._popovers._popup is None
        assert bar._popovers._view is None

        bar.session_btn.click()
        app.processEvents()
        popup = bar._popovers._popup
        assert popup is not None and popup.isVisible()
        assert bar._popovers._active_key == "session"
        view = bar._popovers._view
        available = win.screen().availableGeometry()
        assert view is not None
        assert view.maximumWidth() <= available.width()
        assert view.maximumHeight() <= available.height()
        assert view.scroll_area.maximumHeight() <= view.maximumHeight()
        assert view.scroll_area.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert view.scroll_area.verticalScrollBar().isVisible() is False
        assert view.scroll_area.viewport().width() == view.scroll_area.width()

        # Opening another metric replaces the first one (only one active popover).
        bar.tokens_btn.click()
        app.processEvents()
        assert bar._popovers._active_key == "tokens"
        assert bar._popovers._popup is not None
        assert bar._popovers._popup is not popup

        # Esc closes and clears references (isDeleteOnClose=True).
        QTest.keyClick(bar._popovers._popup, Qt.Key.Key_Escape)
        app.processEvents()
        assert bar._popovers._popup is None
        assert bar._popovers._view is None
        assert not bar.tokens_btn.isChecked()

        # Window resize closes an open popover without leaving a top-level orphan.
        bar.context_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("context")
        win.resize(1300, 720)
        app.processEvents()
        assert bar._popovers._popup is None
        assert not bar.context_btn.isChecked()

        # Hiding the bar (fullscreen path) also closes any popover.
        bar.context_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("context")
        bar.hide()
        app.processEvents()
        assert bar._popovers._popup is None
        assert not bar.context_btn.isChecked()
    finally:
        bar.close_popovers()
        bar.show()


def test_repeated_click_on_same_pill_toggles_popover(status_window):
    _win, bar = status_window(width=1280)
    app = QApplication.instance()
    try:
        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("session")

        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers._popup is None
        assert not bar.session_btn.isChecked()

        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("session")
    finally:
        bar.close_popovers()


def test_qt_popup_close_does_not_reopen_the_same_pill(status_window):
    _win, bar = status_window(width=1280)
    app = QApplication.instance()
    try:
        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("session")

        # On some platforms Qt.Popup closes before the anchor's clicked signal
        # arrives.  The click was already consumed by closing the popup and must
        # not immediately reopen it.
        popup = bar._popovers._popup
        popup.close()
        app.processEvents()
        assert bar._popovers._popup is None
        assert not bar.session_btn.isChecked()

        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers._popup is None
        assert not bar.session_btn.isChecked()

        # The guard is single-shot: the next intentional click opens normally.
        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("session")
    finally:
        bar.close_popovers()


def test_qt_popup_hide_without_close_does_not_reopen_same_pill(status_window):
    _win, bar = status_window(width=1280)
    app = QApplication.instance()
    try:
        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("session")

        # Qt.Popup dismissal on click-outside can call hide() without closeEvent().
        popup = bar._popovers._popup
        popup.hide()
        app.processEvents()
        assert bar._popovers._popup is None
        assert not bar.session_btn.isChecked()

        # The click that dismissed the popup must not immediately reopen it.
        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers._popup is None
        assert not bar.session_btn.isChecked()

        # Next intentional click opens normally.
        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("session")
        assert bar.session_btn.isChecked()
    finally:
        bar.close_popovers()


def test_slow_click_on_anchor_does_not_reopen_after_guard_timeout(status_window, monkeypatch):
    import time as _time
    from PyQt6.QtGui import QCursor

    _win, bar = status_window(width=1280)
    app = QApplication.instance()
    now = [1000.0]
    monkeypatch.setattr("ui.components.bottom_status_bar.time.monotonic", lambda: now[0])
    # Simulate cursor positioned over session_btn when the popup dismisses.
    btn_center_global = bar.session_btn.mapToGlobal(bar.session_btn.rect().center())
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: btn_center_global))
    try:
        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("session")

        popup = bar._popovers._popup
        popup.hide()
        app.processEvents()
        assert bar._popovers._popup is None

        # User holds the mouse button longer than _TOGGLE_REOPEN_GUARD_SECONDS (0.25s).
        now[0] += 0.50
        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers._popup is None
        assert not bar.session_btn.isChecked()

        # Single-shot guard: subsequent click opens normally.
        now[0] += 0.10
        bar.session_btn.click()
        app.processEvents()
        assert bar._popovers.is_open("session")
    finally:
        bar.close_popovers()


def test_metric_flyout_has_no_visible_close_button(qapp):
    view = MetricFlyoutView(
        "session",
        {
            "title": "Сеанс и скорость",
            "subtitle": "session · revision 1",
            "rows": [("Запросов", "1")],
        },
    )
    try:
        view.resize(360, 200)
        view.show()
        qapp.processEvents()
        assert view.close_btn.isHidden() is True
        assert view.close_btn.isVisible() is False
        # No 26 px button + 8 px spacing slot remains; the title spans the header.
        assert view.title_label.width() >= view.width() - 40
    finally:
        view.close()
        view.deleteLater()


def test_cache_none_is_em_dash_not_zero_percent(status_window):
    _win, bar = status_window(width=1280)
    payload = bar.metric_payload("tokens")
    assert "0%" not in payload["badge"]
    assert payload["badge"] == "Кэш —"
    bar._set_metric_texts_compact(False)
    assert bar.tokens_btn.text() == "Кэш —"
    rows = dict(payload["rows"])
    assert rows["Кэш последнего хода"] == "—"
    assert "Источник кэша" not in rows
    assert payload["footer"] == ""


def test_cache_pill_shows_cache_percent_without_token_label(status_window):
    _win, bar = status_window(width=1280)
    cache = build_cache_state(
        session_id="sess-1",
        model_id="model-a",
        backend_kind="llama_server",
        is_cloud=False,
        cache_n=0,
        prompt_n=100,
        cache_n_known=True,
        prompt_n_known=True,
        prompt_tokens=100,
    )
    base = bar.telemetry_store.snapshot()
    bar._apply_snapshot(replace(base, cache=cache))
    bar._set_metric_texts_compact(False)
    assert bar.tokens_btn.text() == "Кэш 0%"
    assert "Токены" not in bar.tokens_btn.text()
    assert bar.metric_payload("tokens", replace(base, cache=cache))["badge"] == "Кэш 0%"


def test_metric_pills_share_fluent_tooltip_filter_with_status_bar(status_window):
    _win, bar = status_window(width=1280)
    for key, btn in bar._metric_buttons.items():
        filters = btn.findChildren(StatusToolTipFilter)
        assert filters, f"metric pill '{key}' has no ToolTipFilter"
        assert bar._metric_tooltip_filters[key] in filters
    for widget in (
        bar.hardware_chip,
        bar.pill_lm,
        bar.btn_lms_toggle,
        bar.btn_forge_toggle,
    ):
        assert widget.findChildren(StatusToolTipFilter), type(widget).__name__


def test_status_tooltip_wraps_long_context_and_stays_flat(status_window):
    _win, bar = status_window(width=1280)
    bar.telemetry_store.set_context(
        ContextSnapshot(
            session_id="sess-1",
            turn_id="turn-1",
            limit_tokens=28672,
            limit_source="model_override",
            runtime_limit_tokens=28672,
            used_tokens=898,
            reserved_output_tokens=4096,
            source="server_usage",
        )
    )
    context_tip = bar.context_btn.toolTip()
    assert "лимит" in context_tip
    assert "использовано" in context_tip

    tooltip = bar._metric_tooltip_filters["context"]._createToolTip()
    try:
        long_text = context_tip + " " + "детали контекста " * 80
        tooltip.setText(long_text)
        assert isinstance(tooltip, StatusToolTip)
        assert tooltip.label.text() == long_text
        assert tooltip.label.wordWrap() is True
        assert tooltip.label.maximumWidth() == StatusToolTip.MAX_TEXT_WIDTH
        assert tooltip.label.textFormat() == Qt.TextFormat.PlainText
        assert tooltip.container.graphicsEffect() is None
        # Label width is capped; outer frame adds the Fluent container margins.
        assert tooltip.width() <= StatusToolTip.MAX_TEXT_WIDTH + 48
        style = tooltip.styleSheet().lower()
        assert "tooltip>#container" in style
        assert "#00f0ff" not in style
        assert "qlineargradient" not in style
    finally:
        tooltip.close()
        tooltip.deleteLater()


def test_native_qt_tooltip_theme_is_neutral():
    from ui.styles import NEON_THEME_QSS

    start = NEON_THEME_QSS.index("QToolTip {")
    block = NEON_THEME_QSS[start:NEON_THEME_QSS.index("}", start) + 1]
    assert "#00F0FF" not in block
    assert "#2B2B2B" in block
    assert "gradient" not in block.lower()


def test_context_pill_is_ring_with_percent_and_token_details(status_window):
    _win, bar = status_window(width=1280)
    bar.telemetry_store.set_context(
        ContextSnapshot(
            session_id="sess-1",
            turn_id="turn-1",
            limit_tokens=28672,
            limit_source="model_override",
            runtime_limit_tokens=28672,
            used_tokens=898,
            reserved_output_tokens=4096,
            source="server_usage",
        )
    )
    payload = bar.metric_payload("context")
    assert "Контекст" not in payload["badge"]
    assert payload["badge"].startswith("3%")
    assert "898/28.7K" in payload["badge"]
    assert payload["ring_visible"] is True
    assert payload["ring_percent"] == pytest.approx(898 / 28672 * 100.0, abs=0.01)

    bar._set_metric_texts_compact(False)
    assert bar.context_btn.text() == "3% · 898/28.7K"
    assert "Контекст" not in bar.context_btn.text()
    assert bar.context_btn._ring_visible is True
    assert bar.context_btn._ring_percent == pytest.approx(
        898 / 28672 * 100.0,
        abs=0.01,
    )
    assert bar.context_btn.height() == 26
    assert bar.context_btn.sizeHint().height() == 26

    bar._set_metric_texts_compact(True)
    assert bar.context_btn.text() == "3%"
    assert bar.context_btn._ring_visible is True


def test_context_ring_percent_is_clamped_to_0_100(status_window):
    _win, bar = status_window(width=1280)
    bar.telemetry_store.set_context(
        ContextSnapshot(
            session_id="sess-1",
            turn_id="turn-1",
            limit_tokens=8192,
            limit_source="mode_config",
            runtime_limit_tokens=8192,
            used_tokens=12000,
            reserved_output_tokens=1024,
            source="server_usage",
        )
    )
    payload = bar.metric_payload("context")
    assert payload["ring_percent"] == 100.0
    assert bar.context_btn._ring_percent == 100.0
    bar.context_btn.set_metric_content("0%", ring_percent=-50, ring_visible=True)
    assert bar.context_btn._ring_percent == 0.0


def test_metric_flyout_uses_scoped_transparent_qss(qapp):
    view = MetricFlyoutView(
        "tokens",
        {
            "title": "Токены и KV-кэш",
            "subtitle": "model-a · llama_server",
            "footer": "Пояснение",
            "rows": [("Prompt", "100"), ("Completion", "50")],
        },
    )
    try:
        assert view.objectName() == "MetricFlyoutView"
        assert "#MetricFlyoutView QLabel" in view.styleSheet()
        assert "background-color: transparent" in view.styleSheet()
        assert view.scroll_area.objectName() == "MetricFlyoutScroll"
        assert view.scroll_area.viewport().objectName() == "MetricFlyoutViewport"
        assert view.body.objectName() == "MetricFlyoutContent"

        labels = [view.title_label, view.subtitle_label, view.footer_label]
        for index in range(view._grid.count()):
            widget = view._grid.itemAt(index).widget()
            if widget is not None:
                labels.append(widget)
        assert len(labels) >= 6
        for label in labels:
            assert label.objectName()
            assert "background-color: transparent" in label.styleSheet()
            assert "background: transparent" in label.styleSheet()
    finally:
        view.deleteLater()


def test_metric_flyout_elides_subtitle_and_wraps_footer(qapp):
    long_model = "gemma-4-12b-it-qat-q4_0-gguf-" + "-".join(["verylongsegment"] * 12)
    subtitle = f"{long_model} · llama_server"
    footer = "Длинное пояснение карточки. " * 12
    view = MetricFlyoutView(
        "tokens",
        {
            "title": "Токены и KV-кэш",
            "subtitle": subtitle,
            "footer": footer,
            "rows": [("Prompt", "100")],
        },
    )
    try:
        view.resize(320, 240)
        view.show()
        qapp.processEvents()
        label = view.subtitle_label
        assert label.full_text == subtitle
        assert label.toolTip() == subtitle
        assert label.text() != subtitle
        assert "…" in label.text()
        assert view.footer_label.wordWrap() is True
        assert view.title_label.wordWrap() is True
        assert view.maximumWidth() > 420
    finally:
        view.close()
        view.deleteLater()


def test_metric_flyout_scroll_area_caps_height(qapp):
    rows = [(f"Строка {index}", f"Значение {index}") for index in range(50)]
    view = MetricFlyoutView(
        "context",
        {
            "title": "Контекст",
            "subtitle": "long context",
            "footer": "Длинный подвал.",
            "rows": rows,
        },
    )
    try:
        view.show()
        view.resize(360, 140)
        qapp.processEvents()
        view.apply_available_size(500, 140)
        view.resize(360, 140)
        qapp.processEvents()
        assert view.maximumWidth() == 500
        assert view.maximumHeight() == 140
        assert view.scroll_area.maximumHeight() <= 140
        assert view.scroll_area.widget() is view.body
        assert view.scroll_area.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
        assert view.scroll_area.verticalScrollBar().maximum() > 0
    finally:
        view.close()
        view.deleteLater()


def test_context_payload_uses_reserve_sources_and_runtime_mismatch(status_window):
    _win, bar = status_window(width=1280)
    bar.telemetry_store.set_context(
        ContextSnapshot(
            session_id="sess-1",
            turn_id="turn-1",
            limit_tokens=14336,
            limit_source="mode_config",
            runtime_limit_tokens=28672,
            used_tokens=2032,
            reserved_output_tokens=4096,
            source="server_usage",
            breakdown_source="estimate",
            system_tokens=1049,
            history_tokens=1955,
        )
    )
    payload = bar.metric_payload("context")
    rows = dict(payload["rows"])
    assert rows["Свободно"] == "22 544 ток."
    assert rows["Загружено у модели"] == "28 672 ток. (28.7K) ≠ лимит настройки"
    assert rows["Системный промт"] == "1 049"
    assert rows["История / ход"] == "1 955"
    assert "System" not in rows
    assert "mode_config" not in str(rows)
    assert "server_usage" not in str(rows)
    assert "estimate" not in str(rows)
    assert payload["subtitle"] == ""
    assert payload["footer"] == ""
    assert payload["badge"] == "7% · 2.0K/28.7K"
    assert payload["ring_percent"] == pytest.approx(2032 / 28672 * 100.0)
    usage = payload["usage_segments"]
    assert usage is not None
    assert usage["overflow"] is False
    assert sum(ratio for _key, ratio in usage["segments"]) == pytest.approx(1.0)
    assert dict(usage["segments"])["free"] == pytest.approx(22544 / 28672)
    assert "отличается от лимита настройки" in payload["tooltip"]


def test_context_usage_bar_is_visible_only_for_loaded_context_popup(status_window):
    _win, bar = status_window(width=1280)
    app = QApplication.instance()
    try:
        bar.context_btn.click()
        app.processEvents()
        view = bar._popovers._view
        assert view is not None
        assert isinstance(view.context_usage_bar, ContextUsageBar)
        assert view.context_usage_bar.isHidden() is True

        bar.telemetry_store.set_context(
            ContextSnapshot(
                session_id="sess-1",
                turn_id="turn-zero",
                limit_tokens=0,
                used_tokens=10,
                reserved_output_tokens=5,
                limit_source="mode_config",
                runtime_limit_tokens=0,
                source="server_usage",
            )
        )
        app.processEvents()
        assert view.context_usage_bar.isHidden() is True
        assert view.context_usage_bar.has_segments() is False

        bar.telemetry_store.set_context(
            ContextSnapshot(
                session_id="sess-1",
                turn_id="turn-one",
                limit_tokens=28672,
                used_tokens=2137,
                reserved_output_tokens=4096,
                limit_source="mode_config",
                runtime_limit_tokens=28672,
                source="server_usage",
                breakdown_source="estimate",
                system_tokens=1049,
                history_tokens=1957,
            )
        )
        app.processEvents()
        assert view.context_usage_bar.isHidden() is False
        assert view.context_usage_bar.has_segments() is True

        bar.telemetry_store.invalidate_context("test")
        app.processEvents()
        assert view.context_usage_bar.isHidden() is True
        assert view.context_usage_bar.has_segments() is False

        bar.telemetry_store.set_context(
            ContextSnapshot(
                session_id="sess-1",
                limit_tokens=28672,
                used_tokens=2137,
                reserved_output_tokens=4096,
                limit_source="mode_config",
                runtime_limit_tokens=28672,
                source="server_usage",
            )
        )
        bar.close_popovers()
        bar.session_btn.click()
        app.processEvents()
        session_view = bar._popovers._view
        assert session_view is not None
        assert session_view.context_usage_bar.isHidden() is True
    finally:
        bar.close_popovers()


def test_context_usage_bar_ignores_segments_for_non_context_views(qapp):
    usage = {
        "segments": [
            ("system", 0.1),
            ("history", 0.2),
            ("reserve", 0.3),
            ("free", 0.4),
        ],
        "overflow": False,
    }
    view = MetricFlyoutView(
        "tokens",
        {
            "title": "Токены и KV-кэш",
            "usage_segments": usage,
            "usage_overflow": False,
        },
    )
    try:
        assert view.key == "tokens"
        assert view.context_usage_bar.isHidden() is True
    finally:
        view.deleteLater()


def test_open_context_popover_updates_usage_segments_in_place(status_window):
    _win, bar = status_window(width=1280)
    app = QApplication.instance()
    try:
        bar.telemetry_store.set_context(
            ContextSnapshot(
                session_id="sess-1",
                turn_id="turn-1",
                limit_tokens=14336,
                used_tokens=2032,
                reserved_output_tokens=4096,
                limit_source="mode_config",
                runtime_limit_tokens=28672,
                source="server_usage",
                breakdown_source="estimate",
                system_tokens=1049,
                history_tokens=1955,
            )
        )
        bar.context_btn.click()
        app.processEvents()
        view = bar._popovers._view
        assert view is not None
        widget = view.context_usage_bar
        initial = dict(view._payload["usage_segments"]["segments"])

        bar.telemetry_store.set_context(
            ContextSnapshot(
                session_id="sess-1",
                turn_id="turn-2",
                limit_tokens=28672,
                used_tokens=2137,
                reserved_output_tokens=4096,
                limit_source="mode_config",
                runtime_limit_tokens=28672,
                source="server_usage",
                breakdown_source="estimate",
                system_tokens=1049,
                history_tokens=1957,
            )
        )
        app.processEvents()
        assert bar._popovers._view is view
        assert view.context_usage_bar is widget
        assert widget.isHidden() is False
        updated = dict(view._payload["usage_segments"]["segments"])
        assert updated != initial
        assert updated["system"] == pytest.approx(
            2137 * 1049 / 3006 / 28672
        )
        assert sum(updated.values()) == pytest.approx(1.0)
    finally:
        bar.close_popovers()


def test_context_usage_bar_overflow_keeps_empty_footer(status_window):
    _win, bar = status_window(width=1280)
    app = QApplication.instance()
    try:
        bar.telemetry_store.set_context(
            ContextSnapshot(
                session_id="sess-1",
                turn_id="turn-overflow",
                limit_tokens=1000,
                used_tokens=1200,
                reserved_output_tokens=100,
                limit_source="mode_config",
                runtime_limit_tokens=1000,
                source="server_usage",
                breakdown_source="estimate",
                system_tokens=100,
                history_tokens=100,
            )
        )
        payload = bar.metric_payload("context")
        assert payload["footer"] == ""
        assert payload["usage_overflow"] is True
        usage = payload["usage_segments"]
        assert usage is not None
        assert usage["overflow"] is True
        assert sum(ratio for _key, ratio in usage["segments"]) == pytest.approx(1.0)

        bar.context_btn.click()
        app.processEvents()
        view = bar._popovers._view
        assert view is not None
        assert view.context_usage_bar.isHidden() is False
        assert view.context_usage_bar._overflow is True
        assert "Превышен лимит контекста." in view.context_usage_bar.toolTip()
    finally:
        bar.close_popovers()


def test_context_payload_cloud_runtime_and_unknown_label(status_window):
    _win, bar = status_window(width=1280)
    bar.telemetry_store.set_context(
        ContextSnapshot(
            session_id="sess-1",
            turn_id="turn-1",
            limit_tokens=131072,
            limit_source="cloud_api",
            runtime_limit_tokens=None,
            used_tokens=1000,
            reserved_output_tokens=4096,
            source="server_usage",
        )
    )
    rows = dict(bar.metric_payload("context")["rows"])
    assert rows["Загружено у модели"] == "—"
    assert "Источник лимита" not in rows
    payload = bar.metric_payload("context")
    assert "cloud_api" not in str(payload)
    assert "облачный API" not in str(payload)

    bar.telemetry_store.set_context(
        ContextSnapshot(
            session_id="sess-1",
            turn_id="turn-2",
            limit_tokens=8192,
            limit_source="unknown",
            runtime_limit_tokens=None,
            used_tokens=100,
            source="estimate",
        )
    )
    rows = dict(bar.metric_payload("context")["rows"])
    assert "Источник лимита" not in rows
    assert "unknown" not in str(bar.metric_payload("context"))


def test_legacy_context_snapshot_is_reset_to_no_data(status_window):
    _win, bar = status_window(width=1280)
    bar.telemetry_store.bind_session(
        {
            "id": "legacy-session",
            "metrics": {
                "schema_version": 2,
                "last_context": {
                    "session_id": "legacy-session",
                    "limit_tokens": 8192,
                    "used_tokens": 100,
                },
            },
        }
    )
    payload = bar.metric_payload("context")
    rows = dict(payload["rows"])
    assert rows["Лимит"] == "—"
    assert "Источник лимита" not in rows
    assert "Источник total" not in rows
    assert "Источник слоёв" not in rows
    assert "unknown" not in str(payload)


def test_context_invalidation_updates_card(status_window):
    _win, bar = status_window(width=1280)
    bar.telemetry_store.set_context(
        ContextSnapshot(
            session_id="sess-1",
            turn_id="turn-1",
            limit_tokens=14336,
            limit_source="mode_config",
            runtime_limit_tokens=14336,
            used_tokens=1000,
            reserved_output_tokens=4096,
            source="server_usage",
        )
    )
    rows = dict(bar.metric_payload("context")["rows"])
    assert rows["Лимит"] != "—"

    bar.telemetry_store.invalidate_context("model_changed")
    rows = dict(bar.metric_payload("context")["rows"])
    assert rows["Лимит"] == "—"
    assert "Источник лимита" not in rows
    snap = bar.telemetry_store.snapshot()
    assert snap.context is None
    assert snap.session.last_context is None


def test_session_payload_has_no_fabricated_steps_or_tool_time(status_window):
    _win, bar = status_window(width=1280)
    payload = bar.metric_payload("session")
    rows = dict(payload["rows"])
    assert rows["Шагов модели"] == "—"
    assert rows["Инструменты, время"] == "—"
    assert payload["footer"] == ""
    assert "продюсер" not in payload["footer"]


def test_tokens_payload_cache_is_consistent_after_session_reload(status_window):
    _win, bar = status_window(width=1280)
    cache = build_cache_state(
        session_id="sess-1",
        model_id="model-a",
        backend_kind="llama_server",
        is_cloud=False,
        cache_n=80,
        prompt_n=20,
        cache_n_known=True,
        prompt_n_known=True,
        prompt_tokens=100,
    )
    metrics = SessionMetrics(session_id="sess-1").add_turn(
        TurnMetrics(
            session_id="sess-1",
            turn_id="turn-1",
            request_id="req-1",
            cache=cache,
        )
    )
    assert metrics.cache_hit_rate == pytest.approx(0.8)
    bar.telemetry_store.bind_session({"id": "sess-1", "metrics": metrics.to_dict()})

    snap = bar.telemetry_store.snapshot()
    assert snap.cache is None
    assert snap.session.cache_hit_rate is None
    rows = dict(bar.metric_payload("tokens")["rows"])
    assert rows["Кэш последнего хода"] == "—"
    assert "Источник кэша" not in rows
    assert rows["Cached (сессия)"] == "80"


def test_metric_details_are_debug_only_on_unchanged_telemetry_revisions(status_window, caplog):
    _win, bar = status_window(width=1280)
    with caplog.at_level(logging.DEBUG, logger="NeonRoute.BottomStatusBar"):
        bar.telemetry_store.set_context(
            ContextSnapshot(
                session_id="sess-1",
                turn_id="turn-1",
                limit_tokens=14336,
                limit_source="mode_config",
                runtime_limit_tokens=28672,
                used_tokens=2032,
                reserved_output_tokens=4096,
                source="server_usage",
                breakdown_source="estimate",
                system_tokens=1049,
                history_tokens=1955,
            )
        )
        base = bar.telemetry_store.snapshot()
        caplog.clear()

        first = replace(base, revision=base.revision + 100)
        bar._metric_payloads(first)
        bar._metric_payloads(first)
        bar._metric_payloads(replace(first, revision=first.revision + 1))

    records = [
        record
        for record in caplog.records
        if record.name == "NeonRoute.BottomStatusBar"
        and "[StatusMetricDetail]" in record.getMessage()
    ]
    info_records = [record for record in records if record.levelno >= logging.INFO]
    debug_records = [record for record in records if record.levelno == logging.DEBUG]
    assert info_records == []
    assert len(debug_records) == 2
    first_debug = debug_records[0].getMessage()
    assert "mode_config" in first_debug
    assert "server_usage" in first_debug
    assert "Лимит настройки (14 336) ≠ загруженному контексту (28 672)." in first_debug
    assert "TTFT" in first_debug
    assert "продюсера" in first_debug
    assert "Источник кэша" in first_debug
    assert "cache usage" in first_debug


def test_metric_digest_logs_once_for_session_model_and_reload_events(status_window, caplog):
    _win, bar = status_window(width=1280)
    cache_a = build_cache_state(
        session_id="sess-1",
        model_id="model-a",
        backend_kind="llama_server",
        is_cloud=False,
    )
    cache_b = build_cache_state(
        session_id="sess-1",
        model_id="model-b",
        backend_kind="llama_server",
        is_cloud=False,
    )
    context = ContextSnapshot(
        session_id="sess-1",
        turn_id="turn-1",
        limit_tokens=14336,
        limit_source="mode_config",
        runtime_limit_tokens=14336,
        used_tokens=2032,
        reserved_output_tokens=4096,
        source="server_usage",
        breakdown_source="estimate",
    )
    with caplog.at_level(logging.INFO, logger="NeonRoute.BottomStatusBar"):
        bar.telemetry_store.set_context(context)
        base = replace(
            bar.telemetry_store.snapshot(),
            session_id="sess-1",
            cache=cache_a,
            revision=bar.telemetry_store.revision() + 100,
        )
        bar._metric_payloads(base)
        caplog.clear()

        # 1. Session switch.
        session_b = replace(base, session_id="sess-2", revision=base.revision + 1)
        bar._metric_payloads(session_b)
        bar._metric_payloads(replace(session_b, revision=session_b.revision + 1))

        # 2. Different model selected in the same session.
        model_b = replace(session_b, cache=cache_b, revision=session_b.revision + 2)
        bar._metric_payloads(model_b)
        bar._metric_payloads(replace(model_b, revision=model_b.revision + 1))

        # 3. Model restart/reload: context and cache are reset.
        reloaded = replace(model_b, context=None, cache=None, revision=model_b.revision + 2)
        bar._metric_payloads(reloaded)
        bar._metric_payloads(replace(reloaded, revision=reloaded.revision + 1))

    info_records = [
        record
        for record in caplog.records
        if record.name == "NeonRoute.BottomStatusBar"
        and record.levelno == logging.INFO
        and "[StatusMetricDetail]" in record.getMessage()
    ]
    assert len(info_records) == 3
    messages = [record.getMessage() for record in info_records]
    assert "session=sess-2" in messages[0]
    assert "model=model-a" in messages[0]
    assert "model=model-b" in messages[1]
    assert "context_limit=0" in messages[2]
    assert "has_context=False" in messages[2]


def test_open_popover_updates_from_revision_snapshot(status_window):
    _win, bar = status_window(width=1280)
    app = QApplication.instance()
    try:
        bar.context_btn.click()
        app.processEvents()
        view = bar._popovers._view
        assert view is not None
        assert "—" in view._payload["badge"]

        bar.telemetry_store.set_context(
            ContextSnapshot(
                session_id="sess-1",
                turn_id="turn-1",
                limit_tokens=28000,
                used_tokens=14000,
                reserved_output_tokens=4096,
                source="server_usage",
            )
        )
        app.processEvents()
        assert bar._popovers._view is view  # updated in place, no rebuild
        assert "50%" in view._payload["badge"]
        assert "28 000" in str(view._payload["rows"])
    finally:
        bar.close_popovers()


def test_bottom_bar_uses_compact_services_at_1280_and_full_at_1920(status_window):
    win, bar = status_window(width=1280)
    app = QApplication.instance()
    # After removing F5-TTS badge, narrow width (below full sizeHint) must still collapse cleanly.
    narrow_width = min(1024, max(640, bar._root_layout.sizeHint().width() - 20))
    win.resize(narrow_width, 700)
    app.processEvents()
    assert bar._compact is True
    assert bar.pill_lm.label.isVisible() is False
    assert bar.pill_lm.dot.isVisible() is True

    win.resize(1920, 900)
    app.processEvents()
    assert bar._compact is False
    assert bar.pill_lm.label.isVisible() is True


@pytest.mark.parametrize(
    ("raw_text", "expected"),
    [
        ("\u2601\ufe0f Cloud Art API", "Cloud Art API"),
        ("\u23f9 \u041e\u0441\u0442\u0430\u043d\u043e\u0432\u0438\u0442\u044c Forge", "\u041e\u0441\u0442\u0430\u043d\u043e\u0432\u0438\u0442\u044c Forge"),
        ("\u23f3 \u0417\u0430\u043f\u0443\u0441\u043a Forge... (\u043e\u0436\u0438\u0434\u0430\u043d\u0438\u0435 7860)", "\u0417\u0430\u043f\u0443\u0441\u043a Forge... (\u043e\u0436\u0438\u0434\u0430\u043d\u0438\u0435 7860)"),
        ("\u26a1 \u0421\u0442\u0430\u0440\u0442 LLM", "\u0421\u0442\u0430\u0440\u0442 LLM"),
        ("\u25b6 \u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c Forge", "\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c Forge"),
    ],
)
def test_adaptive_action_button_strips_legacy_symbols(qapp, raw_text, expected):
    button = AdaptiveActionButton(raw_text)
    try:
        assert button.full_text() == expected
        assert button.text() == expected
        assert not button.icon().isNull()
        button.set_compact(True)
        assert button.text() == ""
        assert button.full_text() == expected
        assert not button.icon().isNull()
    finally:
        button.deleteLater()


def test_action_buttons_show_clean_labels_and_icons(status_window):
    _win, bar = status_window(width=1920)
    assert bar.btn_lms_toggle.full_text() == "Старт LLM"
    assert bar.btn_forge_toggle.full_text() == "Запустить Forge"
    assert not bar.btn_lms_toggle.icon().isNull()
    assert not bar.btn_forge_toggle.icon().isNull()


def test_adaptive_action_button_icon_layout_uses_size_hint_and_padding(qapp):
    qss = (
        "QPushButton { background-color: #2D1A15; color: #FB923C; "
        "border: 1px solid #F97316; border-radius: 4px; "
        "padding: 2px 7px; font-size: 11px; font-weight: bold; }"
    )
    button = AdaptiveActionButton("Остановить Forge")
    try:
        button.setStyleSheet(qss)
        assert button.iconSize() == QSize(10, 10)
        assert "#FB923C" in button.styleSheet()
        assert button._icon_color == "#FB923C"
        assert "4px 10px 4px 28px" in button.styleSheet()
        full_hint = button.sizeHint().width()
        assert button.minimumWidth() == full_hint

        button.setText("Запустить Forge")
        assert button.text() == "Запустить Forge"
        assert button.minimumWidth() == button.sizeHint().width()

        button.set_compact(True)
        assert button.text() == ""
        assert button.full_text() == "Запустить Forge"
        assert button.minimumWidth() == button.sizeHint().width()
        assert button.minimumWidth() < full_hint

        button.set_compact(False)
        assert button.text() == "Запустить Forge"
        assert button.minimumWidth() == button.sizeHint().width()

        button.setStyleSheet(qss.replace("#FB923C", "#00F0FF"))
        assert "#00F0FF" in button.styleSheet()
        assert button._icon_color == "#00F0FF"
        assert "4px 10px 4px 28px" in button.styleSheet()
    finally:
        button.deleteLater()


def test_service_badges_keep_readable_online_offline_and_cloud_labels(status_window):
    _win, bar = status_window(width=1920)
    pill = bar.pill_lm
    assert pill.label.text() == "LLM Server (1234)"

    pill.set_status(True, "Готов")
    assert "#E2E8F0" in pill.label.styleSheet()
    assert "Онлайн" in pill.toolTip()

    pill.set_status(False, "Недоступен")
    assert "#64748B" in pill.label.styleSheet()
    assert "Офлайн" in pill.toolTip()

    pill.apply_state(
        ServiceStateSnapshot(
            service_id="llm_server",
            name="LLM Server",
            port=1234,
            online=True,
            message="Cloud API: provider/model",
            display_name="Cloud API (model)",
            is_cloud=True,
        )
    )
    assert pill.label.text() == "Cloud API (model)"
    assert "#E2E8F0" in pill.label.styleSheet()
    assert "Cloud API" in pill.toolTip()


def test_fullscreen_hides_bar_and_closes_open_popover(qapp):
    class _Host(WindowStateMixin, QMainWindow):
        pass

    win = _Host()
    central = QWidget(win)
    central.setLayout(QVBoxLayout())
    win.setCentralWidget(central)
    bar = BottomStatusBar(window=win)
    central.layout().addWidget(bar)
    win.bottom_status_bar = bar
    win.resize(1280, 720)
    win.show()
    qapp.processEvents()
    try:
        bar.session_btn.click()
        qapp.processEvents()
        assert bar._popovers.is_open("session")
        win._toggle_fullscreen()
        qapp.processEvents()
        assert win.isFullScreen()
        assert bar.isVisible() is False
        assert bar._popovers._popup is None
    finally:
        try:
            bar.close_popovers()
            if win.isFullScreen():
                win._toggle_fullscreen()
            win.close()
            bar.deleteLater()
            win.deleteLater()
        except Exception:
            pass
        qapp.processEvents()


def test_cache_pending_unknown_reason_and_known_zero_are_distinguished(status_window):
    _win, bar = status_window(width=1280)
    base = bar.telemetry_store.snapshot()
    unknown_session = SessionMetrics(
        session_id="sess-1",
        total_cached_tokens=0,
        total_cached_tokens_known=False,
        total_cached_tokens_source="unknown",
        total_prompt_tokens=100,
        total_completion_tokens=20,
    )
    pending = build_cache_state(
        session_id="sess-1",
        model_id="model-a",
        backend_kind="llama_server",
        is_cloud=False,
        pending=True,
        process_generation=3,
        runtime_context_source="server_props",
    )
    pending_snapshot = replace(
        base,
        session=unknown_session,
        cache=pending,
        revision=base.revision + 50,
    )
    payload = bar.metric_payload("tokens", pending_snapshot)
    pending_rows = dict(payload["rows"])
    assert payload["badge"] == "Кэш …"
    assert "0%" not in payload["badge"]
    assert pending_rows["Кэш последнего хода"] == "…"
    assert pending_rows["Cached (сессия)"] == "—"
    assert "pending" in payload["tooltip"]
    assert "awaiting_response" in payload["tooltip"]

    unknown = build_cache_state(
        session_id="sess-1",
        model_id="model-a",
        backend_kind="llama_server",
        is_cloud=False,
        prompt_tokens=100,
    )
    unknown_snapshot = replace(
        pending_snapshot,
        cache=unknown,
        revision=pending_snapshot.revision + 1,
    )
    unknown_payload = bar.metric_payload("tokens", unknown_snapshot)
    unknown_rows = dict(unknown_payload["rows"])
    assert unknown_payload["badge"] == "Кэш —"
    assert "0%" not in unknown_payload["badge"]
    assert unknown_rows["Кэш последнего хода"] == "—"
    assert unknown_rows["Cached (сессия)"] == "—"
    assert "server_timings_not_reported" in unknown_payload["tooltip"]

    known_cache = build_cache_state(
        session_id="sess-1",
        model_id="model-a",
        backend_kind="llama_server",
        is_cloud=False,
        cache_n=80,
        prompt_n=20,
        cache_n_known=True,
        prompt_n_known=True,
        prompt_tokens=100,
    )
    untrusted = replace(known_cache, known=False)
    untrusted_payload = bar.metric_payload(
        "tokens",
        replace(
            unknown_snapshot,
            cache=untrusted,
            revision=unknown_snapshot.revision + 1,
        ),
    )
    assert untrusted_payload["badge"] == "Кэш —"
    assert dict(untrusted_payload["rows"])["Кэш последнего хода"] == "—"
    assert "known=False" in untrusted_payload["tooltip"]

    known_zero_session = replace(
        unknown_session,
        total_cached_tokens_known=True,
        total_cached_tokens_source="server_usage",
    )
    zero_known_cache = build_cache_state(
        session_id="sess-1",
        model_id="model-a",
        backend_kind="llama_server",
        is_cloud=False,
        cache_n=0,
        prompt_n=100,
        cache_n_known=True,
        prompt_n_known=True,
        prompt_tokens=100,
    )
    known_zero_payload = bar.metric_payload(
        "tokens",
        replace(
            unknown_snapshot,
            session=known_zero_session,
            cache=zero_known_cache,
            revision=unknown_snapshot.revision + 2,
        ),
    )
    assert dict(known_zero_payload["rows"])["Cached (сессия)"] == "0"
    assert known_zero_payload["badge"] == "Кэш 0%"

    partial_session = replace(
        unknown_session,
        total_cached_tokens=120,
        total_cached_tokens_source="partial",
    )
    partial_payload = bar.metric_payload(
        "tokens",
        replace(
            unknown_snapshot,
            session=partial_session,
            revision=unknown_snapshot.revision + 3,
        ),
    )
    assert dict(partial_payload["rows"])["Cached (сессия)"] == "—"
    assert "source=partial" in partial_payload["tooltip"]


def test_cloud_prompt_cache_is_labeled_separately_from_local_kv_cache(status_window):
    _win, bar = status_window(width=1280)
    base = bar.telemetry_store.snapshot()
    cloud = build_cache_state(
        session_id="sess-1",
        model_id="cloud-model",
        backend_kind="cloud",
        is_cloud=True,
        prompt_tokens=100,
        cached_tokens=40,
    )
    cloud_snapshot = replace(base, cache=cloud, revision=base.revision + 20)
    cloud_payload = bar.metric_payload("tokens", cloud_snapshot)
    cloud_rows = dict(cloud_payload["rows"])
    assert cloud_payload["badge"] == "Prompt cache 40%"
    assert cloud_payload["title"] == "Токены и prompt cache"
    assert "KV" not in cloud_payload["title"]
    assert cloud_rows["Prompt cache последнего хода"] == "40%"
    assert "Кэш последнего хода" not in cloud_rows
    assert "облачный prompt cache" in cloud_payload["tooltip"]
    assert "не локальный KV-кэш" in cloud_payload["tooltip"]

    local = build_cache_state(
        session_id="sess-1",
        model_id="local-model",
        backend_kind="llama_server",
        is_cloud=False,
        cache_n=40,
        prompt_n=60,
        cache_n_known=True,
        prompt_n_known=True,
        prompt_tokens=100,
    )
    local_payload = bar.metric_payload(
        "tokens",
        replace(
            cloud_snapshot,
            cache=local,
            revision=cloud_snapshot.revision + 1,
        ),
    )
    assert local_payload["badge"] == "Кэш 40%"
    assert local_payload["title"] == "Токены и KV-кэш"
    assert "Prompt cache" not in local_payload["badge"]
    assert "Prompt cache" not in local_payload["title"]


def test_context_runtime_above_configured_limit_avoids_false_zero_and_keeps_ring_consistent(
    status_window,
):
    _win, bar = status_window(width=1280)
    bar.telemetry_store.set_context(
        ContextSnapshot(
            session_id="sess-1",
            turn_id="turn-runtime",
            limit_tokens=8192,
            limit_source="mode_config",
            runtime_limit_tokens=16384,
            used_tokens=7500,
            reserved_output_tokens=1000,
            source="server_usage",
            breakdown_source="estimate",
            system_tokens=1000,
            history_tokens=2000,
        )
    )
    payload = bar.metric_payload("context")
    rows = dict(payload["rows"])
    assert rows["Лимит"] == "8 192 ток. (8.2K)"
    assert rows["Загружено у модели"] == "16 384 ток. (16.4K) ≠ лимит настройки"
    assert rows["Свободно"] == "7 884 ток."
    assert payload["badge"] == "46% · 7.5K/16.4K"
    assert payload["ring_percent"] == pytest.approx(7500 / 16384 * 100.0)
    assert payload["usage_overflow"] is False
    usage = payload["usage_segments"]
    assert usage is not None
    assert dict(usage["segments"])["free"] == pytest.approx(7884 / 16384)
    assert sum(ratio for _key, ratio in usage["segments"]) == pytest.approx(1.0)
    assert "от загруженного лимита" in payload["tooltip"]


def test_tokens_identity_falls_back_to_context_and_logs_model_mismatch(
    status_window,
    caplog,
):
    _win, bar = status_window(width=1280)
    context = ContextSnapshot(
        session_id="sess-1",
        turn_id="turn-mismatch",
        limit_tokens=8192,
        limit_source="mode_config",
        runtime_limit_tokens=8192,
        used_tokens=100,
        source="server_usage",
        model_id="requested-model",
        backend_kind="cloud",
        requested_model_id="requested-model",
        server_model_id="server-model",
        model_mismatch=True,
    )
    base = bar.telemetry_store.snapshot()
    snapshot = replace(
        base,
        session_id="sess-1",
        cache=None,
        context=context,
        revision=base.revision + 1000,
    )
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="NeonRoute.BottomStatusBar"):
        payload = bar.metric_payload("tokens", snapshot)
    assert (
        payload["subtitle"]
        == "requested-model · cloud · запрошена requested-model · сервер server-model"
    )
    assert payload["title"] == "Токены и prompt cache"
    assert "server-model" in payload["tooltip"]
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "NeonRoute.BottomStatusBar"
        and record.levelno >= logging.INFO
        and "[StatusMetricDetail]" in record.getMessage()
    ]
    assert messages
    message = messages[-1]
    assert "model=requested-model" in message
    assert "backend=cloud" in message
    assert "model_mismatch=True" in message
    assert "requested_model=requested-model" in message
    assert "server_model=server-model" in message


def test_estimate_shares_normalization_is_explicit_in_details_and_tooltip(
    status_window,
    caplog,
):
    _win, bar = status_window(width=1280)
    context = ContextSnapshot(
        session_id="sess-1",
        turn_id="turn-normalized",
        limit_tokens=8192,
        limit_source="mode_config",
        runtime_limit_tokens=8192,
        used_tokens=2000,
        reserved_output_tokens=1000,
        source="server_usage",
        breakdown_source="estimate",
        system_tokens=500,
        history_tokens=500,
        model_id="model-a",
        backend_kind="llama_server",
    )
    base = bar.telemetry_store.snapshot()
    snapshot = replace(
        base,
        session_id="sess-1",
        cache=None,
        context=context,
        revision=base.revision + 1000,
    )
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="NeonRoute.BottomStatusBar"):
        payload = bar._metric_payloads(snapshot)
    assert (
        "доли System/History нормализованы под серверный used_tokens"
        in payload["context"]["tooltip"]
    )
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "NeonRoute.BottomStatusBar"
        and record.levelno >= logging.INFO
        and "[StatusMetricDetail]" in record.getMessage()
    ]
    assert any(
        "Доли System/History (estimate) нормализованы под серверный used_tokens"
        in message
        for message in messages
    )


def test_tokens_badge_falls_back_to_session_cache_rate_when_last_turn_unknown(
    status_window,
):
    _win, bar = status_window(width=1280)
    base = bar.telemetry_store.snapshot()
    session_with_cached = replace(
        base.session,
        session_id="sess-1",
        total_prompt_tokens=34929,
        total_completion_tokens=1735,
        total_cached_tokens=17170,
        total_cached_tokens_known=True,
        total_cached_tokens_source="server_usage",
    )

    # 1. Reloaded session: last-turn cache is None, session cached is known.
    fallback_snapshot = replace(
        base,
        session_id="sess-1",
        session=session_with_cached,
        cache=None,
        revision=base.revision + 1,
    )
    payload = bar.metric_payload("tokens", fallback_snapshot)
    rows = dict(payload["rows"])
    assert payload["badge"] == "Кэш 49%"
    assert payload["compact_badge"] == "Кэш 49%"
    assert rows["Cached (сессия)"] == "17 170"
    assert rows["Кэш последнего хода"] == "—"

    # 2. Pending request: keep ellipsis, do not fall back.
    pending = build_cache_state(
        session_id="sess-1",
        model_id="model-a",
        backend_kind="llama_server",
        is_cloud=False,
        pending=True,
    )
    pending_payload = bar.metric_payload(
        "tokens",
        replace(
            fallback_snapshot,
            cache=pending,
            revision=fallback_snapshot.revision + 1,
        ),
    )
    assert pending_payload["badge"] == "Кэш …"

    # 3. Unknown session cached: keep em-dash.
    unknown_session = replace(
        session_with_cached,
        total_cached_tokens_known=False,
        total_cached_tokens_source="partial",
    )
    unknown_payload = bar.metric_payload(
        "tokens",
        replace(
            fallback_snapshot,
            session=unknown_session,
            revision=fallback_snapshot.revision + 2,
        ),
    )
    assert unknown_payload["badge"] == "Кэш —"

    # 4. Zero total prompt tokens: keep em-dash (avoid division by zero / fake 0%).
    zero_prompt_session = replace(
        session_with_cached,
        total_prompt_tokens=0,
    )
    zero_prompt_payload = bar.metric_payload(
        "tokens",
        replace(
            fallback_snapshot,
            session=zero_prompt_session,
            revision=fallback_snapshot.revision + 3,
        ),
    )
    assert zero_prompt_payload["badge"] == "Кэш —"

    # 5. Live last-turn cache known: takes priority over session aggregate.
    live_cache = build_cache_state(
        session_id="sess-1",
        model_id="model-a",
        backend_kind="llama_server",
        is_cloud=False,
        cache_n=80,
        prompt_n=20,
        cache_n_known=True,
        prompt_n_known=True,
        prompt_tokens=100,
    )
    live_payload = bar.metric_payload(
        "tokens",
        replace(
            fallback_snapshot,
            cache=live_cache,
            revision=fallback_snapshot.revision + 4,
        ),
    )
    assert live_payload["badge"] == "Кэш 80%"
    assert dict(live_payload["rows"])["Кэш последнего хода"] == "80%"

    # 6. Cloud backend with unknown last-turn cache uses "Prompt cache" label.
    cloud_unknown = replace(live_cache, backend_kind="cloud", known=False)
    cloud_payload = bar.metric_payload(
        "tokens",
        replace(
            fallback_snapshot,
            cache=cloud_unknown,
            revision=fallback_snapshot.revision + 5,
        ),
    )
    assert cloud_payload["badge"] == "Prompt cache 49%"

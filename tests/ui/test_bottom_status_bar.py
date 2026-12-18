"""UI contracts for BottomStatusBar, responsive width and lazy Flyout cleanup."""

from __future__ import annotations

import logging
import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMainWindow, QVBoxLayout, QWidget

from services.telemetry import (
    ContextSnapshot,
    SessionMetrics,
    TurnMetrics,
    build_cache_state,
)
from ui.components.bottom_status_bar import BottomStatusBar, MetricFlyoutView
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
        assert "rgba(0, 240, 255" in style

    # The right-side service cluster keeps its existing framed hover controls.
    assert "border: 1px solid" in bar.pill_lm.styleSheet()
    assert "border-color: rgba(0, 240, 255, 0.35)" in bar.pill_lm.styleSheet()
    assert "border: 1px solid" in bar.btn_lms_toggle.styleSheet()
    assert "border: 1px solid" in bar.btn_forge_toggle.styleSheet()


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
    rows = dict(payload["rows"])
    assert rows["Кэш последнего хода"] == "—"
    assert "Источник кэша" not in rows
    assert payload["footer"] == ""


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
    assert rows["Свободно"] == "8 208 ток."
    assert rows["Загружено у модели"] == "28 672 ток. (28.7K) ≠ лимит настройки"
    assert "mode_config" not in str(rows)
    assert "server_usage" not in str(rows)
    assert "estimate" not in str(rows)
    assert payload["subtitle"] == ""
    assert payload["footer"] == ""
    assert "отличается от лимита настройки" in payload["tooltip"]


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


def test_metric_service_details_are_logged_once_per_revision(status_window, caplog):
    _win, bar = status_window(width=1280)
    with caplog.at_level(logging.INFO, logger="NeonRoute.BottomStatusBar"):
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
        second = replace(first, revision=first.revision + 1)
        bar._metric_payloads(second)

    records = [
        record
        for record in caplog.records
        if record.name == "NeonRoute.BottomStatusBar"
        and "[StatusMetricDetail]" in record.getMessage()
    ]
    context_records = [record for record in records if "key=context" in record.getMessage()]
    session_records = [record for record in records if "key=session" in record.getMessage()]
    token_records = [record for record in records if "key=tokens" in record.getMessage()]
    assert len(context_records) == 2
    assert len(session_records) == 2
    assert len(token_records) == 2

    first_context = context_records[0].getMessage()
    assert "Источник лимита" in first_context
    assert "mode_config" in first_context
    assert "server_usage" in first_context
    assert "estimate" in first_context
    assert "Лимит настройки (14 336) ≠ загруженному контексту (28 672)." in first_context
    assert "TTFT" in session_records[0].getMessage()
    assert "продюсера" in session_records[0].getMessage()
    assert "Источник кэша" in token_records[0].getMessage()
    assert "cache usage" in token_records[0].getMessage()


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
    win.resize(1280, 700)
    app.processEvents()
    assert bar._compact is True
    assert bar.pill_lm.label.isVisible() is False

    win.resize(1920, 900)
    app.processEvents()
    assert bar._compact is False
    assert bar.pill_lm.label.isVisible() is True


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

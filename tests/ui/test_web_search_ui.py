"""Offscreen UI tests for the Fluent web-search globe, flyout and settings panel."""

from __future__ import annotations

import os
import time
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QWidget

from services import secret_vault
from services.web_search import reset_web_search_state
from utils.config_manager import ConfigManager


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication(["-platform", "offscreen"])
    return app


@pytest.fixture(autouse=True)
def _isolated_ui(tmp_path, monkeypatch):
    reset_web_search_state()
    monkeypatch.setattr(ConfigManager, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(
        secret_vault,
        "VAULT_FILE",
        tmp_path / "secrets" / "neonroute_vault.bin",
    )
    for var in (
        "TAVILY_API_KEY",
        "WEB_SEARCH_ENABLED",
        "WEB_SEARCH_PROVIDER_MODE",
        "TAVILY_SEARCH_DEPTH",
    ):
        monkeypatch.delenv(var, raising=False)
    yield
    reset_web_search_state()


def _drain_thread(panel, qapp, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        qapp.processEvents()
        thread = getattr(panel, "_test_thread", None)
        if thread is None:
            break
        try:
            if thread.isFinished():
                break
        except RuntimeError:
            break
        time.sleep(0.005)
    qapp.processEvents()
    panel.shutdown()


def _make_header_window() -> QWidget:
    window = QWidget()
    for method_name in (
        "_show_avatar_menu",
        "_on_choose_background_clicked",
        "_on_generate_background_clicked",
        "_on_reset_background_clicked",
        "_on_forge_model_changed",
        "_on_action_export_clicked",
        "_on_action_audio_clicked",
        "_toggle_fullscreen",
        "toggle_workspace_inspector",
    ):
        setattr(window, method_name, MagicMock())
    return window


def test_planet_button_renders_three_states(qapp):
    from ui.components.web_search_panel import WebSearchPlanetButton

    button = WebSearchPlanetButton()
    status = button.refresh_from_service()

    assert button.objectName() == "WebSearchPlanetButton"
    assert not button.icon().isNull()
    assert status["provider_mode"] == "auto"
    assert "Веб-поиск" in button.toolTip()
    assert "Авто" in button.toolTip()
    assert button.property("state") == "on"

    button.set_web_search_state(False, tooltip="Веб-поиск выключен")
    assert button.property("state") == "off"
    button.set_web_search_state(True, cooldown=True, tooltip="DDG cooldown")
    assert button.property("state") == "cooldown"

    # Painting the custom badge/dot must not raise in any state.
    pixmap = button.grab()
    assert not pixmap.isNull()
    button.deleteLater()
    qapp.processEvents()


def test_header_places_globe_left_of_role_selector(qapp, monkeypatch):
    from ui.components.chat_header_widget import ChatHeaderWidget

    monkeypatch.setattr(
        "services.art_director_config.load_art_director_models",
        lambda: [],
    )
    window = _make_header_window()

    header = ChatHeaderWidget(window=window)
    try:
        layout = header.layout()
        assert layout is not None
        globe_index = layout.indexOf(header.btn_web_search)
        role_index = layout.indexOf(header.forge_combo)
        assert globe_index >= 0
        assert role_index >= 0
        assert globe_index < role_index
        assert header.web_search_menu is not None
        assert header.web_search_panel is not None
        # The globe is part of the same header row as the role selector.
        assert header.btn_web_search.parent() is not None
        assert header.forge_combo.parent() is header
    finally:
        try:
            header.web_search_panel.shutdown()
        except Exception:
            pass
        header.deleteLater()
        window.deleteLater()
        qapp.processEvents()


def test_web_search_popup_stays_inside_window_with_right_margin(qapp, monkeypatch):
    from ui.components.chat_header_widget import ChatHeaderWidget
    from ui.components.web_search_panel import position_web_search_popup

    monkeypatch.setattr(
        "services.art_director_config.load_art_director_models",
        lambda: [],
    )
    window = _make_header_window()
    window.resize(560, 520)
    header = ChatHeaderWidget(window=window)
    header.setGeometry(0, 0, 560, 60)
    # MainWindow hides this inspector button; mirror the real header geometry.
    header.btn_toggle_inspector.hide()
    try:
        window.show()
        header.show()
        qapp.processEvents()
        # Press the window against the screen's right edge so the popup tests
        # screen.availableGeometry(), not just the window rectangle.
        screen_rect = window.screen().availableGeometry()
        window.move(
            screen_rect.right() + 1 - window.width(),
            screen_rect.top(),
        )
        qapp.processEvents()

        header._on_web_search_clicked()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not header.web_search_menu.isVisible():
            qapp.processEvents()
            time.sleep(0.005)
        qapp.processEvents()
        assert header.web_search_menu.isVisible() is True

        menu = header.web_search_menu
        available_rect = window.frameGeometry().intersected(
            window.screen().availableGeometry()
        )
        assert not available_rect.isEmpty()
        popup_margins = menu.layout().contentsMargins()
        # Verify the actual final x produced by the real open/exec path, not
        # merely the precomputed request or the panel's inner margins.
        expected_pos = position_web_search_popup(
            header.btn_web_search,
            menu,
            window,
        )
        assert menu.geometry().x() == expected_pos.x() - popup_margins.left()
        assert menu.frameGeometry().x() == menu.geometry().x()

        # The visible edge is inset from the popup frame by RoundMenu's
        # right shadow/content margin; use it to verify the real screen gap.
        visible_right = menu.frameGeometry().right() - popup_margins.right()
        visible_gap = available_rect.right() - visible_right
        assert 12 <= visible_gap <= 16
        assert menu.frameGeometry().right() <= available_rect.right()
        assert menu.frameGeometry().left() >= available_rect.left()
        assert menu.frameGeometry().bottom() <= available_rect.bottom()

        margins = header.web_search_panel.layout().contentsMargins()
        assert 12 <= margins.left() <= 16
        assert 12 <= margins.right() <= 16
        assert 12 <= margins.top() <= 16
        assert 12 <= margins.bottom() <= 16

        # Embedded panel must sit flush at x=0 inside the menu viewport (not
        # shifted right by MenuActionListWidget::item margin/padding).
        panel_geo = header.web_search_panel.geometry()
        vp_geo = menu.view.viewport().geometry()
        assert panel_geo.x() == 0
        assert panel_geo.width() == vp_geo.width()
    finally:
        try:
            header.web_search_menu.close()
        except Exception:
            pass
        try:
            header.web_search_panel.shutdown()
        except Exception:
            pass
        header.deleteLater()
        window.deleteLater()
        qapp.processEvents()


def test_panel_persists_toggle_and_mode(qapp):
    from ui.components.web_search_panel import WebSearchPanel

    panel = WebSearchPanel()
    try:
        assert panel.switch.isChecked() is True
        panel.switch.setChecked(False)
        qapp.processEvents()
        assert ConfigManager.load_config()["web_search"]["enabled"] is False
        assert panel.state_badge.text() == "OFF"
        assert panel.status_label.text() == "Disabled"

        panel.switch.setChecked(True)
        qapp.processEvents()
        assert ConfigManager.load_config()["web_search"]["enabled"] is True

        panel.mode_combo.setCurrentIndex(2)
        qapp.processEvents()
        assert ConfigManager.load_config()["web_search"]["provider_mode"] == "tavily_only"
        assert panel.mode_combo.currentText() == "Только Tavily"
    finally:
        panel.shutdown()
        panel.deleteLater()
        qapp.processEvents()


def test_panel_key_mask_empty_protection_test_and_clear(qapp, monkeypatch):
    from ui.components.web_search_panel import WebSearchPanel

    secret = "tvly-UISECRETKEY123456"
    panel = WebSearchPanel()
    try:
        panel.key_input.setText(secret)
        panel._on_save_key()
        qapp.processEvents()

        assert secret_vault.load_tavily_key() == secret
        assert "vault" in panel.key_source_label.text()
        assert "tvly-***..." in panel.key_source_label.text()
        assert secret not in panel.key_source_label.text()
        assert secret not in panel.feedback_label.text()

        # Empty input must not overwrite the stored key.
        panel.key_input.clear()
        panel._on_save_key()
        assert secret_vault.load_tavily_key() == secret
        assert "не перезаписывает" in panel.feedback_label.text()

        # Test button runs the service in a background QThread and renders OK.
        monkeypatch.setattr(
            "ui.components.web_search_panel.test_tavily_api_key",
            lambda *a, **k: {"ok": True, "status": "OK", "http_status": 200, "message": "OK"},
        )
        panel._on_test_key()
        _drain_thread(panel, qapp)
        assert "OK" in panel.feedback_label.text()

        # Clear removes the vault key.
        panel._on_clear_key()
        qapp.processEvents()
        assert secret_vault.load_tavily_key() == ""
        assert "удалён" in panel.feedback_label.text()
    finally:
        panel.shutdown()
        panel.deleteLater()
        qapp.processEvents()

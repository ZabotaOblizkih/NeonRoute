"""
tests/unit/test_about_dialog.py
==============================
Тесты окна «О программе» (ui/dialogs/about_dialog.py):
- ленивый экспорт из ui.dialogs;
- динамическая версия, подзаголовок, ссылки сообщества и партнер разработки;
- динамический профиль GPU с fallback при ошибке детекта;
- копирование информации о системе в буфер обмена с toast_success.
"""

from unittest.mock import patch

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication

from config import APP_NAME, APP_VERSION


def test_about_dialog_lazy_export_and_content(qtbot):
    from ui.dialogs import AboutDialog
    from ui.dialogs.about_dialog import FOURPDA_TOPIC_URL, GITHUB_REPO_URL

    dlg = AboutDialog()
    qtbot.addWidget(dlg)

    assert dlg.title_lbl.text() == f"{APP_NAME} v{APP_VERSION}"
    assert "Локальный мультимодальный ИИ-оркестратор" in dlg.sub_lbl.text()
    assert dlg.dev_link.text() == "ZabotaOblizkih"
    assert dlg.community_link.text() == "Тема проекта на 4PDA"
    assert "Google Antigravity (Gemini, Hydrogen)" in dlg.partner_val.text()
    assert "Ассистент «Элария»" in dlg.arch_val.text()
    assert "Win32 Job Objects" in dlg.stack_val.text()

    with patch("ui.dialogs.about_dialog.QDesktopServices.openUrl") as mock_open:
        ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease,
            QPointF(5, 5),
            QPointF(5, 5),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        dlg.dev_link.mouseReleaseEvent(ev)
        dlg.community_link.mouseReleaseEvent(ev)
        urls = [call.args[0].toString() for call in mock_open.call_args_list]
        assert urls == [GITHUB_REPO_URL, FOURPDA_TOPIC_URL]


def test_about_dialog_hardware_fallback_and_copy_sysinfo(qtbot):
    from ui.dialogs.about_dialog import HARDWARE_FALLBACK_TEXT, AboutDialog, _resolve_hardware_profile_text

    with patch("services.layer_budgeter.LayerBudgeter.detect_hardware_kv_profile", side_effect=RuntimeError("no nvml")), \
         patch("utils.system_monitor._detect_windows_gpu_via_registry", side_effect=RuntimeError("no gpu")):
        assert _resolve_hardware_profile_text() == HARDWARE_FALLBACK_TEXT

    dlg = AboutDialog()
    qtbot.addWidget(dlg)

    fake_summary = {
        "app_version": APP_VERSION,
        "build_hash": "abc123",
        "integrity": "OK (10 files)",
        "os": "Windows 10",
        "python": "3.10.16",
        "gpu": "Test GPU (8192 MB)",
        "ram": "16.0 / 32.0 GB",
        "missing_deps": [],
        "packages": {"PyQt6": "6.11.0"},
    }
    with patch("services.bug_report_service.collect_environment_summary", return_value=fake_summary), \
         patch("ui.dialogs.about_dialog.toast_success") as mock_toast:
        dlg.btn_copy_sysinfo.click()

    clip_text = QApplication.clipboard().text()
    assert f"App Version: {APP_VERSION}" in clip_text
    assert "GPU: Test GPU (8192 MB)" in clip_text
    assert "Integrity: OK (10 files)" in clip_text
    mock_toast.assert_called_once()

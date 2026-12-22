"""
Unit tests for ModelSamplingDialog in NeonRoute.
Verifies Windows 11 Fluent Design refactoring, adaptive palette, slider/spinbox signals synchronization,
removal of DM mode button, and mode-specific behavior (Engineer mode lock, defaults reset).
"""

import os
import pytest
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtGui import QPixmap, QColor, QKeyEvent
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import ToolTipPosition

from ui.dialogs.model_sampling_dialog import (
    ModelSamplingDialog,
    SamplingSlider,
    SamplingDoubleSpinBox,
    SamplingSpinBox,
)
from ui.common.tooltip_utils import StatusToolTip, StatusToolTipFilter


@pytest.fixture(scope="session")
def qapp():
    """Headless QApplication fixture."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(["-platform", "offscreen"])
    return app


@pytest.fixture
def sample_params():
    return {
        "temperature": 0.70,
        "min_p": 0.05,
        "top_p": 0.95,
        "repeat_penalty": 1.05,
        "dry_multiplier": 0.80,
        "xtc_probability": 0.20,
        "xtc_threshold": 0.10,
        "max_tokens": 1024,
    }


def test_model_sampling_dialog_initialization(qapp, sample_params):
    """Проверяет создание диалога, заголовок, FluentTitleBar и отсутствие чекбокса DM режима."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=True
    )
    dlg.show()

    assert "Глобальные параметры по умолчанию" in dlg.windowTitle()
    assert dlg.isModal() is True
    assert dlg.titleBar is not None
    assert dlg.titleBar.height() == 46

    # Проверка, что min/max кнопки скрыты, а closeBtn видна
    if hasattr(dlg.titleBar, "minBtn") and dlg.titleBar.minBtn:
        assert dlg.titleBar.minBtn.isHidden()
    if hasattr(dlg.titleBar, "maxBtn") and dlg.titleBar.maxBtn:
        assert dlg.titleBar.maxBtn.isHidden()
    if hasattr(dlg.titleBar, "closeBtn") and dlg.titleBar.closeBtn:
        assert dlg.titleBar.closeBtn.isVisible()

    # Проверяем, что кнопка/чекбокс "Режим гейммастер" аккуратно убрана из диалога
    assert not hasattr(dlg, "chk_dm_mode")

    # Проверяем наличие всех 8 регуляторов параметров сэмплинга
    assert hasattr(dlg, "spin_temp") and hasattr(dlg, "slider_temp")
    assert hasattr(dlg, "spin_min_p") and hasattr(dlg, "slider_min_p")
    assert hasattr(dlg, "spin_top_p") and hasattr(dlg, "slider_top_p")
    assert hasattr(dlg, "spin_rep_pen") and hasattr(dlg, "slider_rep_pen")
    assert hasattr(dlg, "spin_dry") and hasattr(dlg, "slider_dry")
    assert hasattr(dlg, "spin_xtc_prob") and hasattr(dlg, "slider_xtc_prob")
    assert hasattr(dlg, "spin_xtc_thresh") and hasattr(dlg, "slider_xtc_thresh")
    assert hasattr(dlg, "spin_max_tokens") and hasattr(dlg, "slider_max_tokens")

    dlg.deleteLater()


def test_model_sampling_dialog_signals_synchronization(qapp, sample_params):
    """Проверяет двустороннюю синхронизацию слайдеров и спинбоксов без потери точности."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=False
    )

    # 1. Temperature: слайдер -> спинбокс и спинбокс -> слайдер
    dlg.slider_temp.setValue(125)
    assert abs(dlg.spin_temp.value() - 1.25) < 0.001

    dlg.spin_temp.setValue(0.85)
    assert dlg.slider_temp.value() == 85

    # 2. Min-P: слайдер -> спинбокс и спинбокс -> слайдер
    dlg.slider_min_p.setValue(8)
    assert abs(dlg.spin_min_p.value() - 0.08) < 0.001

    dlg.spin_min_p.setValue(0.15)
    assert dlg.slider_min_p.value() == 15

    # 3. Top-P
    dlg.slider_top_p.setValue(90)
    assert abs(dlg.spin_top_p.value() - 0.90) < 0.001

    dlg.spin_top_p.setValue(0.75)
    assert dlg.slider_top_p.value() == 75

    # 4. Repetition Penalty
    dlg.slider_rep_pen.setValue(118)
    assert abs(dlg.spin_rep_pen.value() - 1.18) < 0.001

    dlg.spin_rep_pen.setValue(1.10)
    assert dlg.slider_rep_pen.value() == 110

    # 5. DRY Multiplier
    dlg.slider_dry.setValue(65)
    assert abs(dlg.spin_dry.value() - 0.65) < 0.001

    dlg.spin_dry.setValue(1.20)
    assert dlg.slider_dry.value() == 120

    # 6. XTC Probability
    dlg.slider_xtc_prob.setValue(45)
    assert abs(dlg.spin_xtc_prob.value() - 0.45) < 0.001

    dlg.spin_xtc_prob.setValue(0.35)
    assert dlg.slider_xtc_prob.value() == 35

    # 7. XTC Threshold
    dlg.slider_xtc_thresh.setValue(22)
    assert abs(dlg.spin_xtc_thresh.value() - 0.22) < 0.001

    dlg.spin_xtc_thresh.setValue(0.08)
    assert dlg.slider_xtc_thresh.value() == 8

    # 8. Max Tokens (снаппинг к 64 и потолок 12288)
    dlg.slider_max_tokens.setValue(2048)
    assert dlg.spin_max_tokens.value() == 2048

    dlg.slider_max_tokens.setValue(12288)
    assert dlg.spin_max_tokens.value() == 12288

    dlg.spin_max_tokens.setValue(1536)
    assert dlg.slider_max_tokens.value() == 1536

    dlg.deleteLater()


def test_model_sampling_dialog_engineer_mode_locks(qapp, sample_params):
    """Проверяет жесткую фиксацию DRY и XTC на 0.00 в режиме Инженера при открытой температуре."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="engineer",
        is_engineer_mode=True,
        is_global_defaults=False
    )

    # Температура должна быть разблокирована
    assert dlg.spin_temp.isEnabled() is True
    assert dlg.slider_temp.isEnabled() is True

    # DRY и XTC probability должны быть заблокированы на 0.00
    assert dlg.spin_dry.value() == 0.00
    assert dlg.spin_dry.isEnabled() is False
    assert dlg.slider_dry.isEnabled() is False

    assert dlg.spin_xtc_prob.value() == 0.00
    assert dlg.spin_xtc_prob.isEnabled() is False
    assert dlg.slider_xtc_prob.isEnabled() is False

    # get_sampling_params гарантированно возвращает 0.00 для DRY и XTC
    res = dlg.get_sampling_params()
    assert res["dry_multiplier"] == 0.00
    assert res["xtc_probability"] == 0.00

    dlg.deleteLater()


def test_model_sampling_dialog_get_params_and_dm_mode_preservation(qapp):
    """Проверяет корректность возвращаемого словаря параметров и сохранение is_dm_mode."""
    params_with_dm = {
        "temperature": 1.10,
        "min_p": 0.05,
        "top_p": 0.95,
        "repeat_penalty": 1.02,
        "dry_multiplier": 0.80,
        "xtc_probability": 0.30,
        "xtc_threshold": 0.10,
        "max_tokens": 4096,
        "is_dm_mode": True,
    }

    dlg = ModelSamplingDialog(
        current_params=params_with_dm,
        mode="roleplay",
        is_engineer_mode=False,
        is_global_defaults=False
    )

    out = dlg.get_sampling_params()
    assert out["temperature"] == 1.10
    assert out["min_p"] == 0.05
    assert out["top_p"] == 0.95
    assert out["repeat_penalty"] == 1.02
    assert out["dry_multiplier"] == 0.80
    assert out["xtc_probability"] == 0.30
    assert out["xtc_threshold"] == 0.10
    assert out["max_tokens"] == 4096
    # Флаг аккуратно сохранен, хотя кнопки в GUI больше нет
    assert out["is_dm_mode"] is True

    dlg.deleteLater()


def test_model_sampling_dialog_reset_defaults(qapp, sample_params):
    """Проверяет сброс значений к значениям по умолчанию для текущего режима."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=False
    )

    # Меняем параметры
    dlg.spin_temp.setValue(1.80)
    dlg.spin_min_p.setValue(0.18)

    # Нажимаем сброс
    dlg.btn_reset.clicked.emit()
    assert dlg.was_reset_to_defaults is True

    # Для ассистента дефолты: temp 0.70, min_p 0.05
    assert abs(dlg.spin_temp.value() - 0.70) < 0.001
    assert abs(dlg.spin_min_p.value() - 0.05) < 0.001

    dlg.deleteLater()


def test_model_sampling_dialog_adaptive_palette_from_wallpaper(qapp, sample_params):
    """Проверяет адаптацию цветовой палитры под тон обоев."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=False
    )

    # Создаем тестовую картинку обоев (бирюзовый цвет)
    pix = QPixmap(100, 100)
    pix.fill(QColor(0, 240, 255))
    dlg._resolve_pixmap = lambda: pix

    dlg.update_adaptive_palette()
    assert "ModelSamplingDialog#ModelSamplingDialog" in dlg.styleSheet()
    assert "QFrame.ParamCard" in dlg.styleSheet()
    assert "DoubleSpinBox" in dlg.styleSheet()

    dlg.deleteLater()


def test_model_sampling_dialog_escape_key_closes(qapp, sample_params):
    """Проверяет закрытие диалога по клавише Escape."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=False
    )

    dlg.reject = MagicMock()
    escape_event = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    dlg.keyPressEvent(escape_event)

    dlg.reject.assert_called_once()
    dlg.deleteLater()


def test_dialog_controller_open_model_sampling_dialog_no_name_error(qapp, monkeypatch):
    """Проверяет, что вызов _open_model_sampling_dialog и _open_global_model_sampling_dialog не падает с NameError (QApplication)."""
    from PyQt6.QtWidgets import QMainWindow
    from ui.controllers.dialog_controller import DialogControllerMixin

    class DummyWindow(DialogControllerMixin, QMainWindow):
        def __init__(self):
            super().__init__()
            self.current_session = {
                "id": "sess_1",
                "mode": "assistant",
                "sampling_params": {"temperature": 0.70, "min_p": 0.05, "max_tokens": 1024},
            }
            self.current_mode = "assistant"
            self.app_config = {}

        def is_engineer_mode_active(self):
            return False

        def _save_current_session(self):
            pass

    win = DummyWindow()

    # Мокаем ModelSamplingDialog.exec чтобы окно не висело модально в тесте
    mock_exec = MagicMock(return_value=False)
    monkeypatch.setattr("ui.dialogs.model_sampling_dialog.ModelSamplingDialog.exec", mock_exec)

    # 1. Вызов настроек модели активной сессии (вызываемый по клику ПКМ на аватарку)
    win._open_model_sampling_dialog()
    assert mock_exec.called

    # 2. Вызов глобальных настроек модели
    mock_exec.reset_mock()
    win._open_global_model_sampling_dialog()
    assert mock_exec.called

    win.deleteLater()


def test_sampling_dialog_context_change_schedules_kv_cleanup_without_blocking_gui(qapp, monkeypatch):
    from PyQt6.QtWidgets import QMainWindow
    from ui.controllers.dialog_controller import DialogControllerMixin

    class FakeDialog:
        def __init__(self, *args, **kwargs):
            self.was_reset_to_defaults = False
            self.context_changed = True

        def exec(self):
            return True

        def get_sampling_params(self):
            return {"temperature": 0.70, "min_p": 0.05, "max_tokens": 1024}

        def get_context_override(self):
            return 8192

    class DummyWindow(DialogControllerMixin, QMainWindow):
        def __init__(self):
            super().__init__()
            self.current_mode = "assistant"
            self.app_config = {}
            self.process_manager = MagicMock()
            self.process_manager.is_lm_studio_running.return_value = False
            self.current_session = {
                "id": "sess_1",
                "mode": "assistant",
                "sampling_params": {"temperature": 0.70, "min_p": 0.05, "max_tokens": 1024},
            }
            self._status_bar = MagicMock()
            self._invalidated_models = []

        def is_engineer_mode_active(self):
            return False

        def _resolve_model_for_sampling_dialog(self, mode):
            return "TestModel-8B.gguf"

        def _save_current_session(self):
            pass

        def _invalidate_contexts_for_model(self, model_name, reason):
            self._invalidated_models.append((model_name, reason))

        def _invalidate_session_context(self, session_id, reason):
            pass

        def statusBar(self):
            return self._status_bar

    win = DummyWindow()
    try:
        monkeypatch.setattr("ui.dialogs.model_sampling_dialog.ModelSamplingDialog", FakeDialog)
        monkeypatch.setattr(
            "services.session_manager.get_effective_sampling_params",
            lambda *args, **kwargs: {
                "temperature": 0.70,
                "min_p": 0.05,
                "max_tokens": 1024,
            },
        )
        monkeypatch.setattr("utils.config_manager.ConfigManager.set_model_sampling_override", MagicMock())
        monkeypatch.setattr("utils.config_manager.ConfigManager.remove_model_sampling_override", MagicMock())
        monkeypatch.setattr("utils.config_manager.ConfigManager.update_setting", MagicMock())
        monkeypatch.setattr(
            "utils.config_manager.ConfigManager.load_config",
            staticmethod(lambda: {"model_context_overrides": {}}),
        )

        win._open_global_model_sampling_dialog()
        win.process_manager.clear_kv_slot_cache_async.assert_called_once_with()
        win.process_manager.clear_kv_slot_cache.assert_not_called()

        win.process_manager.clear_kv_slot_cache_async.reset_mock()
        win._open_model_sampling_dialog()
        win.process_manager.clear_kv_slot_cache_async.assert_called_once_with()
        win.process_manager.clear_kv_slot_cache.assert_not_called()
    finally:
        win.deleteLater()


def test_model_sampling_dialog_autofill_worker_and_ctx_update(qapp, sample_params, monkeypatch):
    """Проверяет клик по btn_autofill с моком воркера, blockSignals, обновление n_ctx и context_changed."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="roleplay",
        is_engineer_mode=False,
        is_global_defaults=False,
        model_name="TestModel-8B-Q4_K_M.gguf",
    )
    assert hasattr(dlg, "btn_autofill")
    assert dlg.btn_autofill.isEnabled() is True

    class FakeWorker:
        def __init__(self, model_path_or_name, mode="assistant", allow_network=True):
            self.preset_ready = MagicMock()
            self.error_occurred = MagicMock()
            self.finished = MagicMock()

        def abort(self):
            pass

        def deleteLater(self):
            pass

        def start(self):
            # Имитируем успешный возврат пресета из фонового воркера
            dlg._on_autofill_ready({
                "params": {
                    "temperature": 0.92,
                    "min_p": 0.07,
                    "top_p": 0.90,
                    "repeat_penalty": 1.04,
                    "dry_multiplier": 0.75,
                    "xtc_probability": 0.10,
                    "xtc_threshold": 0.10,
                    "context_length": 16384,
                },
                "source": "HF: org/TestModel-8B",
                "quant_guard_applied": False,
            })

    monkeypatch.setattr("ui.workers.llm_sampling_worker.LLMSamplingAutoFillWorker", FakeWorker)
    dlg.btn_autofill.click()

    assert abs(dlg.spin_temp.value() - 0.92) < 0.001
    assert abs(dlg.spin_min_p.value() - 0.07) < 0.001
    assert abs(dlg.spin_dry.value() - 0.75) < 0.001
    assert abs(dlg.spin_xtc_prob.value() - 0.10) < 0.001
    assert dlg.spin_ctx.value() == 16384
    assert dlg.is_context_auto is False
    assert dlg.context_changed is True
    assert "HF: org/TestModel-8B" in dlg.lbl_autofill_source.text()
    dlg.deleteLater()


def test_model_sampling_dialog_autofill_respects_engineer_locks(qapp, sample_params):
    """Проверяет, что автонастройка в режиме Инженера сохраняет блокировку DRY и XTC на 0.00."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="engineer",
        is_engineer_mode=True,
        is_global_defaults=False,
        model_name="Qwen2.5-Coder-7B.gguf",
    )
    dlg._on_autofill_ready({
        "params": {
            "temperature": 0.25,
            "min_p": 0.00,
            "top_p": 0.95,
            "repeat_penalty": 1.00,
            "dry_multiplier": 0.80,
            "xtc_probability": 0.30,
            "xtc_threshold": 0.10,
        },
        "source": "Профиль: Qwen",
        "quant_guard_applied": False,
    })
    assert abs(dlg.spin_temp.value() - 0.25) < 0.001
    assert dlg.spin_dry.value() == 0.00
    assert dlg.spin_xtc_prob.value() == 0.00
    dlg.deleteLater()


def test_model_sampling_dialog_autofill_invalid_and_corrupted_toasts(qapp, sample_params, monkeypatch):
    """Проверяет показ warning-плашки show_toast при битых/неполных параметрах автонастройки."""
    toast_calls = []
    monkeypatch.setattr(
        "ui.common.toast_helper.show_toast",
        lambda parent, title, content="", kind="info", **kw: toast_calls.append((title, content, kind)),
    )

    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=False,
        model_name="TestModel-8B.gguf",
    )

    # 1. Неполный/битый словарь params -> ползунки не меняются, показывается плашка
    orig_temp = dlg.spin_temp.value()
    dlg._on_autofill_ready({"params": {"temperature": 1.5}, "source": "HF: broken"})
    assert abs(dlg.spin_temp.value() - orig_temp) < 0.001
    assert len(toast_calls) == 1
    assert toast_calls[0][2] == "warning"
    assert "некорректное значение" in toast_calls[0][1].lower()
    assert "попробуйте ещё раз" in toast_calls[0][1].lower()

    # 2. has_invalid_values=True -> безопасные значения применяются, показывается warning-плашка
    toast_calls.clear()
    dlg._on_autofill_ready({
        "params": {
            "temperature": 9.99,  # вне диапазона -> санитизируется к 2.00
            "min_p": 0.05,
            "top_p": 0.95,
            "repeat_penalty": 1.05,
            "dry_multiplier": 0.00,
            "xtc_probability": 0.00,
            "xtc_threshold": 0.10,
        },
        "source": "HF: org/Broken",
        "has_invalid_values": True,
    })
    assert 0.10 <= dlg.spin_temp.value() <= 2.00
    assert len(toast_calls) == 1
    assert toast_calls[0][2] == "warning"
    assert "некорректное значение" in toast_calls[0][1].lower()
    assert "попробуйте ещё раз" in toast_calls[0][1].lower()
    assert "скорректировано" in dlg.lbl_autofill_source.text().lower()
    dlg.deleteLater()


def test_model_sampling_dialog_ignores_stale_worker_after_reset_or_manual_edit(qapp, sample_params, monkeypatch):
    """Опоздавший сигнал preset_ready после btn_reset или ручного сдвига слайдера игнорируется."""
    captured_callbacks = []

    class DelayedWorker:
        def __init__(self, model_path_or_name, mode="assistant", allow_network=True):
            self.preset_ready = MagicMock()
            self.error_occurred = MagicMock()
            self.finished = MagicMock()
            self.preset_ready.connect.side_effect = lambda cb: captured_callbacks.append(cb)

        def abort(self):
            pass

        def deleteLater(self):
            pass

        def start(self):
            pass

    monkeypatch.setattr("ui.workers.llm_sampling_worker.LLMSamplingAutoFillWorker", DelayedWorker)

    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=False,
        model_name="TestModel-8B.gguf",
    )

    # 1. Запускаем автонастройку, но до прихода ответа двигаем слайдер вручную
    dlg.btn_autofill.click()
    assert dlg.btn_autofill.isEnabled() is False
    dlg.slider_temp.setValue(145)
    assert dlg.btn_autofill.isEnabled() is True
    assert abs(dlg.spin_temp.value() - 1.45) < 0.001

    # Прилетает опоздавший preset_ready от первого запроса — должен быть проигнорирован
    captured_callbacks[-1]({
        "params": {
            "temperature": 0.30,
            "min_p": 0.05,
            "top_p": 0.90,
            "repeat_penalty": 1.05,
            "dry_multiplier": 0.00,
            "xtc_probability": 0.00,
            "xtc_threshold": 0.10,
        },
        "source": "HF: stale",
    })
    assert abs(dlg.spin_temp.value() - 1.45) < 0.001

    # 2. Запускаем снова и нажимаем btn_reset до ответа воркера
    dlg.btn_autofill.click()
    dlg.btn_reset.click()
    assert dlg.btn_autofill.isEnabled() is True
    temp_after_reset = dlg.spin_temp.value()

    captured_callbacks[-1]({
        "params": {
            "temperature": 1.80,
            "min_p": 0.05,
            "top_p": 0.90,
            "repeat_penalty": 1.05,
            "dry_multiplier": 0.00,
            "xtc_probability": 0.00,
            "xtc_threshold": 0.10,
        },
        "source": "HF: stale-after-reset",
    })
    assert abs(dlg.spin_temp.value() - temp_after_reset) < 0.001
    dlg.deleteLater()


def test_model_sampling_dialog_global_reset_preserves_default_sampling_mode(qapp, sample_params, monkeypatch):
    """В глобальном режиме btn_reset сбрасывает к MODE_PROFILES + default_sampling_{mode}, игнорируя model_sampling_overrides."""
    from utils.config_manager import ConfigManager

    fake_cfg = {
        "default_sampling_assistant": {
            "temperature": 0.55,
            "min_p": 0.08,
            "top_p": 0.92,
            "repeat_penalty": 1.07,
            "dry_multiplier": 0.25,
            "xtc_probability": 0.00,
            "xtc_threshold": 0.10,
            "max_tokens": 2048,
        },
        "model_sampling_overrides": {
            "assistant::TestModel-8B.gguf": {"temperature": 1.40}
        },
    }
    monkeypatch.setattr(ConfigManager, "load_config", classmethod(lambda cls: dict(fake_cfg)))

    dlg = ModelSamplingDialog(
        current_params={**sample_params, "temperature": 1.40},
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=True,
        model_name="TestModel-8B.gguf",
    )
    dlg.btn_reset.click()

    assert abs(dlg.spin_temp.value() - 0.55) < 0.001
    assert abs(dlg.spin_min_p.value() - 0.08) < 0.001
    assert abs(dlg.spin_dry.value() - 0.25) < 0.001
    assert dlg.spin_max_tokens.value() == 2048
    dlg.deleteLater()


def _sampling_tooltip_groups(dlg):
    return {
        "temperature": (dlg.lbl_temp, dlg.spin_temp, dlg.slider_temp),
        "min_p": (dlg.lbl_min_p, dlg.spin_min_p, dlg.slider_min_p),
        "top_p": (dlg.lbl_top_p, dlg.spin_top_p, dlg.slider_top_p),
        "repeat_penalty": (dlg.lbl_rep_pen, dlg.spin_rep_pen, dlg.slider_rep_pen),
        "dry": (dlg.lbl_dry, dlg.spin_dry, dlg.slider_dry),
        "xtc_probability": (dlg.lbl_xtc_prob, dlg.spin_xtc_prob, dlg.slider_xtc_prob),
        "xtc_threshold": (dlg.lbl_xtc_thresh, dlg.spin_xtc_thresh, dlg.slider_xtc_thresh),
        "max_tokens": (dlg.lbl_tok, dlg.spin_max_tokens, dlg.slider_max_tokens),
        "context_length": (dlg.lbl_ctx, dlg.spin_ctx, dlg.slider_ctx),
    }


def _filters_owned_by(widget):
    return [
        event_filter
        for event_filter in widget.findChildren(StatusToolTipFilter)
        if event_filter.parent() is widget
    ]


def test_model_sampling_dialog_all_settings_have_fluent_help(qapp, sample_params):
    """У каждой настройки одна понятная подсказка и один общий Fluent-фильтр на элемент."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=False,
    )
    try:
        for name, widgets in _sampling_tooltip_groups(dlg).items():
            texts = {widget.toolTip() for widget in widgets}
            assert len(texts) == 1, f"{name}: подпись, поле и ползунок должны иметь общий текст"
            text = next(iter(texts))
            assert text.strip(), f"{name}: пустая подсказка"
            for widget in widgets:
                filters = _filters_owned_by(widget)
                assert len(filters) == 1, f"{name}: ожидался один Fluent-фильтр"
                assert filters[0].position == ToolTipPosition.TOP
                assert filters[0]._tooltipDelay == 250

        for name, button in {
            "autofill": dlg.btn_autofill,
            "ctx_auto": dlg.btn_ctx_auto,
            "reset": dlg.btn_reset,
            "cancel": dlg.btn_cancel,
            "save": dlg.btn_save,
        }.items():
            assert button.toolTip().strip(), f"{name}: пустая подсказка кнопки"
            assert len(_filters_owned_by(button)) == 1, f"{name}: ожидался один Fluent-фильтр"
    finally:
        dlg.deleteLater()


def test_model_sampling_dialog_tooltip_uses_flat_fluent_style(qapp, sample_params):
    """Подсказка диалога — тот же StatusToolTip, что и в статус-баре."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="assistant",
        is_engineer_mode=False,
        is_global_defaults=False,
    )
    try:
        event_filter = _filters_owned_by(dlg.lbl_top_p)[0]
        tooltip = event_filter._createToolTip()
        try:
            assert isinstance(tooltip, StatusToolTip)
            assert tooltip.label.text() == dlg.lbl_top_p.toolTip()
            assert tooltip.label.wordWrap() is True
            assert tooltip.label.maximumWidth() == StatusToolTip.MAX_TEXT_WIDTH
            assert tooltip.label.textFormat() == Qt.TextFormat.PlainText
            assert tooltip.container.graphicsEffect() is None
            style = tooltip.styleSheet().lower()
            assert "tooltip>#container" in style
            assert "#00f0ff" not in style
        finally:
            tooltip.close()
            tooltip.deleteLater()
    finally:
        dlg.deleteLater()


def test_model_sampling_dialog_engineer_tooltips_explain_locks(qapp, sample_params):
    """В режиме Инженера подсказки объясняют блокировку простыми словами и не дублируют фильтры."""
    dlg = ModelSamplingDialog(
        current_params=sample_params,
        mode="engineer",
        is_engineer_mode=True,
        is_global_defaults=False,
    )
    try:
        for widgets in (
            (dlg.lbl_dry, dlg.spin_dry, dlg.slider_dry),
            (dlg.lbl_xtc_prob, dlg.spin_xtc_prob, dlg.slider_xtc_prob),
        ):
            texts = {widget.toolTip() for widget in widgets}
            assert len(texts) == 1
            text = next(iter(texts))
            assert "Инженер" in text
            assert "выключен" in text
            assert "коде" in text
            for widget in widgets:
                assert len(_filters_owned_by(widget)) == 1

        assert dlg.lbl_dry.isEnabled() is True
        assert dlg.lbl_xtc_prob.isEnabled() is True
        assert dlg.spin_dry.isEnabled() is False
        assert dlg.spin_xtc_prob.isEnabled() is False
    finally:
        dlg.deleteLater()

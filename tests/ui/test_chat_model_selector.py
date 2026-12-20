"""Unit & UI scaffold tests for per-chat ChatModelPillButton, ChatModelPopover, and ChatInputPanel."""

from unittest.mock import MagicMock

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QColor, QKeyEvent, QPixmap
from PyQt6.QtWidgets import QWidget

from ui.components.chat_input_panel import ChatInputPanel
from ui.components.chat_model_selector import (
    ChatModelOption,
    ChatModelPillButton,
    ChatModelPopover,
    ChatModelViewState,
)
from utils.config_manager import ConfigManager


class _DummyChatWindow(QWidget):
    def __init__(self, pixmap=None):
        super().__init__()
        self.app_config = {
            "assistant_model_name": "Qwen3-8B-Instruct-Q4_K_M.gguf",
            "rp_model_name": "Llama-3.1-8B-Instruct-Q4_K_M.gguf",
        }
        self.current_mode = "assistant"
        self.active_lms_model = ""
        self.background_pixmap = pixmap

    def _select_attachment(self):
        pass

    def _toggle_voice_input(self):
        pass

    def _show_emoji_picker(self):
        pass

    def _on_send_clicked(self):
        pass

    def _on_stop_clicked(self):
        pass

    def _on_image_pasted(self, _p):
        pass

    def _on_files_dropped(self, _p):
        pass


def test_chat_model_pill_elides_long_names_and_shows_thinking_badge(qapp):
    pill = ChatModelPillButton()
    try:
        state = ChatModelViewState(
            default_model_id="VeryLong-Thinking-Qwen3-32B-Reasoning-Instruct-Q4_K_M.gguf",
            default_model_label="VeryLong-Thinking-Qwen3-32B-Reasoning-Instruct-Q4_K_M",
            selected_model_id="",
            thinking_mode="on",
            available_models=[
                ChatModelOption(
                    model_id="VeryLong-Thinking-Qwen3-32B-Reasoning-Instruct-Q4_K_M.gguf",
                    display_name="VeryLong-Thinking-Qwen3-32B-Reasoning-Instruct-Q4_K_M",
                    is_thinking=True,
                ),
                ChatModelOption(
                    model_id="Llama-3.1-8B-Instruct-Q4_K_M.gguf",
                    display_name="Llama-3.1-8B-Instruct-Q4_K_M",
                    is_thinking=False,
                ),
            ],
        )
        pill.resize(205, 30)
        pill.set_state(state)
        qapp.processEvents()

        assert pill.maximumWidth() <= 210
        assert pill._thinking_badge.isVisibleTo(pill) is True
        assert pill._thinking_badge.text() == "Вкл."
        assert "…" in pill._model_lbl.text() or "..." in pill._model_lbl.text()

        # Переключение на обычную (не думающую) модель скрывает индикатор рассуждений
        state.selected_model_id = "Llama-3.1-8B-Instruct-Q4_K_M.gguf"
        pill.set_state(state)
        qapp.processEvents()
        assert pill._thinking_badge.isVisibleTo(pill) is False
    finally:
        pill.close()
        pill.deleteLater()


def test_chat_model_popover_screens_adaptive_palette_and_thinking_visibility(qapp):
    pix = QPixmap(32, 32)
    pix.fill(QColor(18, 95, 160))
    win = _DummyChatWindow(pixmap=pix)
    win.resize(700, 500)
    win.move(20, 40)
    from PyQt6.QtWidgets import QVBoxLayout
    win_lay = QVBoxLayout(win)
    win_lay.setContentsMargins(16, 360, 16, 16)
    panel = ChatInputPanel(window=win, parent=win)
    win_lay.addWidget(panel)
    win.show()
    qapp.processEvents()

    try:
        state = ChatModelViewState(
            default_model_id="Qwen3-8B-Instruct-Q4_K_M.gguf",
            default_model_label="Qwen3-8B-Instruct-Q4_K_M",
            selected_model_id="",
            thinking_mode="auto",
            available_models=[
                ChatModelOption("Qwen3-8B-Instruct-Q4_K_M.gguf", "Qwen3-8B-Instruct-Q4_K_M", is_thinking=True),
                ChatModelOption("Llama-3.1-8B-Instruct-Q4_K_M.gguf", "Llama-3.1-8B-Instruct-Q4_K_M", is_thinking=False),
            ],
        )
        panel.set_chat_model_view_state(state)

        # 1. Открываем поповер: должен быть на главном экране со строкой «Рассуждения»
        panel._toggle_model_popover()
        qapp.processEvents()
        pop = panel._model_popover
        assert pop is not None
        assert bool(pop.windowFlags() & Qt.WindowType.Popup)
        assert bool(pop.windowFlags() & Qt.WindowType.NoDropShadowWindowHint)
        assert pop.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert pop._stack.currentIndex() == ChatModelPopover.PAGE_MAIN
        assert pop._row_thinking.isVisibleTo(pop) is True
        assert pop._row_model.lbl_subtitle.isVisibleTo(pop) is False
        assert pop._row_thinking.lbl_subtitle.isVisibleTo(pop) is False
        assert pop._current_palette["accent"] != "#6366F1"  # палитра адаптировалась к синему фону

        # Поповер выровнен над пиллом по правому краю и не уезжает влево
        pill_right_global = panel.model_selector_btn.mapToGlobal(panel.model_selector_btn.rect().topRight()).x() + 1
        pop_right_global = pop.x() + pop.width()
        assert abs(pop_right_global - pill_right_global) <= 2
        assert pop.y() + pop.height() <= panel.model_selector_btn.mapToGlobal(panel.model_selector_btn.rect().topLeft()).y()

        # 2. Переходим на экран «Рассуждения» и включаем «on»
        pop._row_thinking.click()
        qapp.processEvents()
        assert pop._stack.currentIndex() == ChatModelPopover.PAGE_THINKING
        for idx in range(pop._thinking_lay.count()):
            row_w = pop._thinking_lay.itemAt(idx).widget()
            assert row_w.height() >= row_w.lbl_title.heightForWidth(row_w.lbl_title.width())
        pop._thinking_lay.itemAt(1).widget().click()  # "on" -> "Включены"
        qapp.processEvents()
        assert panel._chat_model_state.thinking_mode == "on"
        assert panel.model_selector_btn._thinking_badge.text() == "Вкл."

        # 3. Переоткрываем, выбираем не-думающую модель -> строка «Рассуждения» исчезает
        panel._toggle_model_popover()
        qapp.processEvents()
        pop._row_model.click()
        qapp.processEvents()
        assert pop._stack.currentIndex() == ChatModelPopover.PAGE_MODELS
        # Выбираем последний элемент списка моделей (Llama-3.1-8B-Instruct)
        last_model_btn = pop._models_list_lay.itemAt(2).widget()
        last_model_btn.click()
        qapp.processEvents()
        assert panel._chat_model_state.selected_model_id == "Llama-3.1-8B-Instruct-Q4_K_M.gguf"

        panel._toggle_model_popover()
        qapp.processEvents()
        assert pop._row_thinking.isVisibleTo(pop) is False

        # 4. Закрытие по Esc
        esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        pop.keyPressEvent(esc)
        qapp.processEvents()
        assert pop.isVisible() is False
    finally:
        if panel._model_popover is not None:
            panel._model_popover.close()
        win.close()
        win.deleteLater()


def test_chat_input_panel_scaffold_preserves_input_box_and_does_not_mutate_config(monkeypatch, qapp):
    save_spy = MagicMock()
    update_spy = MagicMock()
    monkeypatch.setattr(ConfigManager, "save_config", save_spy)
    monkeypatch.setattr(ConfigManager, "update_setting", update_spy)

    win = _DummyChatWindow()
    panel = ChatInputPanel(window=win, parent=win)
    win.show()
    qapp.processEvents()

    try:
        # Pill and action_btn sit in the bottom toolbar row of ChatInputPanel below full-width ChatInputBox
        pill = panel.model_selector_btn
        box = panel.input_box
        assert pill.parentWidget() is panel
        assert box.action_btn.parentWidget() is panel
        assert panel.btn_plus.isVisible()
        assert panel.btn_plus.x() + panel.btn_plus.width() <= pill.x()
        assert pill.x() + pill.width() <= box.action_btn.x()
        assert not panel.btn_attach.isVisible()
        assert not panel.btn_mic.isVisible()
        assert not panel.btn_emoji.isVisible()
        assert box.min_height == 42
        assert box.max_height == 250

        panel.set_chat_model_view_state(
            ChatModelViewState(
                default_model_id="Qwen3-8B-Instruct-Q4_K_M.gguf",
                default_model_label="Qwen3-8B-Instruct-Q4_K_M",
                available_models=[
                    ChatModelOption("Qwen3-8B-Instruct-Q4_K_M.gguf", "Qwen3-8B-Instruct-Q4_K_M", is_thinking=True),
                    ChatModelOption("Gemma-4-E4B-it-Q4_K_M.gguf", "Gemma-4-E4B-it-Q4_K_M", is_thinking=True),
                ],
            )
        )
        panel._on_popover_model_selected("Gemma-4-E4B-it-Q4_K_M.gguf")
        panel._on_popover_thinking_selected("on")
        qapp.processEvents()

        # Ничего не записано в config.json и не изменён app_config
        assert save_spy.call_count == 0
        assert update_spy.call_count == 0
        assert win.app_config["assistant_model_name"] == "Qwen3-8B-Instruct-Q4_K_M.gguf"

        # Проверка блокировки пилла и автозакрытия поповера при is_busy=True
        panel._toggle_model_popover()
        qapp.processEvents()
        assert panel._model_popover is not None and panel._model_popover.isVisible()

        panel.set_busy(True)
        qapp.processEvents()
        assert not pill.isEnabled()
        assert "генерации" in pill.toolTip().lower()
        assert not panel._model_popover.isVisible()

        # Попытка открыть поповер пока busy игнорируется
        panel._toggle_model_popover()
        qapp.processEvents()
        assert not panel._model_popover.isVisible()

        panel.set_busy(False)
        qapp.processEvents()
        assert pill.isEnabled()
    finally:
        win.close()
        win.deleteLater()


def test_chat_model_popover_source_filter_local_and_cloud(qapp):
    win = _DummyChatWindow()
    win.resize(700, 500)
    panel = ChatInputPanel(window=win, parent=win)
    win.show()
    qapp.processEvents()

    def _collect_row_titles(pop):
        titles = []
        for idx in range(pop._models_list_lay.count()):
            w = pop._models_list_lay.itemAt(idx).widget()
            if w is not None and hasattr(w, "_raw_title"):
                titles.append(w._raw_title)
        return titles

    try:
        state = ChatModelViewState(
            default_model_id="Qwen3-8B-Instruct-Q4_K_M.gguf",
            default_model_label="Qwen3-8B-Instruct-Q4_K_M",
            selected_model_id="",
            thinking_mode="auto",
            available_models=[
                ChatModelOption(
                    model_id="Qwen3-8B-Instruct-Q4_K_M.gguf",
                    display_name="Qwen3-8B-Instruct-Q4_K_M",
                    is_cloud=False,
                    is_thinking=True,
                ),
                ChatModelOption(
                    model_id="cloud::google::gemini-2.5-flash",
                    display_name="Gemini 2.5 Flash",
                    is_cloud=True,
                    is_thinking=True,
                ),
                ChatModelOption(
                    model_id="cloud::openrouter::gpt-oss-20b",
                    display_name="GPT OSS 20B",
                    is_cloud=True,
                    is_thinking=False,
                ),
            ],
        )
        panel.set_chat_model_view_state(state)
        panel._toggle_model_popover()
        qapp.processEvents()

        pop = panel._model_popover
        assert pop is not None
        pop._row_model.click()
        qapp.processEvents()
        assert pop._stack.currentIndex() == ChatModelPopover.PAGE_MODELS

        # 1. По умолчанию фильтр «Все» — видны дефолт, локальная и обе облачные модели
        assert pop.source_filter() == ChatModelPopover.SOURCE_FILTER_ALL
        titles_all = _collect_row_titles(pop)
        assert "По умолчанию режима" in titles_all
        assert "Qwen3-8B-Instruct-Q4_K_M" in titles_all
        assert "Gemini 2.5 Flash" in titles_all
        assert "GPT OSS 20B" in titles_all

        # 2. Фильтр «Локальные» — скрывает облачные, оставляет локальные и локальный дефолт
        pop._filter_buttons[ChatModelPopover.SOURCE_FILTER_LOCAL].click()
        qapp.processEvents()
        assert pop.source_filter() == ChatModelPopover.SOURCE_FILTER_LOCAL
        titles_local = _collect_row_titles(pop)
        assert "По умолчанию режима" in titles_local
        assert "Qwen3-8B-Instruct-Q4_K_M" in titles_local
        assert "Gemini 2.5 Flash" not in titles_local
        assert "GPT OSS 20B" not in titles_local

        # 3. Фильтр «Облачные» — показывает только облачные (локальный дефолт скрыт)
        pop._filter_buttons[ChatModelPopover.SOURCE_FILTER_CLOUD].click()
        qapp.processEvents()
        assert pop.source_filter() == ChatModelPopover.SOURCE_FILTER_CLOUD
        titles_cloud = _collect_row_titles(pop)
        assert "По умолчанию режима" not in titles_cloud
        assert "Qwen3-8B-Instruct-Q4_K_M" not in titles_cloud
        assert titles_cloud == ["Gemini 2.5 Flash", "GPT OSS 20B"]

        # Клик по облачной модели в отфильтрованном списке выбирает именно её
        pop._models_list_lay.itemAt(1).widget().click()  # GPT OSS 20B
        qapp.processEvents()
        assert panel._chat_model_state.selected_model_id == "cloud::openrouter::gpt-oss-20b"

        # 4. Пустое состояние фильтра «Облачные», если облачных моделей нет
        panel.set_chat_model_view_state(
            ChatModelViewState(
                default_model_id="Qwen3-8B-Instruct-Q4_K_M.gguf",
                default_model_label="Qwen3-8B-Instruct-Q4_K_M",
                available_models=[
                    ChatModelOption(
                        model_id="Qwen3-8B-Instruct-Q4_K_M.gguf",
                        display_name="Qwen3-8B-Instruct-Q4_K_M",
                        is_cloud=False,
                        is_thinking=True,
                    ),
                ],
            )
        )
        panel._toggle_model_popover()
        qapp.processEvents()
        pop._row_model.click()
        qapp.processEvents()
        assert _collect_row_titles(pop) == []
        empty_w = pop._models_list_lay.itemAt(0).widget()
        assert empty_w is not None and empty_w.objectName() == "PopoverEmptyLabel"
        assert "облач" in empty_w.text().lower()
    finally:
        if panel._model_popover is not None:
            panel._model_popover.close()
        win.close()
        win.deleteLater()

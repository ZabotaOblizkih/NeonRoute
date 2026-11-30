import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6 import sip
from PyQt6.QtCore import Qt, QEvent
from PyQt6.QtWidgets import QApplication, QWidget, QVBoxLayout

from services.thought_stream_parser import ThoughtStreamParser
from ui.builders.chat_bubble_builder import ChatBubbleBuilderMixin
from ui.components.assistant_chat_bubble import AssistantChatMessageWidget
from ui.controllers.chat_flow_controller import ChatFlowControllerMixin


def test_bubble_thought_methods_ignore_deleted_qt_objects(qapp):
    """Удаленный C++ виджет бабла или ThoughtSpoilerWidget не вызывает RuntimeError."""
    host = QWidget()
    lay = QVBoxLayout(host)
    bubble = AssistantChatMessageWidget(sender="Элария", text="", is_user=False, font_size=14, parent=host)
    lay.addWidget(bubble)
    qapp.processEvents()

    # 1. Удаляем только thought_spoiler
    spoiler = bubble.get_or_create_thought_spoiler()
    assert spoiler is not None
    spoiler.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    assert sip.isdeleted(spoiler)

    # Должен безопасно пересоздать спойлер и не упасть
    bubble.append_thought_chunk("мысль после пересоздания")
    assert bubble.thought_spoiler is not None
    assert not sip.isdeleted(bubble.thought_spoiler)

    # 2. Удаляем весь бабл целиком
    bubble.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    assert sip.isdeleted(bubble)

    assert bubble.get_or_create_thought_spoiler() is None
    bubble.append_thought_chunk("поздний чанк")
    bubble.finalize_thought(1.2, 10)
    bubble.set_thought_data("текст", 1.0, 5)


class _DummyDeleteHost(ChatBubbleBuilderMixin):
    def __init__(self, container: QWidget, layout: QVBoxLayout):
        self.chat_container = container
        self.chat_layout = layout
        self.is_busy = False
        self._turn_bubble = None
        self._current_streaming_widget = None
        self.current_session = None
        self._stream_flush_timer = MagicMock()
        self._stream_flush_timer.isActive.return_value = True
        self._status_bar = MagicMock()

    def statusBar(self):
        return self._status_bar


def test_message_delete_blocked_when_busy_and_logged(qapp, caplog):
    """Во время активной генерации удаление сообщения блокируется и логируется для баг-репорта."""
    caplog.set_level(logging.INFO, logger="NeonRoute.ChatBubbleBuilder")
    container = QWidget()
    lay = QVBoxLayout(container)
    host = _DummyDeleteHost(container, lay)
    bubble = AssistantChatMessageWidget(sender="Элария", text="hi", is_user=False, font_size=14, parent=container)
    lay.addWidget(bubble)
    host.is_busy = True
    host._turn_bubble = bubble
    qapp.processEvents()

    host._on_message_delete_requested(bubble)
    qapp.processEvents()

    assert not sip.isdeleted(bubble)
    assert host._turn_bubble is bubble
    host._status_bar.showMessage.assert_called_once()
    assert any("[UI.MessageDelete] Blocked: is_busy=True" in r.message for r in caplog.records)

    container.deleteLater()
    qapp.processEvents()


def test_remove_message_widget_clears_turn_bubble_reference(qapp, caplog):
    """_remove_message_widget сбрасывает _turn_bubble и _current_streaming_widget и логирует удаление."""
    caplog.set_level(logging.INFO, logger="NeonRoute.ChatBubbleBuilder")
    container = QWidget()
    lay = QVBoxLayout(container)
    host = _DummyDeleteHost(container, lay)
    bubble = AssistantChatMessageWidget(sender="Элария", text="hi", is_user=False, font_size=14, parent=container)
    lay.addWidget(bubble)
    host._turn_bubble = bubble
    host._current_streaming_widget = bubble
    qapp.processEvents()

    host._remove_message_widget(bubble)
    qapp.processEvents()

    assert host._turn_bubble is None
    assert host._current_streaming_widget is None
    host._stream_flush_timer.stop.assert_called_once()
    assert any("[UI.MessageDelete] Removed widget" in r.message for r in caplog.records)

    container.deleteLater()
    qapp.processEvents()


class _DummyStreamHost(ChatFlowControllerMixin):
    def __init__(self, container: QWidget, layout: QVBoxLayout):
        self._container = container
        self._layout = layout
        self.is_busy = True
        self._is_switching_session = False
        self._turn_bubble = None
        self._current_streaming_widget = None
        self.typing_loader = None
        self.active_character = None
        self.current_mode = "assistant"
        self._thought_stream_parser = ThoughtStreamParser()
        self._stream_token_buffer = ""
        self._stream_flush_timer = MagicMock()
        self._stream_flush_timer.isActive.return_value = True

    def _get_current_avatar_path(self):
        return None

    def _append_message(self, sender, text, is_user=False, avatar_path=None):
        w = AssistantChatMessageWidget(sender=sender, text=text, is_user=is_user, font_size=14, parent=self._container)
        self._layout.addWidget(w)
        return w


def test_on_token_streamed_recovers_if_turn_bubble_deleted_in_cpp(qapp):
    """Если _turn_bubble удален в C++ во время стриминга <think>, _on_token_streamed не падает."""
    container = QWidget()
    lay = QVBoxLayout(container)
    host = _DummyStreamHost(container, lay)

    host._on_token_streamed("<think>первая мысль")
    qapp.processEvents()
    old_bubble = host._turn_bubble
    assert old_bubble is not None

    # Имитируем внешнее удаление C++-виджета без сброса _turn_bubble
    old_bubble.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    assert sip.isdeleted(old_bubble)

    # Следующий чанк не должен выбрасывать RuntimeError
    host._on_token_streamed(" вторая мысль</think>ответ")
    qapp.processEvents()

    assert host._turn_bubble is not None
    assert host._turn_bubble is not old_bubble
    assert not sip.isdeleted(host._turn_bubble)

    container.deleteLater()
    qapp.processEvents()

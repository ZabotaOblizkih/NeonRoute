"""
Unit tests for Memory HUD Chip creation and widget rendering.
"""

import sys
from unittest.mock import MagicMock, patch
import pytest
from PyQt6.QtWidgets import QApplication, QLabel
from PyQt6.QtCore import Qt, QPointF
from PyQt6.QtGui import QMouseEvent

# Инициализируем QApplication для PyQt тестов если еще не инициализирован
@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    return app

def test_assemble_assistant_context_generates_memory_source():
    """Тест создания источника знаний с is_memory: True в assemble_assistant_context."""
    from services.assistant_flow import assemble_assistant_context

    mock_mem_db = MagicMock()
    mock_mem_db.search_relevant_facts.return_value = [
        "Пользователь пишет на Python",
        "Пользователь предпочитает чай"
    ]

    dummy_controller = MagicMock()
    dummy_controller.current_session = {"messages": [], "chat_history": []}
    dummy_controller._pending_knowledge_sources = None

    with patch("services.memory_db.memory_db", mock_mem_db):
        msgs, docs, kb_block = assemble_assistant_context(
            actual_prompt="На чем я пишу код?",
            curr_sess=dummy_controller.current_session,
            controller=dummy_controller,
            include_memory=True
        )

    # Проверяем наличие плашки памяти
    sources = dummy_controller._pending_knowledge_sources
    assert sources is not None and len(sources) > 0
    mem_source = next((s for s in sources if s.get("is_memory")), None)
    assert mem_source is not None
    assert "🧠 Долговременная память" in mem_source["filename"]
    assert mem_source["chunk_id"] == "#2"
    assert "Python" in mem_source["snippet"]
    assert "чай" in mem_source["snippet"]

def test_knowledge_source_chip_memory_styling_and_click(qapp):
    """Тест стилизации плашки памяти и безопасного клика (без краша открытия несуществующего файла)."""
    from ui.components.chat_message_widget import KnowledgeSourceChip

    chip = KnowledgeSourceChip(
        filename="🧠 Долговременная память",
        chunk_id="#2",
        snippet="• Пользователь пишет на Python\n• Пользователь предпочитает чай",
        score=1.0,
        is_memory=True
    )

    assert chip.is_memory is True
    lbl = chip.findChild(QLabel)
    assert lbl is not None
    assert "🧠 Память #2" in lbl.text()
    assert "#C084FC" in lbl.styleSheet()
    assert "rgba(168, 85, 247" in chip.styleSheet()

    # Симулируем клик мыши — для памяти должен показываться QToolTip, без попытки open_document_at_chunk
    event = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(10.0, 10.0),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier
    )
    # Клик не должен выбрасывать исключений
    chip.mousePressEvent(event)


def test_knowledge_source_chip_regular_document_styling_and_click(qapp):
    """Тест стилизации обычного документа (не память) и безопасного клика/тултипа."""
    from ui.components.chat_message_widget import KnowledgeSourceChip

    chip = KnowledgeSourceChip(
        filename="manual.pdf",
        chunk_id="#4",
        snippet="Текст фрагмента из документации по проекту...",
        score=0.85,
        is_memory=False
    )

    assert chip.is_memory is False
    assert chip.filename == "manual.pdf"
    lbl = chip.findChild(QLabel)
    assert lbl is not None
    assert "manual.pdf #4" in lbl.text()
    assert "#38BDF8" in lbl.styleSheet()
    assert "rgba(0, 240, 255" in chip.styleSheet()
    assert "Источник: manual.pdf" in chip.tooltip_text
    assert "85%" in chip.tooltip_text

    # Симулируем клик мыши — для обычного документа также штатно показывается тултип без падений
    event = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(10.0, 10.0),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier
    )
    chip.mousePressEvent(event)


def test_knowledge_hud_widget_set_sources_repeated_updates(qapp):
    """Повторный вызов KnowledgeHUDWidget.set_sources() с FlowLayout не падает на takeAt(0)."""
    from ui.components.chat_message_widget import KnowledgeHUDWidget

    hud = KnowledgeHUDWidget()
    try:
        hud.set_sources([
            {"filename": "🧠 Долговременная память", "chunk_id": "#1", "snippet": "Факт 1", "score": 0.9, "is_memory": True}
        ])
        assert len(hud.chips) == 1
        assert hud.hud_layout.count() == 1

        # Повторное обновление с другими источниками должно корректно удалить старый чип
        hud.set_sources([
            {"filename": "doc_a.md", "chunk_id": "#2", "snippet": "Цитата А", "score": 0.8},
            {"filename": "doc_b.md", "chunk_id": "#3", "snippet": "Цитата Б", "score": 0.7},
        ])
        assert len(hud.chips) == 2
        assert hud.hud_layout.count() == 2

        # Очистка пустым списком скрывает HUD без ошибок
        hud.set_sources([])
        assert len(hud.chips) == 0
        assert hud.hud_layout.count() == 0
        assert hud.isVisible() is False
    finally:
        hud.deleteLater()


def test_degraded_no_tools_chip_rendering(qapp):
    from ui.components.chat_message_widget import KnowledgeHUDWidget

    hud = KnowledgeHUDWidget()
    try:
        hud.set_sources(
            [
                {
                    "kind": "tool_status",
                    "filename": "tool_status:degraded_no_tools",
                    "label": "Ответ без инструментов",
                    "chunk_id": "degraded_no_tools",
                    "snippet": "Сервер отклонил вызов инструментов; ответ получен без tools.",
                    "score": 0.0,
                }
            ]
        )

        assert len(hud.chips) == 1
        chip = hud.chips[0]
        assert chip.kind == "tool_status"
        assert "Ответ без инструментов" in chip.tooltip_text
        assert "без tools" in chip.tooltip_text
    finally:
        hud.deleteLater()


def test_build_tool_trace_sources_web_dedup_overflow_and_safety():
    import json
    from services.assistant_flow import _build_tool_trace_sources

    trace = [
        {"role": "assistant", "content": "", "tool_calls": []},
        {
            "role": "tool",
            "name": "web_search",
            "content": json.dumps(
                {
                    "status": "ok",
                    "results": [
                        {"title": "Invalid JS", "url": "javascript:alert(1)", "snippet": "bad"},
                        {"title": "Invalid File", "url": "file:///C:/secret.txt", "snippet": "bad"},
                        {"title": "Погода 1", "url": "https://www.gismeteo.ru/weather-moscow/", "snippet": "+1"},
                        {"title": "Погода дубль", "url": "https://gismeteo.ru/tomorrow/", "snippet": "+2"},
                        {"title": "Яндекс", "url": "https://yandex.ru/pogoda", "snippet": "пасмурно"},
                        {"title": "Метеоинфо", "url": "https://meteoinfo.ru/", "snippet": "ветер"},
                        {"title": "Четвёртый", "url": "https://example.org/4", "snippet": "4"},
                        {"title": "Пятый", "url": "https://example.net/5", "snippet": "5"},
                    ],
                },
                ensure_ascii=False,
            ),
        },
        {
            "role": "tool",
            "name": "web_search",
            "content": json.dumps({"status": "offline", "message": "Нет подключения"}),
        },
        {
            "role": "tool",
            "name": "web_search",
            "content": json.dumps({"status": "aborted", "message": "cancelled"}),
        },
    ]

    sources = _build_tool_trace_sources(trace)
    web_labels = [s["label"] for s in sources if s["kind"] == "web"]
    assert web_labels == ["gismeteo.ru", "yandex.ru", "meteoinfo.ru", "Ещё +2"]
    overflow = next(s for s in sources if s["label"] == "Ещё +2")
    assert "example.org" in overflow["snippet"]
    assert "example.net" in overflow["snippet"]
    assert overflow["url"] == ""

    status_chips = [s for s in sources if s["kind"] == "web_status"]
    assert len(status_chips) == 1
    assert status_chips[0]["label"] == "Интернет недоступен"


def test_build_tool_trace_sources_http_202_label_and_tooltip():
    import json
    from services.assistant_flow import _build_tool_trace_sources

    trace = [
        {
            "role": "tool",
            "name": "web_search",
            "content": json.dumps(
                {
                    "status": "error",
                    "error": "HTTP_202",
                    "message": "provider returned HTTP 202",
                }
            ),
        }
    ]

    sources = _build_tool_trace_sources(trace)
    assert len(sources) == 1
    assert sources[0]["kind"] == "web_status"
    assert sources[0]["label"] == "Поиск ограничен"
    assert "HTTP 202" in sources[0]["snippet"]
    assert "ограничил" in sources[0]["snippet"]


def test_build_tool_trace_sources_pc_reminder_and_invalid_inputs():
    import json
    from services.assistant_flow import _build_tool_trace_sources

    assert _build_tool_trace_sources(None) == []
    assert _build_tool_trace_sources([]) == []
    assert _build_tool_trace_sources(["bad-entry", {"role": "tool", "name": "web_search", "content": "{broken"}]) == []

    trace = [
        {
            "role": "tool",
            "name": "inspect_pc",
            "content": json.dumps({"status": "ok", "scope": "downloads", "files": ["a.txt", "b.txt"]}),
        },
        {
            "role": "tool",
            "name": "inspect_pc",
            "content": json.dumps({"status": "ok", "scope": "docs", "files": ["letter.docx"]}),
        },
        {
            "role": "tool",
            "name": "inspect_pc",
            "content": json.dumps({"status": "error", "error": "INVALID_PATH"}),
        },
        {"role": "tool", "name": "set_reminder", "content": "scheduled: Чай через 5 мин"},
        {"role": "tool", "name": "set_reminder", "content": "already_scheduled: Чай через 5 мин"},
        {"role": "tool", "name": "set_reminder", "content": "INVALID_ARGS: bad"},
    ]

    sources = _build_tool_trace_sources(trace)
    assert [(s["kind"], s["label"]) for s in sources] == [
        ("pc", "ПК: Загрузки"),
        ("pc", "ПК: Документы"),
        ("reminder", "Напоминание"),
        ("reminder", "Уже запланировано"),
    ]
    assert "Найдено элементов: 2" in sources[0]["snippet"]


def test_web_pc_reminder_chips_rendering_and_safe_click(qapp, monkeypatch):
    from ui.components.chat_message_widget import KnowledgeHUDWidget, KnowledgeSourceChip

    opened_urls = []
    monkeypatch.setattr(
        "ui.components.chat_message_widget.QDesktopServices.openUrl",
        lambda qurl: opened_urls.append(qurl.toString()) or True,
    )

    hud = KnowledgeHUDWidget()
    try:
        hud.set_sources(
            [
                {"filename": "🧠 Долговременная память", "chunk_id": "#5", "snippet": "Факт", "score": 1.0, "is_memory": True},
                {
                    "kind": "web",
                    "filename": "gismeteo.ru",
                    "label": "gismeteo.ru",
                    "url": "https://gismeteo.ru/weather-moscow/",
                    "title": "Погода в Москве",
                    "snippet": "+1°C, пасмурно",
                    "chunk_id": 1,
                },
                {
                    "kind": "web",
                    "filename": "bad.local",
                    "label": "bad.local",
                    "url": "javascript:alert(1)",
                    "snippet": "invalid url",
                    "chunk_id": 2,
                },
                {"kind": "pc", "filename": "pc:downloads", "label": "ПК: Загрузки", "snippet": "Найдено элементов: 3", "chunk_id": "downloads"},
                {"kind": "reminder", "filename": "reminder:scheduled", "label": "Напоминание", "snippet": "Чай через 5 мин", "chunk_id": 1},
            ]
        )
        assert len(hud.chips) == 5

        web_chip = hud.chips[1]
        assert isinstance(web_chip, KnowledgeSourceChip)
        assert web_chip.url == "https://gismeteo.ru/weather-moscow/"
        assert "Источник из интернета" in web_chip.tooltip_text
        assert "Погода в Москве" in web_chip.tooltip_text

        bad_url_chip = hud.chips[2]
        assert bad_url_chip.url == ""

        click_event = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(10.0, 10.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        web_chip.mousePressEvent(click_event)
        bad_url_chip.mousePressEvent(click_event)
        hud.chips[3].mousePressEvent(click_event)
        hud.chips[4].mousePressEvent(click_event)

        assert opened_urls == ["https://gismeteo.ru/weather-moscow/"]
    finally:
        hud.deleteLater()


def test_pc_source_chip_human_path_tooltip_and_safe_open(qapp, tmp_path, monkeypatch):
    from services.sandbox_manager import SandboxManager
    from ui.common.tooltip_utils import StatusToolTipFilter
    from ui.components.chat_message_widget import (
        KnowledgeHUDWidget,
        format_pc_human_path,
        open_pc_source_location,
    )

    assert format_pc_human_path("docs", "sub/Рабочий чат.txt") == r"Документы\sub\Рабочий чат.txt"
    assert format_pc_human_path("downloads", "") == "Загрузки"

    root = tmp_path / "docs_root"
    root.mkdir()
    target = root / "Рабочий чат.txt"
    target.write_text("hello", encoding="utf-8")
    monkeypatch.setattr(
        SandboxManager,
        "get_assistant_scope_root",
        classmethod(lambda cls, scope: root.resolve()),
    )

    hud = KnowledgeHUDWidget()
    try:
        hud.set_sources(
            [
                {
                    "kind": "pc",
                    "filename": "search:docs:Рабочий чат.txt",
                    "label": "Документы · Рабочий чат.txt",
                    "snippet": "Совпадений: 1, проверено файлов: 10",
                    "scope": "docs",
                    "path": "Рабочий чат.txt",
                    "chunk_id": "docs",
                }
            ]
        )
        chip = hud.chips[0]
        assert chip.scope == "docs"
        assert chip.pc_path == "Рабочий чат.txt"
        assert chip.tooltip_text.startswith(r"Документы\Рабочий чат.txt")
        assert any(isinstance(f, StatusToolTipFilter) for f in chip.children())
    finally:
        hud.deleteLater()

    # Traversal rejected
    ok, err = open_pc_source_location("docs", "../outside.txt")
    assert ok is False
    assert err

    # Missing file handled gracefully
    ok, err = open_pc_source_location("docs", "missing.txt")
    assert ok is False
    assert "не найден" in err.lower()

    # Existing file triggers properly quoted explorer /select (never quoting '/select,' itself)
    spawned = []
    monkeypatch.setattr("ui.components.chat_message_widget.os.name", "nt")
    monkeypatch.setattr(
        "ui.components.chat_message_widget._reveal_file_via_shell_api",
        lambda path: False,
    )
    monkeypatch.setattr(
        "ui.components.chat_message_widget.subprocess.Popen",
        lambda args: spawned.append(args),
    )
    ok, err = open_pc_source_location("docs", "Рабочий чат.txt")
    assert ok is True
    assert err == ""
    assert spawned == [f'explorer.exe /select,"{target.resolve()}"']

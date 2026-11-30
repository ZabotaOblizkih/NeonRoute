import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from ui.components.code_block_widget import (
    CodeBlockWidget,
    split_markdown_code_segments,
    format_code_language_label,
    highlight_code_to_html,
)
from ui.components.chat_bubble import ChatMessageWidget
from ui.components.assistant_chat_bubble import AssistantChatMessageWidget


def test_split_markdown_code_segments_basic_and_streaming():
    text = (
        "Привет! Вот скрипт:\n"
        "```python\n"
        "def hello():\n"
        "    return 42\n"
        "```\n"
        "А вот PowerShell:\n"
        "```powershell\n"
        "Get-Process | Select-Object -First 5\n"
        "```\n"
        "Готово."
    )
    segs = split_markdown_code_segments(text)
    assert segs == [
        ("text", "", "Привет! Вот скрипт:"),
        ("code", "python", "def hello():\n    return 42"),
        ("text", "", "А вот PowerShell:"),
        ("code", "powershell", "Get-Process | Select-Object -First 5"),
        ("text", "", "Готово."),
    ]

    # Незакрытый блок при стриминге
    streaming = "Запускай:\n```bash\npip install pytest"
    segs_stream = split_markdown_code_segments(streaming)
    assert segs_stream == [
        ("text", "", "Запускай:"),
        ("code", "bash", "pip install pytest"),
    ]


def test_format_language_and_highlight():
    assert format_code_language_label("py") == "Python"
    assert format_code_language_label("ps1") == "PowerShell"
    assert format_code_language_label("") == "Code"

    html_out = highlight_code_to_html('def test(x):\n    return "ok" # cmt')
    assert "def" in html_out
    assert "#C084FC" in html_out
    assert "#4ADE80" in html_out
    assert "#64748B" in html_out


def test_code_block_widget_copy_and_bubble_integration(qapp):
    app = qapp

    sample = (
        "Смотри код:\n"
        "```python\n"
        "print('hello')\n"
        "```\n"
        "И таблица:\n"
        "| A | B |\n"
        "|---|---|\n"
        "| 1 | 2 |"
    )
    bubble = AssistantChatMessageWidget(sender="Элария", text=sample, is_user=False)
    code_widgets = bubble.findChildren(CodeBlockWidget)
    assert len(code_widgets) == 1
    cw = code_widgets[0]
    assert cw.lang_label.text() == "Python"
    assert cw._code == "print('hello')"

    # Проверка копирования в буфер обмена
    cw._on_copy_clicked()
    assert app.clipboard().text() == "print('hello')"

    # Проверка инкрементального стриминга в бабле
    stream_bubble = ChatMessageWidget(sender="Элария", text="", is_user=False)
    stream_bubble.append_stream_chunk("Текст\n```powershell\n")
    stream_bubble.append_stream_chunk("Get-Date\n```")
    stream_code_widgets = stream_bubble.findChildren(CodeBlockWidget)
    assert len(stream_code_widgets) == 1
    assert stream_code_widgets[0].lang_label.text() == "PowerShell"
    assert stream_code_widgets[0]._code == "Get-Date"

    bubble.cleanup()
    stream_bubble.cleanup()


def test_inline_url_and_code_no_nested_anchors(qapp):
    bubble = ChatMessageWidget(
        sender="Элария",
        text="Адрес `https://4pda.to/...` и команда `curl`, а также https://example.com/.",
        is_user=False,
    )
    html_out = bubble.text_browser.toHtml()
    plain_out = bubble.text_browser.toPlainText()
    assert "file:///s://4pda.to/" not in html_out
    assert 'href="https://4pda.to/..."' not in html_out
    assert 'href="https://4pda.to/"' in html_out
    assert 'href="https://example.com/"' in html_out
    assert "style=" not in plain_out
    assert "https://4pda.to/..." in plain_out
    assert "https://example.com/." in plain_out
    assert "curl" in plain_out
    bubble.cleanup()

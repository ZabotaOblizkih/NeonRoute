"""
Roleplay Chat Message Bubble Component for NeonRoute.
Specialized bubble for Roleplay mode with status HUD, thought spoiler, and interactive choices.
"""

import html
import re
import logging
from pathlib import Path
from typing import Optional, List, Union, Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QPushButton

from ui.components.chat_bubble import ChatMessageWidget, SelectableTextBrowser
from ui.components.rpg_elements import (
    RPGBundle,
    RPGContentParser,
    RPGStatusWidget,
    RPGChoicesWidget
)

logger = logging.getLogger("NeonRoute.RPChatBubble")

FILE_PATH_RE = re.compile(
    r'\b([a-zA-Z]:[/\\\\][a-zA-Z0-9_./\\\\-]+|workspace[/\\\\][a-zA-Z0-9_./\\\\-]+)'
)


class RPChatMessageWidget(ChatMessageWidget):
    """
    Специализированный бабл сообщений для ролевого режима (Tavern/RP).
    Инкапсулирует парсинг тегов <thought>, <stats>, <choices>, <meters>
    и интерактивные ролевые виджеты.
    """
    def __init__(
        self,
        sender: str,
        text: str,
        is_user: bool = False,
        is_error: bool = False,
        image_path: Optional[Path] = None,
        file_paths: Optional[List[Path]] = None,
        audio_path: Optional[Path] = None,
        avatar_path: Optional[Path] = None,
        translated_text: Optional[str] = None,
        is_showing_translation: bool = False,
        font_size: int = 13,
        negative_prompt: Optional[str] = None,
        timestamp: Optional[str] = None,
        is_roleplay: bool = True,
        generation_params: Optional[dict] = None,
        visual_intent: Optional[dict] = None,
        message_id: Optional[str] = None,
        reply_to_id: Optional[str] = None,
        parent=None,
        **kwargs
    ):
        self.visual_intent: Optional[dict] = visual_intent
        self.art_source: Optional[str] = None
        self.btn_scene_art: Optional[QPushButton] = None
        self._pending_art_trigger = False
        self.rpg_status_widget: Optional[RPGStatusWidget] = None
        self.rpg_choices_widget: Optional[RPGChoicesWidget] = None

        kwargs.pop("is_roleplay", None)
        super().__init__(
            sender=sender,
            text=text,
            is_user=is_user,
            is_error=is_error,
            image_path=image_path,
            file_paths=file_paths,
            audio_path=audio_path,
            avatar_path=avatar_path,
            translated_text=translated_text,
            is_showing_translation=is_showing_translation,
            font_size=font_size,
            negative_prompt=negative_prompt,
            timestamp=timestamp,
            is_roleplay=True,
            generation_params=generation_params,
            message_id=message_id,
            reply_to_id=reply_to_id,
            parent=parent,
            **kwargs
        )
        if visual_intent is not None:
            self.visual_intent = visual_intent

        if self._thought_style is None:
            from services.thought_styles import resolve_thought_style
            card = kwargs.get("character_card")
            self.apply_thought_style(resolve_thought_style(card))

        self._setup_rp_widgets()

    def _markdown_to_html(self, text: str) -> str:
        if not text:
            return ""
        normalized_text = text.replace(chr(8232), '\n').replace(chr(8233), '\n').replace('\r\n', '\n')
        escaped = html.escape(normalized_text)
        escaped = RPGContentParser.format_inline_rpg_blocks(escaped)

        def code_block_sub(match):
            code = match.group(1)
            return f"<pre style='background-color:#080B11; border:1px solid #1E273A; border-radius:6px; padding:8px; color:#00F0FF; font-family:Consolas, monospace; white-space:pre-wrap; word-break:break-word;'>{code}</pre>"
        escaped = re.sub(r'```(?:[a-zA-Z0-9_-]+)?\n(.*?)```', code_block_sub, escaped, flags=re.DOTALL)

        from utils.markdown_table_parser import parse_markdown_tables_to_qt_html
        escaped = parse_markdown_tables_to_qt_html(escaped)

        def inline_code_sub(match):
            inner = match.group(1)
            if re.fullmatch(r'https?://[^\s<>\[\]\"\'\)]+', inner.strip()):
                return self._format_http_link(inner.strip())
            return f"<code style='background-color:#141D2F; color:#7DD3FC; font-size:0.92em; font-family:\"Cascadia Code\",\"JetBrains Mono\",Consolas,monospace;'>&#8239;{inner}&#8239;</code>"

        escaped = re.sub(r'`([^`]+)`', inline_code_sub, escaped)

        def path_link_sub(match):
            raw_path = match.group(1)
            raw_path = re.sub(r'(&(?:#x27|#39|quot|amp|lt|gt);|[,.;:!?\"\'])*$', '', raw_path)
            norm_path = raw_path.replace('\\', '/')
            return f'<a href="file:///{norm_path}" style="color:#60A5FA; text-decoration:none;" title="Открыть в проводнике">{raw_path}</a>'

        escaped = re.sub(
            r'<a\b[^>]*>.*?</a>|(?<![a-zA-Z0-9_])((?:[a-zA-Z]:[\\/]|(?:workspace[\\/]))[^\s<>\[\]\"\'\)\(&;]+)',
            lambda m: m.group(0) if m.group(1) is None else path_link_sub(m),
            escaped,
        )
        escaped = re.sub(
            r'<a\b[^>]*>.*?</a>|(https?://[^\s<>\[\]\"\'\)]+)',
            lambda m: m.group(0) if m.group(1) is None else self._format_http_link(m.group(1)),
            escaped,
        )

        escaped = re.sub(r'\*\*(.*?)\*\*', r"<strong>\1</strong>", escaped)
        escaped = re.sub(r'\*([^*]+)\*', r"<em style='color:#A78BFA;'>*\1*</em>", escaped)

        escaped = re.sub(r'^### (.*)$', r"<h3 style='color:#93C5FD; font-size:1.03em; font-weight:600; margin-top:4px; margin-bottom:2px;'>\1</h3>", escaped, flags=re.MULTILINE)
        escaped = re.sub(r'^## (.*)$', r"<h2 style='color:#F1F5F9; font-size:1.1em; font-weight:600; margin-top:6px; margin-bottom:2px;'>\1</h2>", escaped, flags=re.MULTILINE)
        escaped = re.sub(r'^# (.*)$', r"<h1 style='color:#F8FAFC; font-size:1.2em; font-weight:700; margin-top:6px; margin-bottom:3px;'>\1</h1>", escaped, flags=re.MULTILINE)

        escaped = re.sub(r'</h([123])>\n+', r'</h\1>', escaped)
        escaped = escaped.replace('\n', '<br>')
        return f"""<div style="font-family: 'Inter', 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif; line-height: 1.2; letter-spacing: -0.01em; overflow-wrap: break-word; word-break: break-word; margin: 0; padding: 0;">{escaped}</div>"""

    def _setup_rp_widgets(self):
        """Парсит и монтирует начальные RPG-виджеты при инициализации бабла."""
        if not self.bubble_container:
            return
        initial_text = self.translated_text if (self.is_showing_translation and self.translated_text) else self.raw_text
        if not initial_text:
            return

        bundle = RPGContentParser.parse(initial_text)
        bubble_layout = self.bubble_container.layout()
        if not bubble_layout:
            return

        # Обновляем основной текст чистым текстом без тегов
        if bundle.clean_text != initial_text:
            self._render_segmented_content(bundle.clean_text)
            self._adjust_text_height()

        # 2. RPG Status HUD & Meters
        if (bundle.stats or bundle.meters) and not self.rpg_status_widget:
            self.rpg_status_widget = RPGStatusWidget(bundle.stats or {}, bundle.meters or {}, self.bubble_container)
            target_idx = bubble_layout.count() - 1 if not self.rpg_choices_widget else bubble_layout.indexOf(self.rpg_choices_widget)
            bubble_layout.insertWidget(max(1, target_idx), self.rpg_status_widget)

        # 3. Interactive Choices Buttons
        if bundle.choices and not self.rpg_choices_widget:
            self.rpg_choices_widget = RPGChoicesWidget(bundle.choices, self.bubble_container)
            self.rpg_choices_widget.choice_selected.connect(self.choice_selected.emit)
            bubble_layout.insertWidget(bubble_layout.count() - 1, self.rpg_choices_widget)

    def _update_rendered_text(self):
        current = self.translated_text if (self.is_showing_translation and self.translated_text) else self.original_text
        self.raw_text = current
        bundle = RPGContentParser.parse(current)

        if getattr(self, "bubble_container", None):
            self._render_segmented_content(bundle.clean_text)
            self._update_bubble_geometry()
            self._adjust_text_height()

        layout = self.bubble_container.layout() if self.bubble_container else None

        # Manage Status & Meters
        if bundle.stats or bundle.meters:
            if not self.rpg_status_widget:
                self.rpg_status_widget = RPGStatusWidget(bundle.stats or {}, bundle.meters or {}, self.bubble_container)
                if layout:
                    target_idx = layout.count() - 1 if not self.rpg_choices_widget else layout.indexOf(self.rpg_choices_widget)
                    layout.insertWidget(max(1, target_idx), self.rpg_status_widget)
            else:
                self.rpg_status_widget.update_data(bundle.stats or {}, bundle.meters or {})
        elif self.rpg_status_widget:
            self.rpg_status_widget.deleteLater()
            self.rpg_status_widget = None

        # Manage Choices
        if bundle.choices:
            if not self.rpg_choices_widget:
                self.rpg_choices_widget = RPGChoicesWidget(bundle.choices, self.bubble_container)
                self.rpg_choices_widget.choice_selected.connect(self.choice_selected.emit)
                if layout:
                    layout.insertWidget(layout.count() - 1, self.rpg_choices_widget)
        elif self.rpg_choices_widget:
            self.rpg_choices_widget.deleteLater()
            self.rpg_choices_widget = None

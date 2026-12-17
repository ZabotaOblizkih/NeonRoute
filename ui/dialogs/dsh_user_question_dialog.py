"""Диалог ответа на структурированный user-question запрос DSH."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentTitleBar, PrimaryPushButton, PushButton

from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog


class DshUserQuestionDialog(IsolatedFramelessDialog):
    """Показывает вопросы DSH и возвращает ответы в protocol-формате."""

    def __init__(self, questions: List[Dict[str, Any]], parent: Optional[QWidget] = None):
        super().__init__(parent=parent)
        self._questions = [q for q in (questions or []) if isinstance(q, dict)]
        self._rows: List[Dict[str, Any]] = []
        self.result_payload: Dict[str, Any] = {"cancelled": True}

        self.setObjectName("DshUserQuestionDialog")
        self.setWindowTitle("Уточнение DSH — NeonRoute")
        self.setMinimumWidth(520)
        self.setMaximumWidth(720)

        title_bar = FluentTitleBar(self)
        title_bar.minBtn.hide()
        title_bar.maxBtn.hide()
        title_bar.setDoubleClickEnabled(False)
        self.setTitleBar(title_bar)
        self.titleBar.raise_()

        self.setStyleSheet("""
            QDialog#DshUserQuestionDialog {
                background-color: #111827;
                border: 1px solid rgba(148, 163, 184, 0.25);
                border-radius: 12px;
            }
            QLabel#dshQuestionTitle {
                color: #F8FAFC;
                font-size: 16px;
                font-weight: 700;
            }
            QLabel#dshQuestionHeader {
                color: #38BDF8;
                font-size: 12px;
                font-weight: 700;
            }
            QLabel#dshQuestionText {
                color: #E2E8F0;
                font-size: 13px;
            }
            QLabel#dshQuestionDetail {
                color: #94A3B8;
                font-size: 12px;
            }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 52, 24, 22)
        root.setSpacing(12)

        title = QLabel("DSH запрашивает уточнение", self)
        title.setObjectName("dshQuestionTitle")
        root.addWidget(title)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget(scroll)
        content.setStyleSheet("background: transparent;")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 6, 0)
        content_layout.setSpacing(14)

        for index, question in enumerate(self._questions):
            content_layout.addWidget(self._build_question_block(question, index))

        content_layout.addStretch(1)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addStretch(1)

        self.submit_button = PrimaryPushButton("Ответить", self)
        self.submit_button.setMinimumWidth(110)
        self.submit_button.setDefault(True)
        self.submit_button.clicked.connect(self.accept)
        buttons.addWidget(self.submit_button)

        self.cancel_button = PushButton("Отмена", self)
        self.cancel_button.setMinimumWidth(110)
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_button)
        root.addLayout(buttons)

        self.adjustSize()

    def _build_question_block(self, question: Dict[str, Any], index: int) -> QWidget:
        block = QWidget(self)
        layout = QVBoxLayout(block)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        header = str(question.get("header") or "").strip()
        if header:
            header_lbl = QLabel(header, block)
            header_lbl.setObjectName("dshQuestionHeader")
            header_lbl.setTextFormat(Qt.TextFormat.PlainText)
            header_lbl.setWordWrap(True)
            layout.addWidget(header_lbl)

        question_text = str(question.get("question") or "").strip()
        question_lbl = QLabel(question_text, block)
        question_lbl.setObjectName("dshQuestionText")
        question_lbl.setTextFormat(Qt.TextFormat.PlainText)
        question_lbl.setWordWrap(True)
        question_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(question_lbl)

        detail = str(question.get("detail") or "").strip()
        if detail:
            detail_lbl = QLabel(detail, block)
            detail_lbl.setObjectName("dshQuestionDetail")
            detail_lbl.setTextFormat(Qt.TextFormat.PlainText)
            detail_lbl.setWordWrap(True)
            detail_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(detail_lbl)

        options = question.get("options") if isinstance(question.get("options"), list) else []
        multi = bool(question.get("multiSelect"))
        option_rows = []
        button_group = QButtonGroup(block) if not multi else None
        if button_group is not None:
            button_group.setExclusive(True)

        for option in options:
            if not isinstance(option, dict):
                continue
            label = str(option.get("label") or "").strip()
            if not label:
                continue
            description = str(option.get("description") or "").strip()
            text = f"{label}\n{description}" if description else label
            widget = QCheckBox(text, block) if multi else QRadioButton(text, block)
            widget.setStyleSheet("color: #CBD5E1; font-size: 12px;")
            if button_group is not None:
                button_group.addButton(widget)
            layout.addWidget(widget)
            option_rows.append({"label": label, "widget": widget})

        custom = QLineEdit(block)
        custom.setPlaceholderText("Свой ответ (необязательно)")
        custom.setStyleSheet("""
            QLineEdit {
                background-color: rgba(30, 41, 59, 0.85);
                color: #E2E8F0;
                border: 1px solid rgba(148, 163, 184, 0.35);
                border-radius: 6px;
                padding: 6px 8px;
            }
        """)
        layout.addWidget(custom)

        self._rows.append({
            "id": str(question.get("id") or f"question_{index}"),
            "multi": multi,
            "options": option_rows,
            "custom": custom,
        })
        return block

    def _collect_answers(self) -> Dict[str, Any]:
        answers = []
        for row in self._rows:
            selected = [
                option["label"]
                for option in row["options"]
                if option["widget"].isChecked()
            ]
            custom_text = row["custom"].text().strip()
            answer: Dict[str, Any] = {
                "id": row["id"],
                "selected": selected,
            }
            if custom_text:
                if not row["multi"]:
                    answer["selected"] = []
                answer["custom"] = custom_text
            answers.append(answer)
        return {"answers": answers}

    def accept(self):
        self.result_payload = self._collect_answers()
        super().accept()


__all__ = ["DshUserQuestionDialog"]

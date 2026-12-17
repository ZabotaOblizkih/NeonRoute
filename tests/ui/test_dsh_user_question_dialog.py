from ui.dialogs.dsh_user_question_dialog import DshUserQuestionDialog


def test_single_select_custom_answer_replaces_option(qapp, qtbot):
    dialog = DshUserQuestionDialog([
        {
            "id": "q1",
            "header": "Выбор",
            "question": "Какой вариант?",
            "options": [{"label": "A"}, {"label": "B"}],
        }
    ])
    qtbot.addWidget(dialog)
    try:
        row = dialog._rows[0]
        row["options"][0]["widget"].setChecked(True)
        row["custom"].setText("Свой ответ")
        assert dialog._collect_answers() == {
            "answers": [{"id": "q1", "selected": [], "custom": "Свой ответ"}]
        }
    finally:
        dialog.close()


def test_multi_select_keeps_options_and_custom_answer(qapp, qtbot):
    dialog = DshUserQuestionDialog([
        {
            "id": "q2",
            "question": "Выберите несколько",
            "multiSelect": True,
            "options": [{"label": "A"}, {"label": "B"}],
        }
    ])
    qtbot.addWidget(dialog)
    try:
        row = dialog._rows[0]
        row["options"][0]["widget"].setChecked(True)
        row["options"][1]["widget"].setChecked(True)
        row["custom"].setText("Дополнительно")
        assert dialog._collect_answers() == {
            "answers": [{
                "id": "q2",
                "selected": ["A", "B"],
                "custom": "Дополнительно",
            }]
        }
    finally:
        dialog.close()


def test_reject_keeps_cancelled_result(qapp, qtbot):
    dialog = DshUserQuestionDialog([
        {"id": "q3", "question": "Продолжить?"},
    ])
    qtbot.addWidget(dialog)
    try:
        dialog.reject()
        assert dialog.result_payload == {"cancelled": True}
    finally:
        dialog.close()

import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, r"C:\NeonRoute")

from PyQt6.QtWidgets import QApplication
from ui.controllers.dsh_engineer_controller import DshEngineerControllerMixin
from ui.widgets.engineer_task_card import EngineerTaskCardWidget

app = QApplication.instance() or QApplication(["-platform", "offscreen"])


class StandWindow(DshEngineerControllerMixin):
    def __init__(self):
        self.current_session = {"id": "sess-stand"}
        self.lm_client = object()
        self.synced = []
        self._init_dsh_engineer_controller()
        self._dsh_session_id = "sess-stand"
        self._dsh_bubble = EngineerTaskCardWidget(sender="Элария", text="", is_active=True)

    def statusBar(self):
        return None

    def _sync_turn(self, **kwargs):
        self.synced.append(kwargs)

    def _force_reset_busy_state(self, task_id=None):
        self.is_busy = False

    def _get_current_avatar_path(self):
        return None

    def _scroll_to_bottom(self):
        return None

    def _execute_workspace_script(self, path):
        return None

    def _append_message(self, *args, **kwargs):
        self._dsh_bubble = EngineerTaskCardWidget(sender="Элария", text="", is_active=True)
        return self._dsh_bubble


def run_check():
    win = StandWindow()
    b = win._dsh_bubble

    # Воспроизводим реальный многошаговый сценарий (как с mario_game.py):
    # Шаг 1: reasoning + промежуточный текст перед read
    win._on_dsh_event("sess-stand", {"type": "turn/start", "data": {"turn": 1}})
    win._on_dsh_event("sess-stand", {"type": "assistant/live-chunk", "data": {"step": 1, "chunk": {"type": "reasoning-delta", "index": 0, "text": "Проверю структуру Player.update()."}}})
    win._on_dsh_event("sess-stand", {"type": "assistant/live-chunk", "data": {"step": 1, "chunk": {"type": "text-delta", "index": 1, "text": "Давайте посмотрим на код файла mario_game.py."}}})
    win._on_dsh_event("sess-stand", {"type": "tool/call", "data": {"callId": "c1", "name": "read", "arguments": '{"file_path": "mario_game.py"}'}})
    win._on_dsh_event("sess-stand", {"type": "assistant/message", "data": {"message": {"role": "assistant", "content": [{"type": "text", "text": "Давайте посмотрим на код файла mario_game.py."}, {"type": "tool-call", "id": "c1", "name": "read"}]}}})
    win._on_dsh_event("sess-stand", {"type": "tool/result", "data": {"message": {"role": "tool", "toolCallId": "c1", "content": [{"type": "text", "text": "ok"}], "isError": False}}})

    # Шаг 2: рассуждение в text-delta перед edit
    win._on_dsh_event("sess-stand", {"type": "assistant/live-chunk", "data": {"step": 2, "chunk": {"type": "text-delta", "index": 0, "text": "Ах! Вы видите all_sprites.update() без аргументов в строке 185!"}}})
    win._on_dsh_event("sess-stand", {"type": "tool/call", "data": {"callId": "c2", "name": "edit", "arguments": '{"file_path": "mario_game.py"}'}})
    win._on_dsh_event("sess-stand", {"type": "tool/result", "data": {"message": {"role": "tool", "toolCallId": "c2", "content": [{"type": "text", "text": "edited"}], "isError": False}}})

    # Шаг 3: финальный ответ после всех инструментов
    win._on_dsh_event("sess-stand", {"type": "assistant/live-chunk", "data": {"step": 3, "chunk": {"type": "text-delta", "index": 0, "text": "Вот исправление:\nТеперь попробуйте запустить игру снова."}}})
    win._on_dsh_event("sess-stand", {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}})

    summary = b.get_text()
    thought_saved = (win.synced[-1].get("thought") or {}).get("content", "")
    worker_spoiler = b._thought_spoilers.get("worker")
    in_steps_body = (worker_spoiler is not None) and (b.steps_body_layout.indexOf(worker_spoiler) >= 0)
    in_thoughts_layout = (
        worker_spoiler is not None
        and b.thoughts_layout.indexOf(worker_spoiler) >= 0
    )

    print("summary =", repr(summary))
    print("thought_saved =", repr(thought_saved))
    print("worker_spoiler_in_steps_body =", in_steps_body)
    print("worker_spoiler_in_thoughts_layout =", in_thoughts_layout)

    # Проверяем сворачивание вместе с шагами:
    b.toggle_steps_spoiler()  # -> _steps_collapsed = True
    print("after collapse steps_body_widget.isHidden() =", b.steps_body_widget.isHidden())
    if worker_spoiler is not None:
        print("after collapse worker_spoiler.isVisibleTo(b) =", worker_spoiler.isVisibleTo(b))

    errors = []
    if "Давайте посмотрим" in summary or "Ах! Вы видите" in summary:
        errors.append("FAIL: промежуточный ход модели попал в итоговый ответ (summary)")
    if "Вот исправление:" not in summary:
        errors.append("FAIL: финальный ответ отсутствует в summary")
    if "Давайте посмотрим" not in thought_saved or "Ах! Вы видите" not in thought_saved:
        errors.append("FAIL: промежуточный ход модели не попал в thought")
    if in_steps_body:
        errors.append("FAIL: ThoughtSpoilerWidget всё ещё внутри steps_body_layout")
    if not in_thoughts_layout:
        errors.append("FAIL: ThoughtSpoilerWidget не находится в независимом thoughts_layout")
    if worker_spoiler is not None and not worker_spoiler.isVisibleTo(b):
        errors.append("FAIL: ThoughtSpoilerWidget скрылся вместе со сворачиванием шагов")
    if b.thoughts_container.isHidden():
        errors.append("FAIL: Контейнер мыслей скрыт после сворачивания шагов")

    if errors:
        print("\n".join(errors))
        sys.exit(1)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    run_check()

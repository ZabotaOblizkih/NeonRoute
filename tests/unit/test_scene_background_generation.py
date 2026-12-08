from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from services.art_director.director import ArtDirector
from ui.controllers.roleplay_controller import RoleplayControllerMixin


def test_build_scene_background_plan_follows_sd15_and_sdxl_buckets():
    ad = ArtDirector()

    sd15_plan = ad.build_scene_background_plan(
        location_prompt="cyberpunk alley at night, neon signs",
        preferred_style="realistic",
        use_visual_intent=False,
    )
    assert sd15_plan.width == 768
    assert sd15_plan.height == 512
    assert sd15_plan.enable_adetailer is False
    assert sd15_plan.enable_hand_adetailer is False
    assert "human" in sd15_plan.negative_prompt.lower()

    sdxl_plan = ad.build_scene_background_plan(
        location_prompt="cyberpunk alley at night, neon signs",
        preferred_style="juggernautXL_v9.safetensors",
        available_models=[{"title": "juggernautXL_v9.safetensors", "model_name": "juggernautXL_v9"}],
        use_visual_intent=False,
    )
    assert sdxl_plan.width == 1216
    assert sdxl_plan.height == 832
    assert sdxl_plan.enable_hr is False
    assert sdxl_plan.enable_adetailer is False
    assert sdxl_plan.enable_hand_adetailer is False


def test_build_scene_background_plan_skips_companion_dna_in_roleplay_session(tmp_path, monkeypatch):
    from services.rp_cast_manager import RPCastManager

    monkeypatch.setattr("services.session_manager.SessionManager.get_session_dir", lambda sid: tmp_path / sid)
    sess_dir = tmp_path / "sess_bg"
    sess_dir.mkdir(parents=True, exist_ok=True)
    RPCastManager.save_cast(
        "sess_bg",
        {
            "focus_companion": "Лира",
            "companion_state": {"visual_dna": "1girl, silver hair, red eyes, leather armor", "current_outfit": "crimson cloak"},
            "environment": {"location_dna": "ancient stone library, glowing runes"},
        },
    )

    ad = ArtDirector()
    plan = ad.build_scene_background_plan(
        location_prompt="ancient stone library, glowing runes",
        preferred_style="realistic",
        session_id="sess_bg",
        use_visual_intent=False,
    )
    pos_low = plan.positive_prompt.lower()
    assert "silver hair" not in pos_low
    assert "crimson cloak" not in pos_low
    assert "1girl" not in pos_low


def test_generate_background_pipeline_uses_llm_english_prompt_and_no_qtimer_crash(tmp_path, monkeypatch):
    out_img = tmp_path / "bg.png"
    out_img.write_bytes(b"fake_png")

    monkeypatch.setattr("ui.controllers.roleplay_controller.SessionManager.get_session_images_dir", lambda sid: tmp_path)
    monkeypatch.setattr("services.rp_cast_manager.RPCastManager.load_cast", lambda sid: {
        "current_location": "Таверна у старого порта",
        "environment": {"location_dna": ""},
    })

    mock_arbiter = MagicMock()
    monkeypatch.setattr("services.vram_arbiter.VRAMArbiter.get_instance", lambda: mock_arbiter)

    class _DummyCtrl(RoleplayControllerMixin):
        def __init__(self):
            self.pill_forge = SimpleNamespace(is_online=True)
            self.selected_forge_checkpoint = "✨ Арт-директор (Авто)"
            self.current_session = {"id": "s1"}
            self.active_character = SimpleNamespace(
                name="Алиса",
                scenario="Старая таверна у моря, камин, деревянные столы, девушка сидит у окна.",
                description="",
            )
            self.lm_client = MagicMock()
            self.lm_client.chat_completion.return_value = "cozy wooden tavern interior, roaring fireplace, sea view window, warm candlelight"
            self.forge_client = MagicMock()
            self.forge_client.get_models.return_value = []
            self.forge_client.text_to_image.return_value = str(out_img)
            self.art_director = ArtDirector()
            self._active_tasks = {}
            self.task_queue = MagicMock()
            self._cancel_lms_reload = MagicMock()
            self._reload_active_lms_model_async = MagicMock()
            self._append_message = MagicMock()

        def statusBar(self):
            return MagicMock()

    ctrl = _DummyCtrl()
    ctrl._on_generate_background_clicked()

    assert ctrl.task_queue.enqueue.called
    task = ctrl.task_queue.enqueue.call_args[0][0]
    assert task.task_type == "scene_background"

    res = task.func(**task.kwargs)
    assert res["image_path"] == str(out_img)
    assert res["is_scene_background"] is True

    # Verify LLM was called with Invariant #5 flags and English environment prompt reached Forge
    llm_call = ctrl.lm_client.chat_completion.call_args
    assert llm_call.kwargs["enable_thinking"] is False
    assert llm_call.kwargs["id_slot"] is None
    forge_kwargs = ctrl.forge_client.text_to_image.call_args.kwargs
    assert "tavern interior" in forge_kwargs["prompt"].lower()
    assert mock_arbiter.release_llm_for_diffusion.called
    ctrl._reload_active_lms_model_async.assert_called_once_with(delay=1.2)
    assert task.metadata["session_id"] == "s1"


def test_chat_scroll_area_paints_chat_viewport_background(qapp):
    from PyQt6.QtGui import QColor, QPixmap
    from PyQt6.QtWidgets import QWidget
    from ui.components.chat_stream_widget import ChatStreamWidget

    host = QWidget()
    host.resize(400, 300)
    win_stub = SimpleNamespace(
        app_config={},
        _open_background_settings_dialog=lambda: None,
        _on_background_reset=lambda: None,
    )
    cs = ChatStreamWidget(win_stub, parent=host)
    cs.resize(400, 300)
    try:
        host.show()
        px = QPixmap(200, 150)
        px.fill(QColor(220, 20, 20))
        cs.chat_viewport.set_background(px, alpha=40)
        qapp.processEvents()

        img = cs.grab().toImage()
        c = img.pixelColor(20, 20)
        assert c.alpha() == 255
        assert c.red() > 100

        # Resize (e.g. entering fullscreen chat mode): background must rescale to new dimensions
        host.resize(800, 600)
        cs.resize(800, 600)
        qapp.processEvents()
        img_resized = cs.grab().toImage()
        c_edge = img_resized.pixelColor(760, 560)
        assert c_edge.alpha() == 255
        assert c_edge.red() > 100

        cs.chat_viewport.set_background(None)
        qapp.processEvents()
        img_cleared = cs.grab().toImage()
        assert img_cleared.pixelColor(20, 20).alpha() == 0
    finally:
        host.close()
        host.deleteLater()


def test_scene_background_completion_no_bubble_and_session_isolation(tmp_path, monkeypatch):
    from services.task_queue import InferenceTask
    from ui.controllers.chat_flow_controller import ChatFlowControllerMixin

    bg_img = tmp_path / "scene_bg.png"
    bg_img.write_bytes(b"png")

    saved_inactive = {}
    monkeypatch.setattr("ui.controllers.chat_flow_controller.SessionManager.load_session", lambda sid: {"id": sid, "messages": []})
    monkeypatch.setattr("ui.controllers.chat_flow_controller.SessionManager.save_session", lambda s: saved_inactive.update(s))

    class _DummyFlow(ChatFlowControllerMixin):
        def __init__(self, current_sid: str):
            self.current_session = {"id": current_sid, "background_image": None}
            self._active_tasks = {}
            self._append_message = MagicMock()
            self._save_current_session = MagicMock()
            self._apply_chat_background = MagicMock()
            self._status_bar = MagicMock()
            self.is_busy = False
            self.input_box = MagicMock()
            self.header_controller = MagicMock()

        def statusBar(self):
            return self._status_bar

        def _update_header_for_current_state(self):
            pass

        def _remove_typing_loader(self):
            pass

        def _flush_stream_buffer(self, force=False):
            pass

        def _force_reset_busy_state(self, task_id=None):
            pass

    # 1. Same session active: applies background without appending a chat bubble
    flow_same = _DummyFlow("sess_A")
    t1 = InferenceTask(name="bg", task_type="scene_background", func=lambda: None, metadata={"is_scene_background": True, "session_id": "sess_A"})
    flow_same._active_tasks[t1.id] = t1
    flow_same._on_task_finished(t1.id, {"image_path": str(bg_img), "is_scene_background": True})
    flow_same._append_message.assert_not_called()
    assert flow_same.current_session["background_image"] == str(bg_img.resolve())
    flow_same._save_current_session.assert_called_once()
    flow_same._apply_chat_background.assert_called_once()

    # 2. User switched to sess_B during generation: updates sess_A on disk, does NOT touch sess_B viewport
    flow_switched = _DummyFlow("sess_B")
    t2 = InferenceTask(name="bg", task_type="scene_background", func=lambda: None, metadata={"is_scene_background": True, "session_id": "sess_A"})
    flow_switched._active_tasks[t2.id] = t2
    flow_switched._on_task_finished(t2.id, {"image_path": str(bg_img), "is_scene_background": True})
    flow_switched._append_message.assert_not_called()
    flow_switched._apply_chat_background.assert_not_called()
    assert flow_switched.current_session["background_image"] is None
    assert saved_inactive["id"] == "sess_A"
    assert saved_inactive["background_image"] == str(bg_img.resolve())


def test_apply_chat_background_uses_full_window_session_pixmap_without_mutating_global(qapp, tmp_path):
    from PyQt6.QtGui import QColor, QPixmap
    from PyQt6.QtWidgets import QWidget
    from ui.controllers.window_state_controller import WindowStateMixin

    bg_file = tmp_path / "full_scene.png"
    src_pix = QPixmap(200, 150)
    src_pix.fill(QColor(180, 40, 40))
    assert src_pix.save(str(bg_file), "PNG")

    global_pix = QPixmap(200, 150)
    global_pix.fill(QColor(20, 40, 180))

    class _DummyWin(QWidget, RoleplayControllerMixin, WindowStateMixin):
        def __init__(self):
            super().__init__()
            self.resize(800, 600)
            self.background_pixmap = global_pix
            self.background_dim_opacity = 40
            self.current_session = {"id": "rp_1", "background_image": str(bg_file)}
            self.chat_viewport = MagicMock()
            self.scroll_area = MagicMock()

    win = _DummyWin()
    try:
        win._apply_chat_background()
        assert win._session_bg_pixmap is not None
        assert not win._session_bg_pixmap.isNull()
        assert win.background_pixmap is global_pix
        assert win._bg_render_cache is not None
        c_scene = win._bg_render_cache.toImage().pixelColor(10, 10)
        assert c_scene.red() > c_scene.blue()

        # Switching to another session without background_image restores global wallpaper
        win.current_session = {"id": "rp_2", "background_image": None}
        win._apply_chat_background()
        assert win._session_bg_pixmap is None
        c_global = win._bg_render_cache.toImage().pixelColor(10, 10)
        assert c_global.blue() > c_global.red()
    finally:
        win.close()
        win.deleteLater()

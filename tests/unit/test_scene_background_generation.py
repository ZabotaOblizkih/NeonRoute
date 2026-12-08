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

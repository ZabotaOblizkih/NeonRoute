"""
Unit tests for native img2img pipeline and targeted hand polishing (fix_hands via ADetailer):
1. VisualIntent & GenerationPlan.to_forge_kwargs() for edit_image / fix_hands.
2. ForgeClient.image_to_image() HTTP payload, resize_mode=0, no hr_* fields, preserved denoising_strength,
   and Host RAM Starvation Guard keeping hand_slot when face_slot ad_model=='None'.
3. Fallback to txt2img when init_image_path is missing on disk.
4. Bit-exact static messages[0]['content'] when [LastArt: available=true] is injected into <TurnContext>.
5. ArtDirector.plan_from_visual_intent() dimension inheritance, Hires disable, and denoise calibration.
"""

import base64
import io
import json
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from services.art_director.contracts import VisualIntent
from services.art_director.director import ArtDirector
from services.art_director.plan import GenerationPlan
from services.assistant_flow import (
    prepare_assistant_art_dispatch,
    resolve_art_continuation,
    run_forge_art_generation,
)
from services.assistant_prompt_builder import ART_DIRECTOR_ASSISTANT_JSON_SCHEMA
from services.context_window_builder import ContextWindowBuilder
from services.forge_client import ForgeClient


def _make_dummy_png(path: Path, width: int = 768, height: int = 1152) -> Path:
    img = Image.new("RGB", (width, height), color=(24, 48, 96))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    path.write_bytes(buf.getvalue())
    return path


def _dummy_png_b64(width: int = 768, height: int = 1152) -> str:
    import os
    raw_rgb = os.urandom(width * height * 3)
    img = Image.frombytes("RGB", (width, height), raw_rgb)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def test_visual_intent_and_plan_fix_hands_skip_face_keeps_hands():
    vi = VisualIntent.from_dict({
        "prompt": "1girl, cyberpunk jacket, neon street",
        "init_image_path": "C:/tmp/art.png",
        "edit_mode": "fix_hands",
        "denoising_strength": 0.02,
        "hands_prompt": "detailed fingers, natural hand pose",
    })
    assert vi.edit_mode == "fix_hands"
    assert vi.init_image_path == "C:/tmp/art.png"
    assert vi.denoising_strength == 0.02

    d = vi.to_dict()
    assert d["edit_mode"] == "fix_hands"
    assert d["init_image_path"] == "C:/tmp/art.png"

    plan = GenerationPlan(
        positive_prompt="1girl, cyberpunk jacket",
        negative_prompt="bad quality",
        enable_adetailer=True,
        enable_hand_adetailer=True,
        adetailer_hands_enabled=True,
        ad_prompt="[SKIP]",
        adetailer_hands_prompt=None,  # Must not inherit '[SKIP]' from face slot
        init_image_path="C:/tmp/art.png",
        edit_mode="fix_hands",
        denoising_strength=0.02,
    )
    kwargs = plan.to_forge_kwargs()
    assert kwargs["init_image_path"] == "C:/tmp/art.png"
    assert kwargs["edit_mode"] == "fix_hands"

    ad_args = kwargs["alwayson_scripts"]["ADetailer"]["args"]
    assert ad_args[0] is True
    assert ad_args[1] is False  # ad_skip_img2img must be False
    face_slot = ad_args[2]
    hand_slot = ad_args[3]
    assert face_slot["ad_model"] == "None"
    assert hand_slot["ad_model"] == "hand_yolov9c.pt"
    assert hand_slot["ad_prompt"] != "[SKIP]"
    assert "cyberpunk jacket" in hand_slot["ad_prompt"]


def test_forge_client_image_to_image_payload_and_ram_guard(tmp_path):
    src_img = _make_dummy_png(tmp_path / "src.png", width=768, height=1152)
    out_b64 = _dummy_png_b64(768, 1152)

    client = ForgeClient()
    client.is_server_ready = MagicMock(return_value=True)
    client.set_model = MagicMock(return_value=True)
    client.ensure_system_options = MagicMock()
    client.unload_checkpoint = MagicMock(return_value=True)
    client.free_vram = MagicMock(return_value=True)
    client._cached_scripts = {
        "txt2img": ["adetailer", "never oom integrated"],
        "img2img": ["adetailer", "never oom integrated"],
    }

    captured = {}

    def fake_post(url, json=None, timeout=120, **kwargs):
        captured["url"] = url
        captured["payload"] = json
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "images": [out_b64],
            "info": '{"seed": 12345}',
        }
        return resp

    plan = GenerationPlan(
        positive_prompt="1girl, neon",
        negative_prompt="",
        steps=20,
        width=768,
        height=1152,
        enable_hr=False,
        enable_adetailer=True,
        enable_hand_adetailer=True,
        adetailer_hands_enabled=True,
        ad_prompt="[SKIP]",
        adetailer_hands_prompt="detailed fingers",
        denoising_strength=0.02,
        init_image_path=str(src_img),
        edit_mode="fix_hands",
    )
    forge_kwargs = plan.to_forge_kwargs(output_dir=tmp_path)

    # Simulate Host RAM Starvation Guard (disable_secondary_adetailer=True)
    # and verify hand_slot is NOT stripped when face_slot ad_model == 'None'.
    starved_policy = {
        "mode": "STAGE_OFFLOAD",
        "always_offload": True,
        "inference_memory_mb": 1024,
        "host_ram_starved": True,
        "force_fp8_storage": False,
        "force_disable_hr": False,
        "disable_secondary_adetailer": True,
        "enable_vae_tiling": False,
    }

    with patch("requests.Session.post", side_effect=fake_post), \
         patch("services.art_director.vram_policy.resolve_forge_offload_policy", return_value=starved_policy):
        out_path = client.image_to_image(**forge_kwargs)

    assert out_path.is_file()
    assert captured["url"].endswith("/sdapi/v1/img2img")
    pl = captured["payload"]
    assert isinstance(pl["init_images"], list) and len(pl["init_images"]) == 1
    assert pl["resize_mode"] == 0
    assert pl["denoising_strength"] == 0.02  # Not overwritten to 0.50 by Latent hires check
    for hr_key in ("enable_hr", "hr_scale", "hr_upscaler", "hr_second_pass_steps", "hr_additional_modules"):
        assert hr_key not in pl

    ad_args = pl["alwayson_scripts"]["ADetailer"]["args"]
    assert len(ad_args) == 4  # hand_slot preserved because face_slot is None
    assert ad_args[2]["ad_model"] == "None"
    assert ad_args[3]["ad_model"] == "hand_yolov9c.pt"


def test_missing_init_image_falls_back_to_txt2img(tmp_path):
    missing_path = str(tmp_path / "deleted_art.png")
    session = {
        "id": "s1",
        "last_generation": {
            "seed": 555,
            "checkpoint": "real.safetensors",
            "image_path": missing_path,
            "width": 768,
            "height": 1152,
        },
    }

    cont = resolve_art_continuation(edit_mode="edit_image", user_query="поменяй цвет куртки", session=session)
    assert cont["edit_mode"] == "new"
    assert cont["init_image_path"] is None

    llm_json = json.dumps({
        "reply_ru": "Меняю цвет!",
        "edit_mode": "edit_image",
        "scene_prompt": "1girl, red jacket",
        "face_prompt": "blue eyes",
        "hands_prompt": "",
        "negative_prompt": "",
        "aspect_ratio": "portrait",
        "suggested_model": "realistic",
        "is_self_portrait": False,
    })
    v_intent, _, _, _ = prepare_assistant_art_dispatch(
        extracted_image_prompt=llm_json,
        user_query="поменяй куртку на красную",
        session=session,
    )
    assert v_intent.edit_mode == "new"
    assert v_intent.init_image_path is None

    # run_forge_art_generation must call text_to_image when file is missing
    mock_forge = MagicMock()
    out_file = _make_dummy_png(tmp_path / "txt_out.png", 512, 768)
    mock_forge.text_to_image.return_value = out_file
    mock_forge.last_generation_info = {"seed": 999}
    mock_forge.get_models.return_value = []

    with patch("services.vram_arbiter.VRAMArbiter") as mock_arb:
        mock_arb.get_instance.return_value.forge_client = None
        res = run_forge_art_generation(
            forge_client=mock_forge,
            visual_intent=v_intent,
            output_dir=tmp_path,
            unload_after=False,
        )

    assert mock_forge.text_to_image.called
    assert not mock_forge.image_to_image.called
    assert res["last_meta"]["image_path"] == str(out_file)
    assert res["last_meta"]["width"] == 512
    assert res["last_meta"]["height"] == 768


def test_static_prefix_preserved_with_last_art_in_turn_context(tmp_path):
    assert "edit_mode" in ART_DIRECTOR_ASSISTANT_JSON_SCHEMA["json_schema"]["schema"]["properties"]
    assert "edit_mode" in ART_DIRECTOR_ASSISTANT_JSON_SCHEMA["json_schema"]["schema"]["required"]

    src_img = _make_dummy_png(tmp_path / "last.png", 512, 768)
    history = [{"role": "user", "content": "Сделай куртку синей"}]

    msgs_without_art = ContextWindowBuilder.get_lm_studio_messages(
        history=history,
        mode="assistant",
        user_name="Виктор",
        active_assistant_skill="gallery",
        dt=datetime(2026, 12, 3, 10, 0, 0),
    )
    msgs_with_art = ContextWindowBuilder.get_lm_studio_messages(
        history=history,
        mode="assistant",
        user_name="Виктор",
        active_assistant_skill="gallery",
        last_generation={"image_path": str(src_img)},
        dt=datetime(2026, 12, 3, 10, 5, 0),
    )

    assert msgs_without_art[0]["content"] == msgs_with_art[0]["content"]
    assert "[LastArt: available=true]" not in msgs_with_art[0]["content"]
    assert "\n[LastArt: available=true]\n" in msgs_with_art[-1]["content"]
    assert "\n[LastArt: available=true]\n" not in msgs_without_art[-1]["content"]


def test_art_director_img2img_dimensions_hires_and_denoise(tmp_path):
    src_img = _make_dummy_png(tmp_path / "hires_src.png", width=768, height=1152)
    ad = ArtDirector()

    vi_hands = VisualIntent(
        prompt="1girl, cyber jacket",
        hands_prompt="",
        init_image_path=str(src_img),
        edit_mode="fix_hands",
    )
    plan_hands = ad.plan_from_visual_intent(vi_hands, preferred_style="realistic")
    assert plan_hands.width == 768
    assert plan_hands.height == 1152
    assert plan_hands.enable_hr is False
    assert plan_hands.denoising_strength == 0.02
    assert plan_hands.ad_prompt == "[SKIP]"
    assert plan_hands.adetailer_hands_enabled is True
    assert plan_hands.adetailer_hands_denoise == 0.42

    vi_edit = VisualIntent(
        prompt="1girl, blue jacket",
        init_image_path=str(src_img),
        edit_mode="edit_image",
    )
    plan_edit = ad.plan_from_visual_intent(vi_edit, preferred_style="realistic")
    assert plan_edit.width == 768
    assert plan_edit.height == 1152
    assert plan_edit.enable_hr is False
    assert plan_edit.denoising_strength == (0.48 if plan_edit.steps <= 12 else 0.35)


def test_cross_architecture_guard_falls_back_to_txt2img(tmp_path):
    src_img = _make_dummy_png(tmp_path / "sdxl_src.png", width=896, height=1152)
    ad = ArtDirector()

    vi = VisualIntent(
        prompt="1girl, red jacket, neon city",
        init_image_path=str(src_img),
        edit_mode="edit_image",
        source_checkpoint="ponyDiffusionV6XL.safetensors",
        aspect_ratio="portrait",
    )
    plan = ad.plan_from_visual_intent(vi, preferred_style="realisticVisionV60.safetensors")

    assert plan.init_image_path is None
    assert plan.edit_mode == "new"
    assert plan.width == 512
    assert plan.height == 768
    assert "realistic" in plan.target_checkpoint.lower()


def test_same_architecture_manual_switch_preserves_img2img(tmp_path):
    src_img = _make_dummy_png(tmp_path / "sdxl_src2.png", width=896, height=1152)
    ad = ArtDirector()

    vi = VisualIntent(
        prompt="1girl, silver dress, neon city",
        init_image_path=str(src_img),
        edit_mode="edit_image",
        source_checkpoint="ponyDiffusionV6XL.safetensors",
    )
    plan = ad.plan_from_visual_intent(vi, preferred_style="dreamshaperXL_lightningDPMSDE.safetensors")

    assert plan.init_image_path == str(src_img)
    assert plan.edit_mode == "edit_image"
    assert plan.width == 896
    assert plan.height == 1152
    assert "dreamshaperxl" in plan.target_checkpoint.lower() or "xl" in plan.target_checkpoint.lower()


def test_auto_checkpoint_inherits_source_checkpoint_on_edit_image(tmp_path):
    src_img = _make_dummy_png(tmp_path / "auto_src.png", width=896, height=1152)
    session = {
        "id": "s_auto",
        "last_generation": {
            "seed": 321,
            "checkpoint": "ponyDiffusionV6XL.safetensors",
            "image_path": str(src_img),
            "width": 896,
            "height": 1152,
        },
    }
    llm_json = json.dumps({
        "reply_ru": "Меняю цвет!",
        "edit_mode": "edit_image",
        "scene_prompt": "1girl, blue jacket",
        "face_prompt": "blue eyes",
        "hands_prompt": "",
        "negative_prompt": "",
        "aspect_ratio": "portrait",
        "suggested_model": "realistic",
        "is_self_portrait": False,
    })

    for auto_val in ("auto", "✨ Арт-директор (Авто)"):
        v_intent, effective_style, _, _ = prepare_assistant_art_dispatch(
            extracted_image_prompt=llm_json,
            user_query="поменяй куртку на синюю",
            selected_forge_checkpoint=auto_val,
            session=session,
        )
        assert v_intent.edit_mode == "edit_image"
        assert v_intent.init_image_path == str(src_img)
        assert v_intent.source_checkpoint == "ponyDiffusionV6XL.safetensors"
        assert effective_style == "ponyDiffusionV6XL.safetensors"
        assert v_intent.suggested_model == "ponyDiffusionV6XL.safetensors"

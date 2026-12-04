"""
Unit tests for lightweight Forge health checks (/sdapi/v1/options with 404 fallback),
early PNG emission before unload_checkpoint(), and idempotent UI mounting.
"""

import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import QApplication

from services.forge_client import ForgeClient
from ui.controllers.assistant_flow_controller import AssistantFlowControllerMixin
from ui.controllers.hardware_engine import HardwareEngineMixin


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def test_is_server_ready_and_check_health_use_options_with_404_fallback():
    client = ForgeClient(base_url="http://127.0.0.1:7860")

    opts_200 = MagicMock(status_code=200)
    with patch("socket.create_connection", return_value=MagicMock()), \
         patch("requests.get", return_value=opts_200) as mock_get:
        assert client.is_server_ready(timeout=0.5) is True
        ok, msg = client.check_health()
        assert ok is True and "Online" in msg
        assert all("/sdapi/v1/options" in c.args[0] for c in mock_get.call_args_list)

    # 404 on /sdapi/v1/options -> fallback to get_models() (cached after first hit)
    opts_404 = MagicMock(status_code=404)
    models_200 = MagicMock(status_code=200)
    models_200.json.return_value = [{"title": "dreamshaper_8.safetensors"}]

    def fake_get(url, timeout=1.5):
        if url.endswith("/sdapi/v1/options"):
            return opts_404
        return models_200

    with patch("socket.create_connection", return_value=MagicMock()), \
         patch("requests.get", side_effect=fake_get) as mock_get:
        assert client.is_server_ready(timeout=0.5) is True
        ok, _ = client.check_health()
        assert ok is True

    sd_models_calls = [c for c in mock_get.call_args_list if c.args[0].endswith("/sdapi/v1/sd-models")]
    assert len(sd_models_calls) == 1

    client.deleteLater()


def test_early_png_signal_emitted_after_file_closed_and_before_unload_checkpoint(tmp_path, qapp):
    client = ForgeClient(base_url="http://127.0.0.1:7860")
    events = []

    # Minimal 1x1 valid PNG bytes padded above 10KB threshold
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x02\x00\x00\x00\x02\x00\x08\x02\x00\x00\x00"
        + b"\x00" * 12000
    )
    b64_png = base64.b64encode(png_bytes).decode("ascii")

    txt2img_resp = MagicMock(status_code=200)
    txt2img_resp.json.return_value = {"images": [b64_png], "info": "{}"}

    fake_session = MagicMock()
    fake_session.post.return_value = txt2img_resp

    class Receiver(QObject):
        def on_saved(self, path_str: str):
            p = Path(path_str)
            assert p.is_file()
            assert p.stat().st_size == len(png_bytes)
            events.append(("signal_saved", path_str))

    recv = Receiver()
    client.image_saved.connect(recv.on_saved, Qt.ConnectionType.QueuedConnection)

    def fake_unload():
        events.append(("unload_checkpoint", None))
        return True

    def fake_cb(p: Path):
        assert p.is_file()
        events.append(("callback_saved", str(p)))

    with patch.object(client, "is_server_ready", return_value=True), \
         patch.object(client, "ensure_system_options", return_value=True), \
         patch.object(client, "has_script", return_value=False), \
         patch.object(client, "_wait_for_vram_clear"), \
         patch.object(client, "unload_checkpoint", side_effect=fake_unload), \
         patch("requests.Session", return_value=fake_session), \
         patch("services.art_director.vram_policy.resolve_forge_offload_policy", return_value={"mode": "FAST_KEEP_VRAM", "always_offload": False, "inference_memory_mb": 768}):
        out_path = client.text_to_image(
            prompt="1girl, portrait",
            width=512,
            height=512,
            enable_hr=False,
            output_dir=tmp_path,
            on_image_saved=fake_cb,
        )

    qapp.processEvents()
    assert out_path.is_file()
    assert events[0][0] == "callback_saved"
    assert events[1][0] == "unload_checkpoint"
    assert any(ev[0] == "signal_saved" and ev[1] == str(out_path) for ev in events)

    recv.deleteLater()
    client.deleteLater()
    qapp.processEvents()


def test_early_mount_and_task_finished_idempotency(tmp_path):
    img_file = tmp_path / "gen_test.png"
    img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)

    class DummyWidget:
        def __init__(self):
            self.set_image_calls = []
            self.busy_calls = []
            self.gen_params_calls = []
            self.hide_loader_calls = 0

        def objectName(self):
            return "dummy_bubble"

        def hide_art_loading_placeholder(self):
            self.hide_loader_calls += 1

        def set_image(self, path_str):
            self.set_image_calls.append(path_str)

        def set_scene_art_busy(self, busy, text=""):
            self.busy_calls.append(busy)

        def set_generation_params(self, params):
            self.gen_params_calls.append(params)

        def get_text(self):
            return "Ready"

    class DummyController(HardwareEngineMixin, AssistantFlowControllerMixin):
        def __init__(self, task_queue, widget):
            self.task_queue = task_queue
            self._active_early_art_widget = widget
            self._pending_early_art_path = None
            self.current_session = {"id": "s1", "messages": [{"role": "assistant", "content": "hi"}]}
            self.saved_sessions = 0
            self.attachment_updates = 0
            self._last_art_meta = None

        def _update_message_attachment(self, widget, path, generation_params=None):
            self.attachment_updates += 1

        def _extract_generation_params(self, result):
            return {"seed": 42, "positive_prompt": "1girl", "checkpoint": "ds8", "width": 512, "height": 512}

        def _save_current_session(self):
            self.saved_sessions += 1

    widget = DummyWidget()
    task = SimpleNamespace(
        task_type="scene_art",
        metadata={"is_scene_art": True, "target_widget": widget},
    )
    tq = SimpleNamespace(current_task=task)
    ctrl = DummyController(tq, widget)

    # 1. Early PNG slot fires before task_finished
    ctrl._on_forge_image_saved(str(img_file))
    assert widget.set_image_calls == [str(img_file)]
    assert getattr(widget, "_early_mounted_path") == str(img_file)
    assert ctrl.attachment_updates == 1

    # 2. task_finished fires: skips duplicate set_image / attachment, but runs finalization
    result = {"image_path": str(img_file), "plan": SimpleNamespace(negative_prompt="bad", visual_intent=None)}
    assert ctrl._handle_assistant_art_completed(task, result) is True
    assert widget.set_image_calls == [str(img_file)]
    assert ctrl.attachment_updates == 1
    assert widget.busy_calls[-1] is False
    assert len(widget.gen_params_calls) == 1
    assert ctrl._last_art_meta["seed"] == 42
    assert ctrl.saved_sessions == 1

    # 3. Different widget without _early_mounted_path mounts normally
    widget2 = DummyWidget()
    task2 = SimpleNamespace(task_type="scene_art", metadata={"is_scene_art": True, "target_widget": widget2})
    assert ctrl._handle_assistant_art_completed(task2, result) is True
    assert widget2.set_image_calls == [str(img_file)]


def test_early_png_skips_mount_on_session_mismatch_or_switching(tmp_path):
    img_file = tmp_path / "gen_switch.png"
    img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 50)

    class DummyBubble:
        def __init__(self):
            self.set_image_calls = []

        def set_image(self, path_str):
            self.set_image_calls.append(path_str)

    class DummyHost(HardwareEngineMixin):
        def __init__(self, task_queue, current_session, switching=False):
            self.task_queue = task_queue
            self.current_session = current_session
            self._is_switching_session = switching
            self._active_early_art_widget = None
            self._pending_early_art_path = None

    new_bubble = DummyBubble()
    old_task = SimpleNamespace(
        task_type="scene_art",
        metadata={"is_scene_art": True, "session_id": "old_sess", "target_widget": new_bubble},
    )
    tq = SimpleNamespace(current_task=old_task)

    host_mismatch = DummyHost(tq, {"id": "new_sess"}, switching=False)
    host_mismatch._on_forge_image_saved(str(img_file))
    assert new_bubble.set_image_calls == []

    host_switching = DummyHost(tq, {"id": "old_sess"}, switching=True)
    host_switching._on_forge_image_saved(str(img_file))
    assert new_bubble.set_image_calls == []


def test_roleplay_task_finished_preserves_generation_params_after_early_mount(tmp_path):
    from ui.controllers.chat_flow_controller import ChatFlowControllerMixin

    img_file = tmp_path / "gen_rp.png"
    img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 50)

    class DummyRPBubble:
        def __init__(self):
            self._early_mounted_path = str(img_file)
            self.set_image_calls = []
            self.busy_calls = []

        def objectName(self):
            return "rp_bubble"

        def set_image(self, path_str):
            self.set_image_calls.append(path_str)

        def set_scene_art_busy(self, busy, text=""):
            self.busy_calls.append(busy)

    class DummyStatusBar:
        def showMessage(self, msg, timeout=0):
            pass

    class DummyRPController(ChatFlowControllerMixin):
        def __init__(self, bubble):
            self._active_tasks = {}
            self._active_generation_status = None
            self.is_busy = True
            self.input_box = SimpleNamespace(set_busy=lambda b: None)
            self.active_character = SimpleNamespace(name="Aria")
            self.current_session = {"id": "rp_1", "messages": [{"role": "assistant", "text": "Hello"}]}
            self._last_art_meta = None
            self.saved_count = 0
            self.attachment_updates = 0
            self.bubble = bubble

        def _remove_typing_loader(self):
            pass

        def _update_header_for_current_state(self):
            pass

        def get_effective_mode(self):
            return "roleplay"

        def _extract_generation_params(self, result):
            return {"seed": 777, "positive_prompt": "1girl", "checkpoint": "ds8", "width": 512, "height": 512}

        def _update_message_attachment(self, widget, path, generation_params=None):
            self.attachment_updates += 1

        def _save_current_session(self):
            self.saved_count += 1

        def statusBar(self):
            return DummyStatusBar()

    bubble = DummyRPBubble()
    task = SimpleNamespace(
        id="t1",
        task_type="scene_art",
        metadata={"is_scene_art": True, "target_widget": bubble},
    )
    ctrl = DummyRPController(bubble)
    ctrl._active_tasks["t1"] = task

    result = {"image_path": str(img_file), "plan": SimpleNamespace(negative_prompt="bad", model_title="ds8", style_badge="Art")}
    ctrl._on_task_finished("t1", result)

    assert bubble.set_image_calls == []
    assert ctrl.attachment_updates == 0
    assert bubble.busy_calls[-1] is False
    assert ctrl.current_session["messages"][0]["image_path"] == str(img_file)
    assert ctrl.current_session["messages"][0]["generation_params"]["seed"] == 777
    assert ctrl.saved_count == 1


def test_get_models_force_refresh_bypasses_ttl_cache():
    client = ForgeClient(base_url="http://127.0.0.1:7860")
    resp1 = MagicMock(status_code=200)
    resp1.json.return_value = [{"title": "model_a.safetensors"}]
    resp2 = MagicMock(status_code=200)
    resp2.json.return_value = [{"title": "model_a.safetensors"}, {"title": "model_b.safetensors"}]

    with patch("requests.get", side_effect=[resp1, resp2]) as mock_get:
        assert len(client._get_models_cached()) == 1
        assert len(client._get_models_cached()) == 1  # TTL cache hit
        refreshed = client.get_models(force_refresh=True)
        assert len(refreshed) == 2
        assert mock_get.call_count == 2

    client.deleteLater()

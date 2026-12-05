"""
Isolated unit tests for ProcessManager._wait_post_forge_vram_settle()
and pre-lock VRAM polling on llama-server return after Forge release.
"""

from types import SimpleNamespace


def _make_pm(tmp_path, monkeypatch):
    from services.process_manager import ProcessManager

    monkeypatch.setattr("services.process_manager.ProcessManager._locate_lms", lambda self: None)
    monkeypatch.setattr("services.process_manager.ProcessManager.clear_kv_slot_cache", lambda self: None)
    return ProcessManager()


def test_post_forge_vram_poll_early_exit_on_drop_and_stabilization(tmp_path, monkeypatch):
    """Ранний выход при падении used_vram <= 400.0 или стабилизации (< 10 МБ на 2 шагах) без ожидания 1.1с."""
    from services.layer_budgeter import LayerBudgeter
    from services.vram_arbiter import VRAMArbiter

    pm = _make_pm(tmp_path, monkeypatch)
    fake_now = {"t": 100.0}
    monkeypatch.setattr("services.process_manager.time.monotonic", lambda: fake_now["t"])
    monkeypatch.setattr(pm._shutdown_event, "wait", lambda dt: (fake_now.__setitem__("t", fake_now["t"] + dt), False)[1])

    arb = VRAMArbiter.get_instance()
    monkeypatch.setattr(arb, "_last_diffusion_release_ts", 99.0)

    # 1. Падение ниже 400 MB на 2-м замере -> ранний выход за 0.12с (< 1.1с)
    readings_drop = iter([950.0, 380.0, 380.0])
    monkeypatch.setattr(LayerBudgeter, "get_current_used_vram_mb", classmethod(lambda cls: next(readings_drop, 380.0)))
    res = pm._wait_post_forge_vram_settle(max_wait_s=1.1, step_s=0.12)
    assert res == 380.0
    assert (fake_now["t"] - 100.0) < 0.3

    # 2. Стабилизация на 844 MB (delta < 10 MB на двух шагах) -> ранний выход за 0.24с (< 1.1с)
    fake_now["t"] = 100.0
    readings_stable = iter([844.1, 844.1, 844.1, 844.1])
    monkeypatch.setattr(LayerBudgeter, "get_current_used_vram_mb", classmethod(lambda cls: next(readings_stable, 844.1)))
    res_stable = pm._wait_post_forge_vram_settle(max_wait_s=1.1, step_s=0.12)
    assert res_stable == 844.1
    assert 0.20 <= (fake_now["t"] - 100.0) < 0.40


def test_post_forge_vram_poll_respects_hard_cap(tmp_path, monkeypatch):
    """Если used_vram продолжает снижаться (> 10 МБ/шаг) выше 400 МБ, цикл выходит по потолку <= 1.2с."""
    from services.layer_budgeter import LayerBudgeter
    from services.vram_arbiter import VRAMArbiter

    pm = _make_pm(tmp_path, monkeypatch)
    fake_now = {"t": 200.0}
    monkeypatch.setattr("services.process_manager.time.monotonic", lambda: fake_now["t"])
    monkeypatch.setattr(pm._shutdown_event, "wait", lambda dt: (fake_now.__setitem__("t", fake_now["t"] + dt), False)[1])

    arb = VRAMArbiter.get_instance()
    monkeypatch.setattr(arb, "_last_diffusion_release_ts", 199.0)

    vram_val = {"v": 2500.0}

    def _decreasing(cls):
        vram_val["v"] -= 50.0
        return vram_val["v"]

    monkeypatch.setattr(LayerBudgeter, "get_current_used_vram_mb", classmethod(_decreasing))
    res = pm._wait_post_forge_vram_settle(max_wait_s=1.1, step_s=0.12)
    assert res is not None and res > 400.0
    elapsed = fake_now["t"] - 200.0
    assert 1.05 <= elapsed <= 1.20


def test_post_forge_vram_poll_instant_exit_on_zero_or_shutdown_and_runs_before_lock(tmp_path, monkeypatch):
    """Мгновенный выход при curr_vram <= 0.0 или флаге остановки; опрос идёт до захвата _process_lock."""
    from services.layer_budgeter import LayerBudgeter
    from services.vram_arbiter import VRAMArbiter

    pm = _make_pm(tmp_path, monkeypatch)
    arb = VRAMArbiter.get_instance()
    monkeypatch.setattr(arb, "_last_diffusion_release_ts", 99.0)
    monkeypatch.setattr("services.process_manager.time.monotonic", lambda: 100.0)

    # 1. curr_vram == 0.0 -> 0 ожиданий
    wait_calls = []
    monkeypatch.setattr(pm._shutdown_event, "wait", lambda dt: (wait_calls.append(dt), False)[1])
    monkeypatch.setattr(LayerBudgeter, "get_current_used_vram_mb", classmethod(lambda cls: 0.0))
    assert pm._wait_post_forge_vram_settle() == 0.0
    assert wait_calls == []

    # 2. Флаг остановки -> мгновенный выход без замеров и без сна
    pm._shutdown_event.set()
    monkeypatch.setattr(
        LayerBudgeter,
        "get_current_used_vram_mb",
        classmethod(lambda cls: (_ for _ in ()).throw(AssertionError("should not poll after shutdown"))),
    )
    assert pm._wait_post_forge_vram_settle() is None
    assert pm.start_llama_server_sync(model_identifier="dummy.gguf") is False

    # 3. В start_llama_server_sync опрос вызывается ДО захвата _process_lock
    pm2 = _make_pm(tmp_path, monkeypatch)
    lock_held_during_poll = []

    class _TrackingLock:
        def __init__(self):
            self.held = False

        def __enter__(self):
            self.held = True
            return self

        def __exit__(self, *args):
            self.held = False

    tracker = _TrackingLock()
    pm2._process_lock = tracker
    monkeypatch.setattr(
        pm2,
        "_wait_post_forge_vram_settle",
        lambda: (lock_held_during_poll.append(tracker.held), None)[1],
    )
    monkeypatch.setattr(pm2, "_is_same_llama_server_running", lambda **kw: True)
    assert pm2.start_llama_server_sync(model_identifier="dummy.gguf") is True
    assert lock_held_during_poll == [False]

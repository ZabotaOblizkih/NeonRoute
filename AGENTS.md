# NeonRoute Project Rules

## Architecture Context (`ARCHITECTURE.md`)
- **Mandatory Session Start Review**: At the start of every new chat (before substantive work or architectural decisions), read `ARCHITECTURE.md` lines 1–60 (Section 0: System Invariants & Guardrails, and System Overview). Load additional sections of `ARCHITECTURE.md` on demand when working on the corresponding subsystem.

## Testing Rules (`pytest`)
- **Airgap & Path Isolation**: Always isolate filesystem access via `tmp_path` and `monkeypatch`. Never rely on real repo directories (`models/`, `data/`, `history/`, `logs/`, `workspace/`) or hardcoded `C:\` paths.
- **Parallel `pytest-xdist` Compatibility**: `pytest.ini` uses `addopts = -n auto`. Tests must be order-independent, avoid fixed ports or shared file paths, and reset/mock any singletons (`ModelRouter`, `ForgeClient`, `ProcessManager`, `VRAMArbiter`) they mutate.
- **Monotonic Time Mocks**: When monkeypatching `time.time()` or `time.monotonic()`, always return a monotonically increasing value (e.g. counter/generator). Never use a finite `pop(0)` list that `logging` or background calls can exhaust and trigger an infinite loop.
- **Qt / PyQt6 Lifecycle**: In UI/integration tests, stop and `wait()` all created `QThread` / `TaskQueueWorker` / timers in `finally`. Never trigger synchronous `DeferredDelete` on global `qfluentwidgets` / `QConfig` singletons.
- **Subprocess & Daemon Isolation**: Do not spawn real external AI backends (`llama-server`, `lms`, SD Forge) or unguarded background daemon threads in tests; guard/mock process launches and network calls.

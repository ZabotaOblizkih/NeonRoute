# NeonRoute Project Rules

## Architecture Context (`ARCHITECTURE.md`)
- **Mandatory Session Start Review**: At the start of every new chat (before substantive work or architectural decisions), read `ARCHITECTURE.md` lines 1–60 (Section 0: System Invariants & Guardrails, and System Overview). Load additional sections of `ARCHITECTURE.md` on demand when working on the corresponding subsystem.
- **Android APK (`mobile_app/`)**: When working on the NeonRoute Android APK (`mobile_app/`), always read and follow `mobile_app/ARCHITECTURE.md` (and keep `mobile_app/hotfix.md` up to date for APK changes).

## Testing Rules (`pytest`)
- **Airgap & Path Isolation**: Always isolate filesystem access via `tmp_path` and `monkeypatch`. Never rely on real repo directories (`models/`, `data/`, `history/`, `logs/`, `workspace/`) or hardcoded `C:\` paths.
- **Parallel `pytest-xdist` Compatibility**: `pytest.ini` uses `addopts = -n auto`. Tests must be order-independent, avoid fixed ports or shared file paths, and reset/mock any singletons (`ModelRouter`, `ForgeClient`, `ProcessManager`, `VRAMArbiter`) they mutate.
- **Monotonic Time Mocks**: When monkeypatching `time.time()` or `time.monotonic()`, always return a monotonically increasing value (e.g. counter/generator). Never use a finite `pop(0)` list that `logging` or background calls can exhaust and trigger an infinite loop.
- **Qt / PyQt6 Lifecycle**: In UI/integration tests, stop and `wait()` all created `QThread` / `TaskQueueWorker` / timers in `finally`. Never trigger synchronous `DeferredDelete` on global `qfluentwidgets` / `QConfig` singletons.
- **Subprocess & Daemon Isolation**: Do not spawn real external AI backends (`llama-server`, `lms`, SD Forge) or unguarded background daemon threads in tests; guard/mock process launches and network calls.

## Installer & Download Pipeline (`Setup.exe` + `install.bat`)
- **Single Source of Truth (`scripts/setup_environment.py`)**: Both `install.bat` and `installer/NeonRoute.iss` (`Setup.exe`) run installation/download steps via `scripts/setup_environment.py` (`--step deps|llama|voice|dsh`). Do NOT add new downloads only to `install.bat`:
  - New Python packages -> add to `requirements.txt` or `requirements-voice.txt` (auto-used by both `install.bat` and `Setup.exe`).
  - New downloads inside existing steps -> add in `scripts/setup_environment.py` (or `download_llama_server.py` / `download_voice_models.py` / `download_dsh.py`), writing live progress/speed/ETA to `NEONROUTE_INSTALL_PROGRESS_FILE` and returning non-zero exit code on failure.
  - New separate optional step/checkbox -> add `--step <name>` in `scripts/setup_environment.py`, `[Tasks]` + `RunSetupStep(...)` + `wpFinished` summary in `installer/NeonRoute.iss`, and call in `install.bat`; verify inclusion in `services/integrity_service.py` (`RELEASE_ROOT_FILES` / `INTEGRITY_SOURCE_DIRS`).

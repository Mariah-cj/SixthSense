# Changelog

All notable changes to **SixthSense** are documented here.

## [2.5.2] - 2027-01-01 (Daemon Auto-Exit & Tray Quit)
### Added
- **Zero-Host Idle Auto-Exit (`server.py`, `daemon.py`)**: Shared Core Daemon now shuts itself down cleanly (removes tray icon, closes overlay, deletes `daemon.json` only if owned by its PID) after all connected AI hosts disconnect and remain idle for `SIXTHSENSE_IDLE_EXIT_S` seconds (default `60s`; set `0` to keep resident).
- **Tray Menu 「退出 SixthSense」 (`tray.py`, `overlay.py`)**: Added explicit Quit item (`CMD_QUIT`) to the Win32 system tray context menu to gracefully stop the shared daemon on demand.

### Fixed
- **Dead Host PID Pruning (`lease.py`, `server.py`)**: Enabled OS PID-liveness checks inside the daemon's `ControlLeaseManager` (with a 5s grace period) so force-killed AI hosts drop from `connected_hosts` and release any held control lease promptly instead of waiting for the 180s TTL.

## [2.5.1] - 2026-12-27 (Multi-Host Coordinate Isolation Fix)
### Fixed
- **Per-Client & Per-Window Capture Metadata Isolation (`action_runner.py`)**: Replaced the single shared `DesktopRuntime.last_meta` slot with `(client_id, hwnd)` and `client_id`-scoped maps (pruned automatically on `/disconnect`). Prevents concurrent multi-host `inspect` calls from overwriting another host's `coord_space="auto"` coordinate mapping during cross-host relays, and prevents a cropped `window_only` capture from being misapplied to a different uninspected window.
- **Per-Step `coord_space` Override (`action_runner.py`, `schemas.py`)**: Honored optional per-step `coord_space` (`"auto"`, `"physical"` / `"screen"`, `"image"`) inside `sixthsense_act` action batches.

## [2.5.0] - 2026-12-27 (First Public Open-Source Release)
### Added
- **Dual-backend Visual Grounding (`visual_grounder.py`)**: OpenAI-compatible Cloud VLM backend (`SIXTHSENSE_VISUAL_PROVIDER=auto|ollama|openai_compat`, supporting both `/chat/completions` and `/responses` endpoints) so laptops without dedicated GPUs can use `visual:` / `ocr+visual:` out of the box.
- **Two-Stage Crop-Zoom Refinement (`refine_crop=true`)**: Coarse full-screen hit followed by native-resolution sub-region zoom for higher accuracy on small taskbar/toolbar icons.
- **Open-Source Release Package**: Bilingual `README.md` + `README.en.md`, vector architecture diagram (`docs/assets/architecture.svg`), 4-state shell showcase (`docs/assets/shell_4states.png`), Windows GitHub Actions CI (`.github/workflows/ci.yml`), `SECURITY.md`, `CONTRIBUTING.md`, and split `[media]` optional extras in `pyproject.toml`.
- **Permanent OSS Path Hygiene Gate**: Added automated regression test ensuring zero hardcoded personal paths across `src/`, `plugin/`, `scripts/`, and `connectors/`.

### Fixed
- Expanded `safety.py` secret redaction regexes to block modern `sk-proj-*`, `sk-ant-*`, `gh[pousr]_*`, and `Bearer *` literals across clipboard writes and action logs.
- Corrected Windows 11 Build `>= 22000` OS display name normalization in `sixthsense_security/collectors.py`.
- Stripped all machine-specific paths from source modules, Antigravity plugin templates, install scripts, and tests.

## [2.4.0] - 2026-12-25 (M4 · Windows 11 Security Ops)
- Implemented `sixthsense_security` (6 domains, 20 rules aligned with Windows 11 25H2/26H2 Security Baseline + CIS v4.0 L1), registering `sixthsense_security_audit` and `sixthsense_security_guide` (`17 -> 19` MCP tools).

## [2.3.1] - 2026-12-25
- Added 60-second idle heartbeat loop in the thin `stdio` proxy so idle connected hosts stay visible in `connected_hosts`.

## [2.3.0] - 2026-12-25 (Shared Core Daemon & Cross-Host Lease)
- Introduced single-instance zero-console `pythonw.exe` Core Daemon + `ControlLeaseManager` (`CONTROL_LEASE_HELD`, 90s safety TTL, cross-host `ACTION_LOG`).
- Slimmed `sixthsense_inspect(mode="ocr")` by >90% (`include_words=False` default) and added 100% typed Pydantic schemas + `ToolAnnotations` across all MCP tools.

## [2.2.0] - 2026-12-25 (4-State Visible Interaction Shell)
- Added Win32 dynamic 4-color tray icon, 3-layer soft-glow border, `[Host]` status pill, click-through action reticle, and 100-entry sanitized ring buffer log.

## [2.1.0] - 2026-12-24 (AV Studio & Local Whisper)
- Added `sixthsense_transcribe_media` (`faster-whisper`), hybrid silent-first mixed batches with `ocr+visual:` fallback, and multi-host MCP installation script.

# SixthSense Progress

- **Current Version**: `v2.5.1` (Public Open-Source Release Candidate — local only, not pushed yet)
- **Completed (`v2.5.1`)**:
  - Completed 3-host live relay verification (`Antigravity` -> `Doubao` -> `VS Code Copilot`) on one shared Core Daemon (`connected_host_count: 3`, DaVinci Resolve GUI + Windows Security Audit).
  - Fixed cross-host & cross-window `DesktopRuntime.last_meta` coordinate pollution caught during live 3-host testing by scoping capture metadata per `(client_id, hwnd)` and `client_id` (with automatic cleanup on `/disconnect`), plus per-step `coord_space` (`"screen"`/`"physical"`/`"image"`) support in `ActionStep` & `_exec_foreground_step`.
- **Completed (`v2.5.0`)**:
  - Removed all hardcoded machine-specific paths across `src/`, `plugin/`, `scripts/`, `connectors/`, and `tests/`; added permanent CI regression guard `test_repo_has_zero_private_hardcoded_paths`.
  - Upgraded `src/sixthsense_desktop/visual_grounder.py` with dual-backend VLM support (local Ollama + OpenAI-compatible Cloud VLM `/chat/completions` & `/responses`) and optional Stage-2 Crop-Zoom refinement (`refine_crop=true`), verified offline and live against a real cloud VLM (zero key leakage).
  - Fixed `safety.py` modern secret prefixes (`sk-proj-*`, `sk-ant-*`, `gh[pousr]_*`, `Bearer *`) and Win11 `Build >= 22000` display name normalization in `sixthsense_security/collectors.py`; split optional `[media]` extras in `pyproject.toml`.
  - Built open-source release suite: bilingual `README.md` + `README.en.md`, `docs/assets/{architecture.svg,shell_4states.png}`, `.github/workflows/ci.yml`, `CHANGELOG.md`, `SECURITY.md`, `CONTRIBUTING.md`, dual-copyright MIT `LICENSE`.
- **Verification Gates**:
  - `pytest -q --tb=short`
  - `python scripts/verify_mcp_transports.py`
  - `npx -y @modelcontextprotocol/inspector --cli ".venv/Scripts/sixthsense-mcp.exe" --method tools/list`
- **Next Step**: User decides GitHub repository name + push timing (clean vs full history).

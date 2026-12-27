<div align="center">

# SixthSense — Shared Single-Daemon Windows MCP Desktop Operator

**1 Resident Core Daemon · Cross-Host Control Lease · 4-State Visible Shell · Local/Cloud VLM Grounding · AV & Whisper Studio · Win11 Security Baseline Auditor**

[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-38BDF8.svg)](pyproject.toml)
[![Platform: Windows 11](https://img.shields.io/badge/Platform-Windows%2011-0078D4.svg)](#)
[![MCP Tools: 19](https://img.shields.io/badge/MCP%20Tools-19%20Typed%20%26%20Annotated-FF6B2B.svg)](#19-unified-mcp-tools)

[中文文档](README.md) | English Documentation

</div>

---

**SixthSense** is an open-source **Model Context Protocol (MCP)** Windows desktop eye-hand operator, audio/video studio, cross-host lesson memory, and Windows 11 security baseline auditor. Any number of AI hosts (**VS Code Copilot, Antigravity, Claude Code, Cursor, Codex, Trae, Cline, Doubao**) connect transparently to **one shared resident daemon** without duplicate tray icons or conflicting mouse/keyboard injections.

![SixthSense Architecture](docs/assets/architecture.svg)

![SixthSense 4-State Shell](docs/assets/shell_4states.png)

---

## Key Highlights

- **Single Shared Core Daemon + Cross-Host Control Lease**: Launching `sixthsense-mcp` from 1 or 10 Agents spawns **exactly one** hidden `pythonw.exe` Core Daemon on `127.0.0.1` (protected by a 64-char random Bearer token). All hosts share live `active_owner`, `connected_hosts`, `can_takeover`, 60s idle heartbeats, and unified sanitized `ACTION_LOG`. Competing foreground takeovers receive structured `CONTROL_LEASE_HELD` until released or aborted via `Esc`.
- **Zero Ghost Input (4-State Visible Shell)**: Emerald (`idle`) → Sky-Blue (`observing`) → Bright Orange (`controlling` with 3-layer soft-glow border, `[Host]` status pill, click-through reticle) → Crimson (`paused` on human `Esc` abort). Overlays are excluded from screenshots (`WDA_EXCLUDEFROMCAPTURE`) and never steal focus.
- **Three-Tier Target Precision (Local + Cloud VLM)**: Silent `UIA` → compact `WinRT OCR` (`~3–7 KB`, never truncated by VS Code) → **Local Ollama (`qwen3-vl:4b-instruct`, ~0.8–1.5s)** OR **any OpenAI-compatible Cloud VLM**, plus **Two-Stage Crop-Zoom (`refine_crop=true`)** for tiny taskbar/toolbar icons.
- **100% MCP Schema & Annotation Compliance**: Verified by official `@modelcontextprotocol/inspector` (`19/19` tools, `19/19` `ToolAnnotations`, `0` missing parameter descriptions, typed `ActionStep` schema).

---

## Quick Start (3 Minutes)

```powershell
git clone https://github.com/Mariah-cj/SixthSense.git
cd SixthSense

# Core Windows Desktop + Security Ops (lightweight install)
uv venv
uv pip install -e .

# Optional: add local faster-whisper speech/lyric transcription
uv pip install -e ".[media]"

# Verify all 19 registered MCP tools
.\.venv\Scripts\sixthsense-mcp.exe --list-tools
```

### Connect to VS Code Copilot (`%APPDATA%\Code\User\mcp.json`)

```json
{
  "servers": {
    "sixthsense": {
      "type": "stdio",
      "command": "C:\\path\\to\\SixthSense\\.venv\\Scripts\\sixthsense-mcp.exe",
      "args": [],
      "env": {
        "PYTHONUTF8": "1",
        "SIXTHSENSE_VISUAL_MODEL": "qwen3-vl:4b-instruct"
      }
    }
  }
}
```

### Visual Grounding Backend (Local GPU or Cloud API)

- **Local Ollama (default when installed)**: install Ollama and run `ollama pull qwen3-vl:4b-instruct`.
- **Cloud OpenAI-compatible VLM (no GPU required)**:
  ```powershell
  $env:SIXTHSENSE_VISUAL_PROVIDER = "openai_compat"
  $env:SIXTHSENSE_VISUAL_API_BASE = "https://api.openai.com/v1"
  $env:SIXTHSENSE_VISUAL_API_KEY  = "<your-api-key>"
  $env:SIXTHSENSE_VISUAL_CLOUD_MODEL = "gpt-4o-mini"
  ```
  Automatically supports both `/chat/completions` and `/responses` endpoints.

---

## 19 Unified MCP Tools

| Pillar | Tools | Summary |
| :--- | :--- | :--- |
| **M1 · Desktop Eye-Hand (8)** | `sixthsense_app_catalog`, `sixthsense_request_access`, `sixthsense_windows`, `sixthsense_open_app`, `sixthsense_inspect`, `sixthsense_locate_visual`, `sixthsense_act`, `sixthsense_control` | Silent `PrintWindow`/UIA/compact OCR, local/cloud VLM (`visual:`, `ocr+visual:`, `refine_crop`), hybrid silent-first actions, 4-state shell, cross-host lease & history |
| **M2 · AV & Whisper (7)** | `sixthsense_analyze_audio`, `sixthsense_analyze_visual`, `sixthsense_analyze_media`, `sixthsense_transcribe_media`, `sixthsense_plan_edit`, `sixthsense_render_plan`, `sixthsense_video_studio` | CPU AV loudness/beats/cuts/palettes, local `faster-whisper` lyric/speech cues, beat-snapped `EditPlan`, FFmpeg NLE (`<=8` threads), DaVinci Resolve CursorBridge |
| **M3 · Lesson Memory (2)** | `sixthsense_search_lessons`, `sixthsense_record_lesson` | Cross-host SQLite WAL workflow memory (`~/.sixthsense/lessons.db`) |
| **M4 · Win11 Security Ops (2)** | `sixthsense_security_audit`, `sixthsense_security_guide` | Local-only 6-domain 20-rule Windows 11 25H2/26H2 + CIS v4.0 L1 read-only audit & `dry_run=true` reversible remediation guide |

---

## Safety Guardrails

- Permanently blocks password managers, UAC dialogs, credential prompts, lock screens, and `IsPassword=True` controls; never bypasses Windows UIPI or CAPTCHAs.
- Automatically redacts secrets (`sk-*`, `sk-proj-*`, `sk-ant-*`, `ghp_*`, `AKIA*`, `Bearer *`, private keys) across clipboard writes, action logs, and security reports.
- `sixthsense_security_audit` performs zero mutations; `sixthsense_security_guide` defaults to `dry_run=true` and rejects forbidden requests (`powercfg`, UAC bypass, credential dumps). See [SECURITY.md](SECURITY.md).

## License & Attribution

Inspired during early prototyping by [Freefall](https://github.com/walidboulanouar/freefall) and redesigned into SixthSense's shared multi-host Windows architecture. Released under the [MIT License](LICENSE).

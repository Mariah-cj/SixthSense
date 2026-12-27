<div align="center">

<img src="docs/assets/banner.svg" alt="SixthSense — Shared Single-Daemon Windows Computer Use MCP" width="100%" />

<br />

# SixthSense

**Shared Single-Daemon Windows Computer Use MCP · Multi-Host GUI Agent · AV & Whisper Studio · Win11 Security Baseline**

*Windows 全感官多宿主 MCP 桌面操控引擎 · 单实例共享内核 · 跨宿主控制权租约 · 本地/云端双模视觉定位 · 音视频/Whisper · 安全基线体检*

<p>
  <a href="https://github.com/Mariah-cj/SixthSense/actions/workflows/ci.yml">
    <img src="https://github.com/Mariah-cj/SixthSense/actions/workflows/ci.yml/badge.svg?branch=main" alt="Windows CI" />
  </a>
  <a href="https://github.com/Mariah-cj/SixthSense/releases">
    <img src="https://img.shields.io/github/v/tag/Mariah-cj/SixthSense?label=release&color=FF6B2B" alt="Latest Release" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-10B981.svg" alt="License: MIT" />
  </a>
  <a href="pyproject.toml">
    <img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12-38BDF8.svg" alt="Python 3.11 | 3.12" />
  </a>
  <img src="https://img.shields.io/badge/Platform-Windows%2011-0078D4.svg" alt="Windows 11" />
  <a href="#19-unified-mcp-tools">
    <img src="https://img.shields.io/badge/MCP%20Tools-19%20Typed%20%26%20Annotated-8B5CF6.svg" alt="19 MCP Tools" />
  </a>
  <a href="https://github.com/Mariah-cj/SixthSense/stargazers">
    <img src="https://img.shields.io/github/stars/Mariah-cj/SixthSense?style=social" alt="GitHub Stars" />
  </a>
</p>

<p>
  <strong>English</strong> · <a href="README.zh-CN.md"><strong>简体中文</strong></a>
</p>

<p>
  <a href="#why-sixthsense">Why SixthSense</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#mcp-client-setup">MCP Clients</a> ·
  <a href="#visual-grounding-backends">Local & Cloud VLM</a> ·
  <a href="#19-unified-mcp-tools">19 Tools</a> ·
  <a href="#safety-guardrails">Safety</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

</div>

---

**SixthSense** is an open-source **Windows Computer Use & Multi-Modal MCP Server** (`Model Context Protocol`) designed for real daily desktop work. Connect **VS Code Copilot, Claude Desktop, Claude Code, Cursor, Windsurf, Antigravity, Codex CLI, Cline, Trae, or Doubao** to **one shared resident Windows daemon**—giving every AI host deterministic UI Automation, WinRT OCR, local/cloud VLM visual grounding, local Whisper + FFmpeg/DaVinci Resolve media workflows, cross-host lesson memory, and read-only Windows 11 security baseline auditing.

---

## Why SixthSense?

Most Windows computer-use tools run a blind screenshot-and-click loop per client, spawn duplicate tray processes, burn tokens on full-screen images, and hide when the agent is touching your mouse. **SixthSense solves all four:**

| Capability | SixthSense (v2.5.1) | Screenshot-Only VLM Agents | Traditional UIA / RPA Scripts |
| :--- | :---: | :---: | :---: |
| **Single Shared Daemon Across Multiple AI Hosts** | ✅ 1 `pythonw.exe` Core + Lease | ❌ Conflicting mouse/keyboard | ❌ Single-process scripts |
| **Silent-First Execution (No Window Stealing)** | ✅ UIA + `PrintWindow` + WinRT OCR | ❌ Foreground screenshots only | ⚠️ UIA only (fails on canvas/web) |
| **Unlabeled Icons & Custom Canvases** | ✅ Local Qwen3-VL (~0.8s) / Cloud VLM + 2-Stage Zoom | ⚠️ Slow cloud round-trips | ❌ Cannot see canvas UI |
| **Zero Ghost Input (Visible Control Shell)** | ✅ 4-State Tray + Glow Border + `[Host]` Pill + `Esc` | ❌ Invisible clicks | ❌ No live human handback |
| **Multi-Host Coordinate Isolation** | ✅ Scoped per `(client_id, hwnd)` | ❌ N/A | ❌ N/A |
| **Built-in AV Studio & Local Whisper** | ✅ 7 MCP Tools (FFmpeg + `faster-whisper` + Resolve) | ❌ External scripts | ❌ None |
| **Read-Only Win11 Security Baseline Ops** | ✅ 20 Rules (Win11 25H2/26H2 + CIS v4.0 L1) | ❌ None | ❌ None |

---

## Real-World Workflows

- **Multi-Agent Relay on One Windows PC**: Start a task in **Antigravity**, hand off GUI cleanup to **Doubao**, and run final UI verification + security audit in **VS Code Copilot**—all sharing the same `daemon_pid`, exclusive `ControlLeaseManager`, and sanitized `ACTION_LOG`.
- **AI Video & Beat Editing**: Analyze loudness/beats/cuts on CPU (`0 GB` VRAM), extract word-level lyric & vocal cues with local `faster-whisper`, generate beat-snapped `EditPlan` timelines, and drive FFmpeg (`≤ 8` threads) or DaVinci Resolve.
- **Zero-Mutation Windows 11 Hardening Audit**: Run a 5-second local read-only audit across 6 security domains (Defender, Firewall/SMB, Accounts/UAC, ASR, Audit Policy, Workstation) with secret redaction and reversible `dry_run=true` remediation guides.

---

## Architecture

![SixthSense Architecture](docs/assets/architecture.svg)

### 4-State Visible Interaction Shell

> **Emerald (`idle`)** → **Sky-Blue (`observing`)** → **Bright Orange (`controlling`: 3-layer soft-glow border, `[Host]` status pill, click-through reticle)** → **Crimson (`paused`: instant human `Esc` abort)**. All overlays use `WDA_EXCLUDEFROMCAPTURE` so they never pollute screenshots or steal focus.

![SixthSense 4-State Shell](docs/assets/shell_4states.png)

---

## Quick Start

### Prerequisites
- **OS**: Windows 11 (x64)
- **Python**: 3.11 or 3.12 (`uv` recommended)
- **Optional**: [Ollama](https://ollama.com/) (`qwen3-vl:4b-instruct`) for offline local VLM grounding, **or** any OpenAI-compatible Cloud VLM API key; `ffmpeg` in `PATH` for M2 media tools.

### 1. Install (3 Minutes)

```powershell
git clone https://github.com/Mariah-cj/SixthSense.git
cd SixthSense

# Lightweight install (Desktop Eye-Hand + Lesson Memory + Win11 Security Ops)
uv venv
uv pip install -e .

# Optional: add local faster-whisper speech/lyric transcription (M2 full media stack)
uv pip install -e ".[media]"

# Optional: install dev & test dependencies
uv pip install -e ".[dev]"
```

Verify all 19 MCP tools are registered:

```powershell
.\.venv\Scripts\sixthsense-mcp.exe --list-tools
```

---

## MCP Client Setup

Every host points to the **same** `sixthsense-mcp.exe`. The first host to connect spawns the single hidden `pythonw.exe` Core Daemon on `127.0.0.1` (authenticated with a 64-char random Bearer token); every subsequent host attaches transparently to that same daemon.

<details open>
<summary><strong>VS Code Copilot Chat</strong> (<code>%APPDATA%\Code\User\mcp.json</code>)</summary>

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

</details>

<details>
<summary><strong>Claude Desktop / Cursor / Windsurf / Antigravity / Trae / Cline</strong> (<code>mcp_config.json</code> / <code>mcp.json</code>)</summary>

```json
{
  "mcpServers": {
    "sixthsense": {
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

</details>

<details>
<summary><strong>Codex CLI</strong> (<code>~/.codex/config.toml</code>)</summary>

```toml
[mcp_servers.sixthsense]
command = 'C:\path\to\SixthSense\.venv\Scripts\sixthsense-mcp.exe'
args = []

[mcp_servers.sixthsense.env]
PYTHONUTF8 = "1"
SIXTHSENSE_VISUAL_MODEL = "qwen3-vl:4b-instruct"
```

</details>

<details>
<summary><strong>One-Command Multi-Host Sync Script</strong> (with automatic timestamped backups)</summary>

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_multi_host_mcp.ps1
```

</details>

---

## Visual Grounding Backends

SixthSense resolves targets across **three tiers**: `UIA` → compact `WinRT OCR` (`~3–7 KB`, never truncated by IDE tool limits) → **Visual VLM** (`target="visual:..."` or `target="ocr+visual:..."`).

| Backend Mode | Environment Variables | Best For |
| :--- | :--- | :--- |
| **`auto` (Default)** | None required | Uses local Ollama if installed; automatically falls back to Cloud VLM when configured |
| **Local GPU (`≥ 6 GB VRAM`)** | `SIXTHSENSE_VISUAL_PROVIDER=ollama`<br>`SIXTHSENSE_VISUAL_MODEL=qwen3-vl:4b-instruct` | 100% offline, ~0.8–1.5s/click, zero API cost (`ollama pull qwen3-vl:4b-instruct`) |
| **Cloud OpenAI-Compatible VLM** | `SIXTHSENSE_VISUAL_PROVIDER=openai_compat`<br>`SIXTHSENSE_VISUAL_API_BASE=https://api.openai.com/v1`<br>`SIXTHSENSE_VISUAL_API_KEY=<your-api-key>`<br>`SIXTHSENSE_VISUAL_CLOUD_MODEL=gpt-4o-mini` | Works on GPU-less ultrabooks; auto-supports `/chat/completions` & `/responses` |

> **Pro Tip — Two-Stage Crop-Zoom (`refine_crop=true`)**: For tiny taskbar or NLE toolbar icons, pass `refine_crop=true` to `sixthsense_locate_visual` to perform **Stage-1 full-screen coarse localization → Stage-2 native-resolution sub-crop zoom**.

---

## 19 Unified MCP Tools

Verified by official `@modelcontextprotocol/inspector` (`19/19` tools, `19/19` `ToolAnnotations`, `0` missing parameter descriptions, typed `ActionStep` schema).

| Pillar | Tools | Capabilities |
| :--- | :--- | :--- |
| **M1 · Desktop Eye-Hand & Shell (8)** | `sixthsense_app_catalog`, `sixthsense_request_access`, `sixthsense_windows`, `sixthsense_open_app`, `sixthsense_inspect`, `sixthsense_locate_visual`, `sixthsense_act`, `sixthsense_control` | Silent `PrintWindow`/UIA/compact OCR, local & cloud VLM (`visual:`, `ocr+visual:`, `refine_crop`), hybrid silent-first batches, per-`(client_id, hwnd)` coordinate isolation, 4-state shell, exclusive control lease & sanitized action log |
| **M2 · AV Media & Whisper Studio (7)** | `sixthsense_analyze_audio`, `sixthsense_analyze_visual`, `sixthsense_analyze_media`, `sixthsense_transcribe_media`, `sixthsense_plan_edit`, `sixthsense_render_plan`, `sixthsense_video_studio` | CPU loudness/beats/cuts/color palettes, local `faster-whisper` word/lyric cues, beat-snapped `EditPlan`, FFmpeg NLE (`≤ 8` threads) & DaVinci Resolve CursorBridge |
| **M3 · Cross-Host Lesson Memory (2)** | `sixthsense_search_lessons`, `sixthsense_record_lesson` | Shared `~/.sixthsense/lessons.db` (SQLite WAL) so lessons learned in one AI host immediately help every other host |
| **M4 · Win11 Security Ops (2)** | `sixthsense_security_audit`, `sixthsense_security_guide` | Local-only 6-domain 20-rule Windows 11 25H2/26H2 + CIS v4.0 L1 read-only audit & `dry_run=true` reversible remediation planner |

---

## Safety Guardrails

- **Protected UI Hard Blocks**: Permanently blocks password managers, UAC dialogs, credential prompts, lock screens, and `IsPassword=True` inputs; never bypasses Windows UIPI or solves CAPTCHAs/payment checkouts.
- **Automatic Secret Redaction**: Strips/blocks `sk-*`, `sk-proj-*`, `sk-ant-*`, `gh[pousr]_*`, `AKIA*`, `Bearer *`, and PEM private keys across clipboard writes, `ACTION_LOG`, and security audit reports.
- **Zero-Mutation Security Audit**: `sixthsense_security_audit` is strictly read-only; `sixthsense_security_guide` defaults to `dry_run=true` and permanently rejects `powercfg` / UAC bypass requests.
- **Loopback-Only Bearer Auth**: Shared Core Daemon binds strictly to `127.0.0.1` with a 64-character random Bearer token. See [SECURITY.md](SECURITY.md).

---

## Verification & Testing

```powershell
# 1. Full unit & regression suite (includes zero-private-path hygiene gate)
.\.venv\Scripts\pytest.exe -q --tb=short

# 2. Dual-transport handshake test (stdio + Bearer Streamable HTTP, 19/19 tools)
.\.venv\Scripts\python.exe scripts\verify_mcp_transports.py

# 3. Official MCP Inspector schema & annotation validation
npx -y @modelcontextprotocol/inspector --cli ".\.venv\Scripts\sixthsense-mcp.exe" --method tools/list
```

---

## Roadmap

- [x] **M1 · Shared Single-Daemon Desktop Eye-Hand** — UIA + WinRT OCR + Local/Cloud VLM + 2-Stage Zoom + 4-State Visible Shell + Multi-Host Coordinate Isolation (`v2.5.1`)
- [x] **M2 · Local AV & Whisper Studio** — Loudness/beats/cuts + `faster-whisper` + FFmpeg + DaVinci Resolve bridge
- [x] **M3 · Cross-Host Self-Learning Lesson Store** — Shared SQLite WAL skill memory across AI hosts
- [x] **M4 · Windows 11 Security Baseline Ops** — Read-only 20-rule CIS v4.0 L1 / Win11 25H2+ auditor
- [ ] **Next · PyPI & `uvx` One-Line Install** — `uvx sixthsense-mcp` zero-clone distribution + video demo GIFs

---

## Contributing, License & Attribution

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

Early prototyping of SixthSense was inspired by [Freefall](https://github.com/walidboulanouar/freefall), then redesigned into SixthSense's shared single-daemon multi-host Windows architecture, 4-state visible shell, AV/Whisper studio, and Windows 11 security baseline engine. Released under the [MIT License](LICENSE).

<div align="center">

### Star History

<a href="https://star-history.com/#Mariah-cj/SixthSense&Date">
  <img src="https://api.star-history.com/svg?repos=Mariah-cj/SixthSense&type=Date" alt="Star History Chart" width="760" />
</a>

</div>

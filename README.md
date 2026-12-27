<div align="center">

# SixthSense · Windows 全感官多宿主 MCP 桌面操作引擎

**单实例共享守护内核 · 跨宿主控制权租约 · 四态可见交互外壳 · 本地/云端双模视觉定位 · 音视频/Whisper 引擎 · Win11 安全基线体检**

[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-38BDF8.svg)](pyproject.toml)
[![Platform: Windows 11](https://img.shields.io/badge/Platform-Windows%2011-0078D4.svg)](#)
[![MCP Tools: 19](https://img.shields.io/badge/MCP%20Tools-19%20Typed%20%26%20Annotated-FF6B2B.svg)](#19-个统一-mcp-工具一览)

中文文档 | [English Documentation](README.en.md)

</div>

---

**SixthSense** 是一个面向 Windows 11 开发者与创作者的 **Model Context Protocol (MCP)** 桌面操作与多模态能力底座。它让 **VS Code Copilot、Antigravity、Claude Code、Cursor、Codex、Trae、DSH、豆包** 等任意 AI Agent 共享同一套「眼、耳、手、记忆与安全守卫」：

- **全机只启 1 个共享内核（告别重复托盘与互相抢键鼠）**：无论同时打开几个 IDE / Agent，`sixthsense-mcp` 自动以轻量 `stdio` 代理接入同一个无黑框 `pythonw.exe` 常驻 Core Daemon；通过 `ControlLeaseManager` 实时共享 `active_owner`、`connected_hosts` 与 `can_takeover`，前台操控严格互斥（`CONTROL_LEASE_HELD`），释放或 `Esc` 急停后无缝交接。
- **零幽灵输入（4 态可见外壳）**：绿（待命）/ 蓝（静默观察）/ 橙（3 层呼吸柔光框 + `[宿主名]` 顶部状态胶囊 + 点击准星）/ 红（`Esc` 急停交还），所有浮层自动排除出截屏画面且不抢目标窗口焦点。
- **三层精准定位（本地 + 云端双模 VLM）**：`UIA` 控件树 → `WinRT OCR`（精简行级坐标，默认仅 `~3–7 KB` 不触发宿主折叠）→ 本地 `Ollama (qwen3-vl:4b-instruct)` 或 **任意 OpenAI-compatible 云端 VLM**，并支持 **Two-Stage 局部二次放大精定（`refine_crop=true`）** 提升小图标点击命中率。
- **四大垂直支柱（19 个强类型全注解工具）**：桌面眼手操控（8）+ 音视频分析/本地 `faster-whisper`/FFmpeg/DaVinci Resolve 桥接（7）+ 跨宿主自学习经验库（2）+ Windows 11 25H2/26H2 & CIS v4.0 L1 纯只读安全体检与可回滚规划（2）。

---

## 架构总览

![SixthSense Architecture](docs/assets/architecture.svg)

## 四态可见外壳与落点准星

![SixthSense 4-State Shell](docs/assets/shell_4states.png)

---

## 3 分钟快速开始

### 1. 安装（Windows 11 + Python 3.11/3.12）

```powershell
git clone https://github.com/Mariah-cj/SixthSense.git
cd SixthSense

# 推荐使用 uv 创建隔离虚拟环境（轻量桌面 + 安全核心）
uv venv
uv pip install -e .

# 可选：启用本地 faster-whisper 语音/歌词转录（M2 完整媒体栈）
uv pip install -e ".[media]"

# 可选：安装开发测试依赖
uv pip install -e ".[dev]"
```

校验 19 个 MCP 工具已注册：

```powershell
.\.venv\Scripts\sixthsense-mcp.exe --list-tools
```

### 2. 接入你的 AI 宿主（复制即用）

> 所有宿主都直接配置同一个 `sixthsense-mcp.exe` 即可——首启者自动在后台拉起唯一共享 Core Daemon，其余宿主自动复用同一个托盘与状态。

#### VS Code Copilot Chat（`%APPDATA%\Code\User\mcp.json`）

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

#### Claude Desktop / Cursor / Trae / Antigravity（`mcp_config.json` / `mcp.json`）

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

#### Codex（`~/.codex/config.toml`）

```toml
[mcp_servers.sixthsense]
command = 'C:\path\to\SixthSense\.venv\Scripts\sixthsense-mcp.exe'
args = []

[mcp_servers.sixthsense.env]
PYTHONUTF8 = "1"
SIXTHSENSE_VISUAL_MODEL = "qwen3-vl:4b-instruct"
```

#### 一键同步本机多宿主配置（自动时间戳备份，绝不覆盖其他 MCP 条目）

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_multi_host_mcp.ps1
```

---

## 视觉定位后端配置（本地 Ollama 或云端 VLM）

| 模式 | 环境变量 | 适用场景 |
| :--- | :--- | :--- |
| **`auto`（默认）** | 不需额外配置 | 优先使用本机 Ollama（`qwen3-vl:4b-instruct`）；若未装 Ollama 且配了云端变量则自动切云端 |
| **本地小模型（推荐独显 ≥ 6GB）** | `SIXTHSENSE_VISUAL_PROVIDER=ollama`<br>`SIXTHSENSE_VISUAL_MODEL=qwen3-vl:4b-instruct` | 完全离线、~0.8–1.5s、零 API 费用；需先执行 `ollama pull qwen3-vl:4b-instruct` |
| **云端 OpenAI-compatible VLM** | `SIXTHSENSE_VISUAL_PROVIDER=openai_compat`<br>`SIXTHSENSE_VISUAL_API_BASE=https://.../v1`<br>`SIXTHSENSE_VISUAL_API_KEY=...`<br>`SIXTHSENSE_VISUAL_CLOUD_MODEL=gpt-4o-mini` | 无独显轻薄本开箱即用；自动兼容 `/chat/completions` 与 `/responses` 两种接口 |

> 提示：定位任务栏/工具栏等极小图标时，给 `sixthsense_locate_visual` 传入 `refine_crop=true`，会自动执行 **Stage-1 全屏粗定位 → Stage-2 原生分辨率裁切放大精定**，大幅提高命中精度。

---

## 19 个统一 MCP 工具一览

| 支柱 | 工具清单 | 核心能力 |
| :--- | :--- | :--- |
| **M1 · 桌面眼手与外壳（8）** | `sixthsense_app_catalog`, `sixthsense_request_access`, `sixthsense_windows`, `sixthsense_open_app`, `sixthsense_inspect`, `sixthsense_locate_visual`, `sixthsense_act`, `sixthsense_control` | 静默 `PrintWindow`/UIA/精简 OCR、本地/云端 VLM 视觉定位（支持 `ocr+visual:` 与 `refine_crop`）、混合静默优先批处理、4 态可见外壳、跨宿主租约与脱敏操作日志 |
| **M2 · 音视频与 Whisper（7）** | `sixthsense_analyze_audio`, `sixthsense_analyze_visual`, `sixthsense_analyze_media`, `sixthsense_transcribe_media`, `sixthsense_plan_edit`, `sixthsense_render_plan`, `sixthsense_video_studio` | 零显存响度/节拍/切点/主色调分析、本地 `faster-whisper` 语音/歌词时间戳与换气点 cues、卡点 `EditPlan`、FFmpeg（`≤ 8` 线程）无损裁剪/母带化与 DaVinci Resolve CursorBridge 桥接 |
| **M3 · 跨宿主经验记忆（2）** | `sixthsense_search_lessons`, `sixthsense_record_lesson` | `~/.sixthsense/lessons.db`（SQLite WAL）跨宿主读写，在 VS Code 沉淀的经验可在任意宿主立刻检索复用 |
| **M4 · Win11 安全运维（2）** | `sixthsense_security_audit`, `sixthsense_security_guide` | 对标 Windows 11 25H2/26H2 Security Baseline + CIS v4.0 L1 的 6 域 20 项纯本地只读体检（诚实五态含 `requires_admin`、自动脱敏），默认 `dry_run=true` 产出逐项人工步骤与回滚方案 |

---

## 硬安全红线

- **绝不触碰受保护边界**：密码管理器、UAC 提权弹窗、凭据界面、锁屏与 `IsPassword=True` 输入框永久拦截；不绕过 Windows UIPI，不破解 CAPTCHA 或支付确认。
- **密钥与隐私自动脱敏**：剪贴板写入、`ACTION_LOG` 与安全体检输出统一拦截/脱敏 `sk-*`、`sk-proj-*`、`sk-ant-*`、`ghp_*`、`AKIA*`、`Bearer *` 与私钥块。
- **先体检后逐项确认**：`sixthsense_security_audit` 严格只读零写入；`sixthsense_security_guide` 默认 `dry_run=true`，并永久拒绝修改电源/休眠计划（`powercfg`）或 UAC 绕过请求。
- **仅回环鉴权通信**：共享 Core Daemon 强制绑定 `127.0.0.1` 并要求 64 位随机 Bearer Token。详见 [SECURITY.md](SECURITY.md)。

---

## 本地测试与协议体检

```powershell
# 1. 运行全量单元测试（含开源路径卫生回归门禁）
.\.venv\Scripts\pytest.exe -q --tb=short

# 2. 双传输握手检查（stdio + Bearer 鉴权 Streamable HTTP，19/19 工具一致）
.\.venv\Scripts\python.exe scripts\verify_mcp_transports.py

# 3. 官方 MCP Inspector 协议与 Schema 第三方校验
npx -y @modelcontextprotocol/inspector --cli ".\.venv\Scripts\sixthsense-mcp.exe" --method tools/list
```

## 致谢与开源协议

SixthSense 早期原型受开源项目 [Freefall](https://github.com/walidboulanouar/freefall) 启发，随后面向 Windows 跨宿主场景完整重构为单实例共享内核、四态外壳、音视频引擎与安全运维四大支柱。项目采用 [MIT License](LICENSE) 开源发布。

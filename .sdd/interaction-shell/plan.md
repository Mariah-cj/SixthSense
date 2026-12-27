# SixthSense v2.2 交互外壳设计方案（Plan）

> 对应契约：[spec.md](./spec.md) · 宪法约束：[constitution.md](../constitution.md)

## 1. 架构分层与数据流

```text
MCP Tools (sixthsense_mcp/server.py)
  ├─ sixthsense_inspect / sixthsense_locate_visual  ──► state="observing" (blue)
  ├─ sixthsense_act (auto/takeover/hybrid)          ──► state="controlling" (orange) + border + pill + reticle
  ├─ Esc hotkey / pill stop / tray stop             ──► state="paused" (red, >=1200ms) -> "idle" (green)
  └─ sixthsense_control (status/history/test_overlay/restart_shell)
                  │
                  ▼
      DesktopRuntime (action_runner.py)
         ├── ActionLog (action_log.py)     # thread-safe 100-item sanitized ring buffer
         ├── ControlOverlay (overlay.py)   # Tkinter glow border + top pill + click reticle + min_visible_ms
         └── SystemTray (tray.py)          # Win32 Shell_NotifyIconW + GDI 4-color icon + popup menu + log window
```

## 2. 模块职责与接口签名（4 个核心模块）

### 模块 1：`src/sixthsense_desktop/action_log.py`（新增）
- 职责：内存环形缓冲记录最近 `<= 100` 条桌面操作摘要，写入前统一经 `safety.contains_secret_literal` 与 `is_password` 脱敏。
- 对外接口：
  - `ActionRecord`（dataclass：`ts`, `state`, `mode`, `app`, `action`, `target`, `elapsed_ms`, `ok`, `detail`）
  - `ActionLog(maxlen: int = 100)`:
    - `record(*, state: str, mode: str, app: str, action: str, target: str = "", elapsed_ms: float = 0.0, ok: bool = True, detail: str = "", is_password: bool = False) -> ActionRecord`
    - `recent(limit: int = 20) -> list[dict[str, Any]]`
    - `count() -> int`
    - `clear() -> None`
  - 模块单例：`ACTION_LOG = ActionLog(maxlen=100)`

### 模块 2：`src/sixthsense_desktop/tray.py`（新增）
- 职责：纯 Win32 `ctypes`（`Shell_NotifyIconW` + GDI `CreateDIBSection` 动态四色圆环图标 + 隐藏消息窗口 `WndProc`）零依赖系统托盘，运行在独立守护线程中；右键菜单包含 4 项约定动作。
- 菜单项常量（可被单测直接校验）：
  - `TRAY_MENU_ITEMS = ("交还控制 (Esc)", "查看最近操作记录", "自检提示效果", "重新同步状态提示")`
- 对外接口：
  - `SystemTray(on_abort, on_show_log, on_test_overlay, on_restart_shell)`:
    - `ensure_started() -> bool`
    - `set_state(state: str, tooltip: str = "") -> None`
    - `is_alive() -> bool`
    - `state_info() -> dict[str, Any]`
    - `stop() -> None`
- 降级方案：在无桌面会话 / 非 Windows 环境或 `Shell_NotifyIconW` 返回失败时静默降级（`is_alive() == False`），绝不阻塞或崩溃主 MCP 服务。

### 模块 3：`src/sixthsense_desktop/overlay.py`（升级）
- 职责：管理互斥四态（`idle` / `observing` / `controlling` / `paused`）、更醒目的多层屏边呼吸光晕（`4 px` 核心 + `10 px` 中层 + `18 px` 外晕，适配深/浅背景）、顶部居中状态胶囊（含应用名、`[i/N]` 进度与 `交还控制 (Esc)` 按钮）、穿透且排除截屏的落点高亮准星（`flash_target`），以及 `min_visible_ms = 260` 短动作可见下限。
- 对外接口（保留全部既有方法兼容）：
  - `VALID_STATES = ("idle", "observing", "controlling", "paused")`
  - `ControlOverlay`:
    - `set_state(state: str, status_text: str = "") -> None`
    - `set_observing(status_text: str = "静默观察中") -> None`
    - `end_observing() -> None`
    - `begin_session(status_text: str = "SixthSense 控制中") -> None`（自动切为 `controlling` 并记录 `_shown_at`）
    - `flash_target(x: int, y: int, label: str = "", duration_ms: int = 260) -> dict[str, Any]`
    - `test_overlay(duration_ms: int = 1500) -> dict[str, Any]`
    - `restart_ui() -> None`
    - `end_session() -> None`（若处于 `controlling` 且显示不足 `260 ms`，通过队列延后 `hide` 以确保肉眼可辨）
    - `trigger_abort() -> None`（切 `paused`，红框/胶囊持续 `>= 1200 ms` 后回到 `idle`）
    - `session_info() -> dict[str, Any]`（新增 `state`、`tray_alive`、`overlay_visible`、`history_count`、`recent_reticles`）
    - `attach_tray(tray) -> None`（状态变更同步推给托盘，延迟 `< 150 ms`）
    - `show_log_window() -> None`（弹出只读 Tk 最近操作记录窗口）
- 窗口样式保障：仅在创建窗口时设置 `WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE`（边框与落点光圈加 `WS_EX_TRANSPARENT` 穿透）及 `WDA_EXCLUDEFROMCAPTURE`，`show` 时仅做 `deiconify` + `lift` + `SetWindowPos(HWND_TOPMOST, SWP_NOACTIVATE)` 避免反复重置样式引起 DWM 闪烁。

### 模块 4：`src/sixthsense_desktop/action_runner.py` & `src/sixthsense_mcp/server.py`（接线）
- `inspect` / `_run_ocr` / `locate_visual` 期间置 `observing`（结束后回退 `idle`），并写入 `ACTION_LOG`。
- `run_act`：
  - `session_started` 保证 `takeover` 与 `auto` 升级两条路径 `100%` 进入 `controlling`；
  - 每次前台鼠标/带坐标操作（`click`/`double_click`/`right_click`/`mouse_move`/`drag`/`scroll`/`type` 带坐标）前调用 `OVERLAY.flash_target(x, y, label=...)`；
  - 每步结果写入 `ACTION_LOG`（自动脱敏密码与密钥）。
- `sixthsense_control` 扩展 `action`：
  - `status`：返回 `state`、`in_control`、`tray_alive`、`overlay_visible`、`history_count` 等；
  - `history`：参数 `limit`（默认 `20`，夹紧 `[1, 100]`），返回最近操作记录；
  - `test_overlay`：触发 1.5s 非侵入式自检闪示（边框 + 胶囊 + 中心落点光圈，零真实键鼠输入）；
  - `restart_shell`：重启提示层并同步托盘。

## 3. 复用清单与风险降级

- **零新依赖**：仅用标准库 `ctypes` / `tkinter` / `collections.deque` / `threading` + 既有 `safety.py` 与 `pywin32`。
- **风险 1（托盘图标在无桌面会话 / CI 失败）**：`SystemTray.ensure_started()` 捕获异常并标记 `alive=False`，单测支持 mock 与真实创建双路径。
- **风险 2（DWM 多屏 DPI 缩放偏移）**：使用 `GetSystemMetrics` / `win32api.GetMonitorInfo` 物理像素或 `Tk` 逻辑坐标，并在 `overlay.py` 内做 `HWND_TOPMOST | SWP_NOACTIVATE` 保活。
- **风险 3（Tk 线程退出卡顿）**：窗口与轮询均在 daemon 线程运行；命令队列异常隔离，单条 UI 异常不影响 MCP 工具返回。

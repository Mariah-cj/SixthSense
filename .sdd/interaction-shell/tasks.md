# SixthSense v2.2 交互外壳任务拆解（Tasks）

> 对应方案：[plan.md](./plan.md) · 对应标准：[spec.md](./spec.md)

| 任务 ID | 任务描述 | 依赖 | 并行组 | 预估 | 绑定 AC | 验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | 新增 `action_log.py`（线程安全 100 条环缓冲 + 敏感文本/密码脱敏） | 无 | P1 | 2h | `AC-06` | `pytest tests/test_sixthsense_v22_shell.py -k action_log` |
| T2 | 新增 `tray.py`（Win32 `Shell_NotifyIconW` 四色动态图标 + 悬停文案 + 4 项右键菜单 + 优雅降级） | 无 | P1 | 3h | `AC-01`, `AC-03` | `pytest tests/test_sixthsense_v22_shell.py -k tray` + 本机托盘启动实测 |
| T3 | 升级 `overlay.py`（四态机、加宽三层呼吸光晕、带进度胶囊、`flash_target` 落点光圈、`min_visible_ms=260`、急停红闪 `>=1200ms`、只读日志窗口、挂载托盘） | T1, T2 | P2 | 4h | `AC-01`, `AC-04`, `AC-05` | `pytest tests/test_sixthsense_v22_shell.py -k overlay` + 实机 `test_overlay` 演示 |
| T4 | 接线 `action_runner.py` 与 `server.py`（`observing`/`controlling`/`paused`/`idle` 自动流转、每步落点光圈、脱敏日志写入、`control` 新增 `history`/`test_overlay`/`restart_shell`） | T3 | P3 | 3h | `AC-01`, `AC-02`, `AC-05`, `AC-06` | `pytest tests/test_sixthsense_v2_desktop.py tests/test_sixthsense_v22_shell.py` |
| T5 | 全量验收与发布（从 AC 反推测试、双传输握手检查、`pyproject.toml`/文档同步、提交并打 `v2.2.0` tag、更新豆包守护与反重力插件） | T4 | P4 | 2h | `AC-01`~`AC-07` | `pytest -q --tb=short` + `scripts/verify_mcp_transports.py` + `check_sdd_artifacts.py` |

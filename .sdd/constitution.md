# SixthSense 工程宪法（Constitution）

> 全项目不可违背的工程底线（≤ 12 条，每条均可在 1 分钟内通过命令或人工核验）。

1. **C1 · 单进程低开销底座**：所有桌面控制、视觉定位、音视频与经验库必须运行在单一 MCP 服务进程内，禁止重新引入跨进程 TCP/WebSocket 断链架构。验证：`sixthsense-mcp.exe --list-tools` 单进程正常输出全部工具且无子服务常驻端口（HTTP 模式除外）。
2. **C2 · 零模拟假执行**：禁止以 `dry-run` 伪造桌面点击/输入成功结果。验证：代码审查 `src/sixthsense_desktop/` 无静默跳过真实输入的模拟分支。
3. **C3 · 显存与线程红线**：本地视觉与音频推理默认遵循宿主机预算（GPU 显存 ≤ 7.5 GB、优先 ~4 GB 档位，FFmpeg/CPU 批量线程 ≤ 8，音频无 GPU 需求时走 CPU `int8`）。验证：检查 `audio.py` / `transcribe.py` / `video_studio.py` 线程上限配置及 `nvidia-smi`。
4. **C4 · 安全护栏永久不可绕过**：受保护进程（密码管理器、UAC、凭据界面、锁屏）、密码输入框与疑似明文密钥写入永久拒绝；不得绕过 Windows UIPI 或 CAPTCHA。验证：`pytest tests/test_sixthsense_v2_desktop.py tests/test_sixthsense_v2_mcp.py` 安全用例全绿。
5. **C5 · 零无提示前台接管（Zero Ghost Input）**：任何真实键鼠接管操作启动前必须同步进入可见控制态；严禁在无可见状态提示的情况下执行前台键鼠注入。验证：验收测试断言任意 `takeover` / 升级接管调用均触发 `begin_control_session` 与可见状态切换。
6. **C6 · 截图纯净与无焦点抢占**：所有提示边框、定位光圈与状态浮层必须排除出截屏画面且不抢夺目标窗口输入焦点（除用户主动点击“交还控制”或托盘菜单外）。验证：验证窗口扩展样式含无激活与穿透/排除截屏标记。
7. **C7 · 最小依赖原则**：桌面交互外壳优先复用系统原生能力与标准库，不引入重型 GUI 框架（如 Electron/Qt/PySide）或额外常驻进程。验证：核查 `pyproject.toml` 新增运行期依赖数为 `0`。
8. **C8 · 环境变量与多宿主无损兼容**：禁止篡改用户/系统级全局环境变量；多宿主配置修改前必须生成时间戳备份且不破坏既有 MCP 条目。验证：`git diff` 与 `install_multi_host_mcp.ps1` 备份逻辑。
9. **C9 · 确定性测试门禁**：任何版本发布前必须跑通全量单元测试与双传输（`stdio` + Bearer 鉴权 `streamable-http`）握手验证，严禁删除/放宽断言或跳过失败用例。验证：`pytest -q --tb=short` 与 `scripts/verify_mcp_transports.py` 退出码均为 `0`。
10. **C10 · Spec 先行与同步**：跨模块功能变更必须先更新 `.sdd/<feature>/spec.md`、`plan.md`、`tasks.md` 并通过校验，再修改业务代码。验证：运行 `check_sdd_artifacts.py` 退出码为 `0`。

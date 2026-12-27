# SixthSense M4 Windows 安全运维任务拆解（Tasks）

> 对应方案：[plan.md](./plan.md) · 对应标准：[spec.md](./spec.md)

| 任务 ID | 任务描述 | 依赖 | 并行组 | 预估 | 绑定 AC | 验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | 新增 `src/sixthsense_security/models.py` 与 `collectors.py`（强类型契约、Windows 只读注册表/端口/单次 PowerShell 采集与权限诚实降级） | 无 | P1 | 3h | `AC-01`, `AC-02`, `AC-05` | `pytest tests/test_sixthsense_v24_security.py -k "models or collector"` |
| T2 | 新增 `src/sixthsense_security/rules.py`（20 条 Win11 25H2/26H2 + CIS L1 规则评估、强脱敏清洗、健康评分与 Markdown 报告生成） | T1 | P2 | 4h | `AC-01`, `AC-02`, `AC-04`, `AC-05` | `pytest tests/test_sixthsense_v24_security.py -k "rules or sanitize"` |
| T3 | 新增 `src/sixthsense_security/guide.py` 与 `mcp_tools.py`（`dry_run=True` 默认只读加固/回滚计划、禁区拦截、白名单设置页导航、2 个全注解 MCP 工具注册） | T2 | P3 | 3h | `AC-03`, `AC-06` | `pytest tests/test_sixthsense_v24_security.py -k "guide or mcp"` |
| T4 | 接线 `server.py` / `schemas.py` / `overlay.py` / `pyproject.toml`（升级至 `v2.4.0`、工具数 `17 → 19` 同步更新门禁与既有测试断言） | T3 | P4 | 2h | `AC-06`, `AC-07` | `pytest -q --tb=short` + `scripts/verify_mcp_transports.py` |
| T5 | 从 AC 反推补齐 `tests/test_sixthsense_v24_security.py`，跑通官方 `@modelcontextprotocol/inspector` 19 工具复审 + 本机首次纯只读安全体检并提交打标 `v2.4.0` | T4 | P5 | 2h | `AC-01`~`AC-07` | `pytest` + `verify_mcp_transports.py` + `inspector` + 本机只读体检实测 |

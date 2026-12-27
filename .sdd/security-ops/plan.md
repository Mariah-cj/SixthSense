# SixthSense M4 Windows 安全运维模块系统设计（Plan）

> 对应规范：[spec.md](./spec.md) · 对应宪法：[constitution.md](../constitution.md)

## 1. 架构分层与数据流

遵循垂直切片原则新增 `src/sixthsense_security/`，完全复用现有单核 FastMCP 服务、共享 `OVERLAY` / `ACTION_LOG` 与 `safety.contains_secret_literal` 脱敏能力，零新增运行期依赖：

```
Agent Host (Antigravity / VS Code / Doubao / ...)
        │  MCP tools/call (sixthsense_security_audit / sixthsense_security_guide)
        ▼
src/sixthsense_security/mcp_tools.py   (Typed Pydantic 参数描述 + ToolAnnotations + OVERLAY observing 状态同步)
        │
        ├──▶ collectors.py   (Windows 原生只读采集：winreg / psutil / 单次批处理 PowerShell 只读查询 + 权限诚实降级)
        ├──▶ rules.py        (20 条对标 Win11 25H2/26H2 + CIS v4.0 L1 的纯函数规则评估 + 脱敏 + 评分汇总)
        └──▶ guide.py        (dry_run=True 默认只读加固方案 + 回滚方案生成 + 仅白名单 ms-settings URI 可选导航)
```

## 2. 模块划分与核心接口（4 个模块）

### 模块 1：`src/sixthsense_security/models.py`（强类型数据契约）
- 职责：定义 `SecurityFinding`、`SecurityAuditReport`、`RemediationStep`、`SecurityGuideReport` 等 Pydantic 模型，强制约束五态 `status`、五级 `severity`、三级 `workstation_impact` 与全部 10 个必填字段。
- 关键常量：`SECURITY_DOMAINS = ("defense", "network", "account", "asr", "audit", "workstation")`、`FORBIDDEN_TOPICS = ("powercfg", "power_plan", "hibernation", "credential_dump", "uac_bypass")`、`SAFE_SETTINGS_URIS` 白名单。

### 模块 2：`src/sixthsense_security/collectors.py`（纯只读系统信号采集器）
- 职责：以最小开销（目标总耗时 `< 4s`，硬上限 `< 15s`）收集只读系统快照，全部异常降级为 `None` / `requires_admin`，绝不报错中断体检。
- 接口：
  - `collect_system_snapshot(domains: tuple[str, ...] | None = None) -> dict[str, Any]`
  - `is_process_elevated() -> bool`
  - `_read_reg_value(hive: int, subkey: str, name: str) -> tuple[Any, str]`（返回 `(val, "ok"|"missing"|"access_denied")`）
  - `_collect_listening_ports() -> list[dict[str, Any]]`（复用 `psutil.net_connections(kind="inet")` 只读采集，识别 `0.0.0.0`/`::` 对外监听端口与 `127.0.0.1` 本地端口）
  - `_collect_powershell_readonly(domains: set[str]) -> dict[str, Any]`（仅在需要 Defender / Firewall / Update / LocalUser 等 WMI/CIM 只读信号时执行单次无写入 `-NoProfile` 查询，超时 `8s` 自动降级为 `requires_admin`）

### 模块 3：`src/sixthsense_security/rules.py`（基线规则引擎 + 脱敏 + 报告生成）
- 职责：实现 **20 条**纯函数规则（支持单元测试直接喂入模拟快照，完全与真机解耦），覆盖全部 6 大安全域，计算 `0–100` 健康分、过滤敏感字面量、生成简洁 Markdown 报告。
- 接口：
  - `evaluate_snapshot(snapshot: dict[str, Any], *, domains: list[str] | None = None) -> SecurityAuditReport`
  - `run_security_audit(*, domains: list[str] | None = None, include_markdown: bool = True) -> SecurityAuditReport`
  - `sanitize_security_text(text: str) -> str`（复用 `sixthsense_desktop.safety.contains_secret_literal` + 额外清理 `Bearer ...` / `sk-...` / `BEGIN ... PRIVATE KEY` / `password=...` 等字面量）

### 模块 4：`src/sixthsense_security/guide.py` + `mcp_tools.py`（可控加固规划与 MCP 注册）
- 职责：
  - `build_remediation_guide(rule_ids: list[str], *, dry_run: bool = True, confirm_open_settings: bool = False, snapshot: dict[str, Any] | None = None) -> SecurityGuideReport`
  - 严格默认 `dry_run=True`；若 `rule_ids` 包含未知 ID 或触及电源/凭据/UAC 绕过禁区，返回结构化拒绝条目；仅当 `dry_run=False` 且 `confirm_open_settings=True` 且该条规则具备白名单 `ms-settings:` URI 时，才通过 `os.startfile(uri)` 打开对应 Windows 设置页供用户核对（绝不自动改注册表、服务或防火墙）。
  - `register_security_tools(server: FastMCP) -> list[str]`：注册 `sixthsense_security_audit`（`readOnlyHint=True`）与 `sixthsense_security_guide`（`readOnlyHint=False, destructiveHint=False`），全部参数配备 `Annotated[..., Field(description=...)]`。

## 3. 20 条基线规则清单（覆盖 6 域）

- **defense（4 条）**：`DEF-01` Defender 实时保护、`DEF-02` 云端保护与防篡改、`DEF-03` 虚拟化安全/内存完整性（HVCI）、`DEF-04` Windows 防火墙三配置（Domain/Private/Public）
- **network（4 条）**：`NET-01` 遗留 TLS 1.0/1.1 禁用与 TLS 1.2/1.3、`NET-02` SMBv1 禁用与 SMB 加密/签名、`NET-03` NetBIOS over TCP/IP 禁用（25H2 新增）、`NET-04` 非回环对外监听端口暴露面
- **account（3 条）**：`ACC-01` UAC 启用与安全桌面提示（Admin Approval Mode）、`ACC-02` 来宾账户禁用与空密码限制、`ACC-03` 远程桌面（RDP）暴露与 NLA 强制要求
- **asr（3 条）**：`ASR-01` 攻击面缩减规则（含 25H2 PSExec/WMI `d1e49aac-...` 审计态检查）、`ASR-02` 禁用 IE11 COM 启动（25H2 基线）、`ASR-03` Mark of the Web（MotW）网络文件标记保留
- **audit（3 条）**：`AUD-01` 进程创建日志包含命令行（Event 4688，25H2 基线）、`AUD-02` 系统更新状态与待重启检查、`AUD-03` NTLM 审计可见性检查
- **workstation（3 条）**：`WKS-01` 开机自启项暴露面核查（HKCU/HKLM Run）、`WKS-02` 本地 SixthSense 共享守护进程回环绑定与 Token 鉴权核验、`WKS-03` 系统广告 ID 与隐私遥测开关检查

## 4. 风险与降级方案

| 风险 | 降级与兜底策略 |
| :--- | :--- |
| 非管理员进程无法读取部分 Defender/ASR/Firewall/Audit 策略 | 诚实返回 `status="requires_admin"`，注明需管理员核验，不假报 `pass`/`fail`，也不扣健康分（单独列出 `requires_admin_count`） |
| PowerShell CIM/Defender 查询偶发卡慢 | 单次合并脚本 + `8s` 硬超时；超时自动跳过并回退为纯 `winreg` + `psutil` 毫秒级采集 |
| 体检输出意外带出环境变量或命令行中的密钥 | 所有字符串字段统一经过 `sanitize_security_text()` 清洗，任何疑似密钥均替换为 `[REDACTED:secret]` |
| 工具数由 `17` 升级至 `19` 影响既有契约测试 | 同步更新 `server.py`、`scripts/mcp_probe_common.py` 与既有 `test_*` 中的 `17 → 19` 断言，确保全量回归 100% 绿灯 |

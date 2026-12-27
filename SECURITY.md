# Security Policy

## Architectural Guardrails

SixthSense interacts directly with your local Windows desktop and strictly enforces the following non-bypassable boundaries:

1. **Protected UI & OS Isolation**:
   - Password managers, Windows UAC prompts, credential UI, lock screens, and `IsPassword=True` inputs are permanently blocked.
   - SixthSense never attempts to bypass Windows UIPI (User Interface Privilege Isolation), CAPTCHAs, or payment confirmations.
2. **Loopback-Only Shared Daemon**:
   - The resident Core Daemon binds strictly to `127.0.0.1` and requires a per-launch 64-character random Bearer token (`~/.sixthsense/daemon.json`).
3. **Secret Redaction**:
   - Clipboard writes, in-memory `ACTION_LOG`, and security audit outputs automatically redact `sk-*`, `sk-proj-*`, `sk-ant-*`, `gh[pousr]_*`, `AKIA*`, `Bearer *`, and PEM private key headers.
4. **Read-Only Security Auditing**:
   - `sixthsense_security_audit` performs zero system mutations and never transmits host telemetry externally.
   - `sixthsense_security_guide` defaults to `dry_run=true` and permanently rejects requests touching power plans (`powercfg`), UAC bypass, or credential extraction.

## Reporting a Vulnerability

Please **do not** open public GitHub issues for security vulnerabilities. Report them privately via GitHub Security Advisories or directly to the repository maintainers with reproduction steps and affected version.

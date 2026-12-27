# Contributing to SixthSense

Thank you for contributing to **SixthSense**!

## Development Setup

```powershell
uv venv
uv pip install -e ".[all]"
```

## Engineering Guidelines

1. **Zero Hardcoded Local Paths**: Never commit machine-specific paths (`C:\Users\<name>`, custom drive letters, personal media folders). Use environment variables, `Path.home() / ".sixthsense"`, or `shutil.which`.
2. **Zero Ghost Input & Hard Guardrails**: Every foreground mouse/keyboard action must enter `controlling` state first; never weaken `safety.py` blocklists, secret redaction, or `dry_run=True` security defaults.
3. **Full MCP Schema Hygiene**: Every new MCP tool must declare `ToolAnnotations` and `Annotated[..., Field(description=...)]` on all parameters.
4. **Deterministic Verification Before PR**:
   ```powershell
   pytest -q --tb=short
   python scripts/verify_mcp_transports.py
   ```
   All tests—including `test_repo_has_zero_private_hardcoded_paths` and `test_ac06_mcp_19_tools_annotations_and_descriptions`—must pass with exit code `0`.

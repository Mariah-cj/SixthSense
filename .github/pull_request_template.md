## Summary

<!-- Describe what this PR changes and why. -->

## Verification Checklist

- [ ] `pytest -q --tb=short` passes locally on Windows
- [ ] `python scripts/verify_mcp_transports.py` passes (stdio + Streamable HTTP)
- [ ] Zero hardcoded local user paths, personal media paths, or secret literals (`test_repo_has_zero_private_hardcoded_paths` passes)
- [ ] No weakening of safety guardrails (password fields, UAC/UIPI, secret redaction, read-only security audit)
- [ ] Updated `CHANGELOG.md` / docs if user-facing behavior changed

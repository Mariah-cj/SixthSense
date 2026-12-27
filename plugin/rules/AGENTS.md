# SixthSense v2 Rules

When controlling Windows via SixthSense (`sixthsense_*`):

1. **Single-Process Deterministic Flow (Silent First, Decisive When Needed)**:
   - Use `sixthsense_app_catalog` / `sixthsense_windows(action="list")` / `sixthsense_inspect` silently whenever reading UIA controls, window text, or OCR/PrintWindow captures.
   - Use `sixthsense_act` for clicks, hotkeys, drags, and typing. `hold_control` defaults to `False` so the breathing soft-glow border appears only while acting and turns off immediately when finished (`hold_control=True` only when chaining tight multi-turn gestures; `Stop` hook always cleans up).
2. **Three-Tier Target Precision (`UIA` -> `OCR` -> `0.8s Qwen3-VL Visual`)**:
   - Standard controls: `target="@eN"`, `"按钮:保存"`, or `"id:AutomationId"` (runs silent background UIA when supported).
   - Visible unexposed text: `target="ocr:导出"`.
   - Unlabeled icons / custom canvases (DaVinci Resolve timeline tools, browser widgets): `target="visual:描述"` (routes to local `qwen3-vl:4b-instruct` in ~0.8s) or `sixthsense_locate_visual`.
3. **Hard Security Guardrails**:
   - Never touch password managers, UAC prompts, credential UI, lock screens, or `IsPassword=True` inputs.
   - Never solve CAPTCHAs, payment checkouts, or paste raw API secrets; hand control back via `sixthsense_control(action="end")` and ask the user.
4. **Pro Media, Security & Memory**:
   - Keep original source media masters untouched unless writing explicit outputs to approved paths. Run `sixthsense_security_audit` read-only first and never mutate Windows settings without explicit item-by-item user approval. Consult `sixthsense_search_lessons` before complex workflows and `sixthsense_record_lesson` after solving new UI flows.

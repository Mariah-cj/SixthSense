---
name: sixthsense-operator
description: Single-process Windows eye-hand operator (UIA + WinRT OCR + 0.8s local Qwen3-VL visual grounding + hybrid silent-first act & ocr+visual fallback), AV media studio (FFmpeg <=8 threads + local faster-whisper lyric/vocal cues + DaVinci Resolve CursorBridge), and self-learning lesson store.
---

# SixthSense v2.1 Operator Playbook

## 1. Choosing the Right Target Mode
- **Silent inspection**: `sixthsense_app_catalog`, `sixthsense_windows(action="list")`, `sixthsense_inspect(mode="uia"|"ocr"|"snapshot"|"all", include_text=false)`.
- **UI actions (`sixthsense_act`)**:
  - Named Windows / Edge / Electron controls: `target="@e3"` or `target="Button:Save"` or `target="id:SearchBox"`. Even inside mixed batches containing coordinates or `visual:`, UIA steps execute silently first (`hybrid_silent_first`) before lazy takeover.
  - Rendered text without UIA: `target="ocr:导出"`. For low-contrast/small web text, pass `ocr_fallback_visual=true` or use **`target="ocr+visual:未完成"`** to automatically fall back to local Qwen3-VL on OCR miss.
  - Unlabeled icons, video editor tools, custom-drawn canvas widgets: **`target="visual:底部红色录制按钮"`** (invokes local `qwen3-vl:4b-instruct` with `norm1000 -> physical px` mapping) or call `sixthsense_locate_visual` first.
  - Batch multiple steps + post-condition check cleanly in one call using `actions=[...]` and `verify_expect="any_change" | "title:..." | "ocr:..." | "text:..."`.
- **Overlay lifecycle**: By default `hold_control=False`, so the orange soft-glow edge border lights only when foreground takeover is actually needed and extinguishes as soon as `sixthsense_act` finishes. Pass `hold_control=True` across consecutive steps and end with `sixthsense_control(action="end")`.

## 2. Audio/Video, Local Whisper & DaVinci Resolve Workflow
1. Search prior experience first: `sixthsense_search_lessons(query="resolve ...")`.
2. Analyze media (zero GPU memory): `sixthsense_analyze_audio`, `sixthsense_analyze_visual`, `sixthsense_analyze_media`, and `sixthsense_plan_edit`.
3. Transcribe speech & lyrics locally: **`sixthsense_transcribe_media`** (`faster-whisper`, auto CUDA -> CPU `int8` fallback, returns word/line timestamps, `breath_gap`, `chorus_candidate`, and `keyword_hit` edit cues).
4. Run lossless clips / `-14 LUFS` audio mastering / DVC progress bar overlays / DaVinci Resolve `127.0.0.1:9876` CursorBridge commands via `sixthsense_video_studio`.
5. When a complex UI path is solved, save it via `sixthsense_record_lesson`.

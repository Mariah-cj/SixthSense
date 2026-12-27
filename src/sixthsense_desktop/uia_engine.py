"""Fast Windows UI Automation engine: semantic element discovery, refs (@e1..), target parsing & background patterns."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Any

import uiautomation as uia
import win32gui

from .ocr_engine import find_ocr_target, ocr_image
from .safety import inspect_action_safety
from .win32_input import capture_screen, capture_window_background, get_window_process_info, list_top_windows

INTERACTIVE_TYPES: frozenset[str] = frozenset(
    {
        "ButtonControl",
        "EditControl",
        "HyperlinkControl",
        "TabItemControl",
        "MenuItemControl",
        "ListItemControl",
        "ComboBoxControl",
        "CheckBoxControl",
        "RadioButtonControl",
        "TreeItemControl",
        "DataItemControl",
        "SplitButtonControl",
        "SliderControl",
        "DocumentControl",
    }
)

TEXT_CARRYING_TYPES: frozenset[str] = frozenset(
    {
        "TextControl",
        "HyperlinkControl",
        "ButtonControl",
        "ListItemControl",
        "TabItemControl",
        "MenuItemControl",
        "EditControl",
        "DocumentControl",
        "HeaderItemControl",
        "DataItemControl",
    }
)

TYPE_ALIASES: dict[str, str] = {
    "按钮": "ButtonControl", "button": "ButtonControl", "btn": "ButtonControl",
    "输入框": "EditControl", "文本框": "EditControl", "编辑框": "EditControl", "edit": "EditControl", "input": "EditControl",
    "链接": "HyperlinkControl", "超链接": "HyperlinkControl", "link": "HyperlinkControl", "hyperlink": "HyperlinkControl",
    "标签": "TabItemControl", "标签页": "TabItemControl", "tab": "TabItemControl", "tabitem": "TabItemControl",
    "菜单": "MenuItemControl", "菜单项": "MenuItemControl", "menuitem": "MenuItemControl", "menu": "MenuItemControl",
    "列表项": "ListItemControl", "listitem": "ListItemControl",
    "复选框": "CheckBoxControl", "checkbox": "CheckBoxControl",
    "单选框": "RadioButtonControl", "radio": "RadioButtonControl", "radiobutton": "RadioButtonControl",
    "下拉框": "ComboBoxControl", "combobox": "ComboBoxControl",
    "文本": "TextControl", "text": "TextControl",
    "文档": "DocumentControl", "document": "DocumentControl",
}

SHORT_TYPE_LABELS: dict[str, str] = {
    "ButtonControl": "Button",
    "EditControl": "Edit",
    "HyperlinkControl": "Link",
    "TabItemControl": "Tab",
    "MenuItemControl": "MenuItem",
    "ListItemControl": "ListItem",
    "ComboBoxControl": "ComboBox",
    "CheckBoxControl": "CheckBox",
    "RadioButtonControl": "Radio",
    "TreeItemControl": "TreeItem",
    "DataItemControl": "DataItem",
    "SplitButtonControl": "SplitBtn",
    "SliderControl": "Slider",
    "DocumentControl": "Document",
    "TextControl": "Text",
}


@dataclass
class ElementRecord:
    ref: str
    control_type: str
    short_type: str
    name: str
    automation_id: str
    value: str
    rect: tuple[int, int, int, int]
    center: tuple[int, int]
    hwnd: int
    is_password: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "ref": self.ref,
            "type": self.short_type,
            "name": self.name,
            "rect": list(self.rect),
            "center": list(self.center),
        }
        if self.automation_id:
            d["automation_id"] = self.automation_id
        if self.value and not self.is_password:
            d["value"] = self.value
        if self.is_password:
            d["is_password"] = True
        return d

    def format_compact(self) -> str:
        parts = [f"{self.ref} [{self.short_type}]"]
        if self.name:
            parts.append(f'"{self.name[:80]}"')
        if self.automation_id:
            parts.append(f"id={self.automation_id[:48]}")
        if self.is_password:
            parts.append("[PASSWORD]")
        elif self.value and self.value != self.name:
            parts.append(f'val="{self.value[:60]}"')
        parts.append(f"@({self.center[0]},{self.center[1]})")
        return " ".join(parts)


class ElementCache:
    def __init__(self) -> None:
        self.hwnd: int = 0
        self.by_ref: dict[str, ElementRecord] = {}
        self.records: list[ElementRecord] = []
        self.updated_at: float = 0.0

    def update(self, hwnd: int, records: list[ElementRecord]) -> None:
        self.hwnd = hwnd
        self.records = list(records)
        self.by_ref = {r.ref: r for r in records}
        self.updated_at = time.time()

    def get(self, ref: str) -> ElementRecord | None:
        key = ref.strip()
        if not key.startswith("@"):
            key = "@" + key
        return self.by_ref.get(key)


ELEMENT_CACHE = ElementCache()


def _safe_rect(ctrl: uia.Control) -> tuple[int, int, int, int] | None:
    try:
        r = ctrl.BoundingRectangle
        if r is None:
            return None
        l, t, ri, b = int(r.left), int(r.top), int(r.right), int(r.bottom)
        if ri <= l or b <= t:
            return None
        return l, t, ri, b
    except Exception:
        return None


def _safe_is_password(ctrl: uia.Control) -> bool:
    try:
        return bool(ctrl.IsPassword)
    except Exception:
        return False


def _safe_value(ctrl: uia.Control, ctrl_type: str, is_password: bool = False) -> str:
    if is_password or ctrl_type not in ("EditControl", "ComboBoxControl", "DocumentControl", "SliderControl"):
        return ""
    try:
        vp = ctrl.GetValuePattern()
        if vp is not None:
            val = vp.Value
            if val:
                return str(val).strip()[:200]
    except Exception:
        pass
    return ""


def _rect_intersects(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _get_root_control(hwnd: int | None) -> tuple[uia.Control, int, str, str]:
    target_hwnd = hwnd or win32gui.GetForegroundWindow()
    if not target_hwnd or not win32gui.IsWindow(target_hwnd):
        raise RuntimeError("未找到可用的目标窗口。")
    title = (win32gui.GetWindowText(target_hwnd) or "").strip()
    _, proc_name = get_window_process_info(target_hwnd)
    ctrl = uia.ControlFromHandle(target_hwnd)
    if ctrl is None:
        raise RuntimeError(f"无法通过 UI Automation 附加到窗口 hwnd={target_hwnd} ({title})。")
    return ctrl, int(target_hwnd), title, proc_name


def inspect_window(
    hwnd: int | None = None,
    max_elements: int = 160,
    max_depth: int = 24,
    include_text: bool = False,
    max_text_chars: int = 4000,
    time_budget: float = 2.0,
) -> dict[str, Any]:
    with uia.UIAutomationInitializerInThread():
        root, target_hwnd, title, proc_name = _get_root_control(hwnd)
        try:
            wl, wt, wr, wb = win32gui.GetWindowRect(target_hwnd)
            win_rect = (int(wl), int(wt), int(wr), int(wb))
        except Exception:
            win_rect = (-10000, -10000, 10000, 10000)

        t0 = time.monotonic()
        records: list[ElementRecord] = []
        seen_keys: set[tuple[str, str, int, int]] = set()
        text_chunks: list[str] = []
        text_len = 0
        last_text = ""
        truncated_by_budget = False

        queue: deque[tuple[uia.Control, int]] = deque([(root, 0)])
        visited = 0

        while queue:
            if time.monotonic() - t0 > time_budget:
                truncated_by_budget = True
                break
            if len(records) >= max_elements and (not include_text or text_len >= max_text_chars):
                break

            ctrl, depth = queue.popleft()
            visited += 1
            if visited > 3600:
                truncated_by_budget = True
                break

            try:
                ctrl_type = ctrl.ControlTypeName or ""
                is_offscreen = bool(ctrl.IsOffscreen)
            except Exception:
                continue

            rect = _safe_rect(ctrl)
            if depth > 2 and is_offscreen and ctrl_type not in ("PaneControl", "GroupControl", "DocumentControl"):
                continue
            if depth > 2 and rect is not None and not _rect_intersects(rect, win_rect):
                if ctrl_type not in ("PaneControl", "GroupControl", "DocumentControl", "TabControl"):
                    continue

            name = ""
            auto_id = ""
            try:
                name = (ctrl.Name or "").strip()
            except Exception:
                pass
            try:
                auto_id = (ctrl.AutomationId or "").strip()
            except Exception:
                pass

            if include_text and text_len < max_text_chars and ctrl_type in TEXT_CARRYING_TYPES:
                candidate_txt = ""
                if name and len(name) >= 1:
                    candidate_txt = name
                elif ctrl_type in ("EditControl", "DocumentControl"):
                    candidate_txt = _safe_value(ctrl, ctrl_type)
                if candidate_txt and candidate_txt != last_text:
                    if not (ctrl_type == "DocumentControl" and candidate_txt == title):
                        text_chunks.append(candidate_txt)
                        text_len += len(candidate_txt) + 1
                        last_text = candidate_txt

            if len(records) < max_elements and ctrl_type in INTERACTIVE_TYPES and rect is not None and not is_offscreen:
                w = rect[2] - rect[0]
                h = rect[3] - rect[1]
                is_useful = (w >= 8 and h >= 8) and ((ctrl_type != "DocumentControl") or bool(name))
                if is_useful and (name or auto_id or ctrl_type in ("EditControl", "ComboBoxControl")):
                    cx = (rect[0] + rect[2]) // 2
                    cy = (rect[1] + rect[3]) // 2
                    dedup_key = (ctrl_type, name[:40], cx // 6, cy // 6)
                    if dedup_key not in seen_keys:
                        seen_keys.add(dedup_key)
                        is_pwd = _safe_is_password(ctrl)
                        val = _safe_value(ctrl, ctrl_type, is_password=is_pwd)
                        ref = f"@e{len(records) + 1}"
                        records.append(
                            ElementRecord(
                                ref=ref,
                                control_type=ctrl_type,
                                short_type=SHORT_TYPE_LABELS.get(ctrl_type, ctrl_type.replace("Control", "")),
                                name=name[:120],
                                automation_id=auto_id[:80],
                                value=val,
                                rect=rect,
                                center=(cx, cy),
                                hwnd=target_hwnd,
                                is_password=is_pwd,
                            )
                        )

            if depth < max_depth:
                try:
                    children: list[tuple[uia.Control, int]] = []
                    child = ctrl.GetFirstChildControl()
                    child_count = 0
                    while child is not None and child_count < 120:
                        children.append((child, depth + 1))
                        child = child.GetNextSiblingControl()
                        child_count += 1
                    if ctrl_type == "DocumentControl" and auto_id == "RootWebArea":
                        for item in reversed(children):
                            queue.appendleft(item)
                    else:
                        queue.extend(children)
                except Exception:
                    pass

        ELEMENT_CACHE.update(target_hwnd, records)

        result: dict[str, Any] = {
            "hwnd": target_hwnd,
            "title": title,
            "process": proc_name,
            "window_rect": list(win_rect),
            "element_count": len(records),
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "truncated": truncated_by_budget,
            "elements": [r.to_dict() for r in records],
            "compact_lines": [r.format_compact() for r in records],
        }
        if include_text:
            joined = "\n".join(text_chunks)
            if len(joined) > max_text_chars:
                joined = joined[:max_text_chars] + "\n...[TRUNCATED]"
            result["text"] = joined
        return result


def parse_target_spec(target: str) -> tuple[str, str | None, str]:
    """Parse target expression into (kind, control_type_filter, value).

    Supported formats:
      - '@e12' or 'e12'             -> ('ref', None, '@e12')
      - 'id:NavBtn' or '#NavBtn'     -> ('id', None, 'NavBtn')
      - 'ocr:文本'                   -> ('ocr', None, '文本')
      - 'visual:视觉图标描述'         -> ('visual', None, '视觉图标描述')
      - 'uia:按钮:保存'              -> ('name', 'ButtonControl', '保存')
      - '按钮:保存' / '保存'         -> ('name', ..., ...)
    """
    raw = (target or "").strip()
    if not raw:
        raise ValueError("target 不能为空")

    low = raw.lower()
    if low.startswith("uia:"):
        raw = raw[4:].strip()
        low = raw.lower()

    if raw.startswith("@e") and raw[2:].isdigit():
        return "ref", None, raw
    if raw.startswith("e") and raw[1:].isdigit():
        return "ref", None, "@" + raw
    if raw.startswith("#"):
        return "id", None, raw[1:].strip()
    if low.startswith("id:"):
        return "id", None, raw[3:].strip()
    if low.startswith("ocr+visual:") or low.startswith("ocr_or_visual:"):
        return "ocr_or_visual", None, raw.split(":", 1)[1].strip()
    if low.startswith("ocr:"):
        return "ocr", None, raw[4:].strip()
    if low.startswith("visual:") or low.startswith("vlm:"):
        return "visual", None, raw.split(":", 1)[1].strip()

    for sep in (":", "："):
        if sep in raw:
            prefix, rest = raw.split(sep, 1)
            mapped = TYPE_ALIASES.get(prefix.strip().lower())
            if mapped:
                return "name", mapped, rest.strip()

    return "name", None, raw


def resolve_target(
    target: str,
    hwnd: int | None = None,
    time_budget: float = 1.6,
) -> tuple[ElementRecord | None, list[ElementRecord]]:
    kind, type_filter, value = parse_target_spec(target)
    if kind == "ref":
        rec = ELEMENT_CACHE.get(value)
        if rec is not None and (hwnd is None or rec.hwnd == hwnd):
            return rec, [rec]
        return None, []

    inspect_window(hwnd=hwnd, max_elements=220, max_depth=16, include_text=False, time_budget=time_budget)
    val_low = value.lower()
    exact: list[ElementRecord] = []
    partial: list[ElementRecord] = []

    for rec in ELEMENT_CACHE.records:
        if type_filter and rec.control_type != type_filter:
            continue
        if kind == "id":
            if rec.automation_id.lower() == val_low:
                exact.append(rec)
            elif val_low in rec.automation_id.lower():
                partial.append(rec)
        else:
            rname = rec.name.lower()
            if rname == val_low:
                exact.append(rec)
            elif val_low in rname:
                partial.append(rec)

    candidates = exact if exact else partial
    if not candidates:
        return None, []
    return candidates[0], candidates[:8]


def try_uia_set_value_at_point(x: int, y: int, text: str) -> bool:
    try:
        with uia.UIAutomationInitializerInThread():
            ctrl = uia.ControlFromPoint(x, y)
            if ctrl is None:
                return False
            vp = ctrl.GetValuePattern()
            if vp is not None:
                vp.SetValue(text)
                return True
    except Exception:
        pass
    return False


def inspect_control_at_point(x: int, y: int) -> tuple[bool, str]:
    try:
        with uia.UIAutomationInitializerInThread():
            ctrl = uia.ControlFromPoint(int(x), int(y))
            if ctrl is None:
                return False, ""
            is_pwd = _safe_is_password(ctrl)
            parts: list[str] = []
            for candidate in (ctrl, ctrl.GetParentControl()):
                if candidate is None:
                    continue
                try:
                    if _safe_is_password(candidate):
                        is_pwd = True
                    ctype = (candidate.ControlTypeName or "").strip()
                    cname = (candidate.Name or "").strip()
                    caid = (candidate.AutomationId or "").strip()
                    if ctype in ("WindowControl", "PaneControl", "DocumentControl") and candidate is not ctrl:
                        continue
                    if cname:
                        parts.append(cname[:80])
                    if caid:
                        parts.append(caid[:60])
                except Exception:
                    continue
            return is_pwd, " ".join(dict.fromkeys(parts))
    except Exception:
        return False, ""


def try_uia_focus_at_point(x: int, y: int) -> bool:
    try:
        with uia.UIAutomationInitializerInThread():
            ctrl = uia.ControlFromPoint(x, y)
            if ctrl is not None:
                ctrl.SetFocus()
                return True
    except Exception:
        pass
    return False


def _find_live_control_in_window(
    target: str,
    hwnd: int | None = None,
    time_budget: float = 1.8,
) -> tuple[uia.Control | None, ElementRecord | None, int]:
    kind, type_filter, value = parse_target_spec(target)
    ref_hint: ElementRecord | None = None

    if kind == "ref":
        ref_hint = ELEMENT_CACHE.get(value)
        if ref_hint is None:
            return None, None, 0
        if hwnd is None:
            hwnd = ref_hint.hwnd

    root, target_hwnd, _, _ = _get_root_control(hwnd)
    t0 = time.monotonic()
    queue: deque[tuple[uia.Control, int]] = deque([(root, 0)])
    visited = 0
    val_low = value.lower()
    best_partial: tuple[uia.Control, ElementRecord] | None = None

    while queue and visited < 3600 and (time.monotonic() - t0) < time_budget:
        ctrl, depth = queue.popleft()
        visited += 1
        try:
            ctype = ctrl.ControlTypeName or ""
            cname = (ctrl.Name or "").strip()
            caid = (ctrl.AutomationId or "").strip()
        except Exception:
            continue

        rect = _safe_rect(ctrl)
        matched_exact = False
        matched_partial = False

        if ref_hint is not None:
            if ctype == ref_hint.control_type:
                same_id = bool(ref_hint.automation_id) and (caid == ref_hint.automation_id)
                same_name = cname == ref_hint.name
                if same_id and same_name:
                    matched_exact = True
                elif same_name and rect is not None:
                    cx = (rect[0] + rect[2]) // 2
                    cy = (rect[1] + rect[3]) // 2
                    if abs(cx - ref_hint.center[0]) <= 24 and abs(cy - ref_hint.center[1]) <= 24:
                        matched_exact = True
                elif same_name and not best_partial:
                    matched_partial = True
        else:
            if not type_filter or ctype == type_filter:
                if kind == "id":
                    if caid.lower() == val_low:
                        matched_exact = True
                    elif val_low in caid.lower():
                        matched_partial = True
                else:
                    clow = cname.lower()
                    if clow == val_low:
                        matched_exact = True
                    elif val_low in clow:
                        matched_partial = True

        if matched_exact or matched_partial:
            r_box = rect or (ref_hint.rect if ref_hint else (0, 0, 0, 0))
            is_pwd = _safe_is_password(ctrl) or (ref_hint.is_password if ref_hint else False)
            rec = ElementRecord(
                ref=ref_hint.ref if ref_hint else "@live",
                control_type=ctype,
                short_type=SHORT_TYPE_LABELS.get(ctype, ctype.replace("Control", "")),
                name=cname[:120],
                automation_id=caid[:80],
                value=_safe_value(ctrl, ctype, is_password=is_pwd),
                rect=r_box,
                center=((r_box[0] + r_box[2]) // 2, (r_box[1] + r_box[3]) // 2),
                hwnd=target_hwnd,
                is_password=is_pwd,
            )
            if matched_exact:
                return ctrl, rec, target_hwnd
            if best_partial is None:
                best_partial = (ctrl, rec)

        if depth < 24:
            try:
                children: list[tuple[uia.Control, int]] = []
                child = ctrl.GetFirstChildControl()
                cc = 0
                while child is not None and cc < 120:
                    children.append((child, depth + 1))
                    child = child.GetNextSiblingControl()
                    cc += 1
                if ctype == "DocumentControl" and caid == "RootWebArea":
                    for item in reversed(children):
                        queue.appendleft(item)
                else:
                    queue.extend(children)
            except Exception:
                pass

    if best_partial is not None:
        return best_partial[0], best_partial[1], target_hwnd
    return None, None, target_hwnd


def try_background_uia_action(
    action: str,
    target: str = "",
    text: str = "",
    direction: str = "down",
    amount: int = 4,
    hwnd: int | None = None,
) -> dict[str, Any]:
    act = action.strip().lower()
    with uia.UIAutomationInitializerInThread():
        if act == "scroll" and not target:
            root, target_hwnd, _, _ = _get_root_control(hwnd)
            q: deque[tuple[uia.Control, int]] = deque([(root, 0)])
            visited = 0
            while q and visited < 600:
                c, d = q.popleft()
                visited += 1
                try:
                    sp = c.GetScrollPattern()
                    if sp is not None and (sp.VerticallyScrollable or sp.HorizontallyScrollable):
                        d_low = direction.lower()
                        steps = max(1, min(abs(int(amount)), 10))
                        no_amt = uia.ScrollAmount.NoAmount
                        v_amt = uia.ScrollAmount.SmallIncrement if d_low == "down" else (uia.ScrollAmount.SmallDecrement if d_low == "up" else no_amt)
                        h_amt = uia.ScrollAmount.SmallIncrement if d_low == "right" else (uia.ScrollAmount.SmallDecrement if d_low == "left" else no_amt)
                        for _ in range(steps):
                            sp.Scroll(h_amt, v_amt)
                        return {
                            "ok": True,
                            "action": "scroll",
                            "mode": "background_uia",
                            "pattern": "ScrollPattern",
                            "direction": direction,
                            "amount": steps,
                            "hwnd": target_hwnd,
                        }
                except Exception:
                    pass
                if d < 12:
                    try:
                        ch = c.GetFirstChildControl()
                        cc = 0
                        while ch is not None and cc < 60:
                            q.append((ch, d + 1))
                            ch = ch.GetNextSiblingControl()
                            cc += 1
                    except Exception:
                        pass
            return {"ok": False, "needs_takeover": True, "reason": "目标窗口未暴露后台 UIA ScrollPattern，需前台接管滚动。"}

        if not target:
            return {"ok": False, "needs_takeover": True, "reason": "未指定语义控件 target（纯坐标需前台接管模式）。"}

        ctrl, rec, target_hwnd = _find_live_control_in_window(target, hwnd=hwnd)
        if ctrl is None or rec is None:
            return {"ok": False, "needs_takeover": True, "reason": f"未在 UIA 树找到控件 {target!r}，需前台接管或视觉定位。"}

        desc = rec.format_compact()
        decision, category, s_reason = inspect_action_safety(
            {"action": act, "target": target, "text": text},
            is_password=rec.is_password,
            resolved_label=f"{rec.name} {rec.automation_id}",
        )
        if decision != "allow":
            return {
                "ok": False,
                "blocked_sensitive": True,
                "handback_to_user": True,
                "decision": decision,
                "category": category,
                "resolved": desc,
                "error": s_reason,
            }

        if act in ("left_click", "click", "invoke"):
            for pat_name, getter, invoker in (
                ("InvokePattern", lambda: ctrl.GetInvokePattern(), lambda p: p.Invoke()),
                ("TogglePattern", lambda: ctrl.GetTogglePattern(), lambda p: p.Toggle()),
                ("SelectionItemPattern", lambda: ctrl.GetSelectionItemPattern(), lambda p: p.Select()),
            ):
                try:
                    pat = getter()
                    if pat is not None:
                        invoker(pat)
                        return {"ok": True, "action": act, "mode": "background_uia", "pattern": pat_name, "resolved": desc}
                except Exception:
                    pass
            try:
                ecp = ctrl.GetExpandCollapsePattern()
                if ecp is not None:
                    if ecp.ExpandCollapseState == uia.ExpandCollapseState.Expanded:
                        ecp.Collapse()
                    else:
                        ecp.Expand()
                    return {"ok": True, "action": act, "mode": "background_uia", "pattern": "ExpandCollapsePattern", "resolved": desc}
            except Exception:
                pass
            try:
                lp = ctrl.GetLegacyIAccessiblePattern()
                if lp is not None and (lp.DefaultAction or "").strip():
                    lp.DoDefaultAction()
                    return {"ok": True, "action": act, "mode": "background_uia", "pattern": "LegacyIAccessible.DoDefaultAction", "resolved": desc}
            except Exception:
                pass
            return {"ok": False, "needs_takeover": True, "resolved": desc, "reason": "控件未暴露后台点击 UIA Pattern，需前台接管点击。"}

        if act in ("set_value", "type"):
            try:
                vp = ctrl.GetValuePattern()
                if vp is not None and not getattr(vp, "IsReadOnly", False):
                    vp.SetValue(text)
                    return {"ok": True, "action": act, "mode": "background_uia", "pattern": "ValuePattern", "chars": len(text), "resolved": desc}
            except Exception:
                pass
            try:
                lp = ctrl.GetLegacyIAccessiblePattern()
                if lp is not None:
                    lp.SetValue(text)
                    return {"ok": True, "action": act, "mode": "background_uia", "pattern": "LegacyIAccessible.SetValue", "chars": len(text), "resolved": desc}
            except Exception:
                pass
            return {"ok": False, "needs_takeover": True, "resolved": desc, "reason": "输入框不支持后台 UIA 赋值，需前台键鼠输入。"}

        return {"ok": False, "needs_takeover": True, "resolved": desc, "reason": f"动作 {act!r} 需要真实前台键鼠。"}


def check_wait_condition(until: str, hwnd: int | None = None, gone: bool = False) -> tuple[bool, str]:
    raw = (until or "").strip()
    if not raw:
        return True, "无条件等待完成"

    lower = raw.lower()
    matched = False
    detail = ""

    if lower.startswith("window:"):
        needle = raw[7:].strip().lower()
        for w in list_top_windows(include_minimized=True):
            if needle in w["title"].lower() or needle in w["process"].lower():
                matched = True
                detail = f"匹配窗口: {w['title']} ({w['process']})"
                break
    elif lower.startswith("text:"):
        needle = raw[5:].strip().lower()
        info = inspect_window(hwnd=hwnd, max_elements=80, max_depth=16, include_text=True, max_text_chars=6000, time_budget=1.2)
        haystack = (info.get("title", "") + "\n" + info.get("text", "")).lower()
        if needle in haystack:
            matched = True
            detail = f"窗口文字包含 '{raw[5:].strip()}'"
    elif lower.startswith("ocr:"):
        needle = raw[4:].strip()
        try:
            if hwnd and win32gui.IsWindow(hwnd) and not win32gui.IsIconic(hwnd):
                _, meta, pil_img, _ = capture_window_background(hwnd, max_width=1920)
            else:
                _, meta, pil_img = capture_screen(max_width=1920)
            ocr_res = ocr_image(
                pil_img,
                origin_x=meta.origin_x,
                origin_y=meta.origin_y,
                phys_width=meta.phys_width,
                phys_height=meta.phys_height,
            )
            match = find_ocr_target(needle, ocr_res)
            if match is not None:
                matched = True
                detail = f"OCR 识别匹配 {match.text!r} @{match.screen_center}"
        except Exception as e:
            detail = f"OCR 检测异常: {e}"
    else:
        expr = raw[7:].strip() if lower.startswith("target:") else raw
        rec, _ = resolve_target(expr, hwnd=hwnd, time_budget=1.0)
        if rec is not None:
            matched = True
            detail = f"找到控件 {rec.format_compact()}"

    satisfied = (not matched) if gone else matched
    return satisfied, detail or ("目标已消失" if (gone and satisfied) else f"等待条件: {raw}")

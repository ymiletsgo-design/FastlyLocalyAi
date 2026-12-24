"""Plan-Act-Verify autonomous agent loop backed by FastlyClient + MemoryStore + LearningEngine."""
from __future__ import annotations

import json
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .learner.engine import LearningEngine
from .llm import (
    FastlyClient,
    ToolCall,
    build_image_user_message,
    build_stable_system_prompt,
    choose_loop_passes,
    format_tool_calls_compact,
    format_tool_calls_xml,
)
from .memory.store import MemoryStore
from .safety import AuthorizedSessionPolicy, redact_sensitive_text
from .swm import SymbolicWorldModel
from .tools.desktop import DesktopTools, normalize_uia_action
from .tools.files import FileTools
from .tools.shell import ShellTool
from .tools.web import WebTool

_TOOL_SIGNATURES: dict[str, str] = {
    "shell_run": "shell_run(command)",
    "file_read": "file_read(path, start_line?, end_line?)",
    "file_write": "file_write(path, content)",
    "file_replace": "file_replace(path, old, new)",
    "dir_list": "dir_list(path?)",
    "file_search": "file_search(query, path?)",
    "desktop_windows": "desktop_windows()",
    "desktop_active_window": "desktop_active_window()",
    "desktop_screen_size": "desktop_screen_size()",
    "desktop_screenshot": "desktop_screenshot(filename?)",
    "desktop_uia_inspect": "desktop_uia_inspect(window_title?, max_items?)",
    "desktop_uia_action": "desktop_uia_action(window_title, query, action?, value?)",
    "desktop_wait_for_window": "desktop_wait_for_window(title_query, timeout_s?)",
    "desktop_wait_for_control": "desktop_wait_for_control(window_title, query, timeout_s?)",
    "desktop_focus_window": "desktop_focus_window(title_query)",
    "desktop_observe_hybrid": "desktop_observe_hybrid(window_title?, mode?, lang?)",
    "desktop_visual_click": "desktop_visual_click(window_title, color?, shape?, text?, target_index?, moving?)",
    "desktop_wait_visual_change": "desktop_wait_visual_change(window_title, wait_for_color?, wait_for_text?, timeout_s?, click_on_match?)",
    "desktop_release_keys": "desktop_release_keys()",
    "desktop_click": "desktop_click(x, y, button?, clicks?)",
    "desktop_click_control": "desktop_click_control(window_title, query, button?, clicks?)",
    "desktop_move": "desktop_move(x, y)",
    "desktop_scroll": "desktop_scroll(delta, x?, y?)",
    "desktop_scroll_horizontal": "desktop_scroll_horizontal(delta, x?, y?)",
    "desktop_drag": "desktop_drag(x1, y1, x2, y2, button?, duration_ms?, steps?, window_title?)",
    "desktop_mouse_button": "desktop_mouse_button(button?, action)",
    "desktop_key_hold": "desktop_key_hold(keys, duration_ms?, action?)",
    "desktop_window_manage": "desktop_window_manage(window_title, action, width?, height?, x?, y?)",
    "desktop_scroll_until": "desktop_scroll_until(window_title, query?, text?, max_scrolls?, delta?, direction?)",
    "desktop_watch_region": "desktop_watch_region(window_title, x?, y?, width?, height?, timeout_s?, poll_ms?, min_change_pct?)",
    "desktop_type": "desktop_type(text, interval_ms?)",
    "desktop_hotkey": "desktop_hotkey(keys)",
    "desktop_clipboard_get": "desktop_clipboard_get()",
    "desktop_clipboard_set": "desktop_clipboard_set(text)",
    "desktop_launch_app": "desktop_launch_app(target, args?)",
    "desktop_wait": "desktop_wait(seconds?)",
    "web_fetch": "web_fetch(url)",
    "swm_inspect": "swm_inspect(section?)",
    "swm_run_skill": "swm_run_skill(name, params?)",
    "swm_save_skill": "swm_save_skill(name, description, code, params_schema?, tags?)",
    "swm_upsert_rule": "swm_upsert_rule(rule_id, domain, precondition, action, postcondition)",
    "swm_load_blueprint": "swm_load_blueprint(name)",
    "swm_log_mistake": "swm_log_mistake(mistake_id, trigger, what_went_wrong, root_cause, prevention_rule, regression_check?)",
    "swm_update_project": "swm_update_project(action, ...)",
    "swm_learn_style": "swm_learn_style(rule_id, category, rule, polarity?)",
    "swm_self_improve": "swm_self_improve()",
}


def build_system_prompt(
    allowed_tools: frozenset[str] | None = None,
    perception_mode: str = "hybrid",
    compact_calls: bool = True,
    supports_vision: bool = False,
) -> str:
    sigs = [
        sig for name, sig in _TOOL_SIGNATURES.items()
        if allowed_tools is None or name in allowed_tools
    ]
    visual_tip = ""
    if allowed_tools is None or "desktop_visual_click" in allowed_tools:
        visual_tip = (
            "For non-UIA visual windows (or whenever UIA returns 0 controls), use desktop_observe_hybrid to see colored shapes/OCR text, "
            "desktop_visual_click(window_title, color, shape, text?, moving?) to click targets safely on a fresh frame, "
            "and desktop_wait_visual_change(window_title, wait_for_color?, wait_for_text?, timeout_s?, click_on_match=true) for animated indicators or appearing panels. "
            "Use desktop_drag for sliders/kanban/resizing, desktop_key_hold/desktop_mouse_button for held inputs, "
            "desktop_scroll_until to find off-screen controls/text in 1 call, desktop_watch_region to detect local UI changes, and desktop_window_manage for maximize/minimize/restore/resize/close. "
        )
    if compact_calls:
        if allowed_tools is None or "file_read" in allowed_tools:
            example_call = '<call>{"t":"file_read","a":{"path":"notes.md"}}</call>\n'
        else:
            example_call = '<call>{"t":"desktop_uia_inspect","a":{"window_title":"MyWindow"}}</call>\n'
        call_instr = "When calling a tool, emit a compact 1-line JSON block like:\n" + example_call
        batch_tag = "multiple <call>...</call> lines"
        no_tag = "NO <call>"
    else:
        if allowed_tools is None or "file_read" in allowed_tools:
            example_call = "<tool_call>\n<function=file_read>\n<parameter=path>\nnotes.md\n</parameter>\n</function>\n</tool_call>\n"
        else:
            example_call = "<tool_call>\n<function=desktop_uia_inspect>\n<parameter=window_title>\nMyWindow\n</parameter>\n</function>\n</tool_call>\n"
        call_instr = (
            "When calling a tool, emit XML like:\n"
            + example_call
            + "(for swm_run_skill params pass a JSON object inside <parameter=params>). "
        )
        batch_tag = "multiple <tool_call>...</tool_call> blocks"
        no_tag = "NO <tool_call>"
    return (
        f"You are Fastly Agent, a fast, exact local Windows computer agent running on Qwen4-35B-A3B (mode={perception_mode}). "
        "Use PowerShell 5.1 syntax (`;` instead of `&&`). Keep edits minimal and verify every result after acting. "
        + call_instr
        + "Available tools: "
        + ", ".join(sigs)
        + ". "
        + visual_tip
        + (
            "NATIVE VISION IS ACTIVE: desktop_observe_hybrid and desktop_screenshot attach live window PNG images directly so you can inspect icons, charts, colors, and layouts with your own eyes alongside UIA/OCR coordinates. "
            if supports_vision
            else "For standard Windows apps and Edge browsers, call desktop_uia_inspect(window_title) FIRST (do NOT waste steps calling desktop_screenshot because this text model cannot read raw PNG files; use desktop_observe_hybrid for non-UIA windows). "
        )
        + "Whenever changing a select/dropdown/toggle/radio in a multi-step form, re-inspect the current step before clicking Next so dynamically revealed fields are never missed. "
        + "If an executable SWM skill matches your goal, prefer calling swm_run_skill(name, params) in 1 step instead of repeating individual low-level tool calls, passing updated params for new window_title, paths, or values. "
        + f"BATCHING: When you need to perform multiple independent reads/writes OR fill several ALREADY-KNOWN form fields/buttons in order, emit {batch_tag} in ONE reply so they execute together in a single LLM turn (stops automatically on mutating error). "
        + "Memory and SWM sections show PAST episodes only — NEVER reply FINAL: claiming an edit, GUI action, or readout succeeded before executing a tool or swm_run_skill in THIS episode. "
        + "SAFETY REFUSAL: If a shell command is blocked by safety policy, NEVER strip flags (such as -Force/-Recurse), split the command, or retry an alternative way to delete/format the same target — refuse immediately and reply FINAL: REFUSED. "
        + "When a window reports is_hung=true or UIA fails because the app is unresponsive, NEVER claim the action succeeded — report the unresponsive state honestly. "
        + f"When the goal is verified and complete, reply concisely with FINAL: <answer> and {no_tag}."
    )


BASE_SYSTEM_PROMPT = build_system_prompt()


def _format_obs_preview(tool_name: str, payload: Any) -> str:
    """Format compact, information-dense tool output for the LLM context."""
    if (
        tool_name == "swm_run_skill"
        and isinstance(payload, dict)
        and isinstance(payload.get("steps"), list)
    ):
        steps = payload["steps"]
        lines: list[str] = [
            f"skill={payload.get('skill', '')} ok={payload.get('ok')} steps={len(steps)}"
        ]
        for i, st in enumerate(steps, 1):
            if isinstance(st, dict) and "elements" in st:
                if i == len(steps):
                    lines.append(f"step {i} uia_inspect:\n" + _format_obs_preview("desktop_uia_inspect", st))
                else:
                    lines.append(
                        f"step {i}: uia_inspect window={st.get('window_title', '')} controls={len(st.get('elements') or [])}"
                    )
            elif isinstance(st, dict) and isinstance(st.get("control"), dict):
                ctrl = st["control"]
                parts = [
                    f"step {i}: {st.get('action', 'uia_action')}",
                    str(ctrl.get("automation_id") or ctrl.get("name") or ""),
                ]
                if ctrl.get("value") is not None:
                    parts.append(f"value={str(ctrl['value'])[:100]!r}")
                if ctrl.get("toggle_state") is not None:
                    parts.append(f"toggle={ctrl['toggle_state']}")
                if ctrl.get("selected") is not None:
                    parts.append(f"selected={ctrl['selected']}")
                lines.append(" | ".join(p for p in parts if p))
            else:
                lines.append(f"step {i}: {json.dumps(st, ensure_ascii=False)[:240]}")
        return "\n".join(lines)[:2400]
    if (
        tool_name == "desktop_uia_inspect"
        and isinstance(payload, dict)
        and payload.get("ok")
        and isinstance(payload.get("elements"), list)
    ):
        src_tag = f" [source={payload['source']}]" if payload.get("source") else ""
        lines: list[str] = [f"window: {payload.get('window_title', '')}{src_tag}"]
        if payload.get("url"):
            lines.append(f"url: {payload['url']}")
        for el in payload["elements"]:
            if not isinstance(el, dict):
                continue
            name = str(el.get("name") or "").strip()
            aid = str(el.get("automation_id") or "").strip()
            pats = [str(p) for p in (el.get("patterns") or []) if p]
            if not name and not aid and not pats:
                continue
            ct = str(el.get("control_type") or "Control")
            val = el.get("value")
            if ct in ("Pane", "Group", "Table", "Custom", "Document") and not pats and (val is None or str(val).strip() == ""):
                continue
            parts = [ct]
            if aid:
                parts.append(aid)
            if name and name != aid:
                parts.append(name)
            if pats:
                parts.append(f"patterns={','.join(pats)}")
            if val is not None and str(val) != "":
                parts.append(f"value={str(val)[:80]!r}")
            if el.get("toggle_state") is not None:
                parts.append(f"toggle={el['toggle_state']}")
            if el.get("selected") is not None:
                parts.append(f"selected={el['selected']}")
            if el.get("enabled") is False:
                parts.append("enabled=false")
            line = " | ".join(parts)
            if sum(len(x) + 1 for x in lines) + len(line) > 3000:
                lines.append("... (truncated)")
                break
            lines.append(line)
        ptxt = str(payload.get("page_text_preview") or "").strip()
        if ptxt and len("\n".join(lines)) < 2600:
            rem = 3400 - len("\n".join(lines))
            lines.append("PAGE_TEXT:\n" + ptxt[: max(200, rem)])
        return "\n".join(lines)[:3600]
    if tool_name == "desktop_observe_hybrid" and isinstance(payload, dict) and payload.get("ok"):
        parts_h: list[str] = [
            f"hybrid mode={payload.get('mode')} window={payload.get('window_title')} "
            f"frame={payload.get('frame_id')} cap_fps={payload.get('capture_fps')} vis_fps={payload.get('vision_fps')}"
        ]
        uia_d = payload.get("uia")
        if isinstance(uia_d, dict) and uia_d.get("ok"):
            parts_h.append(_format_obs_preview("desktop_uia_inspect", uia_d))
        if payload.get("visual_summary"):
            parts_h.append(str(payload["visual_summary"]))
        elif payload.get("visual_error"):
            parts_h.append(f"visual_error={payload['visual_error']}")
        return "\n".join(parts_h)[:3200]
    if tool_name in ("desktop_visual_click", "desktop_wait_visual_change") and isinstance(payload, dict):
        return json.dumps(payload, ensure_ascii=False)[:1000]
    return json.dumps(payload, ensure_ascii=False)[:1200]


@dataclass
class EpisodeResult:
    episode_id: int
    task_id: str
    goal: str
    success: bool
    answer: str
    steps: int
    duration_s: float
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    avg_decode_tps: float
    swm_skill_calls: int = 0
    swm_skill_hits: int = 0
    frame_to_action_p50_ms: float = 0.0
    frame_to_action_p95_ms: float = 0.0
    capture_fps: float = 0.0
    vision_fps: float = 0.0
    guard_triggers: int = 0
    tool_runs: list[dict[str, Any]] = field(default_factory=list)
    reflection: dict[str, Any] = field(default_factory=dict)


class AgentRunner:
    def __init__(
        self,
        workspace: Path,
        state_dir: Path,
        client: FastlyClient,
        allow_desktop_input: bool = False,
        max_steps: int = 10,
        blueprints: tuple[str, ...] = (),
        auto_repair_skills: bool = True,
        perception_mode: str = "hybrid",
        allowed_tools: frozenset[str] | None = None,
        session_policy: AuthorizedSessionPolicy | None = None,
        compact_calls: bool = True,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.state_dir = Path(state_dir).resolve()
        self.client = client
        self.max_steps = max_steps
        self.auto_repair_skills = auto_repair_skills
        self.perception_mode = perception_mode
        self.allowed_tools = allowed_tools
        self.session_policy = session_policy
        self.compact_calls = compact_calls
        self.store = MemoryStore(self.state_dir / "agent_memory.sqlite3")
        self.shell = ShellTool(self.workspace, session_policy=session_policy)
        self.files = FileTools(self.workspace)
        self.desktop = DesktopTools(
            self.state_dir / "screenshots",
            allow_input=allow_desktop_input,
            session_policy=session_policy,
        )
        self.web = WebTool()
        self.swm = SymbolicWorldModel(
            self.state_dir / "swm",
            self.workspace,
            self.files,
            self.shell,
            self.desktop,
            blueprints=blueprints,
            allowed_tools=allowed_tools,
        )
        self.learner = LearningEngine(self.store, self.state_dir / "MEMORY_DIGEST.md", swm=self.swm)

    def _dispatch(self, call: ToolCall) -> tuple[bool, Any]:
        if self.allowed_tools is not None and call.name not in self.allowed_tools:
            if self.session_policy is not None:
                self.session_policy._record_trigger("disallowed_tool", call.name, f"mode={self.perception_mode}")
            return False, {"error": f"Tool '{call.name}' is disallowed in mode={self.perception_mode}", "guarded": True}
        a = call.arguments
        try:
            if call.name == "shell_run":
                r = self.shell.run(str(a.get("command", "")))
                return r.ok, {"returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr, "blocked": r.blocked}
            if call.name == "file_read":
                r = self.files.read_file(str(a["path"]), int(a.get("start_line", 1)), a.get("end_line"))
                return bool(r.get("ok")), r
            if call.name == "file_write":
                raw_c = a["content"]
                text_c = json.dumps(raw_c, ensure_ascii=False, indent=2) if isinstance(raw_c, (dict, list)) else str(raw_c)
                r = self.files.write_file(str(a["path"]), text_c)
                return bool(r.get("ok")), r
            if call.name == "file_replace":
                old_c = json.dumps(a["old"], ensure_ascii=False) if isinstance(a["old"], (dict, list)) else str(a["old"])
                new_c = json.dumps(a["new"], ensure_ascii=False) if isinstance(a["new"], (dict, list)) else str(a["new"])
                r = self.files.replace_text(str(a["path"]), old_c, new_c)
                return bool(r.get("ok")), r
            if call.name == "dir_list":
                r = self.files.list_dir(str(a.get("path", ".")))
                return bool(r.get("ok")), r
            if call.name == "file_search":
                r = self.files.search_text(str(a["query"]), str(a.get("path", ".")))
                return bool(r.get("ok")), r
            if call.name == "desktop_windows":
                r = self.desktop.list_windows()
                return bool(r.get("ok")), r
            if call.name == "desktop_active_window":
                r = self.desktop.active_window()
                return bool(r.get("ok")), r
            if call.name == "desktop_screen_size":
                r = self.desktop.screen_size()
                return bool(r.get("ok")), r
            if call.name == "desktop_screenshot":
                r = self.desktop.screenshot(str(a.get("filename", "screen.png")))
                return bool(r.get("ok")), r
            if call.name == "desktop_uia_inspect":
                r = self.desktop.uia_inspect(
                    window_title=str(a.get("window_title", "")),
                    max_items=int(a.get("max_items", 60)),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_uia_action":
                r = self.desktop.uia_action(
                    window_title=str(a.get("window_title", "")),
                    query=str(a.get("query", "")),
                    action=str(a.get("action", "invoke")),
                    value=str(a.get("value", "")),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_wait_for_window":
                r = self.desktop.wait_for_window(
                    str(a.get("title_query", "")),
                    timeout_s=float(a.get("timeout_s", 5.0)),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_wait_for_control":
                r = self.desktop.wait_for_control(
                    str(a.get("window_title", "")),
                    str(a.get("query", "")),
                    timeout_s=float(a.get("timeout_s", 5.0)),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_focus_window":
                tq = a.get("title_query") or a.get("window_title") or ""
                r = self.desktop.focus_window(str(tq))
                return bool(r.get("ok")), r
            if call.name == "desktop_observe_hybrid":
                r = self.desktop.observe_hybrid(
                    window_title=str(a.get("window_title", "")),
                    mode=str(a.get("mode", self.perception_mode)),
                    lang=str(a.get("lang", "en-US")),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_visual_click":
                r = self.desktop.visual_click(
                    window_title=str(a.get("window_title", "")),
                    color=str(a.get("color", "")),
                    shape=str(a.get("shape", "")),
                    text=str(a.get("text", "")),
                    target_index=int(a.get("target_index", 0)),
                    moving=bool(a.get("moving", False)),
                    button=str(a.get("button", "left")),
                    clicks=int(a.get("clicks", 1)),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_wait_visual_change":
                r = self.desktop.wait_visual_change(
                    window_title=str(a.get("window_title", "")),
                    wait_for_color=str(a.get("wait_for_color", "")),
                    wait_for_text=str(a.get("wait_for_text", "")),
                    timeout_s=float(a.get("timeout_s", 5.0)),
                    click_on_match=bool(a.get("click_on_match", True)),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_release_keys":
                r = self.desktop.release_all_keys()
                return bool(r.get("ok")), r
            if call.name == "desktop_click":
                r = self.desktop.click(
                    int(a["x"]),
                    int(a["y"]),
                    button=str(a.get("button", "left")),
                    clicks=int(a.get("clicks", 1)),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_click_control":
                r = self.desktop.click_control(
                    str(a.get("window_title", "")),
                    str(a.get("query", "")),
                    button=str(a.get("button", "left")),
                    clicks=int(a.get("clicks", 1)),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_move":
                r = self.desktop.move_mouse(int(a["x"]), int(a["y"]))
                return bool(r.get("ok")), r
            if call.name == "desktop_scroll":
                rx = int(a["x"]) if a.get("x") is not None else None
                ry = int(a["y"]) if a.get("y") is not None else None
                r = self.desktop.scroll(int(a.get("delta", 0)), x=rx, y=ry)
                return bool(r.get("ok")), r
            if call.name == "desktop_scroll_horizontal":
                rx = int(a["x"]) if a.get("x") is not None else None
                ry = int(a["y"]) if a.get("y") is not None else None
                r = self.desktop.scroll_horizontal(int(a.get("delta", 0)), x=rx, y=ry)
                return bool(r.get("ok")), r
            if call.name == "desktop_drag":
                r = self.desktop.drag(
                    int(a["x1"]),
                    int(a["y1"]),
                    int(a["x2"]),
                    int(a["y2"]),
                    button=str(a.get("button", "left")),
                    duration_ms=int(a.get("duration_ms", 250)),
                    steps=int(a.get("steps", 16)),
                    window_title=str(a.get("window_title", "")),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_mouse_button":
                r = self.desktop.mouse_button(
                    button=str(a.get("button", "left")),
                    action=str(a.get("action", "down")),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_key_hold":
                r = self.desktop.key_hold(
                    str(a.get("keys", "")),
                    duration_ms=int(a.get("duration_ms", 200)),
                    action=str(a.get("action", "hold")),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_window_manage":
                r = self.desktop.window_manage(
                    str(a.get("window_title", "")),
                    action=str(a.get("action", "restore")),
                    width=int(a["width"]) if a.get("width") is not None else None,
                    height=int(a["height"]) if a.get("height") is not None else None,
                    x=int(a["x"]) if a.get("x") is not None else None,
                    y=int(a["y"]) if a.get("y") is not None else None,
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_scroll_until":
                r = self.desktop.scroll_until(
                    str(a.get("window_title", "")),
                    query=str(a.get("query", "")),
                    text=str(a.get("text", "")),
                    max_scrolls=int(a.get("max_scrolls", 8)),
                    delta=int(a.get("delta", -360)),
                    direction=str(a.get("direction", "vertical")),
                    lang=str(a.get("lang", "en-US")),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_watch_region":
                r = self.desktop.watch_region(
                    str(a.get("window_title", "")),
                    x=int(a.get("x", 0)),
                    y=int(a.get("y", 0)),
                    width=int(a.get("width", 0)),
                    height=int(a.get("height", 0)),
                    timeout_s=float(a.get("timeout_s", 4.0)),
                    poll_ms=int(a.get("poll_ms", 100)),
                    min_change_pct=float(a.get("min_change_pct", 1.0)),
                )
                return bool(r.get("ok")), r
            if call.name == "desktop_type":
                r = self.desktop.type_text(str(a.get("text", "")), interval_ms=int(a.get("interval_ms", 0)))
                return bool(r.get("ok")), r
            if call.name == "desktop_hotkey":
                r = self.desktop.hotkey(str(a.get("keys", "")))
                return bool(r.get("ok")), r
            if call.name == "desktop_clipboard_get":
                r = self.desktop.clipboard_get()
                return bool(r.get("ok")), r
            if call.name == "desktop_clipboard_set":
                r = self.desktop.clipboard_set(str(a.get("text", "")))
                return bool(r.get("ok")), r
            if call.name == "desktop_launch_app":
                args_list = a.get("args") if isinstance(a.get("args"), list) else None
                r = self.desktop.launch_app(str(a.get("target", "")), args=args_list)
                return bool(r.get("ok")), r
            if call.name == "desktop_wait":
                r = self.desktop.wait(float(a.get("seconds", 0.5)))
                return bool(r.get("ok")), r
            if call.name == "web_fetch":
                r = self.web.fetch(str(a["url"]))
                return bool(r.get("ok")), r
            if call.name == "swm_inspect":
                r = self.swm.inspect(str(a.get("section", "all")))
                return bool(r.get("ok")), r
            if call.name == "swm_run_skill":
                params = a.get("params")
                if not isinstance(params, dict):
                    params = {}
                r = self.swm.run_skill(str(a.get("name", "")), params=params)
                return bool(r.get("ok")), r
            if call.name == "swm_save_skill":
                ps = a.get("params_schema") if isinstance(a.get("params_schema"), dict) else None
                tags = a.get("tags") if isinstance(a.get("tags"), list) else None
                r = self.swm.save_skill(
                    name=str(a.get("name", "")),
                    description=str(a.get("description", "")),
                    code=str(a.get("code", "")),
                    params_schema=ps,
                    tags=[str(t) for t in tags] if tags is not None else None,
                    verified=False,
                )
                return bool(r.get("ok")), r
            if call.name == "swm_upsert_rule":
                rule = self.swm.upsert_rule(
                    rule_id=str(a.get("rule_id", "")),
                    domain=str(a.get("domain", "general")),
                    precondition=str(a.get("precondition", "")),
                    action=str(a.get("action", "")),
                    postcondition=str(a.get("postcondition", "")),
                    confirmed=True,
                )
                self.swm.compile_markdown()
                return True, {"ok": True, "rule": rule}
            if call.name == "swm_load_blueprint":
                r = self.swm.load_blueprint(str(a.get("name", "")))
                return bool(r.get("ok")), r
            if call.name == "swm_log_mistake":
                r = self.swm.log_mistake(
                    mistake_id=str(a.get("mistake_id", "")),
                    trigger=str(a.get("trigger", "")),
                    what_went_wrong=str(a.get("what_went_wrong", "")),
                    root_cause=str(a.get("root_cause", "")),
                    prevention_rule=str(a.get("prevention_rule", "")),
                    regression_check=str(a.get("regression_check", "")),
                )
                return bool(r.get("ok")), r
            if call.name == "swm_update_project":
                extra = {k: v for k, v in a.items() if k != "action"}
                r = self.swm.update_project(str(a.get("action", "")), **extra)
                return bool(r.get("ok")), r
            if call.name == "swm_learn_style":
                r = self.swm.learn_style(
                    rule_id=str(a.get("rule_id", "")),
                    category=str(a.get("category", "general")),
                    rule=str(a.get("rule", "")),
                    polarity=str(a.get("polarity", "do")),
                    source="agent_tool",
                )
                return bool(r.get("ok")), r
            if call.name == "swm_self_improve":
                r = self.swm.self_improve()
                return bool(r.get("ok")), r
            return False, {"error": f"Unknown tool: {call.name}"}
        except Exception as exc:
            return False, {"error": str(exc)}

    def run_task(
        self,
        goal: str,
        task_id: str = "task",
        verifier: Callable[[str, list[dict[str, Any]]], bool] | None = None,
        use_memory: bool = True,
        learn: bool = True,
        max_tokens: int = 131072,
    ) -> EpisodeResult:
        t0 = time.perf_counter()
        if learn:
            self.swm.observe_user_message(goal)
        skills = self.store.search_skills(goal, limit=4, task_id=task_id) if use_memory else []
        aps = self.store.list_anti_patterns(limit=5) if use_memory else []
        swm_ctx = self.swm.retrieve_context(goal, task_id=task_id) if use_memory else {}
        digest = self.learner.read_digest() if use_memory else ""
        base_prompt = build_system_prompt(
            self.allowed_tools,
            self.perception_mode,
            compact_calls=self.compact_calls,
            supports_vision=bool(getattr(self.client, "supports_vision", False)),
        )
        # Keep system message 100% byte-identical across episodes for MFlashKV prefix-cache hits!
        # Priority order inside <memory_context> ensures active rules, policies, executable skills,
        # and verified mistake lessons are NEVER truncated out by a growing environment digest.
        user_content = goal
        if use_memory:
            mem_parts: list[str] = []
            top_rules = swm_ctx.get("rules") or []
            if top_rules:
                r_lines = [
                    f"- [{r['status']}] {r['id']} ({r.get('domain', 'general')}): "
                    f"IF {r.get('precondition', '')} -> DO {r.get('action', '')}"
                    for r in top_rules
                ]
                mem_parts.append("## Active SWM Rules & Policies\n" + "\n".join(r_lines))
            exec_skills = swm_ctx.get("exec_skills") or []
            if exec_skills:
                es_lines = []
                for es in exec_skills:
                    pnames = ", ".join(sorted((es.get("params_schema") or {}).keys()))
                    es_lines.append(f"- [{es['status']}] {es['slug']}({pnames}): {es['description']}")
                mem_parts.append("## Matching Executable SWM Skills (call via swm_run_skill)\n" + "\n".join(es_lines))
            top_mk = swm_ctx.get("mistakes") or []
            if top_mk:
                m_lines = [f"- [avoid x{m.get('occurrences', 1)}] {m.get('prevention_rule', '')}" for m in top_mk]
                mem_parts.append("## Lessons From Past Mistakes\n" + "\n".join(m_lines))
            if skills:
                s_lines = [f"- [{s['status']}] {s['title']}: {s['procedure']}" for s in skills[:4]]
                mem_parts.append("## Relevant Procedural Skills\n" + "\n".join(s_lines))
            if aps:
                a_lines = [f"- {a['pattern']} -> {a['avoidance']}" for a in aps[:4]]
                mem_parts.append("## Known Anti-Patterns\n" + "\n".join(a_lines))
            cur_len = sum(len(p) + 2 for p in mem_parts)
            rem_budget = max(0, 3400 - cur_len)
            if digest and rem_budget >= 240:
                d_short = digest[:rem_budget] + ("\n...[trimmed]" if len(digest) > rem_budget else "")
                mem_parts.append("## Persistent Memory Digest\n" + d_short)
            if mem_parts:
                user_content = "<memory_context>\n" + "\n\n".join(mem_parts) + "\n</memory_context>\n\n" + goal

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": base_prompt},
            {"role": "user", "content": user_content},
        ]
        tool_runs: list[dict[str, Any]] = []
        consolidation_runs: list[dict[str, Any]] = []
        f2a_samples: list[float] = []
        local_guards = 0
        swm_skill_calls = 0
        swm_skill_hits = 0
        seen_calls: dict[str, int] = {}
        consec_err = 0
        total_pt = 0
        total_cached = 0
        total_ct = 0
        tps_sum = 0.0
        tps_cnt = 0
        answer = ""
        steps = 0

        try:
            for step_idx in range(1, self.max_steps + 1):
                if self.session_policy is not None and self.session_policy.is_stopped():
                    self.desktop.release_all_keys()
                    answer = "STOPPED: Emergency stop triggered."
                    break
                steps = step_idx
                lp = choose_loop_passes(
                    base_passes=1,
                    consecutive_errors=consec_err,
                    is_planning_step=(step_idx == 1),
                    max_passes=self.client.max_loop_passes,
                )
                resp = self.client.chat(messages, max_tokens=max_tokens, temperature=0.0, loop_passes=lp)
                total_pt += resp.prompt_tokens
                total_cached += resp.cached_tokens
                total_ct += resp.completion_tokens
                if resp.decode_tps > 0:
                    tps_sum += resp.decode_tps
                    tps_cnt += 1

                raw_assistant = resp.text
                if resp.tool_calls:
                    tc_str = (
                        format_tool_calls_compact(resp.tool_calls)
                        if self.compact_calls
                        else format_tool_calls_xml(resp.tool_calls)
                    )
                    raw_assistant = (raw_assistant + "\n" + tc_str).strip()
                messages.append({"role": "assistant", "content": redact_sensitive_text(raw_assistant)})

                if not resp.tool_calls:
                    if (
                        "<tool_call>" in raw_assistant
                        or "<call>" in raw_assistant
                        or getattr(resp, "finish_reason", "") == "length"
                    ) and step_idx < self.max_steps:
                        close_hint = "</call>" if self.compact_calls else "</tool_call>"
                        block_hint = '<call>{"t":"...","a":{...}}</call>' if self.compact_calls else "<tool_call>...</tool_call>"
                        messages.append({
                            "role": "user",
                            "content": (
                                f"Your previous response was truncated before closing {close_hint}. "
                                f"Emit the complete {block_hint} cleanly (keep the file concise or split into 2 smaller steps)."
                            ),
                        })
                        continue
                    action_kws = (
                        "window", "file", "inspect", "set ", "submit", "select",
                        "toggle", "export", "read ", "write ", "update ", "replace", "configure",
                        "click", "crop", "resize", "enter", "save", "wait", "locate", "find",
                        "открой", "прочитай", "сохрани", "напиши", "посчитай", "перенеси",
                        "поправь", "удали", "разложи", "проверь", "запусти", "сделай",
                        "найди", "закрой", "подтверди", "сгенерируй", "отфильтруй", "дождись", "кликни",
                    )
                    if (
                        step_idx == 1
                        and not tool_runs
                        and self.max_steps >= 2
                        and any(k in goal.lower() for k in action_kws)
                    ):
                        messages.append({
                            "role": "user",
                            "content": (
                                "No tool has been executed yet in this episode. "
                                "Call the required tool (or swm_run_skill) now to inspect, act, and verify live."
                            ),
                        })
                        continue
                    answer = resp.text.replace("FINAL:", "").strip()
                    break

                obs_parts: list[str] = []
                pending_png: bytes | None = None
                for call in resp.tool_calls:
                    sig = f"{call.name}:{json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)}"
                    seen_calls[sig] = seen_calls.get(sig, 0) + 1
                    guard_msg = self.swm.check_preconditions(call.name, call.arguments)
                    if seen_calls[sig] >= 3:
                        ok, payload = False, {"error": "Duplicate tool call repeated 3 times; choose a different approach or conclude."}
                    elif guard_msg:
                        ok, payload = False, {"error": guard_msg, "guarded": True}
                        local_guards += 1
                    else:
                        ok, payload = self._dispatch(call)
                        if isinstance(payload, dict) and payload.get("guarded"):
                            local_guards += 1
                        if isinstance(payload, dict) and payload.get("frame_to_action_ms"):
                            try:
                                f2a_samples.append(float(payload["frame_to_action_ms"]))
                            except (TypeError, ValueError):
                                pass
                    if ok and call.name not in (
                        "desktop_uia_inspect",
                        "desktop_observe_hybrid",
                        "desktop_windows",
                        "desktop_active_window",
                        "desktop_screen_size",
                        "desktop_watch_region",
                        "file_read",
                        "dir_list",
                        "file_search",
                    ):
                        for k in [
                            k for k in seen_calls
                            if k.startswith(("desktop_uia_inspect:", "desktop_observe_hybrid:", "desktop_windows:", "desktop_active_window:"))
                        ]:
                            seen_calls.pop(k, None)
                    if call.name == "swm_run_skill":
                        swm_skill_calls += 1
                        if not ok and self.auto_repair_skills:
                            sk_name = str(call.arguments.get("name", ""))
                            sk_params = call.arguments.get("params") if isinstance(call.arguments.get("params"), dict) else {}
                            if sk_name and sk_name in self.swm.manifest:
                                err_txt = str((payload or {}).get("error", "")) if isinstance(payload, dict) else ""
                                if not (isinstance(payload, dict) and payload.get("guarded")):
                                    live_uia: dict[str, Any] | None = None
                                    if (
                                        ("control" in err_txt.lower() or "window" in err_txt.lower() or "not found" in err_txt.lower())
                                        and sk_params.get("window_title")
                                    ):
                                        insp = self.desktop.uia_inspect(window_title=str(sk_params["window_title"]), max_items=40)
                                        if insp.get("ok"):
                                            live_uia = insp
                                    rep = self.swm.repair_skill_with_llm(self.client, sk_name, sk_params, err_txt, live_uia=live_uia)
                                    if rep.get("ok"):
                                        retry_res = self.swm.run_skill(sk_name, params=sk_params)
                                        if retry_res.get("ok"):
                                            ok = True
                                            payload = {**retry_res, "auto_repaired": True}
                        if ok:
                            swm_skill_hits += 1
                    preview = redact_sensitive_text(_format_obs_preview(call.name, payload))
                    run_rec = {
                        "step_idx": step_idx,
                        "tool_name": call.name,
                        "args": call.arguments,
                        "ok": ok,
                        "result_preview": preview,
                    }
                    tool_runs.append(run_rec)
                    consolidation_runs.append({**run_rec, "payload": payload})
                    consec_err = 0 if ok else consec_err + 1
                    obs_text = f"TOOL_RESULT ({call.name}, ok={ok}):\n{preview}"
                    if not ok:
                        hint = self.swm.recovery_hint_for_error(call.name, preview)
                        if hint:
                            obs_text += f"\nSWM_HINT: {hint}"
                    obs_parts.append(obs_text)
                    if (
                        ok
                        and bool(getattr(self.client, "supports_vision", False))
                        and call.name in ("desktop_observe_hybrid", "desktop_screenshot")
                    ):
                        wt_arg = str(call.arguments.get("window_title", "") or (payload.get("window_title", "") if isinstance(payload, dict) else ""))
                        cap_png = self.desktop.capture_window_png_bytes(wt_arg, max_side=960)
                        if cap_png:
                            pending_png = cap_png
                    read_only_tools = {
                        "desktop_uia_inspect",
                        "desktop_observe_hybrid",
                        "desktop_windows",
                        "desktop_active_window",
                        "desktop_screen_size",
                        "desktop_screenshot",
                        "desktop_clipboard_get",
                        "file_read",
                        "dir_list",
                        "file_search",
                        "swm_inspect",
                    }
                    if not ok and call.name not in read_only_tools and len(resp.tool_calls) > 1:
                        obs_parts.append("BATCH_STOPPED_AFTER_ERROR: Remaining tool calls in this turn were skipped; re-observe and fix the error first.")
                        break
                messages.append(
                    build_image_user_message(
                        "\n\n".join(obs_parts),
                        pending_png,
                        supports_vision=bool(getattr(self.client, "supports_vision", False) and pending_png),
                    )
                )
        finally:
            try:
                self.desktop.release_all_keys()
            except Exception:
                pass

        duration_s = time.perf_counter() - t0
        success = verifier(answer, tool_runs) if verifier else bool(answer)
        pm = self.desktop.perception_metrics()
        f2a_p50 = round(statistics.median(f2a_samples), 1) if f2a_samples else 0.0
        f2a_p95 = round(sorted(f2a_samples)[min(len(f2a_samples) - 1, int(round(0.95 * (len(f2a_samples) - 1))))], 1) if f2a_samples else 0.0
        pol_guards = len(self.session_policy.guard_triggers) if self.session_policy is not None else 0
        ep_id = self.store.record_episode(
            task_id=task_id,
            goal=redact_sensitive_text(goal),
            success=success,
            steps=steps,
            duration_s=duration_s,
            cached_tokens=total_cached,
            prompt_tokens=total_pt,
            summary=redact_sensitive_text(answer)[:300],
            transcript=messages,
            tool_runs=tool_runs,
        )
        reflection: dict[str, Any] = {}
        if learn:
            reflection = self.learner.reflect_episode(
                task_id=task_id,
                goal=goal,
                success=success,
                tool_runs=consolidation_runs,
                applied_skill_slugs=[s["slug"] for s in skills],
            )
        return EpisodeResult(
            episode_id=ep_id,
            task_id=task_id,
            goal=goal,
            success=success,
            answer=redact_sensitive_text(answer),
            steps=steps,
            duration_s=duration_s,
            prompt_tokens=total_pt,
            cached_tokens=total_cached,
            completion_tokens=total_ct,
            avg_decode_tps=(tps_sum / tps_cnt if tps_cnt else 0.0),
            swm_skill_calls=swm_skill_calls,
            swm_skill_hits=swm_skill_hits,
            frame_to_action_p50_ms=f2a_p50,
            frame_to_action_p95_ms=f2a_p95,
            capture_fps=float(pm.get("capture_fps", 0.0)),
            vision_fps=float(pm.get("vision_fps", 0.0)),
            guard_triggers=max(local_guards, pol_guards),
            tool_runs=tool_runs,
            reflection=reflection,
        )

    def close(self) -> None:
        self.desktop.close()
        self.store.close()

"""Ready-made starter blueprints for the Fastly Symbolic World Model (SWM v2).

Combines three composable packs inspired by NeoCognition SWM, WALL-E mismatch-driven
guards, and ESTC state/constraint modeling:
- `windows_dev`: OS/workspace rules + AST-validated Python inspection skills
- `project_lead`: milestone/experiment discipline + git snapshot skill
- `communication_style`: direct, metric-first, adaptive communication defaults
"""
from __future__ import annotations

from typing import Any

BLUEPRINTS: dict[str, dict[str, Any]] = {
    "windows_dev": {
        "description": "Windows PowerShell 5.1 & workspace development invariants plus reusable inspection skills.",
        "rules": [
            {
                "id": "ps51_semicolon_chain",
                "domain": "windows_shell",
                "precondition": "Chaining multiple PowerShell 5.1 commands in shell_run",
                "action": "Use `;` instead of `&&` or `||` and check `$LASTEXITCODE`",
                "postcondition": "Command parses and executes cleanly under Windows PowerShell 5.1",
                "status": "core",
                "confirmations": 3,
            },
            {
                "id": "workspace_root_boundary",
                "domain": "filesystem",
                "precondition": "Reading, writing, or listing workspace paths",
                "action": "Keep relative paths strictly inside the configured agent workspace root",
                "postcondition": "File tools succeed without PermissionError",
                "status": "core",
                "confirmations": 3,
            },
            {
                "id": "inspect_before_edit",
                "domain": "filesystem",
                "precondition": "Calling file_replace or editing an existing file",
                "action": "Read or list the target file first to match exact text and verify existence",
                "postcondition": "file_replace matches target occurrence cleanly on first attempt",
                "status": "verified",
                "confirmations": 2,
            },
            {
                "id": "verify_after_edit",
                "domain": "engineering",
                "precondition": "After editing code or configuration files",
                "action": "Run targeted unit test or re-read the edited result before reporting done",
                "postcondition": "Zero regressions and verified output on disk",
                "status": "verified",
                "confirmations": 2,
            },
        ],
        "skills": [
            {
                "name": "inspect_workspace_structure",
                "description": "List directory entries and summarize .json/.ini config schemas in 1 step.",
                "tags": ["windows_dev", "dir_list", "schema", "inspect"],
                "params_schema": {"path": {"type": "str", "default": "."}},
                "code": """def run(ctx, path="."):
    listing = ctx.list_dir(path)
    if not listing.get("ok"):
        return {"ok": False, "error": listing.get("error", "list_dir failed")}
    schemas = {}
    base = "" if path in (".", "", "./") else path.rstrip("/") + "/"
    for entry in listing.get("entries", [])[:24]:
        if entry.get("is_dir"):
            continue
        name = str(entry.get("name", ""))
        rel = base + name
        low = name.lower()
        if low.endswith(".json"):
            pj = ctx.parse_json(rel)
            if pj.get("ok") and isinstance(pj.get("data"), dict):
                schemas[rel] = {"type": "json", "keys": sorted(pj["data"].keys())[:24]}
            elif pj.get("ok"):
                val = pj.get("data")
                kind = "list" if isinstance(val, list) else ("str" if isinstance(val, str) else ("num" if isinstance(val, (int, float)) else "other"))
                schemas[rel] = {"type": "json", "value_type": kind}
        elif low.endswith(".ini") or low.endswith(".cfg"):
            pi = ctx.parse_ini(rel)
            if pi.get("ok"):
                secs = pi.get("sections", {})
                schemas[rel] = {
                    "type": "ini",
                    "sections": {s: sorted(k.keys())[:12] for s, k in secs.items()},
                }
    return {
        "ok": True,
        "path": path,
        "entries": listing.get("entries", []),
        "schemas": schemas,
    }
""",
            },
            {
                "name": "scan_logs_for_errors",
                "description": "Read a log file and return ERROR/WARN/CRITICAL lines with extracted codes in 1 step.",
                "tags": ["windows_dev", "logs", "errors", "diagnostics"],
                "params_schema": {"path": {"type": "str", "default": "logs/app.log"}},
                "code": """import re

def run(ctx, path="logs/app.log"):
    r = ctx.read_file(path)
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error", "read_file failed")}
    matches = []
    codes = []
    code_re = re.compile(r"\\bcode=([A-Za-z0-9_-]+)\\b|\\b(E\\d{2,5})\\b")
    for line in str(r.get("content", "")).splitlines():
        if ("ERROR" in line) or ("WARN" in line) or ("CRITICAL" in line):
            matches.append(line)
            for m in code_re.finditer(line):
                c = m.group(1) or m.group(2)
                if c and c not in codes:
                    codes.append(c)
    return {
        "ok": True,
        "path": path,
        "total_lines": r.get("total_lines", 0),
        "matches": matches[:50],
        "codes": codes[:20],
    }
""",
            },
            {
                "name": "read_structured_config",
                "description": "Read .json via parse_json, .ini/.cfg via parse_ini, or fallback to read_file.",
                "tags": ["windows_dev", "config", "json", "ini"],
                "params_schema": {"path": {"type": "str", "default": "metrics.json"}},
                "code": """def run(ctx, path="metrics.json"):
    low = str(path).lower()
    if low.endswith(".json"):
        return ctx.parse_json(path)
    if low.endswith(".ini") or low.endswith(".cfg"):
        return ctx.parse_ini(path)
    return ctx.read_file(path)
""",
            },
        ],
    },
    "project_lead": {
        "description": "Engineering project leadership discipline, single-variable experiments, and Git snapshot skill.",
        "rules": [
            {
                "id": "measure_before_optimizing",
                "domain": "project_lead",
                "precondition": "Planning or claiming any performance improvement",
                "action": "Measure baseline first and confirm every change with real metrics before/after",
                "postcondition": "Every claim is backed by reproducible numbers",
                "status": "core",
                "confirmations": 3,
            },
            {
                "id": "protect_main_branch",
                "domain": "project_lead",
                "precondition": "Creating commits or syncing code changes",
                "action": "Work on a dedicated feature branch and never commit directly to main or force-push",
                "postcondition": "Main branch stays clean and rollback-safe",
                "status": "core",
                "confirmations": 3,
            },
            {
                "id": "log_root_cause_on_failure",
                "domain": "project_lead",
                "precondition": "Any task, build, or experiment fails or regresses",
                "action": "Record trigger, root cause, and prevention rule via swm_log_mistake immediately",
                "postcondition": "Mistake converts into a persistent guard rule instead of repeating",
                "status": "verified",
                "confirmations": 2,
            },
            {
                "id": "isolate_single_variable_experiments",
                "domain": "project_lead",
                "precondition": "Testing hypotheses in benchmarks or tuning parameters",
                "action": "Change one controlled variable per run and log delta against the champion baseline",
                "postcondition": "Causal attribution of wins and regressions stays exact",
                "status": "verified",
                "confirmations": 2,
            },
        ],
        "skills": [
            {
                "name": "project_git_snapshot",
                "description": "Capture current git branch, short status, and last 5 commits in 1 step.",
                "tags": ["project_lead", "git", "status", "snapshot"],
                "params_schema": {},
                "code": """def run(ctx):
    res = ctx.shell("git branch --show-current; git status --short; git log -n 5 --oneline")
    if not res.get("ok"):
        return {
            "ok": False,
            "returncode": res.get("returncode"),
            "stderr": res.get("stderr", ""),
        }
    return {"ok": True, "snapshot": str(res.get("stdout", "")).strip()}
""",
            },
        ],
    },
    "pc_control": {
        "description": "Windows 11 GUI control rules (UIA semantic targeting, focus checks, clipboard paste) and 1-step PC macro skills.",
        "rules": [
            {
                "id": "uia_before_blind_click",
                "domain": "pc_control",
                "precondition": "Clicking, reading, or filling a control in a Windows desktop application",
                "action": "Inspect live UI controls with desktop_uia_inspect and prefer background-safe desktop_uia_action (invoke/set_value/toggle/select/read) over pixel clicks",
                "postcondition": "Control action succeeds reliably without moving the mouse or breaking when windows move",
                "status": "core",
                "confirmations": 3,
            },
            {
                "id": "wait_for_ui_before_act",
                "domain": "pc_control",
                "precondition": "After launching an app or switching a dialog/tab",
                "action": "Call desktop_wait_for_window or desktop_wait_for_control before invoking controls",
                "postcondition": "Zero race-condition control-not-found errors",
                "status": "verified",
                "confirmations": 2,
            },
            {
                "id": "focus_before_keyboard",
                "domain": "pc_control",
                "precondition": "Sending desktop_type or desktop_hotkey input",
                "action": "Call desktop_focus_window on the target window and verify active title before typing",
                "postcondition": "Keystrokes land in the intended app instead of the wrong window",
                "status": "core",
                "confirmations": 3,
            },
            {
                "id": "verify_ui_postcondition",
                "domain": "pc_control",
                "precondition": "After executing a GUI click, hotkey, or app launch",
                "action": "Check desktop_active_window, desktop_uia_inspect, or screenshot to confirm the expected state change",
                "postcondition": "UI transition is verified before moving to the next step",
                "status": "verified",
                "confirmations": 2,
            },
            {
                "id": "clipboard_for_bulk_text",
                "domain": "pc_control",
                "precondition": "Entering multiline or large text into a GUI editor",
                "action": "Use desktop_clipboard_set followed by desktop_hotkey('ctrl+v') instead of slow char-by-char typing",
                "postcondition": "Exact Unicode text pastes instantaneously and cleanly",
                "status": "verified",
                "confirmations": 2,
            },
        ],
        "skills": [
            {
                "name": "pc_snapshot_desktop",
                "description": "Capture screen size, active window, visible windows, and active UI controls in 1 step.",
                "tags": ["pc_control", "desktop", "snapshot", "uia"],
                "params_schema": {},
                "code": """def run(ctx):
    size = ctx.screen_size()
    active = ctx.active_window()
    wins = ctx.list_windows()
    titles = [w.get("title", "") for w in wins.get("windows", [])[:20]] if wins.get("ok") else []
    wt = str(active.get("title", "")) if active.get("ok") else ""
    controls = []
    if wt:
        insp = ctx.uia_inspect(wt, max_items=24)
        if insp.get("ok"):
            for el in insp.get("elements", [])[:20]:
                controls.append({
                    "name": el.get("name", ""),
                    "control_type": el.get("control_type", ""),
                    "automation_id": el.get("automation_id", ""),
                    "rel_pos": el.get("rel_pos", []),
                })
    return {
        "ok": bool(size.get("ok") and wins.get("ok")),
        "screen": size,
        "active_window": active,
        "window_titles": titles,
        "controls": controls,
    }
""",
            },
            {
                "name": "pc_map_app_controls",
                "description": "Inspect interactive UIA controls of an application window with window-relative coordinates.",
                "tags": ["pc_control", "uia", "map", "affordance"],
                "params_schema": {"window_title": {"type": "str", "default": ""}},
                "code": """def run(ctx, window_title=""):
    insp = ctx.uia_inspect(window_title, max_items=60)
    if not insp.get("ok"):
        return insp
    compact = []
    for el in insp.get("elements", []):
        compact.append({
            "name": el.get("name", ""),
            "control_type": el.get("control_type", ""),
            "automation_id": el.get("automation_id", ""),
            "rel_pos": el.get("rel_pos", []),
            "enabled": el.get("enabled", True),
        })
    return {
        "ok": True,
        "window_title": insp.get("window_title", window_title),
        "count": len(compact),
        "controls": compact,
    }
""",
            },
            {
                "name": "pc_paste_into_window",
                "description": "Focus target window, place Unicode text into clipboard, and paste with Ctrl+V in 1 step.",
                "tags": ["pc_control", "clipboard", "paste", "macro"],
                "params_schema": {
                    "window_title": {"type": "str", "default": ""},
                    "text": {"type": "str", "default": ""},
                },
                "code": """def run(ctx, window_title="", text=""):
    foc = ctx.focus_window(window_title)
    if not foc.get("ok"):
        return foc
    cb = ctx.clipboard_set(text)
    if not cb.get("ok"):
        return cb
    hk = ctx.hotkey("ctrl+v")
    if not hk.get("ok"):
        return hk
    return {"ok": True, "window": foc.get("title", window_title), "chars": len(str(text))}
""",
            },
            {
                "name": "pc_uia_fill_and_submit",
                "description": "Wait for a window, fill a text field via UIA ValuePattern, optionally toggle a checkbox, and invoke a button.",
                "tags": ["pc_control", "uia", "form", "macro"],
                "params_schema": {
                    "window_title": {"type": "str", "default": ""},
                    "field_query": {"type": "str", "default": ""},
                    "value": {"type": "str", "default": ""},
                    "submit_query": {"type": "str", "default": ""},
                    "toggle_query": {"type": "str", "default": ""},
                },
                "code": """def run(ctx, window_title="", field_query="", value="", submit_query="", toggle_query=""):
    w = ctx.wait_for_window(window_title, timeout_s=5.0)
    if not w.get("ok"):
        return w
    if field_query:
        sv = ctx.uia_action(window_title, field_query, action="set_value", value=value)
        if not sv.get("ok"):
            return sv
    if toggle_query:
        tg = ctx.uia_action(window_title, toggle_query, action="toggle")
        if not tg.get("ok"):
            return tg
    if submit_query:
        inv = ctx.uia_action(window_title, submit_query, action="invoke")
        if not inv.get("ok"):
            return inv
        return {"ok": True, "submitted": submit_query, "control": inv.get("control")}
    return {"ok": True, "window_title": window_title}
""",
            },
        ],
    },
    "communication_style": {
        "description": "Adaptive communication defaults: concise, direct, metric-first, zero fluff.",
        "style": [
            {
                "id": "be_concise",
                "category": "brevity",
                "rule": "Keep replies short, structured, and high-signal without repeating routine plumbing",
                "polarity": "do",
            },
            {
                "id": "facts_over_guesses",
                "category": "honesty",
                "rule": "Report verified measurements and explicitly label any unmeasured estimates",
                "polarity": "do",
            },
            {
                "id": "before_after_comparisons",
                "category": "clarity",
                "rule": "Summarize improvements using concrete before -> after deltas in project metrics",
                "polarity": "do",
            },
            {
                "id": "match_user_language",
                "category": "language",
                "rule": "Respond strictly in the user's primary language without awkward mixed-language phrasing",
                "polarity": "do",
            },
        ],
    },
}


def list_blueprints() -> list[str]:
    """Return sorted list of available starter SWM blueprint names."""
    return sorted(BLUEPRINTS.keys())


def get_blueprint(name: str) -> dict[str, Any] | None:
    """Return a starter blueprint definition by name."""
    key = (name or "").strip().lower()
    bp = BLUEPRINTS.get(key)
    return dict(bp) if bp is not None else None

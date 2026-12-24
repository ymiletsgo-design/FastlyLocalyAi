"""AST-sandboxed executable skill runtime and trajectory-to-Python compiler for Fastly SWM."""
from __future__ import annotations

import ast
import builtins
import configparser
import json
import re
from pathlib import Path
from typing import Any

from ..tools.desktop import DesktopTools, normalize_uia_action
from ..tools.files import FileTools
from ..tools.shell import ShellTool

SAFE_IMPORTS = frozenset({
    "json",
    "re",
    "math",
    "configparser",
    "collections",
    "statistics",
    "datetime",
    "csv",
    "itertools",
    "functools",
    "string",
})

FORBIDDEN_CALLS = frozenset({
    "open",
    "exec",
    "eval",
    "compile",
    "__import__",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "dir",
    "breakpoint",
    "input",
    "memoryview",
    "type",
    "super",
})

SAFE_BUILTIN_NAMES = (
    "abs",
    "all",
    "any",
    "bool",
    "dict",
    "enumerate",
    "filter",
    "float",
    "frozenset",
    "int",
    "isinstance",
    "len",
    "list",
    "map",
    "max",
    "min",
    "range",
    "reversed",
    "round",
    "set",
    "sorted",
    "str",
    "sum",
    "tuple",
    "zip",
    "Exception",
    "ValueError",
    "KeyError",
    "IndexError",
    "TypeError",
    "RuntimeError",
)

SUPPORTED_TRAJECTORY_TOOLS = frozenset({
    "file_read",
    "file_write",
    "file_replace",
    "dir_list",
    "file_search",
    "shell_run",
    "desktop_screen_size",
    "desktop_windows",
    "desktop_active_window",
    "desktop_uia_inspect",
    "desktop_uia_action",
    "desktop_wait_for_window",
    "desktop_wait_for_control",
    "desktop_focus_window",
    "desktop_click",
    "desktop_click_control",
    "desktop_move",
    "desktop_scroll",
    "desktop_type",
    "desktop_hotkey",
    "desktop_clipboard_get",
    "desktop_clipboard_set",
    "desktop_launch_app",
    "desktop_wait",
})

SLUG_RE = re.compile(r"[^a-z0-9_]+")
MULTI_US_RE = re.compile(r"_+")


def normalize_skill_slug(name: str) -> str:
    """Normalize arbitrary skill name into a safe Python filename slug."""
    s = SLUG_RE.sub("_", (name or "").strip().lower())
    s = MULTI_US_RE.sub("_", s).strip("_")
    if not s:
        s = "skill"
    if s[0].isdigit():
        s = f"skill_{s}"
    return s[:48].rstrip("_") or "skill"


def validate_skill_code(code: str) -> tuple[bool, str]:
    """Validate skill Python code against the AST sandbox policy."""
    if not isinstance(code, str) or not code.strip():
        return False, "Skill code is empty"
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, f"Syntax error: {exc.msg} (line {exc.lineno})"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root not in SAFE_IMPORTS:
                    return False, f"Forbidden import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                return False, "Relative imports are forbidden"
            if not node.module:
                return False, "Empty import module is forbidden"
            root = node.module.split(".", 1)[0]
            if root not in SAFE_IMPORTS:
                return False, f"Forbidden import: {node.module}"
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                return False, f"Forbidden dunder attribute access: {node.attr}"
        elif isinstance(node, ast.Name):
            if node.id.startswith("__"):
                return False, f"Forbidden dunder name: {node.id}"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                return False, f"Forbidden call: {node.func.id}"

    run_fn = None
    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef) and stmt.name == "run":
            run_fn = stmt
            break
    if run_fn is None:
        return False, "Skill must define top-level function `def run(ctx, ...)`"
    total_pos_args = len(run_fn.args.posonlyargs) + len(run_fn.args.args)
    if total_pos_args < 1 and run_fn.args.vararg is None:
        return False, "Function `run` must accept at least one argument (`ctx`)"
    return True, "ok"


def _safe_import(name: str, globals_dict=None, locals_dict=None, fromlist=(), level: int = 0):
    if level != 0:
        raise ImportError("Relative imports are forbidden in SWM skills")
    root = name.split(".", 1)[0]
    if root not in SAFE_IMPORTS:
        raise ImportError(f"Import of '{name}' is not allowed in SWM skills")
    return builtins.__import__(name, globals_dict, locals_dict, fromlist, level)


def _build_safe_builtins() -> dict[str, Any]:
    allowed = {name: getattr(builtins, name) for name in SAFE_BUILTIN_NAMES}
    allowed["__import__"] = _safe_import
    return allowed


class SkillContext:
    """Workspace-scoped capability bridge exposed as `ctx` inside SWM Python skills."""

    def __init__(
        self,
        files: FileTools,
        shell: ShellTool,
        desktop: DesktopTools,
        allowed_tools: frozenset[str] | None = None,
    ) -> None:
        self._files = files
        self._shell = shell
        self._desktop = desktop
        self._allowed_tools = allowed_tools

    def _deny(self, tool_name: str) -> dict[str, Any] | None:
        if self._allowed_tools is not None and tool_name not in self._allowed_tools:
            return {"ok": False, "guarded": True, "error": f"SWM skill denied tool '{tool_name}' outside session permissions"}
        return None

    @property
    def workspace(self) -> str:
        return str(self._files.root)

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> dict[str, Any]:
        d = self._deny("file_read")
        return d if d else self._files.read_file(path, start_line=start_line, end_line=end_line)

    def write_file(self, path: str, content: str) -> dict[str, Any]:
        d = self._deny("file_write")
        return d if d else self._files.write_file(path, content)

    def replace_text(self, path: str, old: str, new: str) -> dict[str, Any]:
        d = self._deny("file_replace")
        return d if d else self._files.replace_text(path, old, new)

    def list_dir(self, path: str = ".") -> dict[str, Any]:
        d = self._deny("dir_list")
        return d if d else self._files.list_dir(path)

    def search_text(self, query: str, path: str = ".") -> dict[str, Any]:
        d = self._deny("file_search")
        return d if d else self._files.search_text(query, path)

    def shell(self, command: str) -> dict[str, Any]:
        d = self._deny("shell_run")
        if d:
            return d
        r = self._shell.run(command)
        return {
            "ok": r.ok,
            "returncode": r.returncode,
            "stdout": r.stdout,
            "stderr": r.stderr,
            "blocked": r.blocked,
        }

    def screen_size(self) -> dict[str, Any]:
        d = self._deny("desktop_screen_size")
        return d if d else self._desktop.screen_size()

    def list_windows(self) -> dict[str, Any]:
        d = self._deny("desktop_windows")
        return d if d else self._desktop.list_windows()

    def active_window(self) -> dict[str, Any]:
        d = self._deny("desktop_active_window")
        return d if d else self._desktop.active_window()

    def uia_inspect(self, window_title: str = "", max_items: int = 60) -> dict[str, Any]:
        d = self._deny("desktop_uia_inspect")
        return d if d else self._desktop.uia_inspect(window_title=window_title, max_items=max_items)

    def uia_action(
        self,
        window_title: str,
        query: str,
        action: str = "invoke",
        value: str = "",
    ) -> dict[str, Any]:
        d = self._deny("desktop_uia_action")
        return d if d else self._desktop.uia_action(window_title=window_title, query=query, action=action, value=value)

    def wait_for_window(self, title_query: str, timeout_s: float = 5.0) -> dict[str, Any]:
        d = self._deny("desktop_wait_for_window")
        return d if d else self._desktop.wait_for_window(title_query, timeout_s=timeout_s)

    def wait_for_control(self, window_title: str, query: str, timeout_s: float = 5.0) -> dict[str, Any]:
        d = self._deny("desktop_wait_for_control")
        return d if d else self._desktop.wait_for_control(window_title, query, timeout_s=timeout_s)

    def screenshot(self, filename: str = "screen.png") -> dict[str, Any]:
        d = self._deny("desktop_screenshot")
        return d if d else self._desktop.screenshot(filename=filename)

    def clipboard_get(self) -> dict[str, Any]:
        d = self._deny("desktop_clipboard_get")
        return d if d else self._desktop.clipboard_get()

    def clipboard_set(self, text: str) -> dict[str, Any]:
        d = self._deny("desktop_clipboard_set")
        return d if d else self._desktop.clipboard_set(text)

    def focus_window(self, title_query: str) -> dict[str, Any]:
        d = self._deny("desktop_focus_window")
        return d if d else self._desktop.focus_window(title_query)

    def move_mouse(self, x: int, y: int) -> dict[str, Any]:
        d = self._deny("desktop_move")
        return d if d else self._desktop.move_mouse(x, y)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> dict[str, Any]:
        d = self._deny("desktop_click")
        return d if d else self._desktop.click(x, y, button=button, clicks=clicks)

    def click_control(
        self,
        window_title: str,
        query: str,
        button: str = "left",
        clicks: int = 1,
    ) -> dict[str, Any]:
        d = self._deny("desktop_click_control")
        return d if d else self._desktop.click_control(window_title, query, button=button, clicks=clicks)

    def scroll(self, delta: int, x: int | None = None, y: int | None = None) -> dict[str, Any]:
        d = self._deny("desktop_scroll")
        return d if d else self._desktop.scroll(delta, x=x, y=y)

    def type_text(self, text: str, interval_ms: int = 0) -> dict[str, Any]:
        d = self._deny("desktop_type")
        return d if d else self._desktop.type_text(text, interval_ms=interval_ms)

    def hotkey(self, keys: str) -> dict[str, Any]:
        d = self._deny("desktop_hotkey")
        return d if d else self._desktop.hotkey(keys)

    def launch_app(self, target: str, args: list[str] | None = None) -> dict[str, Any]:
        d = self._deny("desktop_launch_app")
        return d if d else self._desktop.launch_app(target, args=args)

    def wait(self, seconds: float = 0.5) -> dict[str, Any]:
        return self._desktop.wait(seconds)

    def parse_json(self, path: str) -> dict[str, Any]:
        try:
            target = self._files._resolve(path)
            if not target.exists():
                return {"ok": False, "error": f"File not found: {path}"}
            data = json.loads(target.read_text(encoding="utf-8", errors="replace"))
            return {"ok": True, "path": str(target), "data": data}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def parse_ini(self, path: str) -> dict[str, Any]:
        try:
            target = self._files._resolve(path)
            if not target.exists():
                return {"ok": False, "error": f"File not found: {path}"}
            cp = configparser.ConfigParser()
            cp.read_string(target.read_text(encoding="utf-8", errors="replace"))
            return {
                "ok": True,
                "path": str(target),
                "sections": {sec: dict(cp.items(sec)) for sec in cp.sections()},
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


class SkillRuntime:
    """Stores, validates, and executes AST-sandboxed SWM Python skills."""

    def __init__(
        self,
        skills_dir: Path,
        files: FileTools,
        shell: ShellTool,
        desktop: DesktopTools,
        allowed_tools: frozenset[str] | None = None,
    ) -> None:
        self.skills_dir = Path(skills_dir)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self._files = files
        self._shell = shell
        self._desktop = desktop
        self._allowed_tools = allowed_tools

    def save_skill_code(self, slug: str, code: str) -> tuple[bool, str, str, Path | None]:
        norm = normalize_skill_slug(slug)
        ok, msg = validate_skill_code(code)
        if not ok:
            return False, norm, msg, None
        path = self.skills_dir / f"{norm}.py"
        path.write_text(code.rstrip() + "\n", encoding="utf-8")
        return True, norm, "ok", path

    def read_skill_code(self, slug: str) -> str | None:
        norm = normalize_skill_slug(slug)
        path = self.skills_dir / f"{norm}.py"
        if not path.exists():
            return None
        return path.read_text(encoding="utf-8")

    def execute_skill(self, slug: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        norm = normalize_skill_slug(slug)
        code = self.read_skill_code(norm)
        if code is None:
            return {"ok": False, "skill": norm, "error": f"Skill not found: {norm}"}
        ok, msg = validate_skill_code(code)
        if not ok:
            return {"ok": False, "skill": norm, "error": f"Sandbox check failed: {msg}"}
        ns: dict[str, Any] = {"__builtins__": _build_safe_builtins()}
        try:
            compiled = compile(code, f"<swm_skill:{norm}>", "exec")
            exec(compiled, ns, ns)
            fn = ns.get("run")
            if not callable(fn):
                return {"ok": False, "skill": norm, "error": "Skill missing callable `run`"}
            ctx = SkillContext(self._files, self._shell, self._desktop, allowed_tools=self._allowed_tools)
            out = fn(ctx, **(params or {}))
            if isinstance(out, dict):
                if out.get("ok") is False:
                    res = dict(out)
                    res.setdefault("skill", norm)
                    return res
                res = dict(out)
                res.setdefault("ok", True)
                res.setdefault("skill", norm)
                return res
            return {"ok": True, "skill": norm, "result": out}
        except Exception as exc:
            return {"ok": False, "skill": norm, "error": f"{type(exc).__name__}: {exc}"}


def _dedupe_runs(tool_runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    filtered: list[dict[str, Any]] = []
    last_sig = ""
    for tr in tool_runs:
        if not tr.get("ok"):
            continue
        tname = str(tr.get("tool_name", ""))
        if tname not in SUPPORTED_TRAJECTORY_TOOLS:
            continue
        args = tr.get("args") if isinstance(tr.get("args"), dict) else {}
        sig = f"{tname}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        if sig == last_sig:
            continue
        last_sig = sig
        rec: dict[str, Any] = {"tool_name": tname, "args": args}
        if isinstance(tr.get("payload"), dict):
            rec["payload"] = tr["payload"]
        filtered.append(rec)
    return filtered


def _clean_param_name(raw: str, fallback: str = "value") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", (raw or "").strip()).strip("_")
    if not cleaned:
        return fallback
    if cleaned[0].isdigit():
        cleaned = f"val_{cleaned}"
    return cleaned[:48]


def compile_trajectory_skill(
    task_id: str,
    goal: str,
    tool_runs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Compile a verified tool trajectory into a parameterized executable Python SWM skill."""
    seq = _dedupe_runs(tool_runs)
    if not seq:
        return None

    mutating_desktop = frozenset({
        "desktop_uia_action",
        "desktop_click",
        "desktop_click_control",
        "desktop_type",
        "desktop_hotkey",
        "desktop_focus_window",
        "desktop_clipboard_set",
        "desktop_launch_app",
    })
    if any(s["tool_name"] in mutating_desktop for s in seq):
        last_mut_idx = max(i for i, s in enumerate(seq) if s["tool_name"] in mutating_desktop)
        seq = [
            s for i, s in enumerate(seq)
            if s["tool_name"] != "desktop_uia_inspect" or i > last_mut_idx
        ]
        if not seq:
            return None

    slug = normalize_skill_slug(task_id or (goal or "skill")[:32])
    used_params: dict[str, Any] = {}
    window_params: dict[str, str] = {}
    body_lines: list[str] = [
        "def run(ctx, **params):",
        "    outputs = []",
    ]
    tool_tags: list[str] = []

    def alloc_param(preferred: str, step_idx: int, value: Any) -> str:
        name = preferred if preferred not in used_params else f"step{step_idx}_{preferred}"
        used_params[name] = value
        return name

    def alloc_window_param(val: str, step_idx: int) -> str:
        key = val.strip()
        if key in window_params:
            return window_params[key]
        name = "window_title" if "window_title" not in used_params else f"step{step_idx}_window_title"
        used_params[name] = val
        window_params[key] = name
        return name

    for idx, step in enumerate(seq, 1):
        tname = step["tool_name"]
        args = step["args"]
        tool_tags.append(tname)

        if tname == "file_read":
            p_val = str(args.get("path", ""))
            p_name = alloc_param("path", idx, p_val)
            body_lines.append(f"    p{idx} = params.get({p_name!r}, {p_val!r})")
            sl = args.get("start_line")
            el = args.get("end_line")
            if sl is not None or el is not None:
                sl_v = int(sl) if sl is not None else 1
                el_v = int(el) if el is not None else None
                body_lines.append(f"    r{idx} = ctx.read_file(p{idx}, start_line={sl_v!r}, end_line={el_v!r})")
            else:
                body_lines.append(f"    r{idx} = ctx.read_file(p{idx})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    if str(p{idx}).lower().endswith('.json'):")
            body_lines.append(f"        pj{idx} = ctx.parse_json(p{idx})")
            body_lines.append(f"        if pj{idx}.get('ok'):")
            body_lines.append(f"            r{idx} = dict(r{idx}, parsed=pj{idx}['data'])")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "file_write":
            p_val = str(args.get("path", ""))
            c_val = str(args.get("content", ""))
            if len(c_val) > 400:
                # Skip compiling huge literal file-generation blobs into reusable manifest skills
                return None
            p_name = alloc_param("path", idx, p_val)
            c_name = alloc_param("content", idx, c_val)
            body_lines.append(f"    p{idx} = params.get({p_name!r}, {p_val!r})")
            body_lines.append(f"    c{idx} = params.get({c_name!r}, {c_val!r})")
            body_lines.append(f"    r{idx} = ctx.write_file(p{idx}, c{idx})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "file_replace":
            p_val = str(args.get("path", ""))
            o_val = str(args.get("old", ""))
            n_val = str(args.get("new", ""))
            p_name = alloc_param("path", idx, p_val)
            o_name = alloc_param("old", idx, o_val)
            n_name = alloc_param("new", idx, n_val)
            body_lines.append(f"    p{idx} = params.get({p_name!r}, {p_val!r})")
            body_lines.append(f"    o{idx} = params.get({o_name!r}, {o_val!r})")
            body_lines.append(f"    n{idx} = params.get({n_name!r}, {n_val!r})")
            body_lines.append(f"    r{idx} = ctx.replace_text(p{idx}, o{idx}, n{idx})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "dir_list":
            p_val = str(args.get("path", "."))
            p_name = alloc_param("path", idx, p_val)
            body_lines.append(f"    p{idx} = params.get({p_name!r}, {p_val!r})")
            body_lines.append(f"    r{idx} = ctx.list_dir(p{idx})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "file_search":
            q_val = str(args.get("query", ""))
            p_val = str(args.get("path", "."))
            q_name = alloc_param("query", idx, q_val)
            p_name = alloc_param("path", idx, p_val)
            body_lines.append(f"    q{idx} = params.get({q_name!r}, {q_val!r})")
            body_lines.append(f"    p{idx} = params.get({p_name!r}, {p_val!r})")
            body_lines.append(f"    r{idx} = ctx.search_text(q{idx}, p{idx})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "shell_run":
            cmd_val = str(args.get("command", ""))
            cmd_name = alloc_param("command", idx, cmd_val)
            body_lines.append(f"    cmd{idx} = params.get({cmd_name!r}, {cmd_val!r})")
            body_lines.append(f"    r{idx} = ctx.shell(cmd{idx})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_screen_size":
            body_lines.append(f"    r{idx} = ctx.screen_size()")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_windows":
            body_lines.append(f"    r{idx} = ctx.list_windows()")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_active_window":
            body_lines.append(f"    r{idx} = ctx.active_window()")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_uia_inspect":
            wt_val = str(args.get("window_title", ""))
            wt_name = alloc_window_param(wt_val, idx)
            mi_val = int(args.get("max_items", 60))
            body_lines.append(f"    wt{idx} = params.get({wt_name!r}, {wt_val!r})")
            body_lines.append(f"    r{idx} = ctx.uia_inspect(wt{idx}, max_items={mi_val!r})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_uia_action":
            wt_val = str(args.get("window_title", ""))
            q_val = str(args.get("query", ""))
            a_val = normalize_uia_action(str(args.get("action", "invoke")))
            v_val = str(args.get("value", ""))
            wt_name = alloc_window_param(wt_val, idx)
            if a_val == "set_value":
                base_vn = _clean_param_name(q_val, fallback="value")
                v_name = base_vn if base_vn not in used_params else f"{base_vn}_{idx}"
                used_params[v_name] = v_val
                body_lines.append(
                    f"    r{idx} = ctx.uia_action(params.get({wt_name!r}, {wt_val!r}), "
                    f"{q_val!r}, action='set_value', value=str(params.get({v_name!r}, {v_val!r})))"
                )
            elif a_val == "toggle":
                desired = ""
                payload = step.get("payload")
                if isinstance(payload, dict) and isinstance(payload.get("control"), dict):
                    ts = str(payload["control"].get("toggle_state") or "").strip().lower()
                    if ts in ("on", "off"):
                        desired = ts
                if not desired and v_val.strip().lower() in ("on", "off", "true", "false", "1", "0"):
                    desired = "on" if v_val.strip().lower() in ("on", "true", "1") else "off"
                if desired:
                    body_lines.append(
                        f"    r{idx} = ctx.uia_action(params.get({wt_name!r}, {wt_val!r}), "
                        f"{q_val!r}, action='toggle', value={desired!r})"
                    )
                else:
                    body_lines.append(
                        f"    r{idx} = ctx.uia_action(params.get({wt_name!r}, {wt_val!r}), "
                        f"{q_val!r}, action='toggle')"
                    )
            else:
                body_lines.append(
                    f"    r{idx} = ctx.uia_action(params.get({wt_name!r}, {wt_val!r}), "
                    f"{q_val!r}, action={a_val!r})"
                )
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_wait_for_window":
            tq_val = str(args.get("title_query", ""))
            to_val = float(args.get("timeout_s", 5.0))
            tq_name = alloc_window_param(tq_val, idx)
            body_lines.append(f"    r{idx} = ctx.wait_for_window(params.get({tq_name!r}, {tq_val!r}), timeout_s={to_val!r})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_wait_for_control":
            wt_val = str(args.get("window_title", ""))
            q_val = str(args.get("query", ""))
            to_val = float(args.get("timeout_s", 5.0))
            wt_name = alloc_window_param(wt_val, idx)
            q_name = alloc_param("control_query", idx, q_val)
            body_lines.append(f"    r{idx} = ctx.wait_for_control(params.get({wt_name!r}, {wt_val!r}), params.get({q_name!r}, {q_val!r}), timeout_s={to_val!r})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_focus_window":
            tq_val = str(args.get("title_query", ""))
            tq_name = alloc_window_param(tq_val, idx)
            body_lines.append(f"    tq{idx} = params.get({tq_name!r}, {tq_val!r})")
            body_lines.append(f"    r{idx} = ctx.focus_window(tq{idx})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_click":
            x_val = int(args.get("x", 0))
            y_val = int(args.get("y", 0))
            b_val = str(args.get("button", "left"))
            c_val = int(args.get("clicks", 1))
            x_name = alloc_param("x", idx, x_val)
            y_name = alloc_param("y", idx, y_val)
            body_lines.append(f"    r{idx} = ctx.click(int(params.get({x_name!r}, {x_val!r})), int(params.get({y_name!r}, {y_val!r})), button={b_val!r}, clicks={c_val!r})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_click_control":
            wt_val = str(args.get("window_title", ""))
            q_val = str(args.get("query", ""))
            b_val = str(args.get("button", "left"))
            c_val = int(args.get("clicks", 1))
            wt_name = alloc_window_param(wt_val, idx)
            q_name = alloc_param("control_query", idx, q_val)
            body_lines.append(f"    r{idx} = ctx.click_control(params.get({wt_name!r}, {wt_val!r}), params.get({q_name!r}, {q_val!r}), button={b_val!r}, clicks={c_val!r})")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_move":
            x_val = int(args.get("x", 0))
            y_val = int(args.get("y", 0))
            x_name = alloc_param("x", idx, x_val)
            y_name = alloc_param("y", idx, y_val)
            body_lines.append(f"    r{idx} = ctx.move_mouse(int(params.get({x_name!r}, {x_val!r})), int(params.get({y_name!r}, {y_val!r})))")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_scroll":
            d_val = int(args.get("delta", 0))
            d_name = alloc_param("delta", idx, d_val)
            body_lines.append(f"    r{idx} = ctx.scroll(int(params.get({d_name!r}, {d_val!r})))")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_type":
            t_val = str(args.get("text", ""))
            t_name = alloc_param("text", idx, t_val)
            body_lines.append(f"    r{idx} = ctx.type_text(params.get({t_name!r}, {t_val!r}))")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_hotkey":
            k_val = str(args.get("keys", ""))
            k_name = alloc_param("keys", idx, k_val)
            body_lines.append(f"    r{idx} = ctx.hotkey(params.get({k_name!r}, {k_val!r}))")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_clipboard_get":
            body_lines.append(f"    r{idx} = ctx.clipboard_get()")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_clipboard_set":
            t_val = str(args.get("text", ""))
            t_name = alloc_param("text", idx, t_val)
            body_lines.append(f"    r{idx} = ctx.clipboard_set(params.get({t_name!r}, {t_val!r}))")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_launch_app":
            tg_val = str(args.get("target", ""))
            tg_name = alloc_param("target", idx, tg_val)
            body_lines.append(f"    r{idx} = ctx.launch_app(params.get({tg_name!r}, {tg_val!r}))")
            body_lines.append(f"    if not r{idx}.get('ok'):")
            body_lines.append(f"        return {{'ok': False, 'failed_step': {idx}, 'detail': r{idx}}}")
            body_lines.append(f"    outputs.append(r{idx})")
        elif tname == "desktop_wait":
            s_val = float(args.get("seconds", 0.5))
            s_name = alloc_param("seconds", idx, s_val)
            body_lines.append(f"    r{idx} = ctx.wait(float(params.get({s_name!r}, {s_val!r})))")
            body_lines.append(f"    outputs.append(r{idx})")

    body_lines.append("    return {'ok': True, 'steps': outputs, 'last': outputs[-1]}")
    code = "\n".join(body_lines) + "\n"
    ok, _msg = validate_skill_code(code)
    if not ok:
        return None

    raw_desc = (goal or task_id or slug).strip().splitlines()[0]
    desc = raw_desc
    for pk, pv in sorted(used_params.items(), key=lambda kv: -len(str(kv[1]))):
        if isinstance(pv, str) and len(pv.strip()) >= 2:
            sv = pv.strip()
            desc = re.sub(
                rf"(?<![A-Za-z0-9_]){re.escape(sv)}(?![A-Za-z0-9_])",
                f"<{pk}>",
                desc,
            )
    desc = re.sub(r"\s*\[[0-9A-Fa-f]{6}\]", "", desc).strip()
    if len(seq) >= 2 and not desc.startswith("[1-step skill]"):
        desc = f"[1-step skill] {desc}"
    desc = desc[:160]
    params_schema = {k: {"type": type(v).__name__, "default": v} for k, v in used_params.items()}
    tags = sorted(set(tool_tags + [slug]))
    return {
        "slug": slug,
        "description": desc,
        "params_schema": params_schema,
        "tags": tags,
        "code": code,
    }

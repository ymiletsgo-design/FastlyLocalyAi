"""Full Windows 11 desktop perception & safe actuation tools (Win32 SendInput + UIAutomation + clipboard).

Perception methods are always read-only and safe:
- `list_windows`, `active_window`, `screen_size`, `screenshot`, `uia_inspect`, `clipboard_get`

Actuation methods are strictly gated by `allow_input=True`:
- `focus_window`, `move_mouse`, `click`, `click_control`, `scroll`, `type_text`,
  `hotkey`, `clipboard_set`, `launch_app`, `wait`
"""
from __future__ import annotations

import ctypes
import json
import re
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

# Win32 constants
SW_RESTORE = 9
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

CREATE_NEW_PROCESS_GROUP = 0x00000200

VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "lwin": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "bs": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pageup": 0x21,
    "pgdn": 0x22,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}
for _i in range(1, 13):
    VK_MAP[f"f{_i}"] = 0x6F + _i

BLOCKED_LAUNCH_PATTERNS = (
    re.compile(r"\bformat(\.com|\.exe)?\b", re.IGNORECASE),
    re.compile(r"\bdiskpart(\.exe)?\b", re.IGNORECASE),
    re.compile(r"\bbcdedit(\.exe)?\b", re.IGNORECASE),
    re.compile(r"\bshutdown(\.exe)?\b", re.IGNORECASE),
    re.compile(r"\breg(\.exe)?\b", re.IGNORECASE),
    re.compile(r"powershell.*-enc(odedcommand)?\b", re.IGNORECASE),
    re.compile(r"cmd\s+/c\s+rd\s+/s", re.IGNORECASE),
)

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


def _send_inputs(inputs: list[_INPUT]) -> int:
    arr = (_INPUT * len(inputs))(*inputs)
    return int(ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT)))


def _mouse_input(flags: int, data: int = 0) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_MOUSE
    inp.union.mi = _MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
    return inp


def _key_vk_input(vk: int, key_up: bool = False) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.union.ki = _KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if key_up else 0, 0, 0)
    return inp


def _key_unicode_input(code_unit: int, key_up: bool = False) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if key_up else 0)
    inp.union.ki = _KEYBDINPUT(0, code_unit & 0xFFFF, flags, 0, 0)
    return inp


UIA_ACTION_ALIASES: dict[str, str] = {
    "setvalue": "set_value",
    "set_value": "set_value",
    "set": "set_value",
    "invoke": "invoke",
    "click": "invoke",
    "press": "invoke",
    "toggle": "toggle",
    "check": "toggle",
    "select": "select",
    "switch": "select",
    "read": "read",
    "get": "read",
    "get_value": "read",
}


def normalize_uia_action(action: str) -> str:
    """Normalize common UIA action aliases into canonical tool action names."""
    raw = (action or "invoke").strip().lower()
    return UIA_ACTION_ALIASES.get(raw, raw)


def _clean_control_query(query: str) -> str:
    """Strip accidental label prefixes like `id=`, `automation_id=`, `name=` and surrounding quotes."""
    q = (query or "").strip()
    q = re.sub(r"^(?:automation_id|id|name)\s*=\s*", "", q, flags=re.IGNORECASE).strip()
    if len(q) >= 2 and q[0] == q[-1] and q[0] in ("'", '"'):
        q = q[1:-1].strip()
    return q


class DesktopTools:
    """Native Windows 11 desktop perception, UIA semantic control access, and safe SendInput actuation."""

    def __init__(self, screenshot_dir: Path, allow_input: bool = False) -> None:
        self.screenshot_dir = Path(screenshot_dir).resolve()
        self.allow_input = allow_input

    def _guard_input(self) -> dict[str, Any] | None:
        if not self.allow_input:
            return {"ok": False, "error": "Desktop input disabled (enable with allow_input=True / --allow-desktop-input)"}
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        return None

    @staticmethod
    def parse_hotkey(keys: str) -> list[int]:
        """Parse a hotkey chord string (e.g. 'ctrl+shift+s', 'alt+tab', 'enter') into Win32 VK codes."""
        if not keys or not isinstance(keys, str):
            raise ValueError("Empty hotkey string")
        vks: list[int] = []
        for raw in keys.split("+"):
            tok = raw.strip().lower()
            if not tok:
                continue
            if tok in VK_MAP:
                vks.append(VK_MAP[tok])
            elif len(tok) == 1 and ("a" <= tok <= "z" or "0" <= tok <= "9"):
                vks.append(ord(tok.upper()))
            else:
                raise ValueError(f"Unsupported hotkey token: {raw!r}")
        if not vks:
            raise ValueError("No valid key tokens found")
        return vks

    # ------------------------------------------------------------------
    # Perception (always read-only)
    # ------------------------------------------------------------------
    def active_window(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow())
        if not hwnd:
            return {"ok": True, "hwnd": 0, "title": "", "bounds": [0, 0, 0, 0]}
        length = int(user32.GetWindowTextLengthW(hwnd))
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value[:160]
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        return {
            "ok": True,
            "hwnd": hwnd,
            "title": title,
            "bounds": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
        }

    def list_windows(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        user32 = ctypes.windll.user32
        fg = int(user32.GetForegroundWindow())
        windows: list[dict[str, Any]] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length == 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            windows.append({
                "hwnd": int(hwnd),
                "title": buf.value[:160],
                "bounds": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                "is_foreground": int(hwnd) == fg,
            })
            return len(windows) < 80

        user32.EnumWindows(WNDENUMPROC(cb), 0)
        return {"ok": True, "windows": windows}

    def screen_size(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        user32 = ctypes.windll.user32
        return {"ok": True, "width": int(user32.GetSystemMetrics(0)), "height": int(user32.GetSystemMetrics(1))}

    def uia_inspect(self, window_title: str = "", max_items: int = 60) -> dict[str, Any]:
        """Inspect interactive UI Automation descendants with normalized window-relative positions."""
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        cap = max(1, min(int(max_items), 120))
        title_filter = (window_title or "").replace("'", "''")
        fg_hwnd = 0
        if not title_filter:
            fg = self.active_window()
            fg_hwnd = int(fg.get("hwnd", 0))
        script = (
            "Add-Type -AssemblyName UIAutomationClient; "
            "$ErrorActionPreference = 'Stop'; "
            "$root = [System.Windows.Automation.AutomationElement]::RootElement; "
            "$target = $null; "
            f"if ('{title_filter}') {{ "
            "  $cond = [System.Windows.Automation.Condition]::TrueCondition; "
            "  $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond); "
            "  foreach ($w in $wins) { "
            f"    if (([string]$w.Current.Name).IndexOf('{title_filter}', [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {{ $target = $w; break }} "
            "  } "
            "} else { "
            f"  if ({fg_hwnd} -ne 0) {{ "
            f"    try {{ $target = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{fg_hwnd}) }} catch {{}} "
            "  } "
            "  if (-not $target) { $target = [System.Windows.Automation.AutomationElement]::FocusedElement } "
            "}; "
            "if (-not $target) { Write-Output '{\"ok\":false,\"error\":\"window not found\"}'; exit 0 }; "
            "$wb = $target.Current.BoundingRectangle; "
            "$ww = if ($wb.Width -gt 0) { [double]$wb.Width } else { 1.0 }; "
            "$wh = if ($wb.Height -gt 0) { [double]$wb.Height } else { 1.0 }; "
            "$dcond = [System.Windows.Automation.Condition]::TrueCondition; "
            "$items = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, $dcond); "
            "$out = @(); "
            "foreach ($el in $items) { "
            "  try { "
            "    $c = $el.Current; "
            "    $ct = $c.ControlType.ProgrammaticName -replace '^ControlType\\.',''; "
            "    $nm = [string]$c.Name; $aid = [string]$c.AutomationId; "
            "    if (-not $nm -and -not $aid) { continue }; "
            "    $r = $c.BoundingRectangle; "
            "    if ($r.IsEmpty -or $r.Width -le 0 -or $r.Height -le 0) { continue }; "
            "    $cx = [int]($r.Left + ($r.Width / 2.0)); "
            "    $cy = [int]($r.Top + ($r.Height / 2.0)); "
            "    $rx = [Math]::Round((($r.Left + ($r.Width / 2.0)) - $wb.Left) / $ww, 3); "
            "    $ry = [Math]::Round((($r.Top + ($r.Height / 2.0)) - $wb.Top) / $wh, 3); "
            "    $pats = @(); $val = $null; $tstate = $null; $sel = $null; "
            "    $pObj = $null; "
            "    if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pObj)) { $pats += 'Invoke' }; "
            "    $pObj = $null; "
            "    if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pObj)) { "
            "      $pats += 'Value'; "
            "      try { $v = [string]$pObj.Current.Value; $val = $v.Substring(0, [Math]::Min($v.Length, 160)) } catch {} "
            "    }; "
            "    $pObj = $null; "
            "    if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pObj)) { "
            "      $pats += 'Toggle'; "
            "      try { $tstate = [string]$pObj.Current.ToggleState } catch {} "
            "    }; "
            "    $pObj = $null; "
            "    if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pObj)) { "
            "      $pats += 'SelectionItem'; "
            "      try { $sel = [bool]$pObj.Current.IsSelected } catch {} "
            "    }; "
            "    $out += [ordered]@{ name = $nm.Substring(0, [Math]::Min($nm.Length, 80)); "
            "      control_type = $ct; automation_id = $aid.Substring(0, [Math]::Min($aid.Length, 64)); "
            "      rect = @([int]$r.Left, [int]$r.Top, [int]$r.Right, [int]$r.Bottom); "
            "      center = @($cx, $cy); rel_pos = @($rx, $ry); enabled = [bool]$c.IsEnabled; "
            "      patterns = $pats; value = $val; toggle_state = $tstate; selected = $sel }; "
            f"    if ($out.Count -ge {cap}) {{ break }} "
            "  } catch {} "
            "}; "
            "$res = [ordered]@{ ok = $true; window_title = [string]$target.Current.Name; "
            "  window_bounds = @([int]$wb.Left, [int]$wb.Top, [int]$wb.Right, [int]$wb.Bottom); elements = $out }; "
            "$res | ConvertTo-Json -Depth 5 -Compress"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=12,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "uia_inspect timed out"}
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr[:400]}
        raw = proc.stdout.strip()
        if not raw:
            return {"ok": False, "error": "uia_inspect returned empty output"}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {"ok": False, "error": f"uia_inspect invalid JSON: {raw[:200]}"}
        if isinstance(parsed, dict) and isinstance(parsed.get("elements"), dict):
            parsed["elements"] = [parsed["elements"]]
        return parsed

    def uia_tree(self, window_title: str = "", max_items: int = 40) -> dict[str, Any]:
        """Backwards-compatible wrapper around `uia_inspect`."""
        return self.uia_inspect(window_title=window_title, max_items=max_items)

    def uia_action(
        self,
        window_title: str,
        query: str,
        action: str = "invoke",
        value: str = "",
    ) -> dict[str, Any]:
        """Direct background-safe UIA semantic pattern action (no mouse cursor movement needed)."""
        act = normalize_uia_action(action)
        if act not in ("read", "invoke", "set_value", "toggle", "select"):
            return {"ok": False, "error": f"Invalid uia_action: {action}. Use read, invoke, set_value, toggle, or select."}
        if act != "read":
            guard = self._guard_input()
            if guard:
                return guard
        elif sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        q = _clean_control_query(query)
        if not q:
            return {"ok": False, "error": "query is required"}

        title_filter = (window_title or "").replace("'", "''")
        q_ps = q.replace("'", "''")
        val_ps = str(value or "").replace("'", "''")
        fg_hwnd = 0
        if not title_filter:
            fg = self.active_window()
            fg_hwnd = int(fg.get("hwnd", 0))

        script = (
            "Add-Type -AssemblyName UIAutomationClient; "
            "$ErrorActionPreference = 'Stop'; "
            "$root = [System.Windows.Automation.AutomationElement]::RootElement; "
            "$target = $null; "
            f"if ('{title_filter}') {{ "
            "  $cond = [System.Windows.Automation.Condition]::TrueCondition; "
            "  $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond); "
            "  foreach ($w in $wins) { "
            f"    if (([string]$w.Current.Name).IndexOf('{title_filter}', [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {{ $target = $w; break }} "
            "  } "
            "} else { "
            f"  if ({fg_hwnd} -ne 0) {{ "
            f"    try {{ $target = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{fg_hwnd}) }} catch {{}} "
            "  } "
            "  if (-not $target) { $target = [System.Windows.Automation.AutomationElement]::FocusedElement } "
            "}; "
            "if (-not $target) { Write-Output '{\"ok\":false,\"error\":\"window not found\"}'; exit 0 }; "
            "$dcond = [System.Windows.Automation.Condition]::TrueCondition; "
            "$items = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, $dcond); "
            f"$q = '{q_ps}'.ToLowerInvariant(); "
            "$el = $null; "
            "foreach ($cand in $items) { "
            "  try { "
            "    if (-not $cand.Current.IsEnabled) { continue }; "
            "    $nm = ([string]$cand.Current.Name).Trim().ToLowerInvariant(); "
            "    $aid = ([string]$cand.Current.AutomationId).Trim().ToLowerInvariant(); "
            "    if ($aid -eq $q -or $nm -eq $q) { $el = $cand; break } "
            "  } catch {} "
            "}; "
            "if (-not $el) { "
            "  foreach ($cand in $items) { "
            "    try { "
            "      if (-not $cand.Current.IsEnabled) { continue }; "
            "      $nm = ([string]$cand.Current.Name).ToLowerInvariant(); "
            "      $aid = ([string]$cand.Current.AutomationId).ToLowerInvariant(); "
            "      if ($aid.Contains($q) -or $nm.Contains($q)) { $el = $cand; break } "
            "    } catch {} "
            "  } "
            "}; "
            f"if (-not $el) {{ @{{ ok = $false; error = 'control not found matching: {q_ps}'; window_title = [string]$target.Current.Name }} | ConvertTo-Json -Compress; exit 0 }}; "
            f"$act = '{act}'; "
            "try { "
            "  $pObj = $null; "
            "  if ($act -eq 'invoke') { "
            "    if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pObj)) { $pObj.Invoke() } "
            "    elseif ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pObj)) { $pObj.Select() } "
            "    elseif ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pObj)) { $pObj.Toggle() } "
            "    else { throw 'Element does not support Invoke/Select/Toggle pattern' } "
            "  } elseif ($act -eq 'set_value') { "
            "    if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pObj)) { "
            f"      $pObj.SetValue('{val_ps}') "
            "    } else { throw 'Element does not support ValuePattern' } "
            "  } elseif ($act -eq 'toggle') { "
            "    if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pObj)) { "
            f"      $want = '{val_ps}'.Trim().ToLowerInvariant(); "
            "      $cur = ([string]$pObj.Current.ToggleState).ToLowerInvariant(); "
            "      if ($want -eq 'on' -or $want -eq 'true' -or $want -eq '1') { if ($cur -ne 'on') { $pObj.Toggle() } } "
            "      elseif ($want -eq 'off' -or $want -eq 'false' -or $want -eq '0') { if ($cur -ne 'off') { $pObj.Toggle() } } "
            "      else { $pObj.Toggle() } "
            "    } "
            "    else { throw 'Element does not support TogglePattern' } "
            "  } elseif ($act -eq 'select') { "
            "    if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pObj)) { $pObj.Select() } "
            "    else { throw 'Element does not support SelectionItemPattern' } "
            "  }; "
            "  Start-Sleep -Milliseconds 40; "
            "  $pats = @(); $rval = $null; $rtoggle = $null; $rsel = $null; "
            "  $pObj = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pObj)) { $pats += 'Invoke' }; "
            "  $pObj = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pObj)) { $pats += 'Value'; try { $rval = [string]$pObj.Current.Value } catch {} }; "
            "  $pObj = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pObj)) { $pats += 'Toggle'; try { $rtoggle = [string]$pObj.Current.ToggleState } catch {} }; "
            "  $pObj = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pObj)) { $pats += 'SelectionItem'; try { $rsel = [bool]$pObj.Current.IsSelected } catch {} }; "
            "  $ct = $el.Current.ControlType.ProgrammaticName -replace '^ControlType\\.',''; "
            "  $res = [ordered]@{ ok = $true; window_title = [string]$target.Current.Name; action = $act; "
            "    control = [ordered]@{ name = [string]$el.Current.Name; automation_id = [string]$el.Current.AutomationId; "
            "      control_type = $ct; value = $rval; toggle_state = $rtoggle; selected = $rsel; patterns = $pats } }; "
            "  $res | ConvertTo-Json -Depth 4 -Compress "
            "} catch { "
            "  @{ ok = $false; error = $_.Exception.Message; window_title = [string]$target.Current.Name; action = $act } | ConvertTo-Json -Compress "
            "}"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=12,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "uia_action timed out"}
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr[:400]}
        raw = proc.stdout.strip()
        if not raw:
            return {"ok": False, "error": "uia_action returned empty output"}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"ok": False, "error": f"uia_action invalid JSON: {raw[:200]}"}

    def wait_for_window(self, title_query: str, timeout_s: float = 5.0) -> dict[str, Any]:
        """Poll visible windows until one matches `title_query`."""
        q = (title_query or "").strip().lower()
        if not q:
            return {"ok": False, "error": "title_query is required"}
        deadline = time.monotonic() + max(0.2, min(float(timeout_s), 10.0))
        while True:
            wins = self.list_windows()
            if wins.get("ok"):
                match = next((w for w in wins["windows"] if q in str(w.get("title", "")).lower()), None)
                if match:
                    return {"ok": True, "window": match}
            if time.monotonic() >= deadline:
                return {"ok": False, "error": f"Timed out waiting for window matching: {title_query}"}
            time.sleep(0.15)

    def wait_for_control(self, window_title: str, query: str, timeout_s: float = 5.0) -> dict[str, Any]:
        """Poll UIA tree of `window_title` until enabled control matching `query` appears."""
        q = _clean_control_query(query).lower()
        if not q:
            return {"ok": False, "error": "query is required"}
        deadline = time.monotonic() + max(0.2, min(float(timeout_s), 10.0))
        while True:
            insp = self.uia_inspect(window_title=window_title, max_items=80)
            if insp.get("ok"):
                for el in insp.get("elements", []):
                    if not el.get("enabled", True):
                        continue
                    if q in str(el.get("name", "")).lower() or q in str(el.get("automation_id", "")).lower():
                        return {"ok": True, "window_title": insp.get("window_title", window_title), "control": el}
            if time.monotonic() >= deadline:
                return {"ok": False, "error": f"Timed out waiting for control '{query}' in '{window_title}'"}
            time.sleep(0.25)

    def clipboard_get(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(None):
            return {"ok": False, "error": "Failed to open clipboard"}
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return {"ok": True, "text": ""}
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return {"ok": False, "error": "GlobalLock failed"}
            try:
                text = ctypes.wstring_at(ptr)
                return {"ok": True, "text": text[:16000]}
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def screenshot(self, filename: str = "screen.png") -> dict[str, Any]:
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        out = (self.screenshot_dir / filename).resolve()
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        ps_path = str(out).replace("'", "''")
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds; "
            "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
            "$g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size); "
            f"$bmp.Save('{ps_path}', [System.Drawing.Imaging.ImageFormat]::Png); "
            "$g.Dispose(); $bmp.Dispose(); Write-Output \"$($b.Width)x$($b.Height)\""
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=15,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0 or not out.exists():
            return {"ok": False, "error": proc.stderr[:400]}
        return {"ok": True, "path": str(out), "size_px": proc.stdout.strip(), "bytes": out.stat().st_size}

    # ------------------------------------------------------------------
    # Actuation (strictly gated by `allow_input=True`)
    # ------------------------------------------------------------------
    def focus_window(self, title_query: str) -> dict[str, Any]:
        guard = self._guard_input()
        if guard:
            return guard
        q = (title_query or "").strip().lower()
        if not q:
            return {"ok": False, "error": "title_query is required"}
        wins = self.list_windows()
        if not wins.get("ok"):
            return wins
        match = next((w for w in wins["windows"] if q in str(w.get("title", "")).lower()), None)
        if not match:
            return {"ok": False, "error": f"window not found matching: {title_query}"}
        user32 = ctypes.windll.user32
        hwnd = int(match["hwnd"])
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.08)
        fg = int(user32.GetForegroundWindow())
        return {
            "ok": True,
            "hwnd": hwnd,
            "title": match["title"],
            "focused": fg == hwnd,
        }

    def move_mouse(self, x: int, y: int) -> dict[str, Any]:
        guard = self._guard_input()
        if guard:
            return guard
        sz = self.screen_size()
        cx = max(0, min(int(x), sz["width"] - 1))
        cy = max(0, min(int(y), sz["height"] - 1))
        ctypes.windll.user32.SetCursorPos(cx, cy)
        return {"ok": True, "x": cx, "y": cy}

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> dict[str, Any]:
        guard = self._guard_input()
        if guard:
            return guard
        btn = (button or "left").strip().lower()
        if btn == "right":
            down_f, up_f = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        elif btn == "middle":
            down_f, up_f = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
        else:
            btn = "left"
            down_f, up_f = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        n_clicks = max(1, min(int(clicks), 3))
        pos = self.move_mouse(x, y)
        if not pos.get("ok"):
            return pos
        inputs: list[_INPUT] = []
        for _ in range(n_clicks):
            inputs.append(_mouse_input(down_f))
            inputs.append(_mouse_input(up_f))
        sent = _send_inputs(inputs)
        if sent != len(inputs):
            return {"ok": False, "error": f"SendInput sent {sent}/{len(inputs)} mouse events"}
        return {"ok": True, "x": pos["x"], "y": pos["y"], "button": btn, "clicks": n_clicks}

    def click_control(
        self,
        window_title: str,
        query: str,
        button: str = "left",
        clicks: int = 1,
    ) -> dict[str, Any]:
        """Semantic UIA click: locate enabled control by name/automation_id, focus window, click center."""
        guard = self._guard_input()
        if guard:
            return guard
        q = _clean_control_query(query).lower()
        if not q:
            return {"ok": False, "error": "control query is required"}
        insp = self.uia_inspect(window_title=window_title, max_items=80)
        if not insp.get("ok"):
            return insp
        elements = [el for el in insp.get("elements", []) if el.get("enabled", True)]
        target = next(
            (
                el
                for el in elements
                if str(el.get("name", "")).strip().lower() == q
                or str(el.get("automation_id", "")).strip().lower() == q
            ),
            None,
        )
        if target is None:
            target = next(
                (
                    el
                    for el in elements
                    if q in str(el.get("name", "")).lower()
                    or q in str(el.get("automation_id", "")).lower()
                ),
                None,
            )
        if target is None:
            return {"ok": False, "error": f"control not found matching: {query}", "window_title": insp.get("window_title", window_title)}
        wt = str(insp.get("window_title") or window_title)
        if wt:
            self.focus_window(wt)
        cx, cy = target["center"]
        clk = self.click(int(cx), int(cy), button=button, clicks=clicks)
        if not clk.get("ok"):
            return clk
        return {
            "ok": True,
            "window_title": wt,
            "control": target,
            "x": clk["x"],
            "y": clk["y"],
            "button": clk["button"],
            "clicks": clk["clicks"],
        }

    def scroll(self, delta: int, x: int | None = None, y: int | None = None) -> dict[str, Any]:
        guard = self._guard_input()
        if guard:
            return guard
        if x is not None and y is not None:
            self.move_mouse(x, y)
        sent = _send_inputs([_mouse_input(MOUSEEVENTF_WHEEL, int(delta))])
        if sent != 1:
            return {"ok": False, "error": "SendInput failed for scroll"}
        return {"ok": True, "delta": int(delta)}

    def type_text(self, text: str, interval_ms: int = 0) -> dict[str, Any]:
        """Layout-independent Unicode typing via SendInput (works for Russian Cyrillic & English)."""
        guard = self._guard_input()
        if guard:
            return guard
        s = str(text or "")
        delay = max(0.0, min(float(interval_ms) / 1000.0, 0.2))
        typed = 0
        for ch in s:
            if ch == "\r":
                continue
            if ch == "\n":
                pair = [_key_vk_input(VK_MAP["enter"], False), _key_vk_input(VK_MAP["enter"], True)]
            elif ch == "\t":
                pair = [_key_vk_input(VK_MAP["tab"], False), _key_vk_input(VK_MAP["tab"], True)]
            else:
                utf16 = ch.encode("utf-16-le")
                pair = []
                for i in range(0, len(utf16), 2):
                    unit = int.from_bytes(utf16[i : i + 2], "little")
                    pair.append(_key_unicode_input(unit, False))
                    pair.append(_key_unicode_input(unit, True))
            if _send_inputs(pair) != len(pair):
                return {"ok": False, "error": "SendInput failed during type_text", "typed_chars": typed}
            typed += 1
            if delay > 0:
                time.sleep(delay)
        return {"ok": True, "typed_chars": typed}

    def hotkey(self, keys: str) -> dict[str, Any]:
        guard = self._guard_input()
        if guard:
            return guard
        try:
            vks = self.parse_hotkey(keys)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        inputs: list[_INPUT] = [_key_vk_input(vk, False) for vk in vks]
        inputs.extend(_key_vk_input(vk, True) for vk in reversed(vks))
        sent = _send_inputs(inputs)
        if sent != len(inputs):
            return {"ok": False, "error": f"SendInput sent {sent}/{len(inputs)} key events"}
        return {"ok": True, "keys": keys, "vks": vks}

    def clipboard_set(self, text: str) -> dict[str, Any]:
        guard = self._guard_input()
        if guard:
            return guard
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        data = (str(text or "") + "\0").encode("utf-16-le")
        if not user32.OpenClipboard(None):
            return {"ok": False, "error": "Failed to open clipboard"}
        try:
            user32.EmptyClipboard()
            hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not hmem:
                return {"ok": False, "error": "GlobalAlloc failed"}
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                kernel32.GlobalFree(hmem)
                return {"ok": False, "error": "GlobalLock failed"}
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                kernel32.GlobalUnlock(hmem)
            if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
                kernel32.GlobalFree(hmem)
                return {"ok": False, "error": "SetClipboardData failed"}
            return {"ok": True, "chars": len(str(text or ""))}
        finally:
            user32.CloseClipboard()

    def launch_app(self, target: str, args: list[str] | None = None) -> dict[str, Any]:
        guard = self._guard_input()
        if guard:
            return guard
        tgt = (target or "").strip()
        if not tgt:
            return {"ok": False, "error": "target is required"}
        cmd_str = " ".join([tgt] + [str(a) for a in (args or [])])
        for pat in BLOCKED_LAUNCH_PATTERNS:
            if pat.search(cmd_str):
                return {"ok": False, "blocked": True, "error": f"Blocked unsafe launch target matching {pat.pattern}"}
        try:
            proc = subprocess.Popen(
                [tgt, *[str(a) for a in (args or [])]],
                creationflags=CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
            return {"ok": True, "pid": int(proc.pid), "target": tgt}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def wait(self, seconds: float = 0.5) -> dict[str, Any]:
        dur = max(0.05, min(float(seconds), 5.0))
        time.sleep(dur)
        return {"ok": True, "slept_s": dur}

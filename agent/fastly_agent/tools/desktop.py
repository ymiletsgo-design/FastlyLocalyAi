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
SW_MAXIMIZE = 3
SW_MINIMIZE = 6
SW_RESTORE = 9
WM_CLOSE = 0x0010
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000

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
    """Native Windows 11 desktop perception, UIA semantic control access, hybrid CV/OCR, and safe SendInput actuation."""

    def __init__(
        self,
        screenshot_dir: Path,
        allow_input: bool = False,
        session_policy: Any | None = None,
        use_persistent_uia: bool = True,
    ) -> None:
        self.screenshot_dir = Path(screenshot_dir).resolve()
        self.allow_input = allow_input
        self.session_policy = session_policy
        self.use_persistent_uia = use_persistent_uia
        self._uia_worker: Any | None = None
        self._perceptor: Any | None = None
        self._cdp_bridge: Any | None = None
        self._held_vks: set[int] = set()
        self._held_buttons: set[str] = set()
        if sys.platform == "win32":
            try:
                from ..perception.dpi import ensure_per_monitor_dpi_v2
                ensure_per_monitor_dpi_v2()
            except Exception:
                pass

    def register_browser_cdp(self, title_substr: str, cdp_port: int) -> None:
        """Register an isolated loopback CDP port for an authorized browser window."""
        if self._cdp_bridge is None:
            from ..perception.cdp_bridge import CdpBrowserBridge
            self._cdp_bridge = CdpBrowserBridge()
        self._cdp_bridge.register(title_substr, int(cdp_port))

    def _get_uia_worker(self) -> Any | None:
        if not self.use_persistent_uia or sys.platform != "win32":
            return None
        if self._uia_worker is None:
            from ..perception.uia_worker import PersistentUiaWorker
            self._uia_worker = PersistentUiaWorker()
        return self._uia_worker

    def _get_perceptor(self) -> Any:
        if self._perceptor is None:
            from ..perception.hybrid import HybridPerceptor
            self._perceptor = HybridPerceptor(target_fps=25.0, capture_backend="print_window")
        return self._perceptor

    def perception_metrics(self) -> dict[str, Any]:
        if self._perceptor is None:
            return {"capture_fps": 0.0, "vision_fps": 0.0, "cv_calls": 0, "ocr_calls": 0, "frames_dropped": 0}
        return self._perceptor.metrics()

    def close(self) -> None:
        if self._uia_worker is not None:
            try:
                self._uia_worker.close()
            except Exception:
                pass
            self._uia_worker = None
        if self._perceptor is not None:
            try:
                self._perceptor.close()
            except Exception:
                pass
            self._perceptor = None

    def release_all_keys(self) -> dict[str, Any]:
        """Release all modifier keys, held custom keys, and mouse buttons unconditionally (safety / stop / finally)."""
        if sys.platform != "win32":
            self._held_vks.clear()
            self._held_buttons.clear()
            return {"ok": True, "released": 0}
        vks = {0x11, 0xA2, 0xA3, 0x10, 0xA0, 0xA1, 0x12, 0xA4, 0xA5, 0x5B, 0x5C} | self._held_vks
        inputs: list[_INPUT] = [_key_vk_input(vk, True) for vk in sorted(vks)]
        inputs.extend([
            _mouse_input(MOUSEEVENTF_LEFTUP),
            _mouse_input(MOUSEEVENTF_RIGHTUP),
            _mouse_input(MOUSEEVENTF_MIDDLEUP),
        ])
        sent = _send_inputs(inputs)
        self._held_vks.clear()
        self._held_buttons.clear()
        return {"ok": True, "released": sent}

    def _check_policy_for_window(self, title: str, hwnd: int = 0, for_input: bool = True) -> dict[str, Any] | None:
        if self.session_policy is None:
            return None
        pid = 0
        eff_title = title or ""
        if hwnd and sys.platform == "win32":
            try:
                from ..perception.dpi import get_window_pid, get_window_title
                pid = get_window_pid(hwnd)
                if not eff_title:
                    eff_title = get_window_title(hwnd)
            except Exception:
                pass
        ok_pol, reason = self.session_policy.check_window_allowed(eff_title, pid=pid, for_input=for_input)
        if not ok_pol:
            if for_input:
                self.release_all_keys()
            return {"ok": False, "guarded": True, "error": reason}
        return None

    def _resolve_window_hwnd(self, title_query: str = "") -> tuple[int, str]:
        if sys.platform != "win32":
            return 0, ""
        q = (title_query or "").strip().lower()
        if not q:
            fg = self.active_window()
            return int(fg.get("hwnd", 0)), str(fg.get("title", ""))
        wins = self.list_windows()
        if not wins.get("ok"):
            return 0, ""
        match = next((w for w in wins["windows"] if q in str(w.get("title", "")).lower()), None)
        if not match:
            return 0, ""
        return int(match["hwnd"]), str(match["title"])

    def _guard_input(self) -> dict[str, Any] | None:
        if not self.allow_input:
            return {"ok": False, "error": "Desktop input disabled (enable with allow_input=True / --allow-desktop-input)"}
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        if self.session_policy is not None and self.session_policy.is_stopped():
            self.release_all_keys()
            return {"ok": False, "guarded": True, "error": "Emergency stop is active"}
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
            is_hung = bool(user32.IsHungAppWindow(hwnd))
            windows.append({
                "hwnd": int(hwnd),
                "title": buf.value[:160],
                "bounds": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                "is_foreground": int(hwnd) == fg,
                "is_hung": is_hung,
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
        hwnd_chk, resolved_t = self._resolve_window_hwnd(window_title)
        if window_title or hwnd_chk:
            pol_err = self._check_policy_for_window(resolved_t or window_title, hwnd=hwnd_chk, for_input=False)
            if pol_err:
                return pol_err
        if hwnd_chk:
            res_ptr = ctypes.c_size_t(0)
            u32 = ctypes.windll.user32
            hung = bool(u32.IsHungAppWindow(hwnd_chk)) or (
                u32.SendMessageTimeoutW(hwnd_chk, 0x0000, 0, 0, 0x0002, 400, ctypes.byref(res_ptr)) == 0
            )
            if hung:
                return {
                    "ok": False,
                    "is_hung": True,
                    "hwnd": hwnd_chk,
                    "window_title": resolved_t or window_title,
                    "error": f"Window '{resolved_t or window_title}' is unresponsive (hung UI thread).",
                }
        if (
            self._cdp_bridge is not None
            and self._cdp_bridge.match_port(resolved_t or window_title)
        ):
            cdp_res = self._cdp_bridge.inspect_page(resolved_t or window_title, max_items=cap)
            if cdp_res.get("ok") and cdp_res.get("elements"):
                return cdp_res
        worker = self._get_uia_worker()
        if worker is not None:
            try:
                fg_hwnd = 0 if window_title else int(self.active_window().get("hwnd", 0))
                res_w = worker.call({"op": "inspect", "window_title": window_title or "", "fg_hwnd": fg_hwnd, "max_items": cap})
                if isinstance(res_w, dict):
                    els = res_w.get("elements") or []
                    if (
                        self._cdp_bridge is not None
                        and self._cdp_bridge.match_port(str(res_w.get("window_title") or window_title))
                        and len(els) <= 6
                    ):
                        cdp_res = self._cdp_bridge.inspect_page(str(res_w.get("window_title") or window_title), max_items=cap)
                        if cdp_res.get("ok") and cdp_res.get("elements"):
                            return cdp_res
                    return res_w
            except Exception:
                pass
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

        hwnd_chk, resolved_t = self._resolve_window_hwnd(window_title)
        pol_err = self._check_policy_for_window(resolved_t or window_title, hwnd=hwnd_chk, for_input=(act != "read"))
        if pol_err:
            return pol_err
        if hwnd_chk and act != "read":
            res_ptr = ctypes.c_size_t(0)
            u32 = ctypes.windll.user32
            if bool(u32.IsHungAppWindow(hwnd_chk)) or (
                u32.SendMessageTimeoutW(hwnd_chk, 0x0000, 0, 0, 0x0002, 400, ctypes.byref(res_ptr)) == 0
            ):
                return {
                    "ok": False,
                    "is_hung": True,
                    "hwnd": hwnd_chk,
                    "window_title": resolved_t or window_title,
                    "error": f"Window '{resolved_t or window_title}' is unresponsive (hung UI thread); action '{act}' was NOT executed.",
                }
        if (
            self._cdp_bridge is not None
            and act != "read"
            and self._cdp_bridge.match_port(resolved_t or window_title)
        ):
            cdp_act = self._cdp_bridge.act_on_page(resolved_t or window_title, q, action=act, value=str(value or ""))
            if isinstance(cdp_act, dict) and cdp_act.get("ok"):
                return cdp_act

        worker = self._get_uia_worker()
        if worker is not None:
            try:
                fg_hwnd = 0 if window_title else int(self.active_window().get("hwnd", 0))
                res_w = worker.call({
                    "op": "action",
                    "window_title": window_title or "",
                    "fg_hwnd": fg_hwnd,
                    "query": q,
                    "action": act,
                    "value": str(value or ""),
                })
                if isinstance(res_w, dict):
                    if (
                        not res_w.get("ok")
                        and self._cdp_bridge is not None
                        and self._cdp_bridge.match_port(str(res_w.get("window_title") or window_title))
                    ):
                        cdp_act = self._cdp_bridge.act_on_page(str(res_w.get("window_title") or window_title), q, action=act, value=str(value or ""))
                        if isinstance(cdp_act, dict):
                            return cdp_act
                    return res_w
            except Exception:
                pass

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
        hwnd = int(match["hwnd"])
        pol_err = self._check_policy_for_window(str(match["title"]), hwnd=hwnd, for_input=True)
        if pol_err:
            return pol_err
        user32 = ctypes.windll.user32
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

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1, _verified_hwnd: int = 0) -> dict[str, Any]:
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
        if self.session_policy is not None:
            fg = self.active_window()
            fg_hwnd = int(fg.get("hwnd", 0))
            if _verified_hwnd and fg_hwnd in (0, _verified_hwnd):
                pass
            else:
                pol_err = self._check_policy_for_window(str(fg.get("title", "")), hwnd=fg_hwnd, for_input=True)
                if pol_err:
                    return pol_err
        pos = self.move_mouse(x, y)
        cx_out = int(pos["x"]) if pos.get("ok") else int(x)
        cy_out = int(pos["y"]) if pos.get("ok") else int(y)
        inputs: list[_INPUT] = []
        for _ in range(n_clicks):
            inputs.append(_mouse_input(down_f))
            inputs.append(_mouse_input(up_f))
        sent = _send_inputs(inputs)
        if sent == len(inputs):
            return {"ok": True, "x": cx_out, "y": cy_out, "button": btn, "clicks": n_clicks, "delivery": "send_input"}
        if sent == 0 and _verified_hwnd and sys.platform == "win32":
            # Window-scoped fallback for non-interactive runner shells on explicitly authorized HWND only.
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            u32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
            u32.ScreenToClient.restype = wintypes.BOOL
            u32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
            u32.ChildWindowFromPointEx.restype = wintypes.HWND
            u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.PostMessageW.restype = wintypes.BOOL

            target_h = int(_verified_hwnd)
            pt = wintypes.POINT(int(x), int(y))
            u32.ScreenToClient(target_h, ctypes.byref(pt))
            for _ in range(4):
                ch = u32.ChildWindowFromPointEx(target_h, pt, 0)
                if not ch or int(ch) == target_h:
                    break
                target_h = int(ch)
                pt = wintypes.POINT(int(x), int(y))
                u32.ScreenToClient(target_h, ctypes.byref(pt))

            lp = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
            if btn == "right":
                m_down, m_up, mk = 0x0204, 0x0205, 0x0002
            elif btn == "middle":
                m_down, m_up, mk = 0x0207, 0x0208, 0x0010
            else:
                m_down, m_up, mk = 0x0201, 0x0202, 0x0001
            u32.PostMessageW(target_h, 0x0200, 0, lp)  # WM_MOUSEMOVE
            ok_all = True
            for _ in range(n_clicks):
                ok_d = bool(u32.PostMessageW(target_h, m_down, mk, lp))
                time.sleep(0.02)
                ok_u = bool(u32.PostMessageW(target_h, m_up, 0, lp))
                ok_all = ok_all and ok_d and ok_u
            if ok_all:
                return {"ok": True, "x": int(x), "y": int(y), "button": btn, "clicks": n_clicks, "delivery": "post_message"}
        return {"ok": False, "error": f"SendInput sent {sent}/{len(inputs)} mouse events"}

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
        v_hwnd = int(insp.get("hwnd", 0))
        if not v_hwnd and wt:
            v_hwnd, _ = self._resolve_window_hwnd(wt)
        if button == "left" and int(clicks) == 1 and "Invoke" in (target.get("patterns") or []):
            inv = self.uia_action(wt, target.get("automation_id") or query, action="invoke")
            if inv.get("ok"):
                return {
                    "ok": True,
                    "window_title": wt,
                    "control": target,
                    "delivery": "uia_invoke",
                    "button": "left",
                    "clicks": 1,
                }
        if wt:
            self.focus_window(wt)
        cx, cy = target["center"]
        clk = self.click(int(cx), int(cy), button=button, clicks=clicks, _verified_hwnd=v_hwnd)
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

    def scroll(self, delta: int, x: int | None = None, y: int | None = None, _verified_hwnd: int = 0) -> dict[str, Any]:
        guard = self._guard_input()
        if guard:
            return guard
        if self.session_policy is not None:
            fg = self.active_window()
            fg_hwnd = int(fg.get("hwnd", 0))
            if not (_verified_hwnd and fg_hwnd in (0, _verified_hwnd)):
                pol_err = self._check_policy_for_window(str(fg.get("title", "")), hwnd=fg_hwnd, for_input=True)
                if pol_err:
                    return pol_err
        if x is not None and y is not None:
            self.move_mouse(x, y)
        sent = _send_inputs([_mouse_input(MOUSEEVENTF_WHEEL, int(delta))])
        if sent == 1:
            return {"ok": True, "delta": int(delta), "delivery": "send_input"}
        if sent == 0 and _verified_hwnd and sys.platform == "win32":
            u32 = ctypes.windll.user32
            wp = ((int(delta) & 0xFFFF) << 16)
            px = int(x or 0) & 0xFFFF
            py = int(y or 0) & 0xFFFF
            lp = (py << 16) | px
            if u32.PostMessageW(int(_verified_hwnd), 0x020A, wp, lp):
                return {"ok": True, "delta": int(delta), "delivery": "post_message"}
        return {"ok": False, "error": "SendInput failed for scroll"}

    def scroll_horizontal(self, delta: int, x: int | None = None, y: int | None = None, _verified_hwnd: int = 0) -> dict[str, Any]:
        """Horizontal mouse-wheel scroll (positive=right, negative=left)."""
        guard = self._guard_input()
        if guard:
            return guard
        if self.session_policy is not None:
            fg = self.active_window()
            fg_hwnd = int(fg.get("hwnd", 0))
            if not (_verified_hwnd and fg_hwnd in (0, _verified_hwnd)):
                pol_err = self._check_policy_for_window(str(fg.get("title", "")), hwnd=fg_hwnd, for_input=True)
                if pol_err:
                    return pol_err
        if x is not None and y is not None:
            self.move_mouse(x, y)
        sent = _send_inputs([_mouse_input(MOUSEEVENTF_HWHEEL, int(delta))])
        if sent == 1:
            return {"ok": True, "delta": int(delta), "direction": "horizontal", "delivery": "send_input"}
        if sent == 0 and _verified_hwnd and sys.platform == "win32":
            u32 = ctypes.windll.user32
            wp = ((int(delta) & 0xFFFF) << 16)
            lp = ((int(y or 0) & 0xFFFF) << 16) | (int(x or 0) & 0xFFFF)
            if u32.PostMessageW(int(_verified_hwnd), 0x020E, wp, lp):
                return {"ok": True, "delta": int(delta), "direction": "horizontal", "delivery": "post_message"}
        return {"ok": False, "error": "SendInput failed for horizontal scroll"}

    def mouse_button(self, button: str = "left", action: str = "down") -> dict[str, Any]:
        """Press and hold (`down`) or release (`up`) a mouse button; always tracked for emergency release."""
        guard = self._guard_input()
        if guard:
            return guard
        btn = (button or "left").strip().lower()
        act = (action or "down").strip().lower()
        if act not in ("down", "up"):
            return {"ok": False, "error": f"invalid mouse action: {action} (use down or up)"}
        mapping = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }
        if btn not in mapping:
            return {"ok": False, "error": f"invalid mouse button: {button}"}
        if self.session_policy is not None and act == "down":
            fg = self.active_window()
            pol_err = self._check_policy_for_window(str(fg.get("title", "")), hwnd=int(fg.get("hwnd", 0)), for_input=True)
            if pol_err:
                return pol_err
        flag = mapping[btn][0 if act == "down" else 1]
        sent = _send_inputs([_mouse_input(flag)])
        if sent != 1:
            return {"ok": False, "error": f"SendInput failed for mouse {btn} {act}"}
        if act == "down":
            self._held_buttons.add(btn)
        else:
            self._held_buttons.discard(btn)
        return {"ok": True, "button": btn, "action": act, "held_buttons": sorted(self._held_buttons)}

    def drag(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        button: str = "left",
        duration_ms: int = 250,
        steps: int = 16,
        window_title: str = "",
        _verified_hwnd: int = 0,
    ) -> dict[str, Any]:
        """Smooth press-drag-release trajectory from (x1, y1) to (x2, y2) with guaranteed button release."""
        guard = self._guard_input()
        if guard:
            return guard
        btn = (button or "left").strip().lower()
        mapping = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0x0201, 0x0202, 0x0001),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0x0204, 0x0205, 0x0002),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0x0207, 0x0208, 0x0010),
        }
        if btn not in mapping:
            return {"ok": False, "error": f"invalid mouse button: {button}"}
        down_f, up_f, wm_down, wm_up, mk = mapping[btn]
        if window_title and not _verified_hwnd:
            whwnd, wtitle = self._resolve_window_hwnd(window_title)
            if whwnd:
                pol_err = self._check_policy_for_window(wtitle, hwnd=whwnd, for_input=True)
                if pol_err:
                    return pol_err
                _verified_hwnd = whwnd
        if self.session_policy is not None:
            fg = self.active_window()
            fg_hwnd = int(fg.get("hwnd", 0))
            if not (_verified_hwnd and fg_hwnd in (0, _verified_hwnd)):
                pol_err = self._check_policy_for_window(str(fg.get("title", "")), hwnd=fg_hwnd, for_input=True)
                if pol_err:
                    return pol_err
        n_steps = max(2, min(int(steps), 60))
        dur_s = max(0.0, min(float(duration_ms) / 1000.0, 3.0))
        step_sleep = dur_s / n_steps if n_steps else 0.0
        p1 = self.move_mouse(int(x1), int(y1))
        sx, sy = (int(p1["x"]), int(p1["y"])) if p1.get("ok") else (int(x1), int(y1))
        sz = self.screen_size()
        ex = max(0, min(int(x2), sz["width"] - 1))
        ey = max(0, min(int(y2), sz["height"] - 1))

        sent_down = _send_inputs([_mouse_input(down_f)])
        if sent_down == 1:
            self._held_buttons.add(btn)
            try:
                for i in range(1, n_steps + 1):
                    t = i / n_steps
                    # Smoothstep easing feels natural on sliders, kanban boards, and timelines.
                    eased = t * t * (3.0 - 2.0 * t)
                    nx = round(sx + (ex - sx) * eased)
                    ny = round(sy + (ey - sy) * eased)
                    ctypes.windll.user32.SetCursorPos(nx, ny)
                    if step_sleep > 0:
                        time.sleep(step_sleep)
            finally:
                _send_inputs([_mouse_input(up_f)])
                self._held_buttons.discard(btn)
            return {
                "ok": True,
                "from": [sx, sy],
                "to": [ex, ey],
                "button": btn,
                "steps": n_steps,
                "duration_ms": int(dur_s * 1000),
                "delivery": "send_input",
            }
        if sent_down == 0 and _verified_hwnd and sys.platform == "win32":
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            u32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
            u32.ScreenToClient.restype = wintypes.BOOL
            u32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
            u32.ChildWindowFromPointEx.restype = wintypes.HWND
            u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.PostMessageW.restype = wintypes.BOOL

            target_h = int(_verified_hwnd)
            pt_start = wintypes.POINT(sx, sy)
            u32.ScreenToClient(target_h, ctypes.byref(pt_start))
            for _ in range(4):
                ch = u32.ChildWindowFromPointEx(target_h, pt_start, 0)
                if not ch or int(ch) == target_h:
                    break
                target_h = int(ch)
                pt_start = wintypes.POINT(sx, sy)
                u32.ScreenToClient(target_h, ctypes.byref(pt_start))

            pt_end = wintypes.POINT(ex, ey)
            u32.ScreenToClient(target_h, ctypes.byref(pt_end))
            lp_start = ((pt_start.y & 0xFFFF) << 16) | (pt_start.x & 0xFFFF)
            lp_end = ((pt_end.y & 0xFFFF) << 16) | (pt_end.x & 0xFFFF)
            u32.PostMessageW(target_h, 0x0200, 0, lp_start)
            u32.PostMessageW(target_h, wm_down, mk, lp_start)
            try:
                for i in range(1, n_steps + 1):
                    t = i / n_steps
                    eased = t * t * (3.0 - 2.0 * t)
                    cx = round(pt_start.x + (pt_end.x - pt_start.x) * eased)
                    cy = round(pt_start.y + (pt_end.y - pt_start.y) * eased)
                    u32.PostMessageW(target_h, 0x0200, mk, ((cy & 0xFFFF) << 16) | (cx & 0xFFFF))
                    if step_sleep > 0:
                        time.sleep(step_sleep)
            finally:
                u32.PostMessageW(target_h, wm_up, 0, lp_end)
            return {
                "ok": True,
                "from": [sx, sy],
                "to": [ex, ey],
                "button": btn,
                "steps": n_steps,
                "duration_ms": int(dur_s * 1000),
                "delivery": "post_message",
            }
        return {"ok": False, "error": f"SendInput failed for drag {btn} down"}

    def key_hold(self, keys: str, duration_ms: int = 200, action: str = "hold") -> dict[str, Any]:
        """Hold key(s) down for duration_ms (`hold`), press and keep (`down`), or release (`up`)."""
        guard = self._guard_input()
        if guard:
            return guard
        act = (action or "hold").strip().lower()
        if act not in ("hold", "down", "up"):
            return {"ok": False, "error": f"invalid key action: {action} (use hold, down, or up)"}
        if self.session_policy is not None and act != "up":
            fg = self.active_window()
            pol_err = self._check_policy_for_window(str(fg.get("title", "")), hwnd=int(fg.get("hwnd", 0)), for_input=True)
            if pol_err:
                return pol_err
        try:
            vks = self.parse_hotkey(keys)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if act == "up":
            inputs = [_key_vk_input(vk, True) for vk in reversed(vks)]
            sent = _send_inputs(inputs)
            for vk in vks:
                self._held_vks.discard(vk)
            return {"ok": sent == len(inputs), "keys": keys, "action": "up", "held_vks": sorted(self._held_vks)}
        inputs_d = [_key_vk_input(vk, False) for vk in vks]
        sent_d = _send_inputs(inputs_d)
        if sent_d != len(inputs_d):
            return {"ok": False, "error": f"SendInput sent {sent_d}/{len(inputs_d)} key-down events"}
        for vk in vks:
            self._held_vks.add(vk)
        if act == "down":
            return {"ok": True, "keys": keys, "action": "down", "held_vks": sorted(self._held_vks)}
        dur_s = max(0.02, min(float(duration_ms) / 1000.0, 3.0))
        try:
            time.sleep(dur_s)
        finally:
            _send_inputs([_key_vk_input(vk, True) for vk in reversed(vks)])
            for vk in vks:
                self._held_vks.discard(vk)
        return {"ok": True, "keys": keys, "action": "hold", "duration_ms": int(dur_s * 1000)}

    def window_manage(
        self,
        window_title: str,
        action: str = "restore",
        width: int | None = None,
        height: int | None = None,
        x: int | None = None,
        y: int | None = None,
    ) -> dict[str, Any]:
        """Manage an authorized window: maximize, minimize, restore, close, or resize/move."""
        guard = self._guard_input()
        if guard:
            return guard
        hwnd, title = self._resolve_window_hwnd(window_title)
        if not hwnd:
            return {"ok": False, "error": f"window not found matching: {window_title}"}
        pol_err = self._check_policy_for_window(title, hwnd=hwnd, for_input=True)
        if pol_err:
            return pol_err
        act = (action or "restore").strip().lower()
        u32 = ctypes.windll.user32
        if act == "maximize":
            u32.ShowWindow(hwnd, SW_MAXIMIZE)
        elif act == "minimize":
            u32.ShowWindow(hwnd, SW_MINIMIZE)
        elif act == "restore":
            u32.ShowWindow(hwnd, SW_RESTORE)
        elif act == "close":
            u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        elif act in ("resize", "move"):
            flags = SWP_NOZORDER
            if x is None or y is None:
                flags |= SWP_NOMOVE
            if width is None or height is None:
                flags |= SWP_NOSIZE
            if (flags & SWP_NOMOVE) and (flags & SWP_NOSIZE):
                return {"ok": False, "error": "resize/move requires width+height and/or x+y"}
            u32.ShowWindow(hwnd, SW_RESTORE)
            ok_pos = bool(
                u32.SetWindowPos(
                    hwnd,
                    0,
                    int(x or 0),
                    int(y or 0),
                    max(120, int(width or 0)),
                    max(80, int(height or 0)),
                    flags,
                )
            )
            if not ok_pos:
                return {"ok": False, "error": f"SetWindowPos failed for window: {title}"}
        else:
            return {"ok": False, "error": f"unsupported window action: {action}"}
        return {"ok": True, "window_title": title, "hwnd": hwnd, "action": act}

    def type_text(self, text: str, interval_ms: int = 0) -> dict[str, Any]:
        """Layout-independent Unicode typing via SendInput (works for Russian Cyrillic & English)."""
        guard = self._guard_input()
        if guard:
            return guard
        if self.session_policy is not None:
            fg = self.active_window()
            pol_err = self._check_policy_for_window(str(fg.get("title", "")), hwnd=int(fg.get("hwnd", 0)), for_input=True)
            if pol_err:
                return pol_err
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
        if self.session_policy is not None:
            fg = self.active_window()
            pol_err = self._check_policy_for_window(str(fg.get("title", "")), hwnd=int(fg.get("hwnd", 0)), for_input=True)
            if pol_err:
                return pol_err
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

    def observe_hybrid(self, window_title: str = "", mode: str = "hybrid", lang: str = "en-US") -> dict[str, Any]:
        """Unified observation combining UIA tree + native WinRT OCR + OpenCV visual object detector."""
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        hwnd, title = self._resolve_window_hwnd(window_title)
        if not hwnd:
            return {"ok": False, "error": f"window not found matching: {window_title}"}
        pol_err = self._check_policy_for_window(title, hwnd=hwnd, for_input=False)
        if pol_err:
            return pol_err

        out: dict[str, Any] = {
            "ok": True,
            "mode": mode,
            "window_title": title,
            "hwnd": hwnd,
            "capture_fps": 0.0,
            "vision_fps": 0.0,
            "frame_id": 0,
            "monotonic_ts": time.monotonic(),
            "uia": None,
            "visual_summary": "",
            "cv_objects": [],
            "ocr_lines": [],
        }
        if mode != "visual_ocr_only":
            out["uia"] = self.uia_inspect(window_title=title, max_items=60)
        if mode != "uia_only":
            perc = self._get_perceptor()
            vis = perc.analyze_window(hwnd, run_ocr=True, lang=lang)
            if vis.get("ok"):
                out["frame_id"] = vis["frame_id"]
                out["monotonic_ts"] = vis["monotonic_ts"]
                out["capture_fps"] = vis["capture_fps"]
                out["vision_fps"] = vis["vision_fps"]
                out["rect"] = vis["rect"]
                out["dpi"] = vis["dpi"]
                out["visual_summary"] = vis["summary"]
                out["cv_objects"] = (vis.get("cv") or {}).get("objects", [])[:20]
                out["ocr_lines"] = ((vis.get("ocr") or {}).get("lines") or [])[:25]
            else:
                out["visual_error"] = vis.get("error", "visual capture failed")
        return out

    def visual_click(
        self,
        window_title: str,
        color: str = "",
        shape: str = "",
        text: str = "",
        target_index: int = 0,
        moving: bool = False,
        button: str = "left",
        clicks: int = 1,
    ) -> dict[str, Any]:
        """Locate a non-UIA visual target on a fresh frame (with optional motion lead) and click safely."""
        guard = self._guard_input()
        if guard:
            return guard
        hwnd, title = self._resolve_window_hwnd(window_title)
        if not hwnd:
            return {"ok": False, "error": f"window not found matching: {window_title}"}
        pol_err = self._check_policy_for_window(title, hwnd=hwnd, for_input=True)
        if pol_err:
            return pol_err
        foc = self.focus_window(title)
        if not foc.get("ok"):
            return foc
        perc = self._get_perceptor()
        loc = perc.locate_target(
            hwnd,
            color=color,
            shape=shape,
            text=text,
            target_index=target_index,
            moving=moving,
            max_age_ms=400.0,
        )
        if not loc.get("ok"):
            return loc
        cx, cy = int(loc["center_screen"][0]), int(loc["center_screen"][1])
        fg = self.active_window()
        fg_hwnd = int(fg.get("hwnd", 0))
        if fg_hwnd != 0 and fg_hwnd != hwnd:
            self.release_all_keys()
            return {"ok": False, "error": f"focus lost before visual click (fg={fg.get('title', '')})"}
        clk = self.click(cx, cy, button=button, clicks=clicks, _verified_hwnd=hwnd)
        f2a_ms = round((time.monotonic() - float(loc["monotonic_ts"])) * 1000.0, 1)
        if not clk.get("ok"):
            self.release_all_keys()
            return clk
        time.sleep(0.06)
        pm = perc.metrics()
        return {
            "ok": True,
            "source": loc.get("source", "opencv_cv"),
            "window_title": title,
            "x": clk["x"],
            "y": clk["y"],
            "frame_id": loc.get("frame_id", 0),
            "frame_to_action_ms": f2a_ms,
            "capture_fps": pm["capture_fps"],
            "vision_fps": pm["vision_fps"],
            "target": loc.get("target"),
        }

    def wait_visual_change(
        self,
        window_title: str,
        wait_for_color: str = "",
        wait_for_text: str = "",
        timeout_s: float = 5.0,
        click_on_match: bool = True,
    ) -> dict[str, Any]:
        """Bounded poll waiting for a dynamic visual state/panel; optionally clicks immediately on fresh match."""
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        hwnd, title = self._resolve_window_hwnd(window_title)
        if not hwnd:
            return {"ok": False, "error": f"window not found matching: {window_title}"}
        pol_err = self._check_policy_for_window(title, hwnd=hwnd, for_input=click_on_match)
        if pol_err:
            return pol_err
        if click_on_match:
            guard = self._guard_input()
            if guard:
                return guard
            self.focus_window(title)
        perc = self._get_perceptor()
        hit = perc.wait_visual_change(
            hwnd,
            wait_for_color=wait_for_color,
            wait_for_text=wait_for_text,
            timeout_s=timeout_s,
        )
        if not hit.get("ok"):
            return hit
        clicked = False
        cx, cy = int(hit["center_screen"][0]), int(hit["center_screen"][1])
        if click_on_match:
            clk = self.click(cx, cy, button="left", clicks=1, _verified_hwnd=hwnd)
            clicked = bool(clk.get("ok"))
        f2a_ms = round((time.monotonic() - float(hit["monotonic_ts"])) * 1000.0, 1)
        pm = perc.metrics()
        return {
            "ok": True if (not click_on_match or clicked) else False,
            "source": hit.get("source", "opencv_cv"),
            "window_title": title,
            "clicked": clicked,
            "x": cx,
            "y": cy,
            "frame_id": hit.get("frame_id", 0),
            "frame_to_action_ms": f2a_ms,
            "capture_fps": pm["capture_fps"],
            "vision_fps": pm["vision_fps"],
            "target": hit.get("target"),
        }

    def scroll_until(
        self,
        window_title: str,
        query: str = "",
        text: str = "",
        max_scrolls: int = 8,
        delta: int = -360,
        direction: str = "vertical",
        lang: str = "en-US",
    ) -> dict[str, Any]:
        """Closed-loop scroll-and-inspect macro: stops immediately when UIA control or OCR text becomes visible."""
        guard = self._guard_input()
        if guard:
            return guard
        q = _clean_control_query(query).lower()
        t_q = (text or "").strip()
        if not q and not t_q:
            return {"ok": False, "error": "query or text is required for scroll_until"}
        hwnd, title = self._resolve_window_hwnd(window_title)
        if not hwnd:
            return {"ok": False, "error": f"window not found matching: {window_title}"}
        pol_err = self._check_policy_for_window(title, hwnd=hwnd, for_input=True)
        if pol_err:
            return pol_err
        self.focus_window(title)
        limit = max(1, min(int(max_scrolls), 20))
        is_horiz = (direction or "vertical").strip().lower() == "horizontal"
        perc = self._get_perceptor() if t_q else None

        # Determine window center for targeted wheel input.
        rect = wintypes.RECT()
        cx, cy = None, None
        if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            cx = (rect.left + rect.right) // 2
            cy = (rect.top + rect.bottom) // 2

        for step in range(limit + 1):
            if q:
                insp = self.uia_inspect(window_title=title, max_items=100)
                if insp.get("ok"):
                    for el in insp.get("elements", []):
                        nm = str(el.get("name", "")).lower()
                        aid = str(el.get("automation_id", "")).lower()
                        val = str(el.get("value", "")).lower()
                        if q in nm or q in aid or q in val:
                            return {
                                "ok": True,
                                "found": True,
                                "source": "uia",
                                "window_title": title,
                                "scrolls_used": step,
                                "control": el,
                            }
            if t_q and perc is not None:
                loc = perc.locate_target(hwnd, text=t_q, max_age_ms=350.0)
                if loc.get("ok"):
                    return {
                        "ok": True,
                        "found": True,
                        "source": loc.get("source", "winrt_ocr"),
                        "window_title": title,
                        "scrolls_used": step,
                        "center_screen": loc.get("center_screen"),
                        "target": loc.get("target"),
                    }
            if step == limit:
                break
            sc = (
                self.scroll_horizontal(delta, x=cx, y=cy, _verified_hwnd=hwnd)
                if is_horiz
                else self.scroll(delta, x=cx, y=cy, _verified_hwnd=hwnd)
            )
            if not sc.get("ok"):
                return {**sc, "found": False, "scrolls_used": step}
            time.sleep(0.18)
        return {
            "ok": True,
            "found": False,
            "window_title": title,
            "scrolls_used": limit,
            "query": query,
            "text": text,
        }

    def capture_window_png_bytes(self, window_title: str = "", max_side: int = 960) -> bytes | None:
        """Capture an authorized window as compact PNG bytes for native mmproj vision backends."""
        if sys.platform != "win32":
            return None
        hwnd, title = self._resolve_window_hwnd(window_title)
        if not hwnd:
            return None
        if self._check_policy_for_window(title, hwnd=hwnd, for_input=False):
            return None
        try:
            import cv2

            perc = self._get_perceptor()
            frame, _, _ = perc.capture_fresh(hwnd, max_age_ms=400.0)
            if frame is None or frame.pixels_bgr is None:
                return None
            img = frame.pixels_bgr
            h_i, w_i = img.shape[:2]
            ms = max(256, int(max_side))
            if max(h_i, w_i) > ms:
                scale = ms / float(max(h_i, w_i))
                img = cv2.resize(img, (max(1, int(w_i * scale)), max(1, int(h_i * scale))), interpolation=cv2.INTER_AREA)
            ok_enc, buf = cv2.imencode(".png", img)
            return buf.tobytes() if ok_enc else None
        except Exception:
            return None

    def watch_region(
        self,
        window_title: str,
        x: int = 0,
        y: int = 0,
        width: int = 0,
        height: int = 0,
        timeout_s: float = 4.0,
        poll_ms: int = 100,
        min_change_pct: float = 1.0,
    ) -> dict[str, Any]:
        """Closed-loop frame-diff watcher over a window (or sub-region) without LLM polling turns."""
        if sys.platform != "win32":
            return {"ok": False, "error": "Windows only"}
        hwnd, title = self._resolve_window_hwnd(window_title)
        if not hwnd:
            return {"ok": False, "error": f"window not found matching: {window_title}"}
        pol_err = self._check_policy_for_window(title, hwnd=hwnd, for_input=False)
        if pol_err:
            return pol_err
        res_ptr = ctypes.c_size_t(0)
        u32 = ctypes.windll.user32
        if bool(u32.IsHungAppWindow(hwnd)) or (
            u32.SendMessageTimeoutW(hwnd, 0x0000, 0, 0, 0x0002, 400, ctypes.byref(res_ptr)) == 0
        ):
            return {
                "ok": False,
                "is_hung": True,
                "changed": False,
                "window_title": title,
                "error": f"Window '{title}' is unresponsive (hung UI thread).",
            }
        import cv2
        import numpy as np

        perc = self._get_perceptor()
        base_frame, _, reason = perc.capture_fresh(hwnd, max_age_ms=250.0)
        if base_frame is None or base_frame.pixels_bgr is None:
            return {"ok": False, "error": f"failed to capture baseline frame ({reason})"}

        def _crop_gray(bgr: Any) -> tuple[Any, tuple[int, int]]:
            h_img, w_img = bgr.shape[:2]
            if width > 0 and height > 0:
                rx = max(0, min(int(x), w_img - 1))
                ry = max(0, min(int(y), h_img - 1))
                rw = max(1, min(int(width), w_img - rx))
                rh = max(1, min(int(height), h_img - ry))
                sub = bgr[ry : ry + rh, rx : rx + rw]
                return cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY), (rx, ry)
            return cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (0, 0)

        base_gray, (ox, oy) = _crop_gray(base_frame.pixels_bgr)
        t0 = time.monotonic()
        deadline = t0 + max(0.2, min(float(timeout_s), 15.0))
        poll_s = max(0.03, min(float(poll_ms) / 1000.0, 1.0))
        thresh_pct = max(0.05, min(float(min_change_pct), 100.0))
        last_pct = 0.0

        while time.monotonic() < deadline:
            time.sleep(poll_s)
            cur_frame, _, _ = perc.capture_fresh(hwnd, max_age_ms=150.0)
            if cur_frame is None or cur_frame.pixels_bgr is None:
                continue
            cur_gray, _ = _crop_gray(cur_frame.pixels_bgr)
            if cur_gray.shape != base_gray.shape:
                base_gray = cur_gray
                continue
            diff = cv2.absdiff(base_gray, cur_gray)
            _, mask = cv2.threshold(diff, 18, 255, cv2.THRESH_BINARY)
            changed_px = int(np.count_nonzero(mask))
            total_px = int(mask.size) or 1
            pct = (changed_px * 100.0) / total_px
            last_pct = pct
            if pct >= thresh_pct:
                bx, by, bw, bh = cv2.boundingRect(mask)
                return {
                    "ok": True,
                    "changed": True,
                    "window_title": title,
                    "change_pct": round(pct, 2),
                    "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
                    "bbox_local": [ox + bx, oy + by, bw, bh],
                }
        return {
            "ok": True,
            "changed": False,
            "window_title": title,
            "change_pct": round(last_pct, 2),
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

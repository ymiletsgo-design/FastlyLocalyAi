"""Per-Monitor DPI Awareness V2, multi-monitor geometry, and window state helpers for Windows 11."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Any

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

_dpi_init_done = False


def ensure_per_monitor_dpi_v2() -> bool:
    """Enable Per-Monitor DPI Awareness V2 once per process so coordinates stay physical & exact."""
    global _dpi_init_done
    if _dpi_init_done or sys.platform != "win32":
        return _dpi_init_done
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        res = bool(user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
        _dpi_init_done = True
        return res
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            _dpi_init_done = True
            return True
        except Exception:
            _dpi_init_done = True
            return False


def get_virtual_screen_rect() -> tuple[int, int, int, int]:
    """Return virtual desktop rect `(left, top, right, bottom)` spanning all monitors."""
    if sys.platform != "win32":
        return (0, 0, 1920, 1080)
    ensure_per_monitor_dpi_v2()
    user32 = ctypes.windll.user32
    x = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    y = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    w = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    h = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    return (x, y, x + max(1, w), y + max(1, h))


def get_monitors() -> list[dict[str, Any]]:
    """Enumerate all connected display monitors with physical bounds."""
    if sys.platform != "win32":
        return []
    ensure_per_monitor_dpi_v2()
    user32 = ctypes.windll.user32
    mons: list[dict[str, Any]] = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )

    def cb(hmon: int, _hdc: int, lprect: Any, _lparam: int) -> bool:
        r = lprect.contents
        dpi_val = 96
        try:
            dx = wintypes.UINT(96)
            dy = wintypes.UINT(96)
            if ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                dpi_val = int(dx.value)
        except Exception:
            pass
        mons.append({
            "hmonitor": int(hmon),
            "rect": [int(r.left), int(r.top), int(r.right), int(r.bottom)],
            "width": int(r.right - r.left),
            "height": int(r.bottom - r.top),
            "dpi": dpi_val,
            "scale": round(dpi_val / 96.0, 2),
        })
        return True

    user32.EnumDisplayMonitors(0, None, MONITORENUMPROC(cb), 0)
    return mons


if sys.platform == "win32":
    _u32_dpi = ctypes.WinDLL("user32", use_last_error=True)
    _u32_dpi.GetDpiForWindow.argtypes = [wintypes.HWND]
    _u32_dpi.GetDpiForWindow.restype = wintypes.UINT
    _u32_dpi.IsIconic.argtypes = [wintypes.HWND]
    _u32_dpi.IsIconic.restype = wintypes.BOOL
    _u32_dpi.GetForegroundWindow.argtypes = []
    _u32_dpi.GetForegroundWindow.restype = wintypes.HWND
    _u32_dpi.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _u32_dpi.GetWindowRect.restype = wintypes.BOOL
    _u32_dpi.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _u32_dpi.GetWindowTextLengthW.restype = ctypes.c_int
    _u32_dpi.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _u32_dpi.GetWindowTextW.restype = ctypes.c_int
    _u32_dpi.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _u32_dpi.GetWindowThreadProcessId.restype = wintypes.DWORD


def get_window_dpi(hwnd: int) -> int:
    if sys.platform != "win32" or not hwnd:
        return 96
    ensure_per_monitor_dpi_v2()
    try:
        dpi = int(_u32_dpi.GetDpiForWindow(hwnd))
        return dpi if dpi > 0 else 96
    except Exception:
        return 96


def is_minimized(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    return bool(_u32_dpi.IsIconic(hwnd))


def is_foreground(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    return int(_u32_dpi.GetForegroundWindow() or 0) == int(hwnd)


def get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    if sys.platform != "win32" or not hwnd:
        return None
    ensure_per_monitor_dpi_v2()
    rect = wintypes.RECT()
    if not _u32_dpi.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))


def get_window_title(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    length = int(_u32_dpi.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _u32_dpi.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value[:200]


def get_window_pid(hwnd: int) -> int:
    if sys.platform != "win32" or not hwnd:
        return 0
    pid = wintypes.DWORD(0)
    _u32_dpi.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)

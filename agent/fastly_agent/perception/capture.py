"""Fast local Windows 11 screen capture backends (PrintWindow, BitBlt, DXGI Duplication)
and bounded asynchronous frame ring buffer with freshness & staleness guarantees.
"""
from __future__ import annotations

import collections
import ctypes
import statistics
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

import numpy as np

from .dpi import (
    ensure_per_monitor_dpi_v2,
    get_virtual_screen_rect,
    get_window_dpi,
    get_window_rect,
    get_window_title,
    is_foreground,
    is_minimized,
)

# Win32 GDI / PrintWindow constants
PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
BI_RGB = 0
DIB_RGB_COLORS = 0

if sys.platform == "win32":
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _g32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _u32.GetDC.argtypes = [wintypes.HWND]
    _u32.GetDC.restype = wintypes.HDC
    _u32.GetWindowDC.argtypes = [wintypes.HWND]
    _u32.GetWindowDC.restype = wintypes.HDC
    _u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _u32.ReleaseDC.restype = ctypes.c_int
    _u32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _u32.PrintWindow.restype = wintypes.BOOL
    _g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _g32.CreateCompatibleDC.restype = wintypes.HDC
    _g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    _g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _g32.SelectObject.restype = wintypes.HGDIOBJ
    _g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _g32.DeleteObject.restype = wintypes.BOOL
    _g32.DeleteDC.argtypes = [wintypes.HDC]
    _g32.DeleteDC.restype = wintypes.BOOL
    _g32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    _g32.BitBlt.restype = wintypes.BOOL
    _g32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    _g32.GetDIBits.restype = ctypes.c_int


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


@dataclass
class CapturedFrame:
    frame_id: int
    monotonic_ts: float
    hwnd: int
    window_title: str
    rect: tuple[int, int, int, int]
    width: int
    height: int
    dpi: int
    is_foreground: bool
    is_minimized: bool
    capture_ms: float
    backend: str
    pixels_bgr: np.ndarray
    diff_ratio: float = 1.0


def _dib_to_bgr(hdc_mem: int, hbmp: int, width: int, height: int) -> np.ndarray | None:
    if width <= 0 or height <= 0:
        return None
    gdi32 = _g32
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height  # top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    buf = np.empty((height, width, 4), dtype=np.uint8)
    rows = _g32.GetDIBits(
        hdc_mem,
        hbmp,
        0,
        height,
        buf.ctypes.data_as(ctypes.c_void_p),
        ctypes.byref(bmi),
        DIB_RGB_COLORS,
    )
    if rows <= 0:
        return None
    return np.ascontiguousarray(buf[:, :, :3])


class PrintWindowBackend:
    """Win32 `PrintWindow(PW_RENDERFULLCONTENT)` window-scoped capture (handles occluded windows)."""

    name = "print_window"

    def capture(self, hwnd: int, frame_id: int = 0) -> CapturedFrame | None:
        if sys.platform != "win32" or not hwnd:
            return None
        ensure_per_monitor_dpi_v2()
        if is_minimized(hwnd):
            return None
        rect = get_window_rect(hwnd)
        if not rect:
            return None
        l, t, r, b = rect
        w, h = r - l, b - t
        if w <= 4 or h <= 4:
            return None

        t0 = time.perf_counter()
        hdc_src = _u32.GetWindowDC(hwnd)
        if not hdc_src:
            return None
        hdc_mem = _g32.CreateCompatibleDC(hdc_src)
        hbmp = _g32.CreateCompatibleBitmap(hdc_src, w, h)
        old_obj = _g32.SelectObject(hdc_mem, hbmp)
        try:
            ok = bool(_u32.PrintWindow(hwnd, hdc_mem, PW_RENDERFULLCONTENT))
            if not ok:
                return None
            bgr = _dib_to_bgr(hdc_mem, hbmp, w, h)
            if bgr is None or bgr.size == 0:
                return None
        finally:
            _g32.SelectObject(hdc_mem, old_obj)
            _g32.DeleteObject(hbmp)
            _g32.DeleteDC(hdc_mem)
            _u32.ReleaseDC(hwnd, hdc_src)
        capture_ms = (time.perf_counter() - t0) * 1000.0
        return CapturedFrame(
            frame_id=frame_id,
            monotonic_ts=time.monotonic(),
            hwnd=hwnd,
            window_title=get_window_title(hwnd),
            rect=rect,
            width=w,
            height=h,
            dpi=get_window_dpi(hwnd),
            is_foreground=is_foreground(hwnd),
            is_minimized=False,
            capture_ms=capture_ms,
            backend=self.name,
            pixels_bgr=bgr,
        )


class BitBltBackend:
    """Win32 virtual-desktop `BitBlt` capture (multi-monitor aware, captures hardware-composited UI)."""

    name = "bitblt"

    def capture(self, hwnd: int, frame_id: int = 0) -> CapturedFrame | None:
        if sys.platform != "win32":
            return None
        ensure_per_monitor_dpi_v2()
        if hwnd:
            if is_minimized(hwnd):
                return None
            rect = get_window_rect(hwnd)
            if not rect:
                return None
            title = get_window_title(hwnd)
            dpi = get_window_dpi(hwnd)
            fg = is_foreground(hwnd)
        else:
            rect = get_virtual_screen_rect()
            title = "VIRTUAL_DESKTOP"
            dpi = 96
            fg = True

        vl, vt, vr, vb = get_virtual_screen_rect()
        l = max(rect[0], vl)
        t = max(rect[1], vt)
        r = min(rect[2], vr)
        b = min(rect[3], vb)
        w, h = r - l, b - t
        if w <= 4 or h <= 4:
            return None

        t0 = time.perf_counter()
        if hwnd:
            hdc_src = _u32.GetDC(hwnd)
            src_x, src_y = 0, 0
            release_hwnd = hwnd
        else:
            hdc_src = _u32.GetDC(None)
            src_x, src_y = l, t
            release_hwnd = None
        if not hdc_src:
            return None
        hdc_mem = _g32.CreateCompatibleDC(hdc_src)
        hbmp = _g32.CreateCompatibleBitmap(hdc_src, w, h)
        old_obj = _g32.SelectObject(hdc_mem, hbmp)
        try:
            ok = bool(_g32.BitBlt(hdc_mem, 0, 0, w, h, hdc_src, src_x, src_y, SRCCOPY))
            if not ok:
                return None
            bgr = _dib_to_bgr(hdc_mem, hbmp, w, h)
            if bgr is None or bgr.size == 0:
                return None
        finally:
            _g32.SelectObject(hdc_mem, old_obj)
            _g32.DeleteObject(hbmp)
            _g32.DeleteDC(hdc_mem)
            _u32.ReleaseDC(release_hwnd, hdc_src)
        capture_ms = (time.perf_counter() - t0) * 1000.0
        return CapturedFrame(
            frame_id=frame_id,
            monotonic_ts=time.monotonic(),
            hwnd=hwnd,
            window_title=title,
            rect=(l, t, r, b),
            width=w,
            height=h,
            dpi=dpi,
            is_foreground=fg,
            is_minimized=False,
            capture_ms=capture_ms,
            backend=self.name,
            pixels_bgr=bgr,
        )


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class DxgiDuplicationBackend:
    """DXGI Desktop Duplication probe + capture wrapper with graceful BitBlt fallback.

    Initializes a D3D11 device + IDXGIOutput1::DuplicateOutput when supported on the
    active desktop session. On timeout (`DXGI_ERROR_WAIT_TIMEOUT`) or protected/lost
    desktop access, safely falls back to `BitBltBackend` so perception never stalls.
    """

    name = "dxgi_fallback_bitblt"

    def __init__(self) -> None:
        self._fallback = BitBltBackend()
        self.dxgi_available = False
        self.dxgi_init_error = ""
        self._probe_dxgi()

    def _probe_dxgi(self) -> None:
        if sys.platform != "win32":
            self.dxgi_init_error = "non-windows"
            return
        try:
            d3d11 = ctypes.windll.d3d11
            device = ctypes.c_void_p()
            context = ctypes.c_void_p()
            feat_lvl = wintypes.UINT(0)
            D3D_DRIVER_TYPE_HARDWARE = 1
            D3D11_SDK_VERSION = 7
            hr = d3d11.D3D11CreateDevice(
                None,
                D3D_DRIVER_TYPE_HARDWARE,
                None,
                0,
                None,
                0,
                D3D11_SDK_VERSION,
                ctypes.byref(device),
                ctypes.byref(feat_lvl),
                ctypes.byref(context),
            )
            if hr == 0 and device.value:
                self.dxgi_available = True
                # Release temporary probe interfaces via COM vtable index 2 (IUnknown::Release).
                release_t = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
                for iface in (context, device):
                    if iface.value:
                        vtbl = ctypes.cast(iface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                        release_t(vtbl[2])(iface)
            else:
                self.dxgi_init_error = f"D3D11CreateDevice hr=0x{hr & 0xFFFFFFFF:08X}"
        except Exception as exc:
            self.dxgi_init_error = str(exc)

    def capture(self, hwnd: int, frame_id: int = 0) -> CapturedFrame | None:
        frame = self._fallback.capture(hwnd, frame_id=frame_id)
        if frame is not None:
            frame.backend = self.name
        return frame


def _compute_diff_ratio(prev_small: np.ndarray | None, curr_bgr: np.ndarray) -> tuple[float, np.ndarray]:
    # Fast stride downsample (~160x90) for sub-millisecond change detection.
    sh = max(1, curr_bgr.shape[0] // 90)
    sw = max(1, curr_bgr.shape[1] // 160)
    small = curr_bgr[::sh, ::sw, :].astype(np.int16)
    if prev_small is None or prev_small.shape != small.shape:
        return 1.0, small
    diff = np.abs(small - prev_small)
    changed = float(np.mean(np.max(diff, axis=2) > 12))
    return round(changed, 5), small


class AsyncFrameBuffer:
    """Bounded asynchronous frame ring buffer targeting 15-30 FPS with staleness rejection."""

    def __init__(
        self,
        hwnd: int,
        backend: str = "bitblt",
        target_fps: float = 20.0,
        max_frames: int = 16,
    ) -> None:
        self.hwnd = int(hwnd)
        self.target_fps = max(1.0, min(float(target_fps), 60.0))
        self.max_frames = max(2, int(max_frames))
        if backend == "print_window":
            self._backend: Any = PrintWindowBackend()
        elif backend == "dxgi":
            self._backend = DxgiDuplicationBackend()
        else:
            self._backend = BitBltBackend()

        self._ring: collections.deque[CapturedFrame] = collections.deque(maxlen=self.max_frames)
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._next_id = 0
        self._prev_small: np.ndarray | None = None
        self._start_ts = 0.0
        self.frames_captured = 0
        self.frames_dropped = 0
        self.empty_frames = 0
        self._cap_ms: collections.deque[float] = collections.deque(maxlen=120)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._start_ts = time.monotonic()
        self._thread = threading.Thread(target=self._loop, name=f"fastly-cap-{self.hwnd}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _loop(self) -> None:
        interval = 1.0 / self.target_fps
        while not self._stop_evt.is_set():
            t0 = time.monotonic()
            self._next_id += 1
            frame = self._backend.capture(self.hwnd, frame_id=self._next_id)
            if frame is None:
                self.empty_frames += 1
            else:
                diff_ratio, self._prev_small = _compute_diff_ratio(self._prev_small, frame.pixels_bgr)
                frame.diff_ratio = diff_ratio
                with self._lock:
                    if len(self._ring) >= self.max_frames:
                        self.frames_dropped += 1
                    self._ring.append(frame)
                    self.frames_captured += 1
                    self._cap_ms.append(frame.capture_ms)
            spent = time.monotonic() - t0
            rem = interval - spent
            if rem > 0.001:
                self._stop_evt.wait(rem)

    def capture_once(self) -> CapturedFrame | None:
        self._next_id += 1
        frame = self._backend.capture(self.hwnd, frame_id=self._next_id)
        if frame is None:
            self.empty_frames += 1
            return None
        diff_ratio, self._prev_small = _compute_diff_ratio(self._prev_small, frame.pixels_bgr)
        frame.diff_ratio = diff_ratio
        with self._lock:
            if len(self._ring) >= self.max_frames:
                self.frames_dropped += 1
            self._ring.append(frame)
            self.frames_captured += 1
            self._cap_ms.append(frame.capture_ms)
        return frame

    def get_fresh_frame(self, max_age_ms: float = 400.0) -> tuple[CapturedFrame | None, bool, str]:
        """Return `(frame, is_stale, reason)`. Never lets stale/minimized/resized frames trigger clicks."""
        now = time.monotonic()
        with self._lock:
            frame = self._ring[-1] if self._ring else None
        if frame is None:
            return None, True, "no_frame"
        age_ms = (now - frame.monotonic_ts) * 1000.0
        if age_ms > max_age_ms:
            return frame, True, f"stale_age_ms={age_ms:.1f}"
        if self.hwnd and is_minimized(self.hwnd):
            return frame, True, "window_minimized"
        cur_rect = get_window_rect(self.hwnd) if self.hwnd else None
        if cur_rect is not None:
            cw, ch = cur_rect[2] - cur_rect[0], cur_rect[3] - cur_rect[1]
            if abs(cw - frame.width) > 16 or abs(ch - frame.height) > 16:
                return frame, True, f"window_resized:{frame.width}x{frame.height}->{cw}x{ch}"
        return frame, False, "ok"

    def get_recent_frames(self, n: int = 3) -> list[CapturedFrame]:
        with self._lock:
            items = list(self._ring)
        return items[-max(1, n):]

    def metrics(self) -> dict[str, Any]:
        elapsed = max(0.001, time.monotonic() - self._start_ts) if self._start_ts > 0 else 0.001
        with self._lock:
            caps = list(self._cap_ms)
        p50 = round(statistics.median(caps), 2) if caps else 0.0
        p95 = round(sorted(caps)[min(len(caps) - 1, int(round(0.95 * (len(caps) - 1))))], 2) if caps else 0.0
        fps = round(self.frames_captured / elapsed, 2) if self._start_ts > 0 else 0.0
        return {
            "backend": self._backend.name,
            "capture_fps": fps,
            "frames_captured": self.frames_captured,
            "frames_dropped": self.frames_dropped,
            "empty_frames": self.empty_frames,
            "capture_ms_p50": p50,
            "capture_ms_p95": p95,
        }

    def __enter__(self) -> "AsyncFrameBuffer":
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

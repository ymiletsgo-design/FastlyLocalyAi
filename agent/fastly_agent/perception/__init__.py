"""High-FPS Windows 11 screen perception, async bounded frame buffer, WinRT OCR, and OpenCV vision."""
from __future__ import annotations

from .capture import (
    AsyncFrameBuffer,
    BitBltBackend,
    CapturedFrame,
    DxgiDuplicationBackend,
    PrintWindowBackend,
)
from .dpi import (
    ensure_per_monitor_dpi_v2,
    get_monitors,
    get_virtual_screen_rect,
    get_window_dpi,
    get_window_rect,
    is_foreground,
    is_minimized,
)
from .hybrid import HybridPerceptor
from .ocr import WinRtOcrEngine
from .uia_worker import PersistentUiaWorker
from .vision_cv import analyze_frame_cv, detect_motion_and_changes, format_visual_observation

__all__ = [
    "AsyncFrameBuffer",
    "BitBltBackend",
    "CapturedFrame",
    "DxgiDuplicationBackend",
    "HybridPerceptor",
    "PersistentUiaWorker",
    "PrintWindowBackend",
    "WinRtOcrEngine",
    "analyze_frame_cv",
    "detect_motion_and_changes",
    "ensure_per_monitor_dpi_v2",
    "format_visual_observation",
    "get_monitors",
    "get_virtual_screen_rect",
    "get_window_dpi",
    "get_window_rect",
    "is_foreground",
    "is_minimized",
]

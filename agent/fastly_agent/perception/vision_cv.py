"""Lightweight CPU-only OpenCV computer-vision detector (0 extra VRAM).

Detects colored UI objects/shapes (circle/rect/triangle), tracks motion velocity
across consecutive frames for dynamic clicking, and formats compact deltas so
raw frames never spam the 1M LLM context.
Clearly tagged `source="opencv_cv"` — distinct from OCR and VLM.
"""
from __future__ import annotations

import time
from typing import Any

import cv2
import numpy as np

# HSV ranges tuned for high-contrast desktop UI & synthetic visual harnesses.
# OpenCV Hue range: 0..179, Sat/Val: 0..255.
COLOR_RANGES: dict[str, list[tuple[tuple[int, int, int], tuple[int, int, int]]]] = {
    "red": [((0, 110, 90), (10, 255, 255)), ((168, 110, 90), (179, 255, 255))],
    "orange": [((11, 120, 110), (24, 255, 255))],
    "yellow": [((25, 110, 120), (38, 255, 255))],
    "green": [((39, 80, 70), (85, 255, 255))],
    "cyan": [((86, 90, 90), (98, 255, 255))],
    "blue": [((99, 100, 80), (128, 255, 255))],
    "purple": [((129, 70, 70), (167, 255, 255))],
}


def _classify_shape(contour: np.ndarray, area: float) -> str:
    peri = cv2.arcLength(contour, True)
    if peri <= 0:
        return "unknown"
    circularity = (4.0 * np.pi * area) / (peri * peri)
    approx = cv2.approxPolyDP(contour, 0.04 * peri, True)
    x, y, w, h = cv2.boundingRect(contour)
    fill_ratio = area / max(1.0, float(w * h))
    if len(approx) == 3:
        return "triangle"
    if len(approx) == 4 and fill_ratio >= 0.80:
        return "rect"
    if circularity >= 0.72 and fill_ratio < 0.88:
        return "circle"
    if fill_ratio >= 0.82:
        return "rect"
    return "circle" if circularity >= 0.60 else "blob"


def analyze_frame_cv(
    pixels_bgr: np.ndarray,
    origin_rect: tuple[int, int, int, int] = (0, 0, 0, 0),
    min_area: int = 380,
    ignore_top_px: int = 28,
) -> dict[str, Any]:
    """Detect colored geometric UI controls & status indicators on a BGR window frame."""
    t0 = time.perf_counter()
    if pixels_bgr is None or pixels_bgr.size == 0:
        return {"ok": False, "source": "opencv_cv", "objects": [], "vision_ms": 0.0}
    h, w = pixels_bgr.shape[:2]
    ox, oy = int(origin_rect[0]), int(origin_rect[1])
    top_cut = min(max(0, ignore_top_px), max(0, h - 40))
    roi = pixels_bgr[top_cut:, :]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    kernel = np.ones((3, 3), np.uint8)
    objects: list[dict[str, Any]] = []

    for color_name, ranges in COLOR_RANGES.items():
        mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
        for lo, hi in ranges:
            part = cv2.inRange(hsv, np.array(lo, dtype=np.uint8), np.array(hi, dtype=np.uint8))
            mask = cv2.bitwise_or(mask, part)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            if area < min_area:
                continue
            bx, by, bw, bh = cv2.boundingRect(cnt)
            # Skip full-window background fills
            if bw > w * 0.90 and bh > h * 0.85:
                continue
            ly1 = by + top_cut
            ly2 = ly1 + bh
            lx1, lx2 = bx, bx + bw
            sx1, sy1, sx2, sy2 = ox + lx1, oy + ly1, ox + lx2, oy + ly2
            shape = _classify_shape(cnt, area)
            objects.append({
                "color": color_name,
                "shape": shape,
                "area": int(area),
                "rect_local": [int(lx1), int(ly1), int(lx2), int(ly2)],
                "rect_screen": [int(sx1), int(sy1), int(sx2), int(sy2)],
                "center_screen": [int((sx1 + sx2) // 2), int((sy1 + sy2) // 2)],
                "rel_pos": [round(((lx1 + lx2) * 0.5) / max(1, w), 3), round(((ly1 + ly2) * 0.5) / max(1, h), 3)],
            })

    objects.sort(key=lambda o: -o["area"])
    vision_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "source": "opencv_cv",
        "width": w,
        "height": h,
        "objects": objects[:40],
        "vision_ms": vision_ms,
    }


def detect_motion_and_changes(
    prev_bgr: np.ndarray,
    curr_bgr: np.ndarray,
    dt_s: float,
    origin_rect: tuple[int, int, int, int] = (0, 0, 0, 0),
    lead_s: float = 0.08,
) -> dict[str, Any]:
    """Estimate changed screen regions and moving-target velocity `(vx, vy)` between two frames."""
    if prev_bgr is None or curr_bgr is None or prev_bgr.shape != curr_bgr.shape:
        return {"ok": False, "changed_regions": [], "motion": None}
    diff = cv2.absdiff(prev_bgr, curr_bgr)
    gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
    _, thresh = cv2.threshold(gray, 22, 255, cv2.THRESH_BINARY)
    thresh = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    cnts, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    ox, oy = int(origin_rect[0]), int(origin_rect[1])
    regions = []
    for c in cnts:
        area = cv2.contourArea(c)
        if area < 80:
            continue
        x, y, w, h = cv2.boundingRect(c)
        regions.append([ox + x, oy + y, ox + x + w, oy + y + h])

    motion = None
    if dt_s > 0.005:
        p_objs = analyze_frame_cv(prev_bgr, origin_rect=origin_rect).get("objects", [])
        c_objs = analyze_frame_cv(curr_bgr, origin_rect=origin_rect).get("objects", [])
        best_dist = 1e9
        best_pair = None
        for co in c_objs:
            for po in p_objs:
                if co["color"] == po["color"] and co["shape"] == po["shape"]:
                    dx = co["center_screen"][0] - po["center_screen"][0]
                    dy = co["center_screen"][1] - po["center_screen"][1]
                    dist = (dx * dx + dy * dy) ** 0.5
                    if 1.0 <= dist <= 160.0 and dist < best_dist:
                        best_dist = dist
                        best_pair = (po, co, dx, dy)
        if best_pair is not None:
            _po, co, dx, dy = best_pair
            vx = dx / dt_s
            vy = dy / dt_s
            motion = {
                "color": co["color"],
                "shape": co["shape"],
                "center_screen": co["center_screen"],
                "vx_px_s": round(vx, 1),
                "vy_px_s": round(vy, 1),
                "predicted_screen": [
                    int(round(co["center_screen"][0] + vx * lead_s)),
                    int(round(co["center_screen"][1] + vy * lead_s)),
                ],
                "lead_s": lead_s,
            }
    return {
        "ok": True,
        "changed_regions": regions[:12],
        "motion": motion,
    }


def format_visual_observation(
    cv_obs: dict[str, Any],
    ocr_obs: dict[str, Any] | None = None,
    max_chars: int = 1800,
) -> str:
    """Compact text summary of OpenCV objects + WinRT OCR lines for LLM context."""
    lines: list[str] = [
        f"VISUAL (source=opencv_cv, size={cv_obs.get('width', 0)}x{cv_obs.get('height', 0)}, ms={cv_obs.get('vision_ms', 0)})"
    ]
    for i, obj in enumerate(cv_obs.get("objects") or []):
        cx, cy = obj["center_screen"]
        ln = f"obj[{i}]: {obj['color']} {obj['shape']} center=({cx},{cy}) area={obj['area']}"
        if sum(len(x) + 1 for x in lines) + len(ln) > max_chars // 2:
            break
        lines.append(ln)
    if ocr_obs and ocr_obs.get("ok"):
        lines.append(f"OCR (source=winrt_ocr, ms={ocr_obs.get('ocr_ms', 0)}):")
        for item in (ocr_obs.get("lines") or [])[:25]:
            cx, cy = item["center_screen"]
            txt = str(item.get("text", "")).strip()[:80]
            if not txt:
                continue
            ln = f"txt({cx},{cy}): {txt}"
            if sum(len(x) + 1 for x in lines) + len(ln) > max_chars:
                break
            lines.append(ln)
    return "\n".join(lines)[:max_chars]

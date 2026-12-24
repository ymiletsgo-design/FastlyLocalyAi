"""Hybrid Windows 11 perception layer uniting UIA, WinRT OCR, OpenCV CV, and AsyncFrameBuffer."""
from __future__ import annotations

import statistics
import time
from typing import Any

from .capture import AsyncFrameBuffer, BitBltBackend, CapturedFrame, PrintWindowBackend
from .ocr import WinRtOcrEngine
from .vision_cv import analyze_frame_cv, detect_motion_and_changes, format_visual_observation


class HybridPerceptor:
    """Fuses bounded async capture, OpenCV visual detection, and WinRT OCR with separate FPS metrics."""

    def __init__(self, target_fps: float = 20.0, capture_backend: str = "print_window") -> None:
        self.target_fps = target_fps
        self.capture_backend = capture_backend
        self.ocr = WinRtOcrEngine()
        self._buffers: dict[int, AsyncFrameBuffer] = {}
        self._last_cv: dict[int, dict[str, Any]] = {}
        self._last_ocr: dict[int, dict[str, Any]] = {}
        self._vision_ms_samples: list[float] = []
        self._ocr_calls = 0
        self._cv_calls = 0
        self._bitblt = BitBltBackend()
        self._print_win = PrintWindowBackend()

    def ensure_buffer(self, hwnd: int) -> AsyncFrameBuffer:
        buf = self._buffers.get(hwnd)
        if buf is None:
            buf = AsyncFrameBuffer(hwnd, backend=self.capture_backend, target_fps=self.target_fps, max_frames=16)
            buf.start()
            self._buffers[hwnd] = buf
            # Give the thread a brief moment to acquire the first frame
            deadline = time.monotonic() + 0.35
            while time.monotonic() < deadline and buf.frames_captured == 0:
                time.sleep(0.02)
        return buf

    def capture_fresh(self, hwnd: int, max_age_ms: float = 350.0) -> tuple[CapturedFrame | None, bool, str]:
        buf = self.ensure_buffer(hwnd)
        frame, is_stale, reason = buf.get_fresh_frame(max_age_ms=max_age_ms)
        if is_stale or frame is None:
            # One immediate foreground-safe capture attempt before declaring stale
            frame = buf.capture_once()
            if frame is None:
                return None, True, reason
            return frame, False, "recaptured"
        return frame, False, "ok"

    def analyze_window(
        self,
        hwnd: int,
        run_ocr: bool = True,
        lang: str = "en-US",
        ocr_diff_threshold: float = 0.005,
        max_age_ms: float = 350.0,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        frame, is_stale, reason = self.capture_fresh(hwnd, max_age_ms=max_age_ms)
        if frame is None:
            return {"ok": False, "stale": True, "error": f"No fresh frame ({reason})", "hwnd": hwnd}
        cv_obs = analyze_frame_cv(frame.pixels_bgr, origin_rect=frame.rect)
        self._cv_calls += 1
        self._vision_ms_samples.append(float(cv_obs.get("vision_ms", 0.0)))
        if len(self._vision_ms_samples) > 120:
            self._vision_ms_samples = self._vision_ms_samples[-120:]
        self._last_cv[hwnd] = cv_obs

        ocr_obs = self._last_ocr.get(hwnd)
        should_ocr = run_ocr and (ocr_obs is None or frame.diff_ratio >= ocr_diff_threshold)
        if should_ocr:
            ocr_obs = self.ocr.recognize_bgr(frame.pixels_bgr, origin_rect=frame.rect, lang=lang)
            self._ocr_calls += 1
            self._last_ocr[hwnd] = ocr_obs

        # Associate OCR text with overlapping colored CV objects.
        if ocr_obs and ocr_obs.get("ok"):
            for obj in cv_obs.get("objects") or []:
                ox1, oy1, ox2, oy2 = obj["rect_screen"]
                labels = []
                for ln in ocr_obs.get("lines") or []:
                    cx, cy = ln["center_screen"]
                    if ox1 - 8 <= cx <= ox2 + 8 and oy1 - 8 <= cy <= oy2 + 8:
                        labels.append(ln["text"])
                if labels:
                    obj["label"] = " ".join(labels)[:40]

        cap_metrics = self.ensure_buffer(hwnd).metrics()
        mean_v_ms = statistics.mean(self._vision_ms_samples) if self._vision_ms_samples else 0.0
        vision_fps = round(1000.0 / mean_v_ms, 2) if mean_v_ms > 0 else 0.0
        return {
            "ok": True,
            "stale": is_stale,
            "frame_id": frame.frame_id,
            "monotonic_ts": frame.monotonic_ts,
            "hwnd": hwnd,
            "window_title": frame.window_title,
            "rect": list(frame.rect),
            "dpi": frame.dpi,
            "diff_ratio": frame.diff_ratio,
            "backend": frame.backend,
            "capture_fps": cap_metrics["capture_fps"],
            "vision_fps": vision_fps,
            "cv": cv_obs,
            "ocr": ocr_obs,
            "obs_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "summary": format_visual_observation(cv_obs, ocr_obs),
        }

    def locate_target(
        self,
        hwnd: int,
        color: str = "",
        shape: str = "",
        text: str = "",
        target_index: int = 0,
        moving: bool = False,
        lead_s: float = 0.08,
        max_age_ms: float = 350.0,
    ) -> dict[str, Any]:
        """Locate a non-UIA target on a fresh frame with optional velocity lead prediction."""
        if moving:
            buf = self.ensure_buffer(hwnd)
            f1, _, _ = self.capture_fresh(hwnd, max_age_ms=max_age_ms)
            time.sleep(0.11)
            f2 = buf.capture_once()
            if f1 is not None and f2 is not None:
                dt_s = max(0.01, f2.monotonic_ts - f1.monotonic_ts)
                mot = detect_motion_and_changes(f1.pixels_bgr, f2.pixels_bgr, dt_s, origin_rect=f2.rect, lead_s=lead_s)
                m = mot.get("motion")
                if m and (not color or m["color"] == color.lower()) and (not shape or m["shape"] == shape.lower()):
                    return {
                        "ok": True,
                        "source": "opencv_cv_motion",
                        "frame_id": f2.frame_id,
                        "monotonic_ts": f2.monotonic_ts,
                        "center_screen": m["predicted_screen"],
                        "target": m,
                    }

        obs = self.analyze_window(hwnd, run_ocr=bool(text), max_age_ms=max_age_ms)
        if not obs.get("ok"):
            return obs
        col_q = (color or "").strip().lower()
        shp_q = (shape or "").strip().lower()
        txt_q = (text or "").strip().lower()

        # 1. Color/shape object match (with optional OCR label filter)
        objs = list((obs.get("cv") or {}).get("objects") or [])
        cands = [
            o for o in objs
            if (not col_q or o["color"] == col_q)
            and (not shp_q or o["shape"] == shp_q)
            and (not txt_q or txt_q in str(o.get("label", "")).lower())
        ]
        if cands:
            idx = max(0, min(int(target_index), len(cands) - 1))
            chosen = cands[idx]
            return {
                "ok": True,
                "source": "opencv_cv",
                "frame_id": obs["frame_id"],
                "monotonic_ts": obs["monotonic_ts"],
                "center_screen": chosen["center_screen"],
                "target": chosen,
                "capture_fps": obs["capture_fps"],
                "vision_fps": obs["vision_fps"],
            }

        # 2. Pure OCR text match fallback
        if txt_q and (obs.get("ocr") or {}).get("ok"):
            lines = [ln for ln in obs["ocr"]["lines"] if txt_q in str(ln.get("text", "")).lower()]
            if lines:
                idx = max(0, min(int(target_index), len(lines) - 1))
                chosen_l = lines[idx]
                return {
                    "ok": True,
                    "source": "winrt_ocr",
                    "frame_id": obs["frame_id"],
                    "monotonic_ts": obs["monotonic_ts"],
                    "center_screen": chosen_l["center_screen"],
                    "target": chosen_l,
                    "capture_fps": obs["capture_fps"],
                    "vision_fps": obs["vision_fps"],
                }

        return {
            "ok": False,
            "error": f"visual target not found (color={col_q!r}, shape={shp_q!r}, text={txt_q!r})",
            "summary": obs.get("summary", ""),
        }

    def wait_visual_change(
        self,
        hwnd: int,
        wait_for_color: str = "",
        wait_for_text: str = "",
        timeout_s: float = 5.0,
        poll_s: float = 0.06,
    ) -> dict[str, Any]:
        """Short bounded poll waiting for a dynamic color indicator or appearing text/panel."""
        col_q = (wait_for_color or "").strip().lower()
        txt_q = (wait_for_text or "").strip().lower()
        deadline = time.monotonic() + max(0.2, min(float(timeout_s), 10.0))
        buf = self.ensure_buffer(hwnd)
        while True:
            frame = buf.capture_once()
            if frame is not None:
                cv_obs = analyze_frame_cv(frame.pixels_bgr, origin_rect=frame.rect)
                self._cv_calls += 1
                self._vision_ms_samples.append(float(cv_obs.get("vision_ms", 0.0)))
                if col_q:
                    hit = next((o for o in cv_obs["objects"] if o["color"] == col_q), None)
                    if hit:
                        return {
                            "ok": True,
                            "source": "opencv_cv",
                            "frame_id": frame.frame_id,
                            "monotonic_ts": frame.monotonic_ts,
                            "target": hit,
                            "center_screen": hit["center_screen"],
                        }
                if txt_q and not col_q:
                    ocr_obs = self.ocr.recognize_bgr(frame.pixels_bgr, origin_rect=frame.rect)
                    self._ocr_calls += 1
                    hit_l = next((ln for ln in ocr_obs.get("lines") or [] if txt_q in str(ln.get("text", "")).lower()), None)
                    if hit_l:
                        return {
                            "ok": True,
                            "source": "winrt_ocr",
                            "frame_id": frame.frame_id,
                            "monotonic_ts": frame.monotonic_ts,
                            "target": hit_l,
                            "center_screen": hit_l["center_screen"],
                        }
            if time.monotonic() >= deadline:
                return {"ok": False, "error": f"timeout waiting for visual color={col_q!r} text={txt_q!r}"}
            time.sleep(poll_s)

    def metrics(self) -> dict[str, Any]:
        cap_fps = 0.0
        dropped = 0
        if self._buffers:
            ms = [b.metrics() for b in self._buffers.values()]
            cap_fps = round(sum(m["capture_fps"] for m in ms) / len(ms), 2)
            dropped = sum(m["frames_dropped"] for m in ms)
        mean_v_ms = statistics.mean(self._vision_ms_samples) if self._vision_ms_samples else 0.0
        return {
            "capture_fps": cap_fps,
            "vision_fps": round(1000.0 / mean_v_ms, 2) if mean_v_ms > 0 else 0.0,
            "cv_calls": self._cv_calls,
            "ocr_calls": self._ocr_calls,
            "frames_dropped": dropped,
        }

    def close(self) -> None:
        for buf in list(self._buffers.values()):
            buf.stop()
        self._buffers.clear()
        self.ocr.close()

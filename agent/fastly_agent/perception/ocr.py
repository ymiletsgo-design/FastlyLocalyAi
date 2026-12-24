"""Persistent native Windows 11 WinRT OCR worker (`Windows.Media.Ocr`, en-US & ru).

IMPORTANT: Clearly labelled `source="winrt_ocr"` — OCR extracts visible text and bounding
boxes, it is NOT full multimodal visual understanding (VLM).
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

_OCR_WORKER_PS = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}

$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$engines = @{}
$avail = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
foreach ($tag in $avail) {
    try {
        $lang = [Windows.Globalization.Language]::new($tag)
        $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
        if ($eng) { $engines[$tag.ToLowerInvariant()] = $eng }
    } catch {}
}
$defaultEng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()

Write-Output (@{ ready = $true; langs = $avail } | ConvertTo-Json -Compress)
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    try {
        $req = $line | ConvertFrom-Json
        if ($req.op -eq 'quit') { break }
        $path = [string]$req.path
        $langReq = ([string]$req.lang).Trim().ToLowerInvariant()
        $eng = $null
        if ($langReq -and $engines.ContainsKey($langReq)) { $eng = $engines[$langReq] }
        elseif ($langReq) {
            foreach ($k in $engines.Keys) { if ($k.StartsWith($langReq)) { $eng = $engines[$k]; break } }
        }
        if (-not $eng) { $eng = $defaultEng }
        if (-not $eng) {
            Write-Output '{"ok":false,"error":"no WinRT OCR engine available"}'
            [Console]::Out.Flush()
            continue
        }
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $ocrRes = Await ($eng.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        $stream.Dispose()
        $linesOut = @()
        foreach ($ln in $ocrRes.Lines) {
            $words = @()
            $minX = 1e9; $minY = 1e9; $maxX = 0; $maxY = 0
            foreach ($w in $ln.Words) {
                $r = $w.BoundingRect
                $wx = [int]$r.X; $wy = [int]$r.Y; $ww = [int]$r.Width; $wh = [int]$r.Height
                if ($wx -lt $minX) { $minX = $wx }
                if ($wy -lt $minY) { $minY = $wy }
                if (($wx + $ww) -gt $maxX) { $maxX = $wx + $ww }
                if (($wy + $wh) -gt $maxY) { $maxY = $wy + $wh }
                $words += [ordered]@{ text = [string]$w.Text; rect = @($wx, $wy, ($wx + $ww), ($wy + $wh)) }
            }
            if ($words.Count -gt 0) {
                $linesOut += [ordered]@{
                    text = [string]$ln.Text
                    rect = @([int]$minX, [int]$minY, [int]$maxX, [int]$maxY)
                    words = $words
                }
            }
        }
        $out = [ordered]@{ ok = $true; source = 'winrt_ocr'; text = [string]$ocrRes.Text; lines = $linesOut } | ConvertTo-Json -Depth 5 -Compress
        Write-Output $out
    } catch {
        $err = @{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
        Write-Output $err
    }
    [Console]::Out.Flush()
}
"""


class WinRtOcrEngine:
    """Thread-safe persistent Windows.Media.Ocr engine supporting en-US and ru."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self.available_langs: list[str] = []

    def _ensure_started(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows only")
        if self._proc is not None and self._proc.poll() is None:
            return
        self.close()
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _OCR_WORKER_PS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        assert self._proc.stdout is not None
        ready_raw = self._proc.stdout.readline().strip()
        try:
            ready = json.loads(ready_raw)
        except Exception as exc:
            self.close()
            raise RuntimeError(f"WinRT OCR worker failed: {ready_raw[:160]}") from exc
        if not ready.get("ready"):
            self.close()
            raise RuntimeError(f"WinRT OCR worker not ready: {ready_raw[:160]}")
        self.available_langs = list(ready.get("langs") or [])

    def recognize_bgr(
        self,
        pixels_bgr: np.ndarray,
        origin_rect: tuple[int, int, int, int] = (0, 0, 0, 0),
        lang: str = "en-US",
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Run local WinRT OCR on a BGR numpy frame and map boxes to screen coords."""
        t0 = time.perf_counter()
        if pixels_bgr is None or pixels_bgr.size == 0:
            return {"ok": False, "source": "winrt_ocr", "error": "empty frame", "lines": []}
        tmp_path = Path(tempfile.gettempdir()) / f"fastly_ocr_{threading.get_ident()}.png"
        ok_enc, buf = cv2.imencode(".png", pixels_bgr)
        if not ok_enc:
            return {"ok": False, "source": "winrt_ocr", "error": "png encode failed", "lines": []}
        tmp_path.write_bytes(buf.tobytes())
        try:
            res = self._call_file(tmp_path, lang=lang, timeout_s=timeout_s)
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
        ocr_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        res["ocr_ms"] = ocr_ms
        if not res.get("ok"):
            return res
        ox, oy = int(origin_rect[0]), int(origin_rect[1])
        h, w = pixels_bgr.shape[:2]
        mapped: list[dict[str, Any]] = []
        for ln in res.get("lines") or []:
            r = ln.get("rect") or [0, 0, 0, 0]
            sx1, sy1, sx2, sy2 = ox + int(r[0]), oy + int(r[1]), ox + int(r[2]), oy + int(r[3])
            cx, cy = (sx1 + sx2) // 2, (sy1 + sy2) // 2
            mapped.append({
                "text": str(ln.get("text", "")),
                "rect_local": [int(r[0]), int(r[1]), int(r[2]), int(r[3])],
                "rect_screen": [sx1, sy1, sx2, sy2],
                "center_screen": [cx, cy],
                "rel_pos": [round(((r[0] + r[2]) * 0.5) / max(1, w), 3), round(((r[1] + r[3]) * 0.5) / max(1, h), 3)],
            })
        res["lines"] = mapped
        return res

    def _call_file(self, path: Path, lang: str, timeout_s: float) -> dict[str, Any]:
        with self._lock:
            self._ensure_started()
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            self._proc.stdin.write(json.dumps({"op": "ocr", "path": str(path.resolve()), "lang": lang}) + "\n")
            self._proc.stdin.flush()
            box: list[str] = []

            def reader() -> None:
                assert self._proc is not None and self._proc.stdout is not None
                box.append(self._proc.stdout.readline())

            t = threading.Thread(target=reader, daemon=True)
            t.start()
            t.join(timeout=timeout_s)
            if t.is_alive() or not box:
                self.close()
                return {"ok": False, "source": "winrt_ocr", "error": "ocr worker timed out", "lines": []}
            raw = box[0].strip()
            if not raw:
                self.close()
                return {"ok": False, "source": "winrt_ocr", "error": "ocr worker empty output", "lines": []}
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("lines"), dict):
                parsed["lines"] = [parsed["lines"]]
            return parsed

    def close(self) -> None:
        if self._proc is not None:
            for stream in (self._proc.stdin, self._proc.stdout):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    self._proc.wait(timeout=2.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

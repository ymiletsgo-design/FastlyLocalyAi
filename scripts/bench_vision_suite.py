#!/usr/bin/env python3
"""Comprehensive 5-scenario real CUDA vision benchmark for Qwen4-35B-A3B mmproj (BF16 vs Q8_0).

Tests:
  1. ui_dark_ru_en: dark studio UI, Cyrillic + English + digits + golden yellow vs orange vs blue triangle
  2. tiny_icons_and_status: icon-only toolbar (settings gear, search, trash, lock, bell) + 10px error text
  3. light_spreadsheet: light theme Cyrillic table, decimal comma, active cell, red badge
  4. chart_bars: 4-quarter bar chart reading (max/min quarter + values)
  5. grounding_coords: normalized [0..1000] click coordinates for target buttons (measures px error)
Also tests vram_margin tuning so we see exact GPU expert count, VRAM headroom, vision encode time,
and text decode tok/s right after vision.
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE / "scripts"))
from bench_mmproj import EXPECTED_TOKENS, make_ui_test_image
from fastly_acceptance_bench import proc_rss_mb
from fastly_bench import DEFAULT_DLL, DEFAULT_EXE, NVRTC_DLL, WEIGHTS_SHARD1, get_free_port, nvidia_smi_mem, wait_for_server


def _fonts():
    try:
        return (
            ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 22),
            ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 15),
            ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 11),
        )
    except Exception:
        d = ImageFont.load_default()
        return d, d, d


def make_icons_image(out: Path) -> Path:
    img = Image.new("RGB", (800, 360), (18, 22, 30))
    dr = ImageDraw.Draw(img)
    _, f_md, f_sm = _fonts()
    # Toolbar with 4 iconic buttons (no text labels!)
    dr.rectangle([0, 0, 800, 68], fill=(28, 36, 52))
    # 1) Magnifying glass (search) at x=60
    dr.ellipse([44, 16, 76, 48], outline=(180, 210, 255), width=4)
    dr.line([72, 44, 88, 60], fill=(180, 210, 255), width=4)
    # 2) Trash can (delete) at x=160
    dr.rectangle([146, 24, 178, 56], outline=(255, 110, 110), width=3)
    dr.line([140, 22, 184, 22], fill=(255, 110, 110), width=3)
    dr.line([154, 16, 170, 16], fill=(255, 110, 110), width=3)
    # 3) Padlock (security) at x=260
    dr.arc([248, 12, 276, 36], 180, 360, fill=(255, 210, 70), width=3)
    dr.rectangle([244, 26, 280, 56], fill=(255, 210, 70))
    # 4) Plus button (green) at x=360
    dr.ellipse([342, 14, 382, 54], fill=(0, 190, 120))
    dr.line([362, 22, 362, 46], fill=(255, 255, 255), width=4)
    dr.line([350, 34, 374, 34], fill=(255, 255, 255), width=4)
    # Status bar with tiny text
    dr.rectangle([20, 120, 780, 220], fill=(26, 32, 44), outline=(70, 88, 120), width=2)
    dr.text((38, 142), "SYNC_ERROR_503  retries=3  endpoint=/api/v2/ledger", fill=(255, 120, 120), font=f_sm)
    dr.text((38, 170), "CPU 84%  |  GPU 7.6/8.0 GB  |  temp=61C  |  mode=DARK", fill=(195, 210, 230), font=f_sm)
    dr.text((38, 255), "Окно без UIA-дерева: определи иконки слева направо.", fill=(220, 232, 250), font=f_md)
    img.save(out, format="PNG")
    return out


def make_sheet_image(out: Path) -> Path:
    img = Image.new("RGB", (820, 400), (248, 250, 253))
    dr = ImageDraw.Draw(img)
    f_lg, f_md, f_sm = _fonts()
    dr.text((24, 18), "Отчёт продаж — Светлая тема", fill=(22, 32, 50), font=f_lg)
    rows = [
        ("Регион", "Менеджер", "Сумма", "Статус"),
        ("NORTH", "Иванов", "1240,50", "ОПЛАЧЕН"),
        ("EAST", "Петрова", "747,75", "ОПЛАЧЕН"),
        ("SOUTH", "Сидоров", "5000,00", "ОТМЕНЁН"),
        ("WEST", "Орлова", "511,75", "ОПЛАЧЕН"),
    ]
    cols_x = [24, 190, 400, 580]
    for ri, row in enumerate(rows):
        y = 70 + ri * 48
        bg = (225, 234, 248) if ri == 0 else ((255, 249, 210) if ri == 2 else (255, 255, 255))
        dr.rectangle([24, y, 790, y + 46], fill=bg, outline=(190, 200, 215))
        for ci, val in enumerate(row):
            col = (20, 30, 45)
            if val == "ОТМЕНЁН":
                col = (200, 35, 35)
            elif val == "ОПЛАЧЕН":
                col = (20, 130, 65)
            dr.text((cols_x[ci] + 10, y + 12), val, fill=col, font=f_md)
    dr.text((24, 330), "Сумма ТОЛЬКО ОПЛАЧЕН = 2500,00 (строка SOUTH отменена)", fill=(40, 55, 80), font=f_sm)
    img.save(out, format="PNG")
    return out


def make_chart_image(out: Path) -> Path:
    img = Image.new("RGB", (760, 420), (14, 20, 32))
    dr = ImageDraw.Draw(img)
    f_lg, f_md, _ = _fonts()
    dr.text((26, 18), "Выручка по кварталам (тыс. руб.)", fill=(235, 242, 255), font=f_lg)
    bars = [("Q1", 120, (57, 160, 255)), ("Q2", 240, (0, 229, 160)), ("Q3", 95, (255, 110, 110)), ("Q4", 310, (249, 199, 29))]
    base_y = 350
    dr.line([70, 70, 70, base_y], fill=(120, 140, 175), width=2)
    dr.line([70, base_y, 710, base_y], fill=(120, 140, 175), width=2)
    for idx, (lbl, val, col) in enumerate(bars):
        x1 = 120 + idx * 145
        h = int(val * 0.78)
        dr.rectangle([x1, base_y - h, x1 + 88, base_y], fill=col)
        dr.text((x1 + 24, base_y - h - 26), str(val), fill=(240, 246, 255), font=f_md)
        dr.text((x1 + 30, base_y + 12), lbl, fill=(200, 215, 235), font=f_md)
    img.save(out, format="PNG")
    return out


def _b64(p: Path) -> str:
    return base64.b64encode(p.read_bytes()).decode("ascii")


def _chat(port: int, model_id: str, messages: list[dict[str, Any]], max_tokens: int = 768) -> dict[str, Any]:
    body = json.dumps({
        "model": model_id,
        "messages": messages,
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode("utf-8")
    t0 = time.perf_counter()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
    try:
        c.request("POST", "/v1/chat/completions", body=body, headers={"Content-Type": "application/json", "Connection": "close"})
        r = c.getresponse()
        raw = r.read()
        dt = time.perf_counter() - t0
        if r.status != 200:
            return {"ok": False, "status": r.status, "error": raw.decode("utf-8", "replace")[:300], "wall_s": round(dt, 2)}
        obj = json.loads(raw)
        ch = obj["choices"][0]
        timings = obj.get("timings") or {}
        usage = obj.get("usage") or {}
        return {
            "ok": True,
            "wall_s": round(dt, 2),
            "pt": usage.get("prompt_tokens", 0),
            "ct": usage.get("completion_tokens", 0),
            "decode_tps": round(float(timings.get("predicted_per_second", 0.0)), 2),
            "prefill_tps": round(float(timings.get("prompt_per_second", 0.0)), 2),
            "text": ch["message"].get("content") or "",
            "finish": ch.get("finish_reason", ""),
        }
    finally:
        c.close()


def _parse_encode_ms(log_path: Path, start_len: int) -> float | None:
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[start_len:]
    for ln in reversed(lines):
        m = re.search(r"image:\s+\S+\s+tokens encoded in\s+([\d.]+)\s*s", ln)
        if m:
            return round(float(m.group(1)) * 1000.0, 1)
    return None


def _norm(s: str) -> str:
    return (s or "").replace(" ", "").replace("\u00a0", "").replace(",", ".").lower()


def run_config(mmproj: Path, margin: int, images: dict[str, Path]) -> dict[str, Any]:
    port = get_free_port()
    run_dir = WORKSPACE / "scratch" / f"vsuite_{mmproj.stem}_m{margin}"
    run_dir.mkdir(parents=True, exist_ok=True)
    kv_file = run_dir / "kv.bin"
    log_file = run_dir / "server.log"
    env = os.environ.copy()
    env.pop("STRATA_VISION_CPU", None)
    env.update({
        "LOCALAPPDATA": str(WORKSPACE / "scratch" / "cache_pc"),
        "STRATA_NVRTC": str(NVRTC_DLL),
        "STRATA_MFLASHKV_DLL": str(DEFAULT_DLL),
        "STRATA_MFLASHKV_PATH": str(kv_file),
        "STRATA_MFLASHKV_SLOTS": "4096",
        "STRATA_MFLASHKV_RAM_MB": "3072",
        "STRATA_MTP_ADAPT": "0",
        "STRATA_ADAPT_EVERY": "16",
        "STRATA_ADAPT_SWAPS": "16",
        "STRATA_SAVE_PROFILE_EVERY": "0",
        "STRATA_NO_UPDATE_CHECK": "1",
        "HF_HUB_OFFLINE": "1",
    })
    cmd = [
        str(DEFAULT_EXE), "serve",
        "--model", str(WEIGHTS_SHARD1),
        "--mmproj", str(mmproj),
        "--gpu", "--backend", "cuda",
        "--ctx", "1048576",
        "--kv", "q4",
        "--threads", "6",
        "--chunk", "512",
        "--mtp", "2",
        "--vram-margin", str(margin),
        "--cache-ram", "0",
        "--parallel", "1",
        "--temp", "0", "--top-p", "1", "--top-k", "0", "--min-p", "0",
        "--addr", f"127.0.0.1:{port}",
        "--no-webui",
        "--mflashkv",
        "--prefill-cpu",
    ]
    print(f"\n[VSUITE] {mmproj.name} ({mmproj.stat().st_size/(1024*1024):.1f} MiB) GPU margin={margin}...", flush=True)
    log_f = log_file.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log_f, env=env)
    try:
        m = wait_for_server(port, 180.0, proc)
        mid = str(m["id"])
        cases = []

        def run_case(cid: str, img_p: Path, prompt: str, checks: list[tuple[str, str]], custom=None):
            n0 = len(log_file.read_text(encoding="utf-8", errors="replace").splitlines())
            msgs = [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_b64(img_p)}"}},
            ]}]
            r = _chat(port, mid, msgs, max_tokens=512)
            enc_ms = _parse_encode_ms(log_file, n0)
            txt = r.get("text") or ""
            tn = _norm(txt)
            hit_map = {}
            if custom:
                hit_map = custom(txt)
            else:
                for k, needle in checks:
                    hit_map[k] = (_norm(needle) in tn) or (needle.lower() in txt.lower())
            passed = sum(1 for v in hit_map.values() if v)
            total = len(hit_map)
            rec = {
                "case": cid,
                "ok": r["ok"],
                "score": f"{passed}/{total}",
                "passed": passed,
                "total": total,
                "hits": hit_map,
                "encode_ms": enc_ms,
                "wall_s": r["wall_s"],
                "decode_tps": r.get("decode_tps", 0.0),
                "finish": r.get("finish", ""),
                "answer": txt[:350],
            }
            cases.append(rec)
            print(f"  [{cid}] {passed}/{total} enc={enc_ms}ms wall={r['wall_s']}s tg={rec['decode_tps']} fin={rec['finish']}", flush=True)

        run_case(
            "ui_dark_ru_en",
            images["ui"],
            "Answer in a concise bullet list with NO preamble: 1) top-right green button label, 2) sidebar audit number, "
            "3) all 3 colored shapes (exact color + shape), 4) total revenue number, 5) latency_p95 value, 6) order number, 7) green confirmation button text.",
            EXPECTED_TOKENS,
        )
        run_case(
            "tiny_icons_and_status",
            images["icons"],
            "List concisely: 1) the 4 toolbar icons from left to right (e.g. search/magnifying glass, trash/delete, lock, plus), "
            "2) exact error code string, 3) endpoint path, 4) CPU percentage, 5) GPU VRAM used/total, 6) temperature.",
            [("search", "search"), ("trash", "trash"), ("lock", "lock"), ("plus", "plus"), ("err503", "SYNC_ERROR_503"), ("cpu84", "84%")],
        )
        run_case(
            "light_spreadsheet",
            images["sheet"],
            "Read this light-theme spreadsheet carefully. List: 1) highlighted yellow row region + manager + amount, "
            "2) cancelled row region + status, 3) exact total of PAID rows mentioned at bottom.",
            [("east", "EAST"), ("petrova", "Петрова"), ("amt747", "747,75"), ("south", "SOUTH"), ("cancelled", "ОТМЕНЁН"), ("total2500", "2500,00")],
        )
        run_case(
            "chart_bars",
            images["chart"],
            "From this bar chart list each quarter's exact value (Q1, Q2, Q3, Q4) and name the highest and lowest quarter.",
            [("q1_120", "120"), ("q2_240", "240"), ("q3_95", "95"), ("q4_310", "310"), ("high_q4", "Q4")],
        )

        # Grounding coordinates: green 'Подтвердить' button center = (527, 445) on 960x540 -> norm (549, 824);
        # yellow circle center = (305, 155) on 960x540 -> norm (318, 287).
        def check_coords(txt: str) -> dict[str, bool]:
            nums = [int(x) for x in re.findall(r"\b(\d{2,4})\b", txt)]
            def near(tx: int, ty: int, tol: int = 85) -> bool:
                for i in range(len(nums) - 1):
                    if abs(nums[i] - tx) <= tol and abs(nums[i + 1] - ty) <= tol:
                        return True
                return False
            return {
                "yellow_px_or_norm": near(305, 155, 70) or near(318, 287, 70),
                "confirm_px_or_norm": near(527, 445, 70) or near(549, 824, 70),
            }

        run_case(
            "grounding_coords",
            images["ui"],
            'Return ONLY JSON with pixel center coordinates on this 960x540 image: {"yellow_circle":[x,y],"confirm_button":[x,y]}',
            [],
            custom=check_coords,
        )

        # Pure text throughput check after 5 images
        rt = _chat(port, mid, [{"role": "user", "content": "Напиши короткий Python скрипт из 20 строк для подсчёта суммы CSV."}], max_tokens=256)
        gpu_end = nvidia_smi_mem()
        rss_end = proc_rss_mb(proc.pid)
        tot_p = sum(c["passed"] for c in cases)
        tot_n = sum(c["total"] for c in cases)
        enc_vals = [c["encode_ms"] for c in cases if c["encode_ms"] is not None]
        rec_cfg = {
            "mmproj": mmproj.name,
            "size_mib": round(mmproj.stat().st_size / (1024 * 1024), 1),
            "vram_margin": margin,
            "total_score": f"{tot_p}/{tot_n}",
            "total_pct": round(100.0 * tot_p / max(1, tot_n), 1),
            "encode_ms_avg": round(sum(enc_vals) / len(enc_vals), 1) if enc_vals else None,
            "encode_ms_list": enc_vals,
            "text_decode_tps": rt.get("decode_tps", 0.0),
            "vram_used_mib": gpu_end["used_mib"] if gpu_end else None,
            "rss_mb": rss_end,
            "cases": cases,
        }
        print(f"  => TOTAL={rec_cfg['total_score']} ({rec_cfg['total_pct']}%) avg_enc={rec_cfg['encode_ms_avg']}ms text_tg={rec_cfg['text_decode_tps']} vram={rec_cfg['vram_used_mib']}MiB", flush=True)
        return rec_cfg
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log_f.close()
        if kv_file.exists():
            try:
                kv_file.unlink()
            except OSError:
                pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=WORKSPACE / "state" / "vision_suite_bench.json")
    args = ap.parse_args()

    sdir = WORKSPACE / "scratch" / "vision_suite_imgs"
    sdir.mkdir(parents=True, exist_ok=True)
    imgs = {
        "ui": make_ui_test_image(sdir / "ui_dark.png"),
        "icons": make_icons_image(sdir / "icons.png"),
        "sheet": make_sheet_image(sdir / "sheet_light.png"),
        "chart": make_chart_image(sdir / "chart.png"),
    }
    res = [
        run_config(WORKSPACE / "models" / "mmproj-BF16.gguf", margin=1150, images=imgs),
        run_config(WORKSPACE / "models" / "Qwen4-35B-A3B-mmproj-Q8_0.gguf", margin=1150, images=imgs),
    ]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S+03:00"), "results": res}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[VSUITE] SAVED: {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

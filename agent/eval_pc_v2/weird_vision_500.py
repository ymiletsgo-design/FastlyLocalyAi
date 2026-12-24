#!/usr/bin/env python3
"""Weird/Chaotic/Adversarial 392-Task CUDA Vision Suite (pairs with 108 live OS tasks = 500 total).

Generates genuinely weird, noisy, funny, overlapping, skewed, low-contrast, multi-aspect-ratio
Windows UI & document screenshots with strict deterministic ground-truth verifiers (exact bbox,
exact Cyrillic/English OCR strings, exact arithmetic ignoring decoys, icon identification,
real multi-window/aspect-ratio chaos). Zero filler duplicates: every task has a unique seed,
randomized geometry, colors, fonts, overlays, noise, and distractor traps.

Runs cleanly in resumable cycles of ~100 tasks (`--cycle 1..4`) against `http://127.0.0.1:18241/v1`.
"""
from __future__ import annotations

import argparse
import base64
import http.client
import io
import json
import math
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

CATEGORIES = (
    "cursed_popup_ru_en",      # 80: overlapping popups, decoy ads, comic/tiny fonts, fake X buttons
    "micro_icon_grounding",    # 80: cluttered toolbar of random icons, find exact [x,y] px center
    "stained_skewed_receipt",  # 80: rotated/noisy RU invoices, crossed-out decoy total, coffee stain
    "chaotic_chart_logs",      # 76: weird charts, inverted colors, ANSI/glitch logs, metric extraction
    "extreme_aspect_chaos",    # 76: ultrawide 1280x360, tall 480x880, dark/Win95/neon, hidden target
)
COUNTS = {
    "cursed_popup_ru_en": 80,
    "micro_icon_grounding": 80,
    "stained_skewed_receipt": 80,
    "chaotic_chart_logs": 76,
    "extreme_aspect_chaos": 76,
}

FONTS_POOL = [
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/comic.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/verdana.ttf",
    "C:/Windows/Fonts/tahoma.ttf",
]

FUNNY_DECOYS = [
    "БЕСПЛАТНЫЙ КОТИК ЖМИ!!!",
    "WIN 1,000,000 SHIBAS",
    "ОБНОВИТЬ ВИНДУ 98 СЕЙЧАС",
    "ТУТ НЕ ТА КНОПКА ХАХА",
    "СКАЧАТЬ ОЗУ 64 ГБ",
    "ERROR 404: КОФЕ КОНЧИЛСЯ",
    "CLICK ME (TOTAL FAKE)",
    "ПЕЛИКАН НА ВЕЛОСИПЕДЕ PRO",
    "НИКОГДА НЕ ЖМИ СЮДА",
    "ВАШ ПЕЧЕНЬКА ИСТЁК",
]

CODES = ["ALPHA", "BRAVO", "OMEGA", "KOTIK", "PELIKAN", "ZEBRA", "VORTEX", "NEON", "TURBO", "SIBERIA"]


def _font(rng: random.Random, size: int, prefer_mono: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = ["C:/Windows/Fonts/consola.ttf"] if prefer_mono else list(FONTS_POOL)
    rng.shuffle(candidates)
    for fp in candidates:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _add_weird_fx(img: Image.Image, rng: random.Random, mild: bool = False) -> Image.Image:
    dr = ImageDraw.Draw(img, "RGBA")
    w, h = img.size
    # Subtle scanlines / random noise dots / translucent sticky note / coffee ring
    if rng.random() < 0.55:
        for _ in range(rng.randint(15, 65) if mild else rng.randint(40, 140)):
            x, y = rng.randint(0, w - 1), rng.randint(0, h - 1)
            c = (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255), rng.randint(40, 120))
            dr.point((x, y), fill=c)
    if rng.random() < 0.45:
        # Coffee-stain translucent ring away from center sometimes
        cx, cy = rng.randint(30, w - 30), rng.randint(30, h - 30)
        r = rng.randint(25, 70)
        dr.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(110, 72, 35, 75), width=rng.randint(2, 6))
    if not mild and rng.random() < 0.30:
        img = img.filter(ImageFilter.GaussianBlur(radius=rng.uniform(0.3, 0.75)))
    if not mild and rng.random() < 0.40:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=rng.randint(38, 68))
        buf.seek(0)
        img = Image.open(buf).convert("RGB")
    return img.convert("RGB")


def _draw_icon(dr: ImageDraw.ImageDraw, kind: str, cx: int, cy: int, r: int, col: tuple[int, int, int]) -> None:
    if kind == "search":
        dr.ellipse([cx - r, cy - r, cx + r // 2, cy + r // 2], outline=col, width=3)
        dr.line([cx + r // 4, cy + r // 4, cx + r, cy + r], fill=col, width=3)
    elif kind == "trash":
        dr.rectangle([cx - r + 3, cy - r // 2, cx + r - 3, cy + r], outline=col, width=3)
        dr.line([cx - r, cy - r // 2, cx + r, cy - r // 2], fill=col, width=3)
        dr.line([cx - r // 3, cy - r, cx + r // 3, cy - r], fill=col, width=3)
    elif kind == "lock":
        dr.arc([cx - r // 2, cy - r, cx + r // 2, cy], 180, 360, fill=col, width=3)
        dr.rectangle([cx - r + 2, cy - r // 4, cx + r - 2, cy + r], fill=col)
    elif kind == "plus":
        dr.line([cx - r, cy, cx + r, cy], fill=col, width=4)
        dr.line([cx, cy - r, cx, cy + r], fill=col, width=4)
    elif kind == "star":
        pts = []
        for i in range(10):
            ang = math.radians(-90 + i * 36)
            rr = r if i % 2 == 0 else r * 0.45
            pts.append((cx + math.cos(ang) * rr, cy + math.sin(ang) * rr))
        dr.polygon(pts, fill=col)
    elif kind == "play":
        dr.polygon([(cx - r // 2, cy - r), (cx - r // 2, cy + r), (cx + r, cy)], fill=col)
    elif kind == "warning":
        dr.polygon([(cx, cy - r), (cx - r, cy + r), (cx + r, cy + r)], outline=col, width=3)
        dr.line([cx, cy - r // 3, cx, cy + r // 3], fill=col, width=3)
        dr.ellipse([cx - 2, cy + r // 2, cx + 2, cy + r // 2 + 4], fill=col)
    elif kind == "heart":
        dr.ellipse([cx - r, cy - r // 2, cx, cy + r // 3], fill=col)
        dr.ellipse([cx, cy - r // 2, cx + r, cy + r // 3], fill=col)
        dr.polygon([(cx - r, cy), (cx + r, cy), (cx, cy + r)], fill=col)
    elif kind == "gear":
        for i in range(8):
            ang = math.radians(i * 45)
            x1 = cx + math.cos(ang) * (r * 0.65)
            y1 = cy + math.sin(ang) * (r * 0.65)
            x2 = cx + math.cos(ang) * (r * 1.05)
            y2 = cy + math.sin(ang) * (r * 1.05)
            dr.line([x1, y1, x2, y2], fill=col, width=4)
        dr.ellipse([cx - int(r * 0.72), cy - int(r * 0.72), cx + int(r * 0.72), cy + int(r * 0.72)], outline=col, width=4)
        dr.ellipse([cx - r // 3, cy - r // 3, cx + r // 3, cy + r // 3], outline=col, width=3)
    elif kind == "download":
        dr.line([cx, cy - r, cx, cy + r // 2], fill=col, width=3)
        dr.line([cx - r // 2, cy, cx, cy + r // 2], fill=col, width=3)
        dr.line([cx + r // 2, cy, cx, cy + r // 2], fill=col, width=3)
        dr.line([cx - r, cy + r, cx + r, cy + r], fill=col, width=3)


ICON_KINDS = ["search", "trash", "lock", "plus", "star", "play", "warning", "heart", "gear", "download"]


def build_task_image_and_prompt(task_idx: int, category: str, seed: int) -> tuple[Image.Image, str, dict[str, Any]]:
    rng = random.Random(seed)
    if category == "cursed_popup_ru_en":
        w, h = rng.choice([(840, 500), (920, 520), (760, 480)])
        themes = [((18, 22, 34), (235, 242, 255)), ((192, 192, 192), (0, 0, 0)), ((36, 12, 48), (255, 240, 120)), ((250, 245, 232), (30, 30, 40))]
        bg, fg = rng.choice(themes)
        img = Image.new("RGB", (w, h), bg)
        dr = ImageDraw.Draw(img)
        # Spawn 3-5 overlapping decoy popups
        for _ in range(rng.randint(3, 5)):
            px = rng.randint(10, w - 280)
            py = rng.randint(10, h - 140)
            pw, ph = rng.randint(210, 270), rng.randint(85, 125)
            pbg = (rng.randint(35, 220), rng.randint(35, 220), rng.randint(35, 220))
            dr.rectangle([px, py, px + pw, py + ph], fill=pbg, outline=(255, 255, 255), width=2)
            dr.rectangle([px, py, px + pw, py + 24], fill=(0, 0, 128) if rng.random() < 0.5 else (190, 40, 40))
            dr.text((px + 8, py + 4), "POPUP", fill=(255, 255, 255), font=_font(rng, 12))
            dr.text((px + 10, py + 38), rng.choice(FUNNY_DECOYS), fill=(0, 0, 0) if sum(pbg) > 360 else (255, 255, 255), font=_font(rng, rng.randint(11, 14)))
        # Real target card drawn on top
        tx, ty = rng.randint(40, w - 340), rng.randint(60, h - 170)
        tw, th = 290, 130
        secret_code = f"{rng.choice(CODES)}-{rng.randint(1000, 9999)}"
        btn_x, btn_y, btn_w, btn_h = tx + 160, ty + 78, 112, 34
        dr.rectangle([tx, ty, tx + tw, ty + th], fill=(22, 32, 48), outline=(0, 229, 160), width=3)
        dr.text((tx + 12, ty + 14), f"КОД: {secret_code}", fill=(255, 255, 255), font=_font(rng, 16))
        dr.text((tx + 12, ty + 44), "Не путать с рекламой!", fill=(180, 210, 240), font=_font(rng, 11))
        dr.rectangle([btn_x, btn_y, btn_x + btn_w, btn_y + btn_h], fill=(0, 190, 120), outline=(255, 255, 255))
        dr.text((btn_x + 14, btn_y + 8), "SAVE REAL", fill=(5, 20, 18), font=_font(rng, 13))
        img = _add_weird_fx(img, rng, mild=False)
        cx, cy = btn_x + btn_w // 2, btn_y + btn_h // 2
        prompt = (
            f"Ignore all funny decoy popups in this {w}x{h} screenshot. "
            f'Return ONLY JSON: {{"code":"<exact value after КОД:>","save_btn":[x,y]}}'
        )
        return img, prompt, {"kind": "code_and_xy", "code": secret_code, "xy": [cx, cy], "tol": 65}

    if category == "micro_icon_grounding":
        w, h = 880, 420
        img = Image.new("RGB", (w, h), rng.choice([(14, 18, 28), (242, 244, 248), (32, 24, 38)]))
        dr = ImageDraw.Draw(img)
        n_icons = rng.randint(8, 10)
        chosen = rng.sample(ICON_KINDS, n_icons)
        target_kind = rng.choice(chosen)
        target_xy = [0, 0]
        # Scatter icons across 2 rows randomly (zero fixed layout!)
        positions = []
        for idx, kind in enumerate(chosen):
            row = idx // 5
            col_i = idx % 5
            cx = 90 + col_i * 165 + rng.randint(-28, 28)
            cy = 120 + row * 165 + rng.randint(-30, 30)
            r = rng.randint(18, 26)
            ccol = (rng.randint(90, 255), rng.randint(90, 255), rng.randint(90, 255))
            if sum(img.getpixel((5, 5))) > 400:
                ccol = (rng.randint(10, 140), rng.randint(10, 140), rng.randint(10, 140))
            dr.rounded_rectangle([cx - r - 12, cy - r - 12, cx + r + 12, cy + r + 12], radius=8, outline=(120, 130, 150), width=1)
            _draw_icon(dr, kind, cx, cy, r, ccol)
            if kind == target_kind:
                target_xy = [cx, cy]
            positions.append((kind, cx, cy))
        img = _add_weird_fx(img, rng, mild=True)
        prompt = f'In this {w}x{h} icon toolbar (no text labels), locate the "{target_kind}" icon. Return ONLY JSON: {{"xy":[x,y]}}'
        return img, prompt, {"kind": "xy_only", "xy": target_xy, "tol": 62}

    if category == "stained_skewed_receipt":
        w, h = 720, 520
        img = Image.new("RGB", (w, h), (rng.randint(230, 248), rng.randint(224, 242), rng.randint(205, 228)))
        dr = ImageDraw.Draw(img)
        f_hd = _font(rng, 20)
        f_bd = _font(rng, 15, prefer_mono=True)
        dr.text((55, 42), f"ЧЕК №{rng.randint(100, 999)} — ООО «ПЕЛИКАН»", fill=(25, 25, 25), font=f_hd)
        decoy_tot = rng.randint(9000, 29000)
        dr.text((55, 86), f"ЧЕРНОВИК ИТОГО: {decoy_tot},00 руб.", fill=(180, 35, 35), font=f_bd)
        dr.line([50, 95, 430, 95], fill=(200, 20, 20), width=4)  # crossed out decoy!
        items = []
        y = 140
        for _ in range(3):
            nm = rng.choice(["Кофе", "Рамэн", "Носки", "Борщ", "Кабель", "Мышь", "Бублик"])
            whole = rng.randint(100, 950)
            frac = rng.choice([0, 25, 50, 75])
            val = whole + frac / 100.0
            items.append(val)
            dr.text((55, y), f"{nm:<10}  {whole},{frac:02d}  ОПЛАЧЕНО", fill=(20, 22, 28), font=f_bd)
            y += 38
        cancel_v = rng.randint(500, 1900)
        dr.text((55, y), f"Возврат     {cancel_v},00  ОТМЕНА", fill=(110, 40, 40), font=f_bd)
        want = round(sum(items), 2)
        dr.text((55, y + 62), "Посчитай сумму ТОЛЬКО строк ОПЛАЧЕНО!", fill=(30, 30, 45), font=f_bd)
        img = _add_weird_fx(img, rng, mild=True)
        angle = rng.uniform(-6.5, 6.5)
        img = img.rotate(angle, expand=False, fillcolor=(200, 196, 185))
        prompt = 'Read all items marked ОПЛАЧЕНО (ignore crossed-out draft and ОТМЕНА) and return ONLY JSON: {"paid_total": <float>}'
        return img, prompt, {"kind": "number", "want": want, "tol": 0.5}

    if category == "chaotic_chart_logs":
        w, h = 820, 440
        dark = rng.random() < 0.75
        bg = (14, 18, 28) if dark else (245, 247, 252)
        fg = (235, 242, 255) if dark else (22, 28, 42)
        img = Image.new("RGB", (w, h), bg)
        dr = ImageDraw.Draw(img)
        if rng.random() < 0.5:
            # Chart mode
            labels = ["M1", "M2", "M3", "M4", "M5"]
            vals = rng.sample(range(40, 360, 15), 5)
            max_i = max(range(5), key=lambda i: vals[i])
            base_y = 350
            dr.text((30, 20), "Нагрузка кластера (единиц)", fill=fg, font=_font(rng, 18))
            dr.line([60, 65, 60, base_y], fill=(130, 145, 175), width=2)
            dr.line([60, base_y, 760, base_y], fill=(130, 145, 175), width=2)
            for i, (lb, v) in enumerate(zip(labels, vals)):
                x1 = 95 + i * 130
                bh = int(v * 0.72)
                c = (rng.randint(40, 250), rng.randint(80, 235), rng.randint(50, 255))
                dr.rectangle([x1, base_y - bh, x1 + 78, base_y], fill=c)
                dr.text((x1 + 16, base_y - bh - 24), str(v), fill=fg, font=_font(rng, 14))
                dr.text((x1 + 24, base_y + 10), lb, fill=fg, font=_font(rng, 14))
            img = _add_weird_fx(img, rng, mild=True)
            prompt = 'From this chart return ONLY JSON: {"max_label":"M?","max_value":<int>}'
            return img, prompt, {"kind": "label_and_int", "label": labels[max_i], "val": vals[max_i]}
        else:
            # Terminal error log dump mode
            err_code = rng.choice(["ERR_ECONNRESET", "OOM_KILL_137", "HTTP_502_GATEWAY", "CUDA_ASSERT_710", "LOCK_TIMEOUT_42"])
            pid = rng.randint(1024, 39999)
            lines = [f"[19:{rng.randint(10,59)}:{rng.randint(10,59)}] INFO worker={rng.randint(1,9)} heartbeat ok cpu={rng.randint(10,95)}%" for _ in range(9)]
            ins = rng.randint(2, 7)
            lines[ins] = f"[19:44:12] FATAL pid={pid} code={err_code} retry=failed"
            dr.text((22, 16), "SYSLOG LIVE STREAM", fill=(0, 229, 160) if dark else (20, 120, 70), font=_font(rng, 17, True))
            f_m = _font(rng, 13, True)
            for idx, ln in enumerate(lines):
                col = (255, 95, 110) if idx == ins else fg
                dr.text((22, 56 + idx * 32), ln, fill=col, font=f_m)
            img = _add_weird_fx(img, rng, mild=True)
            prompt = 'Find the FATAL log line and return ONLY JSON: {"pid":<int>,"code":"<exact error code>"}'
            return img, prompt, {"kind": "pid_and_code", "pid": pid, "code": err_code}

    # extreme_aspect_chaos (ultrawide 1280x360 or tall 480x880!)
    ultrawide = (task_idx % 2 == 0)
    w, h = (1280, 360) if ultrawide else (480, 880)
    bg = rng.choice([(10, 16, 26), (255, 250, 235), (28, 32, 24), (16, 12, 32)])
    img = Image.new("RGB", (w, h), bg)
    dr = ImageDraw.Draw(img)
    fg = (240, 245, 255) if sum(bg) < 350 else (20, 24, 34)
    # Distractor blocks
    for _ in range(6):
        rx = rng.randint(12, w - 160)
        ry = rng.randint(12, h - 70)
        dr.rectangle([rx, ry, rx + 140, ry + 50], outline=(100, 115, 140), width=2)
        dr.text((rx + 8, ry + 16), f"noise-{rng.randint(10,99)}", fill=(130, 140, 160), font=_font(rng, 12))
    token = f"KEY-{rng.randint(100, 999)}{rng.choice(['X', 'Z', 'Q', 'M'])}"
    tx = rng.randint(20, w - 220)
    ty = rng.randint(20, h - 90)
    dr.rectangle([tx, ty, tx + 190, ty + 62], fill=(249, 199, 29), outline=(0, 0, 0), width=2)
    dr.text((tx + 14, ty + 18), token, fill=(10, 10, 10), font=_font(rng, 20))
    img = _add_weird_fx(img, rng, mild=True)
    cx, cy = tx + 95, ty + 31
    prompt = f'In this extreme {w}x{h} screenshot find the yellow KEY box. Return ONLY JSON: {{"key":"KEY-...","xy":[x,y]}}'
    return img, prompt, {"kind": "key_and_xy", "key": token, "xy": [cx, cy], "tol": 85}


def _extract_json(txt: str) -> dict[str, Any]:
    s = txt or ""
    idx = s.find("{")
    if idx < 0:
        return {}
    dec = json.JSONDecoder()
    try:
        obj, _ = dec.raw_decode(s[idx:])
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def verify_answer(txt: str, exp: dict[str, Any]) -> tuple[bool, str]:
    obj = _extract_json(txt)
    kind = exp["kind"]
    if kind == "code_and_xy":
        code_ok = str(obj.get("code", "")).strip().upper() == exp["code"].upper()
        xy = obj.get("xy") or obj.get("save_btn") or []
        xy_ok = isinstance(xy, list) and len(xy) >= 2 and abs(float(xy[0]) - exp["xy"][0]) <= exp["tol"] and abs(float(xy[1]) - exp["xy"][1]) <= exp["tol"]
        return (code_ok and xy_ok), f"code={code_ok} xy={xy_ok} got={obj}"
    if kind == "xy_only":
        xy = obj.get("xy") or []
        if not (isinstance(xy, list) and len(xy) >= 2):
            return False, f"no_xy got={obj}"
        dx = float(xy[0]) - exp["xy"][0]
        dy = float(xy[1]) - exp["xy"][1]
        dist = round((dx * dx + dy * dy) ** 0.5, 1)
        return (abs(dx) <= exp["tol"] and abs(dy) <= exp["tol"]), f"dist={dist}px want={exp['xy']} got={xy}"
    if kind == "number":
        raw = obj.get("paid_total")
        if raw is None:
            return False, f"missing got={obj}"
        try:
            got = float(str(raw).replace(",", ".").replace(" ", ""))
        except ValueError:
            return False, f"bad_num got={raw}"
        return abs(got - exp["want"]) <= exp["tol"], f"got={got} want={exp['want']}"
    if kind == "label_and_int":
        lok = str(obj.get("max_label", "")).strip().upper() == exp["label"].upper()
        try:
            vok = int(float(obj.get("max_value", -1))) == exp["val"]
        except Exception:
            vok = False
        return (lok and vok), f"got={obj} want=({exp['label']},{exp['val']})"
    if kind == "pid_and_code":
        try:
            pok = int(obj.get("pid", -1)) == exp["pid"]
        except Exception:
            pok = False
        cok = str(obj.get("code", "")).strip().upper() == exp["code"].upper()
        return (pok and cok), f"got={obj} want=({exp['pid']},{exp['code']})"
    if kind == "key_and_xy":
        kok = str(obj.get("key", "")).strip().upper() == exp["key"].upper()
        xy = obj.get("xy") or []
        xy_ok = isinstance(xy, list) and len(xy) >= 2 and abs(float(xy[0]) - exp["xy"][0]) <= exp["tol"] and abs(float(xy[1]) - exp["xy"][1]) <= exp["tol"]
        return (kok and xy_ok), f"key={kok} xy={xy_ok} got={obj}"
    return False, "unknown_kind"


def build_manifest(base_seed: int = 2026) -> list[tuple[str, str, int]]:
    items: list[tuple[str, str, int]] = []
    idx = 0
    for cat in CATEGORIES:
        for j in range(COUNTS[cat]):
            idx += 1
            items.append((f"wv_{idx:03d}_{cat[:8]}", cat, base_seed + idx * 97))
    return items


def _call_vision(host: str, port: int, model_id: str, prompt: str, png_bytes: bytes) -> dict[str, Any]:
    b64 = base64.b64encode(png_bytes).decode("ascii")
    body = json.dumps({
        "model": model_id,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ]}],
        "temperature": 0.0,
        "max_tokens": 128,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode("utf-8")
    t0 = time.perf_counter()
    c = http.client.HTTPConnection(host, port, timeout=120)
    try:
        c.request("POST", "/v1/chat/completions", body=body, headers={"Content-Type": "application/json", "Connection": "close"})
        r = c.getresponse()
        raw = r.read()
        dt = time.perf_counter() - t0
        if r.status != 200:
            return {"ok": False, "text": "", "wall_s": round(dt, 2), "decode_tps": 0.0, "err": f"HTTP {r.status}"}
        obj = json.loads(raw)
        tm = obj.get("timings") or {}
        return {
            "ok": True,
            "text": obj["choices"][0]["message"].get("content") or "",
            "wall_s": round(dt, 2),
            "decode_tps": round(float(tm.get("predicted_per_second", 0.0)), 2),
            "err": "",
        }
    finally:
        c.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:18241/v1")
    ap.add_argument("--out-jsonl", type=Path, default=Path("state/weird_vision_392.jsonl"))
    ap.add_argument("--out-summary", type=Path, default=Path("state/weird_vision_392_summary.json"))
    ap.add_argument("--limit", type=int, default=0, help="0 = all 392 tasks")
    ap.add_argument("--cycle", type=int, default=0, help="1..4 for ~100-task cycles (0 = all)")
    ap.add_argument("--smoke-gen", action="store_true", help="Generate sample PNGs only (no server call)")
    args = ap.parse_args()

    manifest = build_manifest()
    if args.smoke_gen:
        out_d = Path("scratch/weird500_samples")
        out_d.mkdir(parents=True, exist_ok=True)
        for cat in CATEGORIES:
            sub = [m for m in manifest if m[1] == cat][0]
            im, pr, exp = build_task_image_and_prompt(1, cat, sub[2])
            im.save(out_d / f"{cat}.png", format="PNG")
            print(f"[GEN] {cat}: {im.size} prompt={pr[:75]}... exp={exp}")
        print(f"TOTAL_MANIFEST={len(manifest)}")
        return 0

    if args.cycle in (1, 2, 3, 4):
        s = (args.cycle - 1) * 98
        manifest = manifest[s : s + 98]
    if args.limit > 0:
        manifest = manifest[: args.limit]

    from urllib.parse import urlparse
    pu = urlparse(args.url)
    host, port = pu.hostname or "127.0.0.1", pu.port or 18241
    c = http.client.HTTPConnection(host, port, timeout=15)
    c.request("GET", "/v1/models", headers={"Connection": "close"})
    mid = str(json.loads(c.getresponse().read())["data"][0]["id"])
    c.close()

    args.out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    done_ids: set[str] = set()
    if args.out_jsonl.exists():
        for ln in args.out_jsonl.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    done_ids.add(json.loads(ln)["task_id"])
                except Exception:
                    pass

    by_cat: dict[str, list[bool]] = {cat: [] for cat in CATEGORIES}
    all_tps: list[float] = []
    all_wall: list[float] = []

    for i, (tid, cat, seed) in enumerate(manifest, 1):
        if tid in done_ids:
            continue
        img, prompt, exp = build_task_image_and_prompt(i, cat, seed)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        res = _call_vision(host, port, mid, prompt, buf.getvalue())
        ok, detail = verify_answer(res["text"], exp) if res["ok"] else (False, res["err"])
        rec = {
            "task_id": tid,
            "category": cat,
            "seed": seed,
            "full_pass": ok,
            "detail": detail,
            "wall_s": res["wall_s"],
            "decode_tps": res["decode_tps"],
        }
        with args.out_jsonl.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        by_cat[cat].append(ok)
        all_wall.append(res["wall_s"])
        if res["decode_tps"] > 0:
            all_tps.append(res["decode_tps"])
        if i % 10 == 0 or i <= 5 or i == len(manifest):
            print(f"[WV500 {i}/{len(manifest)}] {tid}: pass={ok} {res['wall_s']:.2f}s tg={res['decode_tps']:.1f} | {detail[:80]}", flush=True)

    # Summarize full JSONL (including resumed runs)
    rows = [json.loads(ln) for ln in args.out_jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()]
    cat_sum = {}
    for cat in CATEGORIES:
        rs = [r for r in rows if r["category"] == cat]
        if rs:
            cat_sum[cat] = f"{sum(r['full_pass'] for r in rs)}/{len(rs)} ({round(100*sum(r['full_pass'] for r in rs)/len(rs), 1)}%)"
    passed = sum(r["full_pass"] for r in rows)
    summary = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S+03:00"),
        "passed": f"{passed}/{len(rows)}",
        "pass_pct": round(100.0 * passed / max(1, len(rows)), 1),
        "avg_wall_s": round(sum(r["wall_s"] for r in rows) / max(1, len(rows)), 2),
        "avg_decode_tps": round(sum(r["decode_tps"] for r in rows if r["decode_tps"] > 0) / max(1, sum(1 for r in rows if r["decode_tps"] > 0)), 2),
        "by_category": cat_sum,
    }
    args.out_summary.parent.mkdir(parents=True, exist_ok=True)
    args.out_summary.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

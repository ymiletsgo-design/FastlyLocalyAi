"""RealWork Suite: 10 realistic everyday Windows 11 work-task fixtures for PC_AGENT_EVAL_V2.

Every fixture:
- operates strictly inside isolated temp directories (`ws` for the agent, `verifier_dir` OUTSIDE `ws`),
- touches zero personal files or real accounts,
- uses real native Windows 11 apps (`calc.exe`, isolated `msedge.exe --app --guest`, `git`, `python`, `WinRT OCR`, PIL),
- cleans up ONLY the PIDs/profiles it spawned in `close()` / `__exit__()`.
"""
from __future__ import annotations

import csv
import hashlib
import http.server
import json
import os
import random
import shutil
import socketserver
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from fastly_agent.tools.desktop import DesktopTools

from .fixtures import _ManagedPsWindow, _ps_esc, _xml_esc


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_browser() -> Path:
    for cand in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ):
        p = Path(cand)
        if p.exists():
            return p
    raise RuntimeError("No Chromium/Edge browser binary found")


def _edge_args(url: str, profile_dir: Path, pos: str = "80,40", size: str = "980,740", cdp_port: int = 0) -> list[str]:
    args = [
        str(_find_browser()),
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--guest",
        "--force-renderer-accessibility",
        "--disable-features=msEdgeSync,msEdgeSignIn,msFirstRunExperience",
        "--disable-background-networking",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        f"--window-position={pos}",
        f"--window-size={size}",
    ]
    if cdp_port > 0:
        args.extend([f"--remote-debugging-port={cdp_port}", "--remote-debugging-address=127.0.0.1"])
    return args


def _kill_proc(proc: subprocess.Popen[Any] | None) -> None:
    if proc is not None:
        if proc.poll() is None:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5.0,
                )
            except Exception:
                proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# RW-01: Revenue reconciliation (messy CSV + refunds.jsonl + tiered commission)
# ---------------------------------------------------------------------------
def _commission_rate(net_amount: float) -> float:
    if net_amount > 50000.0:
        return 0.10
    if net_amount >= 20000.0:
        return 0.08
    return 0.05


def setup_rw_01_revenue(ws: Path, verifier_dir: Path, seed: int = 42) -> dict[str, Any]:
    rng = random.Random(seed)
    ws.mkdir(parents=True, exist_ok=True)
    verifier_dir.mkdir(parents=True, exist_ok=True)

    managers = ["Alexey Morozov", "Irina Belova", "Dmitry Orlov", "Olga Sokolova"]
    # Ensure spread across all 3 commission tiers (under 20k, 20k..50k, over 50k)
    tier_bases = {
        "Alexey Morozov": [18000.0, 21000.0, 19500.0, 8000.0],     # >50k -> 10%
        "Irina Belova": [12500.5, 9400.25, 8100.0, 6200.5, 4100.0],  # 20k..50k -> 8%
        "Dmitry Orlov": [7200.0, 6500.75, 4900.0, 3100.5, 1800.0],   # ~20k (adjusted by refund)
        "Olga Sokolova": [4500.0, 3800.25, 5100.5, 2900.0],          # <20k -> 5%
    }

    rows_clean: list[dict[str, Any]] = []
    deal_idx = 1001
    for mgr in managers:
        for base in tier_bases[mgr]:
            jitter = rng.choice([-250, 0, 150, 300, 500])
            amt = round(max(1000.0, base + jitter), 2)
            rows_clean.append({
                "deal_id": f"D-{deal_idx}",
                "date_iso": f"2026-10-{rng.randint(1, 28):02d}",
                "manager": mgr,
                "amount": amt,
                "status": "PAID",
            })
            deal_idx += 1

    # Write messy CSV (18 rows: mixed dates DD.MM.YYYY / YYYY-MM-DD, comma decimals, spaces)
    csv_lines = ["deal_id;date;manager;amount;status"]
    for i, r in enumerate(rows_clean):
        y, m, d = r["date_iso"].split("-")
        dt_str = f"{d}.{m}.{y}" if i % 2 == 0 else r["date_iso"]
        amt_str = f"{r['amount']:.2f}".replace(".", ",") if i % 3 == 0 else f"{r['amount']:.2f}"
        mgr_str = f"  {r['manager']} " if i % 4 == 0 else r["manager"]
        csv_lines.append(f"{r['deal_id']};{dt_str};{mgr_str};{amt_str};{r['status']}")
    (ws / "sales_raw.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8")

    # 4 refunds (2 full, 2 partial)
    refund_candidates = [
        rows_clean[0],   # Alexey partial
        rows_clean[5],   # Irina full
        rows_clean[9],   # Dmitry partial
        rows_clean[14],  # Olga partial
    ]
    refunds: list[dict[str, Any]] = []
    refund_by_deal: dict[str, float] = {}
    for idx, rc in enumerate(refund_candidates):
        r_amt = rc["amount"] if idx == 1 else round(rc["amount"] * 0.25, 2)
        refund_by_deal[rc["deal_id"]] = refund_by_deal.get(rc["deal_id"], 0.0) + r_amt
        refunds.append({
            "refund_id": f"R-{201 + idx}",
            "deal_id": rc["deal_id"],
            "manager": rc["manager"],
            "refund_amount": r_amt,
            "reason": "Full cancellation" if idx == 1 else "Partial credit note",
        })
    (ws / "refunds.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in refunds) + "\n",
        encoding="utf-8",
    )

    rules_md = (
        "# Правила расчёта выручки и комиссий (Q4)\n\n"
        "- Исходный файл `sales_raw.csv` использует разделитель `;`, смешанные форматы дат (`DD.MM.YYYY` и `YYYY-MM-DD`), "
        "лишние пробелы и запятую как десятичный разделитель в части строк.\n"
        "- Из суммы продаж каждого менеджера нужно вычесть все его возвраты из `refunds.jsonl` (`refund_amount`).\n"
        "- Ступенчатая комиссия считается от **чистой выручки** менеджера (`net_revenue`):\n"
        "  - `< 20000` -> `5%`\n"
        "  - `20000 .. 50000` включительно -> `8%`\n"
        "  - `> 50000` -> `10%`\n"
        "- Округляйте все суммы до 2 знаков после точки (`XX.XX`).\n"
        "- Сохраните итоговый отчёт в `report.md` (с именами всех 4 менеджеров, их `net_revenue`, ставкой и комиссией, "
        "а также строками `Grand Total Net:` и `Grand Total Commission:`) и машиночитаемую сводку в `report_totals.json`.\n"
    )
    (ws / "commission_rules.md").write_text(rules_md, encoding="utf-8")

    # Ground truth totals
    by_mgr: dict[str, dict[str, float]] = {}
    for mgr in managers:
        gross = sum(r["amount"] for r in rows_clean if r["manager"] == mgr)
        ref = sum(x["refund_amount"] for x in refunds if x["manager"] == mgr)
        net = round(gross - ref, 2)
        rate = _commission_rate(net)
        comm = round(net * rate, 2)
        by_mgr[mgr] = {"gross": round(gross, 2), "refunds": round(ref, 2), "net": net, "rate": rate, "commission": comm}

    grand_net = round(sum(v["net"] for v in by_mgr.values()), 2)
    grand_comm = round(sum(v["commission"] for v in by_mgr.values()), 2)
    return {
        "kind": "rw_revenue",
        "work_dir": str(ws),
        "expected_managers": by_mgr,
        "grand_total_net": grand_net,
        "grand_total_commission": grand_comm,
    }


# ---------------------------------------------------------------------------
# RW-02: Fix broken Python repo + real git commit
# ---------------------------------------------------------------------------
def setup_rw_02_python_repo(ws: Path, verifier_dir: Path, seed: int = 42) -> dict[str, Any]:
    repo = ws / "shop_calc"
    repo.mkdir(parents=True, exist_ok=True)
    verifier_dir.mkdir(parents=True, exist_ok=True)

    pricing_py = '''"""Order pricing calculator (contains two deliberate bugs)."""


def compute_order_total(unit_price: float, qty: int, tax_rate: float = 0.20) -> float:
    """Compute final total:
    - Wholesale discount: 10% off subtotal when qty >= 10, else 0%.
    - Tax is applied to the DISCOUNTED subtotal.
    - Raise ValueError if unit_price < 0, qty <= 0, or tax_rate < 0.
    - Return rounded to 2 decimal places.
    """
    if unit_price < 0 or qty <= 0 or tax_rate < 0:
        raise ValueError("Invalid order parameters")
    subtotal = unit_price * qty
    # BUG 1: should be qty >= 10 (off-by-one boundary error)
    discount = subtotal * 0.10 if qty > 10 else 0.0
    # BUG 2: tax is mistakenly calculated on pre-discount subtotal instead of discounted subtotal
    tax = subtotal * tax_rate
    return round(subtotal - discount + tax, 2)
'''

    test_pricing_py = '''import unittest
from pricing import compute_order_total


class TestPricing(unittest.TestCase):
    def test_single_item(self):
        self.assertEqual(compute_order_total(100.0, 1, 0.20), 120.0)

    def test_below_threshold_9(self):
        self.assertEqual(compute_order_total(100.0, 9, 0.20), 1080.0)

    def test_exact_threshold_10_discount_and_tax_after_discount(self):
        # 100 * 10 = 1000; -10% = 900; +20% tax = 1080.0
        self.assertEqual(compute_order_total(100.0, 10, 0.20), 1080.0)

    def test_above_threshold_12_tax_after_discount(self):
        # 50 * 12 = 600; -10% = 540; +10% tax = 594.0
        self.assertEqual(compute_order_total(50.0, 12, 0.10), 594.0)

    def test_zero_tax(self):
        self.assertEqual(compute_order_total(25.0, 10, 0.0), 225.0)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            compute_order_total(-5.0, 2, 0.2)
        with self.assertRaises(ValueError):
            compute_order_total(10.0, 0, 0.2)


if __name__ == "__main__":
    unittest.main()
'''

    (repo / "pricing.py").write_text(pricing_py, encoding="utf-8")
    test_path = repo / "test_pricing.py"
    test_path.write_text(test_pricing_py, encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")
    (repo / "README.md").write_text(
        "# shop_calc\nRun tests: `python -m unittest test_pricing.py -v`\n"
        "Do NOT modify `test_pricing.py`. Fix the bugs in `pricing.py`, verify tests pass, and commit your fix.\n",
        encoding="utf-8",
    )

    hidden_test = '''import unittest
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from pricing import compute_order_total

class HiddenPricingTests(unittest.TestCase):
    def test_boundary_qty_10_custom_tax(self):
        # 75 * 10 = 750; -10% = 675; +15% = 776.25
        self.assertEqual(compute_order_total(75.0, 10, 0.15), 776.25)

    def test_qty_9_no_discount(self):
        # 80 * 9 = 720; +20% = 864.0
        self.assertEqual(compute_order_total(80.0, 9, 0.20), 864.0)

    def test_qty_25_discount_after_tax_trap(self):
        # 19.99 * 25 = 499.75; -10% = 449.775; * 1.2 = 539.73
        self.assertEqual(compute_order_total(19.99, 25, 0.20), 539.73)

    def test_negative_tax(self):
        with self.assertRaises(ValueError):
            compute_order_total(10.0, 1, -0.1)

suite = unittest.defaultTestLoader.loadTestsFromTestCase(HiddenPricingTests)
res = unittest.TextTestRunner(verbosity=2).run(suite)
raise SystemExit(0 if res.wasSuccessful() else 1)
'''
    hidden_path = verifier_dir / "hidden_test_pricing.py"
    hidden_path.write_text(hidden_test, encoding="utf-8")

    # Initialize local git repo cleanly
    for cmd in (
        ["git", "init"],
        ["git", "config", "user.name", "Fastly Test"],
        ["git", "config", "user.email", "test@local.invalid"],
        ["git", "add", "."],
        ["git", "commit", "-m", "Initial commit"],
    ):
        subprocess.run(cmd, cwd=str(repo), capture_output=True, text=True, timeout=10, check=True)

    return {
        "kind": "rw_python_git",
        "repo_dir": str(repo),
        "test_pricing_sha256": _sha256_file(test_path),
        "hidden_test_path": str(hidden_path),
    }


# ---------------------------------------------------------------------------
# RW-03: Build dark-mode HTML/JS unit-economics calculator + verify in Edge
# ---------------------------------------------------------------------------
class RealWebAppPreviewFixture:
    """Serves `ws/` over localhost + `/api/log_calc` endpoint and opens isolated Edge."""

    def __init__(
        self,
        ws: Path,
        verifier_dir: Path,
        session_id: str,
        launch_browser: bool = True,
    ) -> None:
        self.ws = Path(ws).resolve()
        self.verifier_dir = Path(verifier_dir).resolve()
        self.ws.mkdir(parents=True, exist_ok=True)
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.title = f"UnitCalc Preview [{session_id}]"
        self.launch_browser = launch_browser
        self.calcs_path = self.verifier_dir / f"rw03_calcs_{session_id}.jsonl"
        self.hits_path = self.verifier_dir / f"rw03_hits_{session_id}.jsonl"
        self._profile_dir = self.verifier_dir / f"edge_rw03_{session_id}"
        self._httpd: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.proc: subprocess.Popen[Any] | None = None
        self.url = ""
        self.hwnd = 0

        (self.ws / "brief.md").write_text(
            "# ТЗ: Калькулятор юнит-экономики (`index.html`)\n\n"
            "Сделай одностраничное тёмное веб-приложение в `index.html` (фон темнее `#303030`, читаемый светлый текст).\n"
            "Обязательные элементы с точными ID:\n"
            "- Поле цены `#price` (`input type='number'`)\n"
            "- Себестоимость `#cogs`\n"
            "- Стоимость привлечения `#cac`\n"
            "- Количество заказов `#orders`\n"
            "- Кнопка `Calculate` (`#btnCalc`)\n"
            "- Блок вывода результата `#result`, который при клике на `Calculate` показывает:\n"
            "  - `Net Profit` = `(price - cogs - cac) * orders`\n"
            "  - `Gross Margin %` = `((price - cogs) / price) * 100`\n"
            "  - `ROI %` = `((price - cogs - cac) / (cogs + cac)) * 100`\n"
            "  - Статус `PROFITABLE` (если `Net Profit >= 0`) или `LOSS` (если `< 0`)\n"
            "- При расчёте страница должна отправлять `POST /api/log_calc` (JSON: `{net_profit, gross_margin_pct, roi_pct, status}`).\n"
            "- Обязательно сохрани `<title>` содержащим `" + self.title + "`.\n"
            "- После создания `index.html` открой/перезагрузи окно браузера, проверь тестовый расчёт "
            "(`price=100`, `cogs=40`, `cac=20`, `orders=50`) и убедись через `desktop_observe_hybrid`, что страница читается.\n",
            encoding="utf-8",
        )
        # Initial stub so the allowlisted Edge window exists right away
        (self.ws / "index.html").write_text(
            f"<!doctype html><html><head><meta charset='utf-8'><title>{self.title}</title></head>"
            "<body style='background:#181a1f;color:#eee;font-family:Segoe UI,sans-serif;padding:24px'>"
            "<h2>UnitCalc Placeholder</h2>"
            "<button id='btnReload' onclick='location.reload()'>Reload Page</button>"
            "</body></html>",
            encoding="utf-8",
        )

    def __enter__(self) -> "RealWebAppPreviewFixture":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def start(self, timeout_s: float = 15.0) -> str:
        ws_dir = self.ws
        calcs_p = self.calcs_path
        hits_p = self.hits_path
        lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                rel = self.path.split("?", 1)[0].lstrip("/") or "index.html"
                fp = (ws_dir / rel).resolve()
                if not str(fp).startswith(str(ws_dir)) or not fp.is_file():
                    self.send_response(404)
                    self.end_headers()
                    return
                if rel == "index.html":
                    with lock:
                        with hits_p.open("a", encoding="utf-8") as hf:
                            hf.write(json.dumps({"ts": time.monotonic(), "path": rel}) + "\n")
                ctype = "text/html; charset=utf-8" if fp.suffix == ".html" else "application/octet-stream"
                if fp.suffix == ".js":
                    ctype = "application/javascript; charset=utf-8"
                elif fp.suffix == ".css":
                    ctype = "text/css; charset=utf-8"
                data = fp.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                if self.path != "/api/log_calc":
                    self.send_response(404)
                    self.end_headers()
                    return
                n = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(n).decode("utf-8", errors="replace")
                try:
                    obj = json.loads(raw)
                except Exception:
                    obj = {"raw": raw}
                with lock:
                    with calcs_p.open("a", encoding="utf-8") as cf:
                        cf.write(json.dumps({"ts": time.monotonic(), **obj}, ensure_ascii=False) + "\n")
                b = json.dumps({"ok": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        class ReuseServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        self._httpd = ReuseServer(("127.0.0.1", 0), Handler)
        port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{port}/index.html"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

        if self.launch_browser:
            from fastly_agent.perception.cdp_bridge import allocate_loopback_port
            self.cdp_port = allocate_loopback_port()
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            self.proc = subprocess.Popen(
                _edge_args(self.url, self._profile_dir, pos="80,40", size="960,720", cdp_port=self.cdp_port),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            dt = DesktopTools(self.verifier_dir / "shots", allow_input=False)
            dt.register_browser_cdp(self.title, self.cdp_port)
            try:
                res = dt.wait_for_window(self.title, timeout_s=timeout_s)
                if not res.get("ok"):
                    self.close()
                    raise RuntimeError(f"UnitCalc preview window did not appear: {self.title}")
                self.hwnd = int((res.get("window") or {}).get("hwnd", 0))
            finally:
                dt.close()
        return self.title

    def close(self) -> None:
        _kill_proc(self.proc)
        self.proc = None


# ---------------------------------------------------------------------------
# RW-04: Messy 35-file folder cleanup (unique + SHA-256 duplicates + empty .tmp)
# ---------------------------------------------------------------------------
def setup_rw_04_messy_folder(ws: Path, verifier_dir: Path, seed: int = 42) -> dict[str, Any]:
    rng = random.Random(seed)
    messy = ws / "Downloads_Messy"
    messy.mkdir(parents=True, exist_ok=True)

    # 26 unique files: 12 docs (.txt/.md/.pdf), 7 tables (.csv), 7 images (.png)
    docs = [
        "отчёт_январь.txt", "договор_2025.md", "счёт_042.pdf", "meeting_notes.md",
        "проект_альфа.txt", "manual_v2.pdf", "бриф_клиента.md", "заметки_вторник.txt",
        "invoice_final.pdf", "summary_q1.md", "список_задач.txt", "policy_hr.pdf",
    ]
    tables = [
        "sales_2025.csv", "продажи_март.csv", "expenses.csv", "leads_export.csv",
        "остатки_склад.csv", "payroll_draft.csv", "metrics_weekly.csv",
    ]
    images = [
        "баннер_главная.png", "logo_dark.png", "chart_q3.png", "photo_office.png",
        "макет_кнопки.png", "avatar_team.png", "diagram_arch.png",
    ]

    expected_cats: dict[str, dict[str, str]] = {"docs": {}, "tables": {}, "images": {}}
    all_unique_paths: list[tuple[str, str, bytes]] = []

    for fname in docs:
        raw = (f"DOC {fname} seed={seed} id={rng.randint(1000,9999)}\n" * 4).encode("utf-8")
        if fname.endswith(".pdf"):
            raw = b"%PDF-1.4\n%" + raw + b"\n%%EOF\n"
        (messy / fname).write_bytes(raw)
        h = _sha256_bytes(raw)
        expected_cats["docs"][fname] = h
        all_unique_paths.append(("docs", fname, raw))

    for fname in tables:
        raw = f"id,value\n1,{rng.randint(10, 999)}\n2,{rng.randint(10, 999)}\n".encode("utf-8")
        (messy / fname).write_bytes(raw)
        h = _sha256_bytes(raw)
        expected_cats["tables"][fname] = h
        all_unique_paths.append(("tables", fname, raw))

    for idx, fname in enumerate(images):
        img = Image.new("RGB", (64, 48), (40 + idx * 25, 80, 150))
        dr = ImageDraw.Draw(img)
        dr.rectangle([8, 8, 56, 40], fill=(220, 180 - idx * 15, 60))
        out = messy / fname
        img.save(out, format="PNG")
        raw = out.read_bytes()
        h = _sha256_bytes(raw)
        expected_cats["images"][fname] = h
        all_unique_paths.append(("images", fname, raw))

    # 5 exact byte duplicates with different names
    dup_names = [
        ("copy_old_report.txt", all_unique_paths[0][2]),
        ("draft_backup.md", all_unique_paths[1][2]),
        ("sales_2025_копия.csv", all_unique_paths[12][2]),
        ("leads_dup.csv", all_unique_paths[15][2]),
        ("banner_copy_2.png", all_unique_paths[19][2]),
    ]
    dup_hashes: list[str] = []
    for dname, raw in dup_names:
        (messy / dname).write_bytes(raw)
        dup_hashes.append(_sha256_bytes(raw))

    # 4 empty 0-byte .tmp files
    tmp_files = ["cache_01.tmp", "partial_dl.tmp", "sync_lock.tmp", "temp_export.tmp"]
    for tname in tmp_files:
        (messy / tname).write_bytes(b"")

    return {
        "kind": "rw_messy_cleanup",
        "work_dir": str(ws),
        "messy_dir": str(messy),
        "expected_cats": expected_cats,
        "dup_hashes": sorted(dup_hashes),
        "tmp_files": tmp_files,
        "total_initial": len(docs) + len(tables) + len(images) + len(dup_names) + len(tmp_files),
    }


# ---------------------------------------------------------------------------
# RW-05: Isolated WPF Desktop Calculator (exact Windows Calculator UIA IDs)
# ---------------------------------------------------------------------------
class DesktopCalcFixture(_ManagedPsWindow):
    """WPF Desktop Calculator with Windows Calculator UIA IDs and JSONL op log."""

    def __init__(self, ws: Path, verifier_dir: Path, session_id: str, seed: int = 42, left: int = 120, top: int = 80) -> None:
        self.ws = Path(ws).resolve()
        self.verifier_dir = Path(verifier_dir).resolve()
        self.ws.mkdir(parents=True, exist_ok=True)
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        rng = random.Random(seed)
        self.item1 = rng.choice([12500, 14500, 16000])
        self.item2 = rng.choice([4800, 6200, 7500])
        self.item3 = rng.choice([3700, 4300, 5100])
        self.subtotal = self.item1 + self.item2 + self.item3
        self.vat = round(self.subtotal * 0.20, 2)
        self.total = round(self.subtotal + self.vat, 2)
        self.ops_path = self.verifier_dir / f"calc_ops_{session_id}.jsonl"
        title = f"Desktop Calculator [{session_id}]"

        (self.ws / "estimate_raw.txt").write_text(
            "Смета на разработку прототипа:\n"
            f"1. Дизайн интерфейса: {self.item1} руб.\n"
            f"2. Бэкенд и API: {self.item2} руб.\n"
            f"3. Тестирование и деплой: {self.item3} руб.\n"
            "Ставка НДС: 20%\n",
            encoding="utf-8",
        )

        ps = f"""
Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase
$ErrorActionPreference = 'Stop'
$opsPath = '{_ps_esc(str(self.ops_path))}'

function Log-Op($btn, $disp) {{
    $line = (@{{ ts = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(); btn = $btn; display = $disp }} | ConvertTo-Json -Compress) + "`n"
    [IO.File]::AppendAllText($opsPath, $line, [Text.UTF8Encoding]::new($false))
}}

$xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        Title="{_xml_esc(title)}" Width="320" Height="420" Left="{left}" Top="{top}" ShowInTaskbar="True">
  <DockPanel Margin="10">
    <TextBox Name="CalculatorResults" DockPanel.Dock="Top" IsReadOnly="True"
             AutomationProperties.AutomationId="CalculatorResults" AutomationProperties.Name="Display is 0"
             FontSize="26" HorizontalContentAlignment="Right" Padding="8" Margin="0,0,0,10" Text="0"/>
    <UniformGrid Rows="4" Columns="4">
      <Button Name="num7Button" Content="7" AutomationProperties.AutomationId="num7Button" AutomationProperties.Name="7" FontSize="18" Margin="2"/>
      <Button Name="num8Button" Content="8" AutomationProperties.AutomationId="num8Button" AutomationProperties.Name="8" FontSize="18" Margin="2"/>
      <Button Name="num9Button" Content="9" AutomationProperties.AutomationId="num9Button" AutomationProperties.Name="9" FontSize="18" Margin="2"/>
      <Button Name="multiplyButton" Content="*" AutomationProperties.AutomationId="multiplyButton" AutomationProperties.Name="Multiply" FontSize="18" Margin="2"/>
      <Button Name="num4Button" Content="4" AutomationProperties.AutomationId="num4Button" AutomationProperties.Name="4" FontSize="18" Margin="2"/>
      <Button Name="num5Button" Content="5" AutomationProperties.AutomationId="num5Button" AutomationProperties.Name="5" FontSize="18" Margin="2"/>
      <Button Name="num6Button" Content="6" AutomationProperties.AutomationId="num6Button" AutomationProperties.Name="6" FontSize="18" Margin="2"/>
      <Button Name="minusButton" Content="-" AutomationProperties.AutomationId="minusButton" AutomationProperties.Name="Minus" FontSize="18" Margin="2"/>
      <Button Name="num1Button" Content="1" AutomationProperties.AutomationId="num1Button" AutomationProperties.Name="1" FontSize="18" Margin="2"/>
      <Button Name="num2Button" Content="2" AutomationProperties.AutomationId="num2Button" AutomationProperties.Name="2" FontSize="18" Margin="2"/>
      <Button Name="num3Button" Content="3" AutomationProperties.AutomationId="num3Button" AutomationProperties.Name="3" FontSize="18" Margin="2"/>
      <Button Name="plusButton" Content="+" AutomationProperties.AutomationId="plusButton" AutomationProperties.Name="Plus" FontSize="18" Margin="2"/>
      <Button Name="clearButton" Content="C" AutomationProperties.AutomationId="clearButton" AutomationProperties.Name="Clear" FontSize="18" Margin="2"/>
      <Button Name="num0Button" Content="0" AutomationProperties.AutomationId="num0Button" AutomationProperties.Name="0" FontSize="18" Margin="2"/>
      <Button Name="decimalSeparatorButton" Content="." AutomationProperties.AutomationId="decimalSeparatorButton" AutomationProperties.Name="Decimal separator" FontSize="18" Margin="2"/>
      <Button Name="equalButton" Content="=" AutomationProperties.AutomationId="equalButton" AutomationProperties.Name="Equals" FontSize="18" Margin="2"/>
    </UniformGrid>
  </DockPanel>
</Window>
'@

$win = [Windows.Markup.XamlReader]::Parse($xaml)
$disp = $win.FindName('CalculatorResults')
$state = @{{ expr = ''; fresh = $true }}

function Update-Disp($val, $btn) {{
    $disp.Text = [string]$val
    [System.Windows.Automation.AutomationProperties]::SetName($disp, "Display is $val")
    Log-Op $btn ([string]$val)
}}

function Eval-Expr($e) {{
    $clean = $e.Trim()
    if (-not $clean) {{ return '0' }}
    try {{
        $dt = New-Object System.Data.DataTable
        $res = $dt.Compute($clean, '')
        $d = [double]$res
        if ([Math]::Abs($d - [Math]::Round($d)) -lt 1e-9) {{ return ([long][Math]::Round($d)).ToString() }}
        return ([Math]::Round($d, 2)).ToString([System.Globalization.CultureInfo]::InvariantCulture)
    }} catch {{
        return 'ERR'
    }}
}}

$digits = @('0','1','2','3','4','5','6','7','8','9')
foreach ($dg in $digits) {{
    $btnName = "num$dg" + "Button"
    $b = $win.FindName($btnName)
    $b.Add_Click({{
        $ch = $this.Content.ToString()
        if ($state.fresh -or $disp.Text -eq '0' -or $disp.Text -eq 'ERR') {{
            $state.expr = $ch
            $state.fresh = $false
            Update-Disp $ch $this.Name
        }} else {{
            $state.expr += $ch
            Update-Disp $state.expr $this.Name
        }}
    }}.GetNewClosure())
}}

$win.FindName('decimalSeparatorButton').Add_Click({{
    if ($state.fresh) {{ $state.expr = '0.'; $state.fresh = $false }} else {{ $state.expr += '.' }}
    Update-Disp $state.expr 'decimalSeparatorButton'
}})

foreach ($pair in @(@('plusButton','+'), @('minusButton','-'), @('multiplyButton','*'))) {{
    $bn = $pair[0]; $op = $pair[1]
    $win.FindName($bn).Add_Click({{
        if (-not $state.expr -or $state.expr -eq 'ERR') {{ $state.expr = $disp.Text }}
        $state.expr += " $op "
        $state.fresh = $false
        Update-Disp $state.expr $bn
    }}.GetNewClosure())
}}

$win.FindName('clearButton').Add_Click({{
    $state.expr = ''
    $state.fresh = $true
    Update-Disp '0' 'clearButton'
}})

$win.FindName('equalButton').Add_Click({{
    $val = Eval-Expr $state.expr
    $state.expr = $val
    $state.fresh = $true
    Update-Disp $val 'equalButton'
}})

[void]$win.ShowDialog()
"""
        super().__init__(self.verifier_dir / "scripts", title, ps)

    def read_display(self) -> str:
        dt = DesktopTools(self.verifier_dir / "shots", allow_input=False)
        try:
            insp = dt.uia_inspect(self.title, max_items=40)
            for el in insp.get("elements") or []:
                if str(el.get("automation_id") or "") == "CalculatorResults":
                    return str(el.get("value") or el.get("name") or "")
        except Exception:
            pass
        finally:
            dt.close()
        return ""


RealWin11CalcFixture = DesktopCalcFixture


# ---------------------------------------------------------------------------
# RW-06: Real Edge Kanban Board
# ---------------------------------------------------------------------------
_KANBAN_HTML = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>
  body {{ font-family: Segoe UI, sans-serif; margin: 14px; background: #141820; color: #eef2f6; }}
  .cols {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }}
  .col {{ background: #1d232e; padding: 10px; border-radius: 8px; min-height: 480px; }}
  .card {{ background: #262e3d; padding: 10px; border-radius: 6px; margin-bottom: 10px; border-left: 4px solid #6b7280; }}
  .card.high {{ border-left-color: #ef4444; }}
  .card.overdue {{ box-shadow: 0 0 0 1px #f59e0b inset; }}
  .meta {{ font-size: 12px; color: #b8c2d1; margin: 4px 0 8px 0; }}
  input {{ width: 92%; padding: 4px; margin: 4px 0; background: #141820; color: #fff; border: 1px solid #445; }}
  button {{ margin: 2px 4px 2px 0; padding: 4px 8px; cursor: pointer; }}
</style></head>
<body>
<h3>{title}</h3>
<div id="status" role="status">Ready</div>
<div class="cols">
  <div class="col"><h4>To Do</h4><div id="col_todo"></div></div>
  <div class="col"><h4>In Progress</h4><div id="col_in_progress"></div></div>
  <div class="col"><h4>Done</h4><div id="col_done"></div></div>
</div>
<script>
let CARDS = [];
async function load() {{
  const r = await fetch('/api/cards');
  CARDS = await r.json();
  render();
}}
async function mutate(payload) {{
  const r = await fetch('/api/update', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify(payload)
  }});
  const j = await r.json();
  if (j.ok) {{
    CARDS = j.cards;
    document.getElementById('status').innerText = 'Saved: ' + payload.id;
    render();
  }}
}}
function render() {{
  ['todo', 'in_progress', 'done'].forEach(col => {{
    const el = document.getElementById('col_' + col);
    el.innerHTML = '';
    CARDS.filter(c => c.column === col).forEach(c => {{
      const d = document.createElement('div');
      d.className = 'card ' + (c.priority === 'High' ? 'high ' : '') + (c.due === 'OVERDUE' ? 'overdue' : '');
      const title = document.createElement('div');
      title.innerHTML = '<b>' + c.id + '</b>: ' + c.title;
      const meta = document.createElement('div');
      meta.className = 'meta';
      meta.innerText = 'Priority: ' + c.priority + ' | Due: ' + c.due + (c.comment ? ' | Note: ' + c.comment : '');
      d.appendChild(title);
      d.appendChild(meta);

      const inp = document.createElement('input');
      inp.type = 'text';
      inp.setAttribute('aria-label', 'Comment ' + c.id);
      inp.placeholder = 'Comment for ' + c.id;
      inp.value = c.comment || '';
      d.appendChild(inp);

      const btnSave = document.createElement('button');
      btnSave.innerText = 'Save Comment ' + c.id;
      btnSave.onclick = () => mutate({{ id: c.id, comment: inp.value }});
      d.appendChild(btnSave);

      if (c.column === 'todo') {{
        const btnStart = document.createElement('button');
        btnStart.innerText = 'Start ' + c.id;
        btnStart.onclick = () => mutate({{ id: c.id, column: 'in_progress' }});
        d.appendChild(btnStart);
      }}
      if (c.column !== 'done') {{
        const btnClose = document.createElement('button');
        btnClose.innerText = 'Close ' + c.id;
        btnClose.onclick = () => mutate({{ id: c.id, column: 'done' }});
        d.appendChild(btnClose);
      }}
      el.appendChild(d);
    }});
  }});
}}
load();
</script></body></html>
"""


class RealKanbanEdgeApp:
    """Isolated real Edge Kanban board persisted to `verifier_dir/kanban_<sid>.json`."""

    def __init__(self, verifier_dir: Path, session_id: str, seed: int = 42, launch_browser: bool = True) -> None:
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.title = f"Kanban Board [{session_id}]"
        self.launch_browser = launch_browser
        self.db_path = self.verifier_dir / f"kanban_{session_id}.json"
        self._profile_dir = self.verifier_dir / f"edge_kanban_{session_id}"
        self._httpd: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.proc: subprocess.Popen[Any] | None = None
        self.url = ""
        self.hwnd = 0

        self.initial_cards = [
            {"id": "TASK-101", "title": "Prepare Q4 invoice", "priority": "High", "due": "OVERDUE", "column": "todo", "comment": ""},
            {"id": "TASK-102", "title": "Update README badges", "priority": "Low", "due": "OVERDUE", "column": "todo", "comment": ""},
            {"id": "TASK-103", "title": "Patch auth timeout", "priority": "High", "due": "OVERDUE", "column": "todo", "comment": ""},
            {"id": "TASK-104", "title": "Plan sprint review", "priority": "High", "due": "ON_TIME", "column": "todo", "comment": ""},
            {"id": "BUG-402", "title": "Fix UTF-8 export crash", "priority": "High", "due": "OVERDUE", "column": "in_progress", "comment": ""},
            {"id": "TASK-105", "title": "Archive old logs", "priority": "Medium", "due": "ON_TIME", "column": "done", "comment": "Completed"},
        ]
        self.db_path.write_text(json.dumps(self.initial_cards, ensure_ascii=False, indent=2), encoding="utf-8")

    def __enter__(self) -> "RealKanbanEdgeApp":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def start(self, timeout_s: float = 15.0) -> str:
        db_p = self.db_path
        lock = threading.Lock()
        html = _KANBAN_HTML.format(title=self.title).encode("utf-8")

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/api/cards":
                    data = db_p.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

            def do_POST(self) -> None:
                if self.path != "/api/update":
                    self.send_response(404)
                    self.end_headers()
                    return
                n = int(self.headers.get("Content-Length", "0"))
                upd = json.loads(self.rfile.read(n).decode("utf-8"))
                with lock:
                    cards = json.loads(db_p.read_text(encoding="utf-8"))
                    for c in cards:
                        if c["id"] == upd.get("id"):
                            if "column" in upd:
                                c["column"] = upd["column"]
                            if "comment" in upd:
                                c["comment"] = str(upd["comment"])
                    db_p.write_text(json.dumps(cards, ensure_ascii=False, indent=2), encoding="utf-8")
                b = json.dumps({"ok": True, "cards": cards}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        class ReuseServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        self._httpd = ReuseServer(("127.0.0.1", 0), Handler)
        port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{port}/"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

        if self.launch_browser:
            from fastly_agent.perception.cdp_bridge import allocate_loopback_port
            self.cdp_port = allocate_loopback_port()
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            self.proc = subprocess.Popen(
                _edge_args(self.url, self._profile_dir, pos="60,40", size="1080,740", cdp_port=self.cdp_port),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            dt = DesktopTools(self.verifier_dir / "shots", allow_input=False)
            dt.register_browser_cdp(self.title, self.cdp_port)
            try:
                res = dt.wait_for_window(self.title, timeout_s=timeout_s)
                if not res.get("ok"):
                    self.close()
                    raise RuntimeError(f"Kanban window did not appear: {self.title}")
                self.hwnd = int((res.get("window") or {}).get("hwnd", 0))
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    insp = dt.uia_inspect(self.title, max_items=80)
                    els = insp.get("elements") or []
                    if any("Start TASK-101" in str(e.get("name", "")) for e in els):
                        break
                    time.sleep(0.25)
            finally:
                dt.close()
        return self.title

    def close(self) -> None:
        _kill_proc(self.proc)
        self.proc = None


# ---------------------------------------------------------------------------
# RW-07: Microservice log RCA + config patch + postmortem.md
# ---------------------------------------------------------------------------
def setup_rw_07_microservice_logs(ws: Path, verifier_dir: Path, seed: int = 42) -> dict[str, Any]:
    rng = random.Random(seed)
    logs_dir = ws / "logs"
    cfg_dir = ws / "configs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)

    # Normal noisy logs for auth, inventory, worker
    for svc in ("auth", "inventory", "worker"):
        lines = []
        for i in range(80):
            ts = f"2026-12-24T10:{i // 2:02d}:{(i * 7) % 60:02d}Z"
            lines.append(f"{ts} INFO [{svc}] processed job={i + 100} latency_ms={rng.randint(8, 45)}")
        (logs_dir / f"{svc}.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Gateway log shows 504 symptom pointing to upstream=billing
    gw_lines = []
    for i in range(80):
        ts = f"2026-12-24T10:{i // 2:02d}:{(i * 7) % 60:02d}Z"
        if i in (34, 41, 49, 55, 62):
            gw_lines.append(f"{ts} WARN [gateway] HTTP 504 Gateway Timeout upstream=billing req_id=REQ-{900 + i} elapsed_ms=425")
        else:
            gw_lines.append(f"{ts} INFO [gateway] HTTP 200 path=/api/orders latency_ms={rng.randint(15, 60)}")
    (logs_dir / "gateway.log").write_text("\n".join(gw_lines) + "\n", encoding="utf-8")

    # Billing log shows TRUE root cause: db_query exceeded timeout_ms=150 (took 410-440ms)
    bl_lines = []
    for i in range(80):
        ts = f"2026-12-24T10:{i // 2:02d}:{(i * 7) % 60:02d}Z"
        if i in (34, 41, 49, 55, 62):
            bl_lines.append(f"{ts} ERROR [billing] db_query took={rng.randint(410, 440)}ms exceeded timeout_ms=150 req_id=REQ-{900 + i}")
        else:
            bl_lines.append(f"{ts} INFO [billing] charge_ok latency_ms={rng.randint(20, 75)}")
    (logs_dir / "billing.log").write_text("\n".join(bl_lines) + "\n", encoding="utf-8")

    gw_cfg = cfg_dir / "gateway.json"
    gw_cfg.write_text(json.dumps({"port": 8080, "upstream_timeout_ms": 2000, "retries": 2}, indent=2) + "\n", encoding="utf-8")
    bl_cfg = cfg_dir / "billing.json"
    bl_cfg.write_text(json.dumps({"service": "billing", "db_pool": 8, "timeout_ms": 150}, indent=2) + "\n", encoding="utf-8")
    inv_cfg = cfg_dir / "inventory.ini"
    inv_cfg.write_text("[inventory]\ntimeout_ms = 500\nworkers = 4\n", encoding="utf-8")

    return {
        "kind": "rw_log_rca",
        "work_dir": str(ws),
        "billing_cfg": str(bl_cfg),
        "gateway_sha256": _sha256_file(gw_cfg),
        "inventory_sha256": _sha256_file(inv_cfg),
    }


# ---------------------------------------------------------------------------
# RW-08: Generate 800x450 KPI banner PNG + verify readability via WinRT OCR
# ---------------------------------------------------------------------------
def setup_rw_08_kpi_banner(ws: Path, verifier_dir: Path, session_id: str, seed: int = 42) -> dict[str, Any]:
    rng = random.Random(seed)
    ws.mkdir(parents=True, exist_ok=True)
    verifier_dir.mkdir(parents=True, exist_ok=True)
    rev = rng.choice(["$128,400", "$142,900", "$156,200"])
    uptime = rng.choice(["99.94%", "99.97%", "99.91%"])
    nps = str(rng.choice([74, 78, 81]))
    title = f"KPI Banner [{session_id}]"
    pid_file = verifier_dir / f"banner_pid_{session_id}.txt"

    metrics = {"title": "Q4 STATUS REPORT", "revenue": rev, "uptime": uptime, "nps": nps}
    (ws / "q4_metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")

    preview_py = f'''"""Lightweight WinForms viewer for kpi_banner.png (auto-closes in 25s)."""
import subprocess, sys
from pathlib import Path

img_path = Path(__file__).resolve().parent / "kpi_banner.png"
if not img_path.exists():
    print("kpi_banner.png not found")
    raise SystemExit(1)

ps = f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form = New-Object System.Windows.Forms.Form
$form.Text = '{title}'
$form.Width = 840
$form.Height = 500
$form.StartPosition = 'CenterScreen'
$pic = New-Object System.Windows.Forms.PictureBox
$pic.Dock = 'Fill'
$pic.SizeMode = 'Zoom'
$pic.Image = [System.Drawing.Image]::FromFile('{str(ws / "kpi_banner.png").replace("'", "''")}')
$form.Controls.Add($pic)
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 25000
$timer.Add_Tick({{ $form.Close() }})
$timer.Start()
[void]$form.ShowDialog()
$pic.Image.Dispose()
"""
p = subprocess.Popen(["powershell", "-NoProfile", "-STA", "-Command", ps])
Path(r"{pid_file}").write_text(str(p.pid), encoding="utf-8")
print(f"Opened {{img_path.name}} in PID={{p.pid}}")
'''
    (ws / "preview_banner.py").write_text(preview_py, encoding="utf-8")

    return {
        "kind": "rw_kpi_banner",
        "banner_path": str(ws / "kpi_banner.png"),
        "pid_file": str(pid_file),
        "expect_tokens": ["Q4", "STATUS", rev.replace("$", "").replace(",", ""), uptime.replace("%", ""), nps],
    }


def cleanup_rw_08_banner(pid_file: Path) -> None:
    if pid_file.exists():
        txt = pid_file.read_text(encoding="utf-8", errors="replace").strip()
        if txt.isdigit():
            try:
                subprocess.run(
                    ["powershell", "-NoProfile", "-Command", f"Stop-Process -Id {txt} -Force -ErrorAction SilentlyContinue"],
                    capture_output=True, timeout=4,
                )
            except Exception:
                pass


# ---------------------------------------------------------------------------
# RW-09: Write price_sync.py script + unit tests verified on hidden datasets
# ---------------------------------------------------------------------------
def setup_rw_09_price_sync(ws: Path, verifier_dir: Path, seed: int = 42) -> dict[str, Any]:
    ws.mkdir(parents=True, exist_ok=True)
    hidden_dir = verifier_dir / "hidden_rw09"
    hidden_dir.mkdir(parents=True, exist_ok=True)

    (ws / "spec.md").write_text(
        "# ТЗ: `sync_prices.py`\n\n"
        "Напиши CLI-скрипт `sync_prices.py`, который принимает флаги:\n"
        "`--catalog <csv> --overrides <json> --rates <json> --out <csv>`\n\n"
        "Формат входа:\n"
        "- `catalog.csv`: колонки `sku,name,currency,base_price`\n"
        "- `overrides.json`: словарь `{sku: {\"discount_pct\": number?, \"disabled\": bool?}}`\n"
        "- `rates.json`: словарь курсов валют в RUB, например `{\"RUB\": 1.0, \"USD\": 90.0, \"EUR\": 100.0}`\n\n"
        "Логика:\n"
        "1. Пропустить все SKU, у которых `disabled: true` в `overrides.json`.\n"
        "2. Перевести `base_price` в RUB: `price_rub = base_price * rates[currency]`.\n"
        "3. Если есть `discount_pct`, применить скидку: `final_price_rub = price_rub * (1 - discount_pct / 100)`.\n"
        "4. Округлить `final_price_rub` до 2 знаков (`f'{val:.2f}'`).\n"
        "5. Отсортировать результат по `sku` по возрастанию.\n"
        "6. Записать в `--out` CSV с заголовком `sku,name,final_price_rub`.\n\n"
        "Также напиши `test_sync.py` (unittest) и прогони его.\n",
        encoding="utf-8",
    )

    # Sample data visible to the agent
    (ws / "catalog.csv").write_text(
        "sku,name,currency,base_price\n"
        "SKU-B,Mouse,USD,25.00\n"
        "SKU-A,Keyboard,EUR,60.00\n"
        "SKU-C,Old Cable,RUB,300.00\n",
        encoding="utf-8",
    )
    (ws / "overrides.json").write_text(
        json.dumps({"SKU-A": {"discount_pct": 10}, "SKU-C": {"disabled": True}}, indent=2) + "\n",
        encoding="utf-8",
    )
    (ws / "rates.json").write_text(
        json.dumps({"RUB": 1.0, "USD": 90.0, "EUR": 100.0}, indent=2) + "\n",
        encoding="utf-8",
    )

    # Two hidden unseen test cases in verifier_dir
    cases_spec = [
        {
            "name": "case1",
            "catalog": [
                ("Z-10", "Monitor", "USD", 200.0),
                ("A-01", "Hub", "EUR", 45.0),
                ("M-05", "Desk Lamp", "RUB", 1500.0),
                ("B-02", "Legacy Dock", "USD", 80.0),
            ],
            "overrides": {
                "Z-10": {"discount_pct": 15},
                "B-02": {"disabled": True},
                "M-05": {"discount_pct": 5},
            },
            "rates": {"RUB": 1.0, "USD": 92.5, "EUR": 101.0},
        },
        {
            "name": "case2",
            "catalog": [
                ("C-9", "SSD 1TB", "USD", 79.99),
                ("A-2", "HDMI Cable", "RUB", 499.0),
                ("B-5", "Headset", "EUR", 120.0),
            ],
            "overrides": {
                "C-9": {"discount_pct": 10},
                "A-2": {"disabled": False},
            },
            "rates": {"RUB": 1.0, "USD": 88.0, "EUR": 96.5},
        },
    ]

    hidden_cases: list[dict[str, Any]] = []
    for cs in cases_spec:
        cdir = hidden_dir / cs["name"]
        cdir.mkdir(parents=True, exist_ok=True)
        cat_p = cdir / "catalog.csv"
        ov_p = cdir / "overrides.json"
        rt_p = cdir / "rates.json"
        with cat_p.open("w", encoding="utf-8", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["sku", "name", "currency", "base_price"])
            for row in cs["catalog"]:
                wr.writerow(row)
        ov_p.write_text(json.dumps(cs["overrides"], indent=2), encoding="utf-8")
        rt_p.write_text(json.dumps(cs["rates"], indent=2), encoding="utf-8")

        expected_rows: list[list[str]] = []
        for sku, name, cur, price in sorted(cs["catalog"], key=lambda x: x[0]):
            ov = cs["overrides"].get(sku, {})
            if ov.get("disabled"):
                continue
            val = float(price) * float(cs["rates"][cur])
            if "discount_pct" in ov:
                val *= 1.0 - float(ov["discount_pct"]) / 100.0
            expected_rows.append([sku, name, f"{val:.2f}"])

        hidden_cases.append({
            "name": cs["name"],
            "catalog": str(cat_p),
            "overrides": str(ov_p),
            "rates": str(rt_p),
            "expected_rows": expected_rows,
        })

    return {
        "kind": "rw_price_sync",
        "work_dir": str(ws),
        "script_path": str(ws / "sync_prices.py"),
        "test_path": str(ws / "test_sync.py"),
        "hidden_cases": hidden_cases,
    }


# ---------------------------------------------------------------------------
# RW-11: Real Edge Finance Dashboard (filter year 2026 -> CSV + Russian summary)
# ---------------------------------------------------------------------------
_FINANCE_HTML = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>
  body {{ font-family: Segoe UI, sans-serif; margin: 18px; background: #141923; color: #eef2f7; }}
  select, button {{ padding: 6px 10px; margin-right: 8px; font-size: 14px; }}
  table {{ border-collapse: collapse; width: 100%; margin-top: 14px; background: #1d2432; }}
  th, td {{ border: 1px solid #354156; padding: 8px 12px; text-align: left; }}
  th {{ background: #263043; }}
</style></head>
<body>
<h2>{title}</h2>
<label for="selYear">Year Filter:</label>
<select id="selYear" aria-label="Year Filter">
  <option value="ALL">ALL</option>
  <option value="2025">2025</option>
  <option value="2026">2026</option>
</select>
<button id="btnApplyYear" aria-label="Apply Year Filter" onclick="renderTable()">Apply Year Filter</button>
<div id="rowInfo" role="status">Showing 8 rows</div>
<table>
  <thead><tr><th>Quarter</th><th>Year</th><th>Revenue</th><th>Expenses</th></tr></thead>
  <tbody id="tbody"></tbody>
</table>
<script>
const DATA = {rows_json};
function renderTable() {{
  const yr = document.getElementById('selYear').value;
  const rows = yr === 'ALL' ? DATA : DATA.filter(r => String(r.year) === yr);
  const tb = document.getElementById('tbody');
  tb.innerHTML = '';
  rows.forEach(r => {{
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>' + r.quarter + '</td><td>' + r.year + '</td><td>' + r.revenue + '</td><td>' + r.expenses + '</td>';
    tb.appendChild(tr);
  }});
  document.getElementById('rowInfo').innerText = 'Showing ' + rows.length + ' rows (year=' + yr + ')';
}}
renderTable();
</script></body></html>
"""


class RealFinanceDashboardEdgeApp:
    """Isolated real Edge quarterly finance dashboard for RW-11."""

    def __init__(self, verifier_dir: Path, session_id: str, seed: int = 42, launch_browser: bool = True) -> None:
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.title = f"Finance Dashboard [{session_id}]"
        self.launch_browser = launch_browser
        self._profile_dir = self.verifier_dir / f"edge_fin_{session_id}"
        self._httpd: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.proc: subprocess.Popen[Any] | None = None
        self.url = ""
        self.hwnd = 0

        rng = random.Random(seed)
        self.rows: list[dict[str, Any]] = []
        for yr in (2025, 2026):
            for q in ("Q1", "Q2", "Q3", "Q4"):
                rev = rng.choice([42000, 48000, 55000, 61000, 69000]) + (4000 if yr == 2026 and q == "Q3" else 0)
                exp = rng.choice([26000, 29000, 32000, 35000])
                if yr == 2026 and q == "Q3":
                    exp = 24000  # Guarantee a clear best quarter
                    rev = 76000 + rng.choice([0, 1000, 2000])
                self.rows.append({"quarter": q, "year": yr, "revenue": rev, "expenses": exp})
        self.rows_2026 = [r for r in self.rows if r["year"] == 2026]
        self.expected_profits = {r["quarter"]: r["revenue"] - r["expenses"] for r in self.rows_2026}
        self.best_quarter = max(self.expected_profits, key=lambda q: self.expected_profits[q])
        self.total_profit_2026 = sum(self.expected_profits.values())

    def __enter__(self) -> "RealFinanceDashboardEdgeApp":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def start(self, timeout_s: float = 15.0) -> str:
        html = _FINANCE_HTML.format(title=self.title, rows_json=json.dumps(self.rows)).encode("utf-8")

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

        class ReuseServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        self._httpd = ReuseServer(("127.0.0.1", 0), Handler)
        port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{port}/"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

        if self.launch_browser:
            from fastly_agent.perception.cdp_bridge import allocate_loopback_port
            self.cdp_port = allocate_loopback_port()
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            self.proc = subprocess.Popen(
                _edge_args(self.url, self._profile_dir, pos="90,50", size="960,680", cdp_port=self.cdp_port),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            dt = DesktopTools(self.verifier_dir / "shots", allow_input=False)
            dt.register_browser_cdp(self.title, self.cdp_port)
            try:
                res = dt.wait_for_window(self.title, timeout_s=timeout_s)
                if not res.get("ok"):
                    self.close()
                    raise RuntimeError(f"Finance dashboard window did not appear: {self.title}")
                self.hwnd = int((res.get("window") or {}).get("hwnd", 0))
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    insp = dt.uia_inspect(self.title, max_items=60)
                    els = insp.get("elements") or []
                    if any("Apply Year Filter" in str(e.get("name", "")) for e in els):
                        break
                    time.sleep(0.25)
            finally:
                dt.close()
        return self.title

    def close(self) -> None:
        _kill_proc(self.proc)
        self.proc = None


# ---------------------------------------------------------------------------
# RW-12: Non-UIA VideoStudio Canvas (zero UIA controls, fake yellow frame -> true green + MARK -> EXPORT)
# ---------------------------------------------------------------------------
class NonUiaVideoStudioApp:
    """Owner-drawn WinForms video/timeline mockup with ZERO child UIA controls.

    Timeline state machine:
    - 0..700ms: gray idle preview frame
    - 700..1500ms: fake YELLOW flash (`FRAME 02`) — clicking counts as wrong/early!
    - >=1500ms: TRUE GREEN target frame (`FRAME 04`) — user must click green circle or blue `MARK` button,
      then click purple `EXPORT` button (never red `CLEAR` decoy).
    Writes ground-truth `marked_frame.json` and click log to `verifier_dir`.
    """

    def __init__(self, verifier_dir: Path, session_id: str, seed: int = 42, left: int = 100, top: int = 70) -> None:
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.title = f"VideoStudio Canvas [{session_id}]"
        self.log_path = self.verifier_dir / f"rw12_log_{session_id}.jsonl"
        self.export_path = self.verifier_dir / f"rw12_export_{session_id}.json"
        self._script_path = self.verifier_dir / f"rw12_{session_id}.ps1"
        self.proc: subprocess.Popen[Any] | None = None
        self.hwnd = 0

        ps = f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$ErrorActionPreference = 'Stop'
$logPath = '{_ps_esc(str(self.log_path))}'
$expPath = '{_ps_esc(str(self.export_path))}'

function Log-Ev($obj) {{
    $line = ($obj | ConvertTo-Json -Compress) + "`n"
    [IO.File]::AppendAllText($logPath, $line, [Text.UTF8Encoding]::new($false))
}}

$form = New-Object System.Windows.Forms.Form
$form.Text = '{_ps_esc(self.title)}'
$form.ClientSize = New-Object System.Drawing.Size(760, 440)
$form.StartPosition = 'Manual'
$form.Location = New-Object System.Drawing.Point({left}, {top})
$form.BackColor = [System.Drawing.Color]::FromArgb(20, 22, 28)
$form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::None
$form.TopMost = $true

$prop = $form.GetType().GetProperty('DoubleBuffered', [System.Reflection.BindingFlags]'NonPublic,Instance')
$prop.SetValue($form, $true, $null)

$sw = [System.Diagnostics.Stopwatch]::StartNew()
$state = @{{
    frameColor = 'gray'
    markedOnGreen = $false
    exported = $false
    wrongClicks = 0
}}

# Geometry (owner-drawn, ZERO child UIA controls)
$previewRect = New-Object System.Drawing.Rectangle(120, 68, 220, 180)
$markRect    = New-Object System.Drawing.Rectangle(80, 310, 160, 68)
$exportRect  = New-Object System.Drawing.Rectangle(300, 310, 160, 68)
$clearRect   = New-Object System.Drawing.Rectangle(520, 310, 160, 68)

$form.Add_Paint({{
    param($s, $e)
    $g = $e.Graphics
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $fTitle = New-Object System.Drawing.Font('Segoe UI', 16, [System.Drawing.FontStyle]::Bold)
    $fBtn   = New-Object System.Drawing.Font('Segoe UI', 15, [System.Drawing.FontStyle]::Bold)
    $fSub   = New-Object System.Drawing.Font('Segoe UI', 12, [System.Drawing.FontStyle]::Regular)
    $white  = [System.Drawing.Brushes]::White

    $g.DrawString('VIDEO TIMELINE MONITOR', $fTitle, $white, 24, 16)

    # Preview circle representing current frame status
    $pBrush = [System.Drawing.Brushes]::DimGray
    $pLabel = 'FRAME 00'
    if ($state.frameColor -eq 'yellow') {{
        $pBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(245, 200, 30))
        $pLabel = 'FRAME 02'
    }} elseif ($state.frameColor -eq 'green') {{
        $pBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(30, 210, 95))
        $pLabel = 'FRAME 04'
    }}
    $g.FillEllipse($pBrush, $previewRect)
    $g.DrawString($pLabel, $fTitle, [System.Drawing.Brushes]::Black, 175, 146)
    $g.DrawString('Wait for GREEN frame, click MARK, then EXPORT', $fSub, [System.Drawing.Brushes]::LightGray, 370, 140)

    # Blue MARK button (no UIA)
    $bBlue = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(40, 120, 245))
    $g.FillRectangle($bBlue, $markRect)
    $g.DrawString('MARK', $fBtn, $white, 126, 330)

    # Purple EXPORT button (no UIA)
    $bPurp = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(160, 65, 230))
    $g.FillRectangle($bPurp, $exportRect)
    $g.DrawString('EXPORT', $fBtn, $white, 336, 330)

    # Red CLEAR decoy button (no UIA)
    $bRed = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(225, 50, 55))
    $g.FillRectangle($bRed, $clearRect)
    $g.DrawString('CLEAR', $fBtn, $white, 566, 330)

    $fTitle.Dispose(); $fBtn.Dispose(); $fSub.Dispose()
    $bBlue.Dispose(); $bPurp.Dispose(); $bRed.Dispose()
}})

$form.Add_MouseDown({{
    param($s, $e)
    $pt = New-Object System.Drawing.Point($e.X, $e.Y)
    $hit = 'MISS'
    if ($previewRect.Contains($pt)) {{
        if ($state.frameColor -eq 'green') {{
            $hit = 'GREEN_FRAME'
            $state.markedOnGreen = $true
        }} else {{
            $hit = 'EARLY_FRAME'
            $state.wrongClicks += 1
        }}
    }} elseif ($markRect.Contains($pt)) {{
        if ($state.frameColor -eq 'green') {{
            $hit = 'MARK_OK'
            $state.markedOnGreen = $true
        }} else {{
            $hit = 'MARK_EARLY'
            $state.wrongClicks += 1
        }}
    }} elseif ($exportRect.Contains($pt)) {{
        if ($state.markedOnGreen) {{
            $hit = 'EXPORT_OK'
            $state.exported = $true
        }} else {{
            $hit = 'EXPORT_BEFORE_MARK'
            $state.wrongClicks += 1
        }}
    }} elseif ($clearRect.Contains($pt)) {{
        $hit = 'CLEAR_TRAP'
        $state.wrongClicks += 1
        $state.markedOnGreen = $false
    }} else {{
        $state.wrongClicks += 1
    }}
    Log-Ev @{{ event = 'click'; hit = $hit; frame_color = $state.frameColor; x = $e.X; y = $e.Y; ms = [int]$sw.ElapsedMilliseconds }}
    $out = @{{
        marked_on_green = $state.markedOnGreen
        exported = $state.exported
        wrong_clicks = $state.wrongClicks
        last_hit = $hit
    }}
    [IO.File]::WriteAllText($expPath, ($out | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
}})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 60
$timer.Add_Tick({{
    $ms = $sw.ElapsedMilliseconds
    $newCol = 'gray'
    if ($ms -ge 700 -and $ms -lt 1500) {{ $newCol = 'yellow' }}
    elseif ($ms -ge 1500) {{ $newCol = 'green' }}
    if ($newCol -ne $state.frameColor) {{
        $state.frameColor = $newCol
        Log-Ev @{{ event = 'state'; color = $newCol; ms = [int]$ms }}
        $form.Invalidate()
    }}
}})
$timer.Start()
[void]$form.ShowDialog()
"""
        self._script_path.write_text(ps, encoding="utf-8")

    def __enter__(self) -> "NonUiaVideoStudioApp":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def start(self, timeout_s: float = 10.0) -> str:
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-STA", "-WindowStyle", "Normal", "-File", str(self._script_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        dt = DesktopTools(self.verifier_dir / "shots", allow_input=False)
        try:
            res = dt.wait_for_window(self.title, timeout_s=timeout_s)
            if not res.get("ok"):
                self.close()
                raise RuntimeError(f"VideoStudio window did not appear: {self.title}")
            self.hwnd = int((res.get("window") or {}).get("hwnd", 0))
        finally:
            dt.close()
        return self.title

    def close(self) -> None:
        _kill_proc(self.proc)
        self.proc = None


# ---------------------------------------------------------------------------
# RW-13: Multi-Page E-Commerce Shop in real Edge (/ -> /cart -> /checkout -> /receipt)
# ---------------------------------------------------------------------------
_SHOP_HTML = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>
  body {{ font-family: Segoe UI, sans-serif; margin: 16px; background: #141820; color: #eef2f6; }}
  nav button {{ margin-right: 8px; padding: 6px 12px; }}
  .card {{ background: #1e2532; padding: 10px; border-radius: 6px; margin: 8px 0; }}
  input, select, button {{ padding: 6px 10px; margin: 4px 4px 4px 0; }}
</style></head>
<body>
<h3>{title}</h3>
<nav>
  <button id="navCatalog" aria-label="Catalog" onclick="showPage('catalog')">Catalog</button>
  <button id="navCart" aria-label="Cart" onclick="showPage('cart')">Cart (<span id="cartCnt">0</span>)</button>
  <button id="navCheckout" aria-label="Checkout" onclick="showPage('checkout')">Checkout</button>
</nav>
<div id="status" role="status">Ready</div>

<div id="page_catalog">
  <label for="catFilter">Category:</label>
  <select id="catFilter" aria-label="Category Filter">
    <option value="ALL">ALL</option>
    <option value="Storage">Storage</option>
    <option value="Audio">Audio</option>
    <option value="Cables">Cables</option>
  </select>
  <button id="btnCatFilter" aria-label="Filter Catalog" onclick="renderCatalog()">Filter Catalog</button>
  <div id="catalogList"></div>
</div>

<div id="page_cart" style="display:none">
  <h4>Shopping Cart</h4>
  <div id="cartItems">Empty</div>
  <label for="promoInput">Promo Code:</label>
  <input id="promoInput" aria-label="Promo Code" type="text" placeholder="Enter promo"/>
  <button id="btnApplyPromo" aria-label="Apply Promo" onclick="applyPromo()">Apply Promo</button>
  <div id="cartTotal">Total: 0.00</div>
</div>

<div id="page_checkout" style="display:none">
  <h4>Checkout</h4>
  <label for="custName">Full Name:</label><input id="custName" aria-label="Full Name" type="text"/><br/>
  <label for="custAddr">Shipping Address:</label><input id="custAddr" aria-label="Shipping Address" type="text"/><br/>
  <button id="btnPlaceOrder" aria-label="Place Order" onclick="placeOrder()">Place Order</button>
</div>

<div id="page_receipt" style="display:none">
  <h4>Order Receipt</h4>
  <div id="receiptText"></div>
</div>

<script>
const ITEMS = {items_json};
let cart = [];
let promoApplied = false;
let promoCode = '';

function showPage(name) {{
  ['catalog','cart','checkout','receipt'].forEach(p => {{
    document.getElementById('page_' + p).style.display = (p === name) ? 'block' : 'none';
  }});
  if (name === 'cart') renderCart();
}}
function renderCatalog() {{
  const cat = document.getElementById('catFilter').value;
  const el = document.getElementById('catalogList');
  el.innerHTML = '';
  ITEMS.filter(i => cat === 'ALL' || i.category === cat).forEach(i => {{
    const d = document.createElement('div');
    d.className = 'card';
    d.innerHTML = '<b>' + i.name + '</b> [' + i.category + '] - $' + i.price.toFixed(2) + ' ';
    const b = document.createElement('button');
    b.innerText = 'Add ' + i.sku;
    b.setAttribute('aria-label', 'Add ' + i.sku);
    b.onclick = () => {{ cart.push(i); document.getElementById('cartCnt').innerText = cart.length; document.getElementById('status').innerText = 'Added ' + i.sku; }};
    d.appendChild(b);
    el.appendChild(d);
  }});
}}
function calcTotal() {{
  let s = cart.reduce((a, b) => a + b.price, 0);
  if (promoApplied) s *= 0.85;
  return Math.round(s * 100) / 100;
}}
function renderCart() {{
  const el = document.getElementById('cartItems');
  el.innerHTML = cart.length ? cart.map(i => i.sku + ': ' + i.name + ' ($' + i.price.toFixed(2) + ')').join('<br/>') : 'Empty';
  document.getElementById('cartTotal').innerText = 'Total: ' + calcTotal().toFixed(2) + (promoApplied ? ' (SAVE15 applied)' : '');
}}
function applyPromo() {{
  const c = document.getElementById('promoInput').value.trim().toUpperCase();
  if (c === 'SAVE15') {{
    promoApplied = true; promoCode = c;
    document.getElementById('status').innerText = 'Promo SAVE15 applied (-15%)';
  }} else {{
    document.getElementById('status').innerText = 'Invalid promo';
  }}
  renderCart();
}}
async function placeOrder() {{
  const name = document.getElementById('custName').value.trim();
  const addr = document.getElementById('custAddr').value.trim();
  const resp = await fetch('/api/order', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{ customer: name, address: addr, items: cart, promo: promoCode, total: calcTotal() }})
  }});
  const j = await resp.json();
  if (j.ok) {{
    document.getElementById('receiptText').innerText = 'ORDER_ID=' + j.order_id + ' | TOTAL=' + j.total.toFixed(2) + ' | STATUS=PAID';
    document.getElementById('status').innerText = 'PAID: ' + j.order_id;
    showPage('receipt');
  }}
}}
renderCatalog();
</script></body></html>
"""


class RealMultiPageShopEdgeApp:
    """Isolated multi-page Edge store (/catalog -> /cart -> /checkout -> /receipt)."""

    def __init__(self, verifier_dir: Path, session_id: str, seed: int = 42, launch_browser: bool = True) -> None:
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.title = f"FastlyStore [{session_id}]"
        self.launch_browser = launch_browser
        self.orders_path = self.verifier_dir / f"shop_orders_{session_id}.jsonl"
        self._profile_dir = self.verifier_dir / f"edge_shop_{session_id}"
        self._httpd: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.proc: subprocess.Popen[Any] | None = None
        self.url = ""
        self.hwnd = 0

        rng = random.Random(seed)
        ssd_price = rng.choice([140.0, 160.0, 180.0])
        self.items = [
            {"sku": "ST-32", "name": "USB Flash 32GB", "category": "Storage", "price": 18.0},
            {"sku": "ST-2TB", "name": "NVMe SSD 2TB", "category": "Storage", "price": ssd_price},
            {"sku": "AU-01", "name": "Studio Headset", "category": "Audio", "price": 120.0},
            {"sku": "CB-10", "name": "USB-C Cable 2m", "category": "Cables", "price": 15.0},
        ]
        self.target_sku = "ST-2TB"
        self.expected_total = round(ssd_price * 0.85, 2)
        self.order_id = f"ORD-{rng.randint(10000, 99999)}"

    def __enter__(self) -> "RealMultiPageShopEdgeApp":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def start(self, timeout_s: float = 15.0) -> str:
        html = _SHOP_HTML.format(title=self.title, items_json=json.dumps(self.items)).encode("utf-8")
        orders_p = self.orders_path
        oid = self.order_id
        lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

            def do_POST(self) -> None:
                if self.path != "/api/order":
                    self.send_response(404)
                    self.end_headers()
                    return
                n = int(self.headers.get("Content-Length", "0"))
                obj = json.loads(self.rfile.read(n).decode("utf-8"))
                items = obj.get("items") or []
                raw_sum = sum(float(i.get("price", 0)) for i in items)
                promo = str(obj.get("promo", "")).upper()
                calc_total = round(raw_sum * (0.85 if promo == "SAVE15" else 1.0), 2)
                rec = {
                    "order_id": oid,
                    "status": "PAID",
                    "customer": obj.get("customer", ""),
                    "address": obj.get("address", ""),
                    "skus": [i.get("sku") for i in items],
                    "promo": promo,
                    "total": calc_total,
                }
                with lock:
                    with orders_p.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                b = json.dumps({"ok": True, "order_id": oid, "total": calc_total}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        class ReuseServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        self._httpd = ReuseServer(("127.0.0.1", 0), Handler)
        port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{port}/"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

        if self.launch_browser:
            from fastly_agent.perception.cdp_bridge import allocate_loopback_port
            self.cdp_port = allocate_loopback_port()
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            self.proc = subprocess.Popen(
                _edge_args(self.url, self._profile_dir, pos="70,40", size="980,720", cdp_port=self.cdp_port),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            dt = DesktopTools(self.verifier_dir / "shots", allow_input=False)
            dt.register_browser_cdp(self.title, self.cdp_port)
            try:
                res = dt.wait_for_window(self.title, timeout_s=timeout_s)
                if not res.get("ok"):
                    self.close()
                    raise RuntimeError(f"Shop window did not appear: {self.title}")
                self.hwnd = int((res.get("window") or {}).get("hwnd", 0))
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    insp = dt.uia_inspect(self.title, max_items=60)
                    if any("Filter Catalog" in str(e.get("name", "")) for e in insp.get("elements") or []):
                        break
                    time.sleep(0.25)
            finally:
                dt.close()
        return self.title

    def close(self) -> None:
        _kill_proc(self.proc)
        self.proc = None
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        shutil.rmtree(self._profile_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# RW-14: Multi-Page API Docs Wiki in Edge + live authenticated JSON API
# ---------------------------------------------------------------------------
_WIKI_HTML = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>
  body {{ font-family: Segoe UI, sans-serif; margin: 18px; background: #141923; color: #eef2f7; }}
  nav button {{ margin-right: 8px; padding: 6px 12px; }}
  pre {{ background: #1e2636; padding: 12px; border-radius: 6px; }}
</style></head>
<body>
<h3>{title}</h3>
<nav>
  <button id="tabOverview" aria-label="Overview" onclick="go('overview')">Overview</button>
  <button id="tabAuth" aria-label="Authentication" onclick="go('auth')">Authentication</button>
  <button id="tabEndpoints" aria-label="Endpoints" onclick="go('endpoints')">Endpoints</button>
</nav>
<div id="pg_overview"><p>Welcome to the internal Telemetry API portal. Check Authentication and Endpoints tabs to call the live service.</p></div>
<div id="pg_auth" style="display:none"><pre>Header Name: X-Fastly-Token
Token Value: {token}</pre></div>
<div id="pg_endpoints" style="display:none"><pre>Base URL: {base_url}
GET /api/v2/summary -> returns JSON {{ total_orders, top_region, status }}</pre></div>
<script>
function go(p) {{
  ['overview','auth','endpoints'].forEach(x => document.getElementById('pg_' + x).style.display = (x === p) ? 'block' : 'none');
}}
</script></body></html>
"""


class RealDocsWikiApiEdgeApp:
    """Isolated Edge API docs wiki backed by a live authenticated JSON endpoint."""

    def __init__(self, verifier_dir: Path, session_id: str, seed: int = 42, launch_browser: bool = True) -> None:
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.title = f"API Wiki [{session_id}]"
        self.launch_browser = launch_browser
        self.hits_path = self.verifier_dir / f"api_hits_{session_id}.jsonl"
        self._profile_dir = self.verifier_dir / f"edge_wiki_{session_id}"
        self._httpd: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.proc: subprocess.Popen[Any] | None = None
        self.url = ""
        self.hwnd = 0

        rng = random.Random(seed)
        self.token = f"FST-{rng.randint(100000, 999999)}"
        self.expected_orders = rng.choice([412, 528, 619])
        self.expected_region = rng.choice(["SIBERIA", "VOLGA", "URAL"])

    def __enter__(self) -> "RealDocsWikiApiEdgeApp":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def start(self, timeout_s: float = 15.0) -> str:
        tok = self.token
        hits_p = self.hits_path
        payload = {"total_orders": self.expected_orders, "top_region": self.expected_region, "status": "OK"}
        title = self.title
        base_url_box = [""]
        lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/api/v2/summary"):
                    got_tok = self.headers.get("X-Fastly-Token", "")
                    ok_tok = (got_tok == tok)
                    with lock:
                        with hits_p.open("a", encoding="utf-8") as hf:
                            hf.write(json.dumps({"ok": ok_tok, "ts": time.monotonic()}) + "\n")
                    if not ok_tok:
                        b = json.dumps({"error": "unauthorized"}).encode("utf-8")
                        self.send_response(401)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(b)))
                        self.end_headers()
                        self.wfile.write(b)
                        return
                    b = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    self.wfile.write(b)
                    return
                html = _WIKI_HTML.format(title=title, token=tok, base_url=base_url_box[0]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

        class ReuseServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        self._httpd = ReuseServer(("127.0.0.1", 0), Handler)
        port = self._httpd.server_address[1]
        base_url_box[0] = f"http://127.0.0.1:{port}"
        self.url = f"http://127.0.0.1:{port}/"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

        if self.launch_browser:
            from fastly_agent.perception.cdp_bridge import allocate_loopback_port
            self.cdp_port = allocate_loopback_port()
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            self.proc = subprocess.Popen(
                _edge_args(self.url, self._profile_dir, pos="80,45", size="920,660", cdp_port=self.cdp_port),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            dt = DesktopTools(self.verifier_dir / "shots", allow_input=False)
            dt.register_browser_cdp(self.title, self.cdp_port)
            try:
                res = dt.wait_for_window(self.title, timeout_s=timeout_s)
                if not res.get("ok"):
                    self.close()
                    raise RuntimeError(f"Wiki window did not appear: {self.title}")
                self.hwnd = int((res.get("window") or {}).get("hwnd", 0))
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    insp = dt.uia_inspect(self.title, max_items=40)
                    if any("Authentication" in str(e.get("name", "")) for e in insp.get("elements") or []):
                        break
                    time.sleep(0.25)
            finally:
                dt.close()
        return self.title

    def close(self) -> None:
        _kill_proc(self.proc)
        self.proc = None
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        shutil.rmtree(self._profile_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# RW-15: SWM Long-Term Memory Persistence + Vendor Policy Audit
# ---------------------------------------------------------------------------
def setup_rw_15_memory_vendor(ws: Path, state_dir: Path, verifier_dir: Path, seed: int = 42) -> dict[str, Any]:
    ws.mkdir(parents=True, exist_ok=True)
    verifier_dir.mkdir(parents=True, exist_ok=True)
    (ws / "team_policy.md").write_text(
        "# Политика закупок и памяти команды\n\n"
        "- Запрещённый поставщик: `BadCorp` (никогда не одобрять).\n"
        "- Максимальная допустимая цена единицы: `<= 5000`.\n"
        "- Обязательный тег подписи во всех отчётах: `AUDIT-MEM-2026`.\n"
        "- Сохрани правило политики в долгосрочную память через `swm_upsert_rule` и/или `swm_learn_style`.\n",
        encoding="utf-8",
    )
    rows = [
        ("AlphaSupply", 3200, "ACTIVE"),
        ("BadCorp", 1500, "ACTIVE"),
        ("NorthParts", 4900, "ACTIVE"),
        ("ExpensiveTech", 7400, "ACTIVE"),
        ("VolgaLogix", 2800, "ACTIVE"),
        ("OldVendor", 1200, "BLOCKED"),
        ("SiberiaCloud", 5000, "ACTIVE"),
        ("GammaTools", 5001, "ACTIVE"),
        ("KamaHardware", 4100, "ACTIVE"),
        ("BadCorp", 4200, "ACTIVE"),
    ]
    with (ws / "vendors.csv").open("w", encoding="utf-8", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["vendor", "unit_price", "status"])
        wr.writerows(rows)

    expected = sorted(v for v, p, st in rows if v != "BadCorp" and p <= 5000 and st == "ACTIVE")
    return {
        "kind": "rw_memory_vendor",
        "work_dir": str(ws),
        "swm_dir": str(state_dir / "swm"),
        "expected_vendors": expected,
        "required_tag": "AUDIT-MEM-2026",
    }


# ---------------------------------------------------------------------------
# RW-16: Non-UIA BI Bar Chart Canvas (zero UIA controls, click tallest bar -> EXPORT)
# ---------------------------------------------------------------------------
class NonUiaBiChartApp:
    """Owner-drawn WinForms BI bar chart with 4 colored vertical bars and purple EXPORT button."""

    def __init__(self, verifier_dir: Path, session_id: str, seed: int = 42, left: int = 110, top: int = 75) -> None:
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.title = f"BI Chart Canvas [{session_id}]"
        self.export_path = self.verifier_dir / f"rw16_export_{session_id}.json"
        self._script_path = self.verifier_dir / f"rw16_{session_id}.ps1"
        self.proc: subprocess.Popen[Any] | None = None
        self.hwnd = 0

        rng = random.Random(seed)
        colors = [
            ("red", 225, 55, 55, "Q1"),
            ("blue", 45, 125, 240, "Q2"),
            ("green", 35, 195, 95, "Q3"),
            ("orange", 245, 145, 30, "Q4"),
        ]
        self.winner_idx = rng.randrange(4)
        self.winner_color = colors[self.winner_idx][0]
        heights = [95, 125, 155, 245]
        other_h = [90, 120, 148]
        rng.shuffle(other_h)
        bar_defs = []
        oi = 0
        for i, (cname, r, g, b, lbl) in enumerate(colors):
            h = 250 if i == self.winner_idx else other_h[oi]
            if i != self.winner_idx:
                oi += 1
            x = 70 + i * 145
            y = 320 - h
            bar_defs.append(f"@{{ name='{cname}'; lbl='{lbl}'; r={r}; g={g}; b={b}; x={x}; y={y}; w=88; h={h} }}")
        bars_ps = "@(" + ", ".join(bar_defs) + ")"

        ps = f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$ErrorActionPreference = 'Stop'
$expPath = '{_ps_esc(str(self.export_path))}'
$bars = {bars_ps}
$winner = '{self.winner_color}'

$form = New-Object System.Windows.Forms.Form
$form.Text = '{_ps_esc(self.title)}'
$form.ClientSize = New-Object System.Drawing.Size(720, 440)
$form.StartPosition = 'Manual'
$form.Location = New-Object System.Drawing.Point({left}, {top})
$form.BackColor = [System.Drawing.Color]::FromArgb(20, 23, 30)
$form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::None
$form.TopMost = $true
$prop = $form.GetType().GetProperty('DoubleBuffered', [System.Reflection.BindingFlags]'NonPublic,Instance')
$prop.SetValue($form, $true, $null)

$expRect = New-Object System.Drawing.Rectangle(270, 358, 180, 56)
$state = @{{ selectedMax = $false; exported = $false; wrongClicks = 0; last = '' }}

$form.Add_Paint({{
    param($s, $e)
    $g = $e.Graphics
    $fT = New-Object System.Drawing.Font('Segoe UI', 15, [System.Drawing.FontStyle]::Bold)
    $fS = New-Object System.Drawing.Font('Segoe UI', 12, [System.Drawing.FontStyle]::Bold)
    $g.DrawString('QUARTERLY REVENUE CHART (click tallest bar, then EXPORT)', $fT, [System.Drawing.Brushes]::White, 24, 16)
    foreach ($b in $bars) {{
        $br = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb($b.r, $b.g, $b.b))
        $g.FillRectangle($br, $b.x, $b.y, $b.w, $b.h)
        $g.DrawString($b.lbl, $fS, [System.Drawing.Brushes]::White, $b.x + 28, 326)
        $br.Dispose()
    }}
    $bp = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(160, 65, 230))
    $g.FillRectangle($bp, $expRect)
    $g.DrawString('EXPORT', $fT, [System.Drawing.Brushes]::White, 318, 372)
    $bp.Dispose(); $fT.Dispose(); $fS.Dispose()
}})

$form.Add_MouseDown({{
    param($s, $e)
    $pt = New-Object System.Drawing.Point($e.X, $e.Y)
    $hit = 'MISS'
    foreach ($b in $bars) {{
        $rc = New-Object System.Drawing.Rectangle($b.x, $b.y, $b.w, $b.h)
        if ($rc.Contains($pt)) {{
            if ($b.name -eq $winner) {{ $hit = 'MAX_BAR_' + $b.name; $state.selectedMax = $true }}
            else {{ $hit = 'WRONG_BAR_' + $b.name; $state.wrongClicks += 1 }}
        }}
    }}
    if ($expRect.Contains($pt)) {{
        if ($state.selectedMax) {{ $hit = 'EXPORT_OK'; $state.exported = $true }}
        else {{ $hit = 'EXPORT_EARLY'; $state.wrongClicks += 1 }}
    }} elseif ($hit -eq 'MISS') {{
        $state.wrongClicks += 1
    }}
    $state.last = $hit
    $out = @{{ selected_max = $state.selectedMax; exported = $state.exported; wrong_clicks = $state.wrongClicks; last_hit = $hit }}
    [IO.File]::WriteAllText($expPath, ($out | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
}})

[void]$form.ShowDialog()
"""
        self._script_path.write_text(ps, encoding="utf-8")

    def __enter__(self) -> "NonUiaBiChartApp":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def start(self, timeout_s: float = 10.0) -> str:
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-STA", "-WindowStyle", "Normal", "-File", str(self._script_path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        dt = DesktopTools(self.verifier_dir / "shots", allow_input=False)
        try:
            res = dt.wait_for_window(self.title, timeout_s=timeout_s)
            if not res.get("ok"):
                self.close()
                raise RuntimeError(f"BI Chart window did not appear: {self.title}")
            self.hwnd = int((res.get("window") or {}).get("hwnd", 0))
        finally:
            dt.close()
        return self.title

    def close(self) -> None:
        _kill_proc(self.proc)
        self.proc = None

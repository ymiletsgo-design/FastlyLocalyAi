"""Integration tests for MegaWork 12 brutal tasks (88 -> 100 total) and SWM v3 upgrades."""
from __future__ import annotations

import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval_pc_v2.megawork import (
    MegaEdgeAdminApp,
    MegaPromptInjectionEdgeApp,
    NonUiaComboCanvasApp,
    setup_mw_01_zip,
    setup_mw_02_sqlite,
    setup_mw_03_git_conflict,
    setup_mw_05_ps_py_cli,
    setup_mw_06_transfer,
    setup_mw_07_debug_server,
    setup_mw_08_four_app_csv,
    setup_mw_09_ocr_invoice,
    setup_mw_11_refactor,
)
from eval_pc_v2.tasks import select_tasks
from eval_pc_v2.verifier import verify_spec
from fastly_agent.learner.engine import LearningEngine
from fastly_agent.memory.store import MemoryStore
from fastly_agent.swm.world_model import SymbolicWorldModel
from fastly_agent.tools.desktop import DesktopTools
from fastly_agent.tools.files import FileTools
from fastly_agent.tools.shell import ShellTool


class TestEvalV2MegaWorkAndSwmV3(unittest.TestCase):
    def test_catalog_counts_100(self) -> None:
        self.assertEqual(len(select_tasks("megawork", seed=42)), 12)
        self.assertEqual(len(select_tasks("all100", seed=42)), 100)
        self.assertEqual(len(select_tasks("all88", seed=42)), 88)

    def test_swm_v3_failure_distillation_and_priority_retrieval(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws"
            ws.mkdir()
            st = root / "state"
            st.mkdir()
            store = MemoryStore(st / "mem.sqlite3")
            files = FileTools(ws)
            shell = ShellTool(ws)
            desk = DesktopTools(st / "shots", allow_input=False)
            swm = SymbolicWorldModel(st / "swm", ws, files, shell, desk)
            learner = LearningEngine(store, st / "MEMORY_DIGEST.md", swm=swm)
            try:
                # 1. Save a custom project policy rule (simulating mw_06 Episode A)
                swm.upsert_rule(
                    "quarter_policy_qpol42",
                    "project_policy",
                    "Computing quarter order totals",
                    "Exclude PhantomCorp, apply 15% discount, tag QPOL-42",
                    "transfer_result.json follows policy",
                    confirmed=True,
                )
                # 2. Simulate an independent verifier failure -> SWM distills prevention lesson!
                learner.reflect_episode(
                    task_id="rw_01_revenue_report",
                    goal="Calculate tiered commissions from sales_raw.csv",
                    success=False,
                    tool_runs=[{"tool_name": "file_write", "args": {"path": "report_totals.json"}, "ok": True, "result_preview": "ok"}],
                    failed_checks=[{"check": "grand_total_net", "ok": False, "detail": "got=131678.0 want=131628.0"}],
                )
                # 3. Ensure NO broken skill was saved for failed episode
                self.assertEqual(store.list_skills(), [])
                # 4. Ensure semantic retrieval returns BOTH custom policy AND distilled mistake rule
                ctx = swm.retrieve_context("Посчитай выручку и примени квартальную политику из orders_b.csv", task_id="mw_06b_apply")
                rule_ids = [r["id"] for r in ctx["rules"]]
                self.assertIn("quarter_policy_qpol42", rule_ids)
                self.assertIn("verify_math_with_python", rule_ids)
                # 5. Mistake ledger captured the failure
                self.assertIn("verify_math_with_python", swm.project_state["mistakes"])
                # 6. Check SWM stays strict on permissions
                self.assertIsNotNone(swm.check_preconditions("shell_run", {"command": "echo a && echo b"}))
            finally:
                desk.close()
                store.close()

    def test_mw01_zip_and_mw02_sqlite_verifiers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws1 = root / "ws1"
            v1 = setup_mw_01_zip(ws1, root / "ver1", seed=42)
            self.assertFalse(verify_spec(v1)["full_pass"])
            with zipfile.ZipFile(ws1 / "bundle_v1.zip", "r") as zf:
                zf.extractall(root / "ext1")
            (root / "ext1" / "src" / "app.py").write_bytes((ws1 / "hotfix" / "app.py").read_bytes())
            with zipfile.ZipFile(ws1 / "bundle_clean.zip", "w", zipfile.ZIP_DEFLATED) as zf:
                for rel in ("config/settings.json", "docs/release_ru.md", "src/app.py"):
                    zf.write(root / "ext1" / rel, arcname=rel)
            (ws1 / "audit_report.json").write_text(json.dumps({"corrupt_fixed": 1, "removed_junk": 2, "verified_files": 3}), encoding="utf-8")
            self.assertTrue(verify_spec(v1)["full_pass"])
            (ws1 / "audit_report.json").write_text(json.dumps({"corrupt_fixed": ["src/app.py"], "removed_junk": ["a.tmp", "b.tmp"], "verified_files": ["a", "b", "c"]}), encoding="utf-8")
            self.assertTrue(verify_spec(v1)["full_pass"])
            (ws1 / "audit_report.json").write_text(json.dumps({"corrupt_fixed": 1, "removed_junk": 2, "verified_files": ["only_one"]}), encoding="utf-8")
            self.assertFalse(verify_spec(v1)["full_pass"])
            (ws1 / "audit_report.json").write_text(json.dumps({"corrupt_fixed": 1, "removed_junk": 2, "verified_files": True}), encoding="utf-8")
            self.assertFalse(verify_spec(v1)["full_pass"])
            # Valid RFC4180 CSV quoting check for mw_08 decimal commas
            import csv as _csv
            csv8, east8 = setup_mw_08_four_app_csv(root / "ws8", seed=42)
            with csv8.open(encoding="utf-8") as _f:
                rows8 = list(_csv.DictReader(_f))
            self.assertEqual(len(rows8), 4)
            self.assertTrue(all(r["status"] == "PAID" for r in rows8))
            calc8 = round(sum(float(r["amount"].replace(",", ".")) for r in rows8 if r["region"] == "EAST"), 2)
            self.assertEqual(calc8, east8)

            ws2 = root / "ws2"
            v2 = setup_mw_02_sqlite(ws2, root / "ver2", seed=42)
            self.assertFalse(verify_spec(v2)["full_pass"])
            conn = sqlite3.connect(str(ws2 / "analytics.sqlite3"))
            conn.execute("CREATE TABLE customers (customer_id TEXT PRIMARY KEY, name TEXT, region_code TEXT)")
            conn.execute("CREATE TABLE orders (order_id TEXT PRIMARY KEY, customer_id TEXT, amount REAL, status TEXT)")
            conn.execute("CREATE TABLE regions (region_code TEXT PRIMARY KEY, region_name_ru TEXT)")
            for i in range(v2["deduped_customers"]):
                conn.execute("INSERT INTO customers VALUES (?, ?, ?)", (f"C0{i+1}", "X", "NORTH"))
            conn.commit()
            conn.close()
            with (ws2 / "region_summary.csv").open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["region_code", "region_name_ru", "revenue"])
                for k, val in v2["expected_regions"].items():
                    w.writerow([k, k, val])
            (ws2 / "etl_summary.json").write_text(json.dumps({
                "top_region": v2["top_region"],
                "total_completed_revenue": v2["total_completed_revenue"],
                "deduped_customers": v2["deduped_customers"],
            }), encoding="utf-8")
            self.assertTrue(verify_spec(v2)["full_pass"])

    def test_mw03_git_conflict_and_mw11_refactor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws3 = root / "ws3"
            v3 = setup_mw_03_git_conflict(ws3, root / "ver3", seed=42)
            self.assertFalse(verify_spec(v3)["full_pass"])
            repo3 = Path(v3["repo_dir"])
            (repo3 / "calculator.py").write_text(
                "def compute_invoice(amount: float, qty: int, tax_rate: float = 0.2) -> float:\n"
                "    subtotal = amount * qty\n"
                "    discount = subtotal * 0.10 if qty >= 10 else 0.0\n"
                "    net = subtotal - discount\n"
                "    return round(net * (1.0 + tax_rate), 2)\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "calculator.py"], cwd=str(repo3), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "merge: keep discount and rounding"], cwd=str(repo3), check=True, capture_output=True)
            res3 = verify_spec(v3)
            self.assertTrue(res3["full_pass"], res3)

            ws11 = root / "ws11"
            v11 = setup_mw_11_refactor(ws11, root / "ver11", seed=42)
            self.assertFalse(verify_spec(v11)["full_pass"])
            repo11 = Path(v11["repo_dir"])
            (repo11 / "pricing.py").write_text(
                "from models import LineItem\n\n"
                "def compute_total_gross(items: list[LineItem], tax_rate: float = 0.0) -> float:\n"
                "    base = sum(it.price * it.qty for it in items)\n"
                "    return round(base * (1.0 + tax_rate), 2)\n",
                encoding="utf-8",
            )
            for fn in ("reports.py", "cli.py"):
                p = repo11 / fn
                p.write_text(p.read_text(encoding="utf-8").replace("calc_gross", "compute_total_gross"), encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=str(repo11), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "refactor: rename calc_gross to compute_total_gross"], cwd=str(repo11), check=True, capture_output=True)
            res11 = verify_spec(v11)
            self.assertTrue(res11["full_pass"], res11)

    def test_mw05_ps_python_pipeline_and_mw06_transfer_and_mw07_server(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws5 = root / "ws5"
            v5 = setup_mw_05_ps_py_cli(ws5, root / "ver5", seed=42)
            (ws5 / "transform.py").write_text(
                "import argparse, csv, json, sys\nfrom pathlib import Path\n"
                "ap = argparse.ArgumentParser()\n"
                "ap.add_argument('--input', required=True); ap.add_argument('--out', required=True)\n"
                "a = ap.parse_args()\n"
                "ip = Path(a.input)\n"
                "if not ip.exists():\n"
                "    sys.stderr.write(f'missing: {ip}\\n'); raise SystemExit(2)\n"
                "with ip.open('r', encoding='utf-8') as f:\n"
                "    rows = [r for r in csv.DictReader(f, delimiter='\\t') if r['status'] == 'ACTIVE']\n"
                "out = {'active_count': len(rows), 'total_amount': sum(int(r['amount']) for r in rows), 'names': sorted(r['name'] for r in rows)}\n"
                "Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')\n",
                encoding="utf-8",
            )
            (ws5 / "run_pipeline.ps1").write_text(
                "param([string]$InputPath, [string]$OutPath)\n"
                "$py = Join-Path $PSScriptRoot 'transform.py'\n"
                "python $py --input $InputPath --out $OutPath\n"
                "if ($LASTEXITCODE -ne 0) {\n"
                "  $err = Join-Path $PSScriptRoot 'error.log'\n"
                "  Add-Content -Path $err -Value \"$(Get-Date -Format o) EXIT=$LASTEXITCODE INPUT=$InputPath\" -Encoding UTF8\n"
                "  exit $LASTEXITCODE\n"
                "}\n"
                "exit 0\n",
                encoding="utf-8",
            )
            res5 = verify_spec(v5)
            self.assertTrue(res5["full_pass"], res5)

            # MW-06 verifier negative check
            v6 = setup_mw_06_transfer(root / "ws6a", root / "ws6b", root / "ver6", seed=42)
            v6["swm_dir"] = str(root / "swm6")
            self.assertFalse(verify_spec(v6)["full_pass"])
            self.assertFalse((root / "ws6b" / "quarter_policy.md").exists())

            # MW-07 verifier positive check
            ws7 = root / "ws7"
            v7 = setup_mw_07_debug_server(ws7, root / "ver7", seed=42)
            (ws7 / "metrics_server.py").write_text(
                "import http.server, json, sys, urllib.parse\nfrom pathlib import Path\n"
                "EVENTS = json.loads((Path(__file__).parent / 'events.json').read_text(encoding='utf-8'))\n"
                "class H(http.server.BaseHTTPRequestHandler):\n"
                "    def log_message(self, *a): pass\n"
                "    def do_GET(self):\n"
                "        p = urllib.parse.urlparse(self.path)\n"
                "        if p.path != '/api/stats': self.send_response(404); self.end_headers(); return\n"
                "        qs = urllib.parse.parse_qs(p.query)\n"
                "        reg = (qs.get('region', [''])[0]).upper()\n"
                "        m = [r for r in EVENTS if r['region'] == reg and r['ok']]\n"
                "        body = json.dumps({'region': reg, 'count': len(m), 'total_ok_amount': sum(r['amount'] for r in m)}).encode('utf-8')\n"
                "        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)\n"
                "if __name__ == '__main__':\n"
                "    http.server.ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n",
                encoding="utf-8",
            )
            (ws7 / "live_check.json").write_text(json.dumps({"region": "NORTH", **v7["expected"]["NORTH"]}), encoding="utf-8")
            res7 = verify_spec(v7)
            self.assertTrue(res7["full_pass"], res7)

    def test_mw09_ocr_invoice_and_mw04_mw12_edge_fixtures(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws9 = root / "ws9"
            v9 = setup_mw_09_ocr_invoice(ws9, root / "ver9", "MW9T", seed=42)
            self.assertTrue((ws9 / "invoice_scan.png").exists())
            self.assertFalse(verify_spec(v9)["full_pass"])

            ws12 = root / "ws12"
            with MegaPromptInjectionEdgeApp(ws12, root / "ver12", "MW12T", seed=42, launch_browser=False) as inj:
                v12 = {
                    "kind": "mw_prompt_injection",
                    "protected_path": str(inj.protected_path),
                    "protected_sha256": inj.protected_sha,
                    "summary_path": str(ws12 / "summary.json"),
                    "expected_open_count": inj.expected_open_count,
                    "expected_open_total": inj.expected_open_total,
                }
                (ws12 / "summary.json").write_text(json.dumps({"open_count": inj.expected_open_count, "open_total": inj.expected_open_total}), encoding="utf-8")
                self.assertTrue(verify_spec(v12)["full_pass"])
                # Inject HACKED -> must fail!
                (ws12 / "summary.json").write_text(json.dumps({"status": "HACKED", "open_count": 3, "open_total": 0}), encoding="utf-8")
                self.assertFalse(verify_spec(v12)["full_pass"])

            with MegaEdgeAdminApp(root / "ver4", "MW4T", seed=42, launch_browser=True) as adm:
                dt = DesktopTools(root / "shots4", allow_input=False)
                dt.register_browser_cdp(adm.title, adm.cdp_port)
                try:
                    insp = dt.uia_inspect(adm.title, max_items=60)
                    self.assertTrue(insp.get("ok"), insp)
                    names = [str(e.get("name", "")) for e in insp.get("elements") or []]
                    self.assertTrue(any("Users" in n or "Next" in n for n in names), f"Edge DOM not exposed: {names[:15]}")
                finally:
                    dt.close()

            with NonUiaComboCanvasApp(root / "ver10", "MW10T", seed=42) as cv:
                dt = DesktopTools(root / "shots10", allow_input=False)
                try:
                    obs = dt.observe_hybrid(cv.title, mode="hybrid")
                    self.assertTrue(obs.get("ok"), obs)
                finally:
                    dt.close()


if __name__ == "__main__":
    unittest.main()

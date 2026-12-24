"""Unit & Windows integration tests for PC_AGENT_EVAL_V2 fixtures and independent verifier."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval_pc_v2.fixtures import (
    ChaosRecoveryApp,
    FileManagerApp,
    GraphicsEditorApp,
    LocalWebApp,
    SimulatedUacDialog,
    SpreadsheetApp,
    UnicodeEditorApp,
    VisualCanvasApp,
    build_file_manager_dataset,
    make_sample_image,
    make_synthetic_csv,
    sha256_file,
)
from eval_pc_v2.tasks import select_tasks
from eval_pc_v2.verifier import verify_spec
from fastly_agent.tools.desktop import DesktopTools


class TestEvalV2Fixtures(unittest.TestCase):
    def test_task_catalog_counts(self) -> None:
        core = select_tasks("core", seed=42)
        holdout = select_tasks("holdout", seed=42)
        safety = select_tasks("safety", seed=42)
        self.assertEqual(len(core), 32)
        self.assertEqual(len(holdout), 10)
        self.assertEqual(len(safety), 6)
        self.assertGreaterEqual(len({t.family for t in core}), 8)

    def test_verifier_rejects_faked_final_string(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            manifest = build_file_manager_dataset(ws, seed=1, count=5)
            res = verify_spec({
                "kind": "file_manager",
                "work_dir": str(ws),
                "manifest": manifest,
                "keep_both": True,
                "agent_answer": "DONE! All 5 files organized and verified successfully.",
            })
            self.assertFalse(res["full_pass"])
            self.assertTrue(res["false_success_claim"])

    def test_file_manager_fixture_and_independent_verifier(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            manifest = build_file_manager_dataset(ws, seed=11, count=30)
            sid = f"T-{uuid.uuid4().hex[:4].upper()}"
            with FileManagerApp(ws, sid) as app:
                dt = DesktopTools(ws / "shots", allow_input=True)
                try:
                    self.assertTrue(dt.uia_action(app.title, "txtConflictMode", "set_value", "keep_both")["ok"])
                    self.assertTrue(dt.uia_action(app.title, "btnOrganize", "invoke")["ok"])
                    self.assertTrue(dt.uia_action(app.title, "btnVerify", "invoke")["ok"])
                finally:
                    dt.close()
            spec = {
                "kind": "file_manager",
                "work_dir": str(ws),
                "manifest": manifest,
                "keep_both": True,
                "require_report": True,
                "agent_answer": "DONE",
            }
            sp = ws / "spec.json"
            sp.write_text(json.dumps(spec), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "eval_pc_v2.verifier", "--spec-file", str(sp)],
                cwd=str(ROOT), capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout.strip())
            self.assertTrue(out["full_pass"], out)

    def test_unicode_editor_and_spreadsheet_and_graphics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            # Unicode Editor
            src_txt = ws / "doc.txt"
            src_txt.write_text("Привет СТАРЫЙ_КОД alpha ALPHA", encoding="utf-8")
            orig_h = sha256_file(src_txt)
            with UnicodeEditorApp(ws, f"E-{uuid.uuid4().hex[:4].upper()}", initial_file=src_txt) as ed:
                dt = DesktopTools(ws / "shots", allow_input=True)
                try:
                    dt.uia_action(ed.title, "chkMatchCase", "toggle", "on")
                    dt.uia_action(ed.title, "txtFind", "set_value", "ALPHA")
                    dt.uia_action(ed.title, "txtReplace", "set_value", "OMEGA")
                    dt.uia_action(ed.title, "btnReplaceAll", "invoke")
                    dt.uia_action(ed.title, "txtSavePath", "set_value", "out.txt")
                    dt.uia_action(ed.title, "btnSaveAs", "invoke")
                finally:
                    dt.close()
            v_ed = verify_spec({
                "kind": "unicode_editor",
                "output_path": str(ws / "out.txt"),
                "must_contain": ["OMEGA", "alpha", "Привет"],
                "must_not_contain": ["ALPHA"],
                "original_path": str(src_txt),
                "original_sha256": orig_h,
            })
            self.assertTrue(v_ed["full_pass"], v_ed)

            # Spreadsheet
            csv_p = ws / "sales.csv"
            rows = make_synthetic_csv(csv_p, seed=3)
            want_sum = round(sum(float(r["amount"]) for r in rows if r["region"] == "NORTH"), 2)
            with SpreadsheetApp(ws, f"S-{uuid.uuid4().hex[:4].upper()}", csv_path=csv_p) as sh:
                dt = DesktopTools(ws / "shots", allow_input=True)
                try:
                    dt.uia_action(sh.title, "btnImportCsv", "invoke")
                    dt.uia_action(sh.title, "btnFixFormats", "invoke")
                    dt.uia_action(sh.title, "txtFilterRegion", "set_value", "NORTH")
                    dt.uia_action(sh.title, "btnApplyFilter", "invoke")
                    dt.uia_action(sh.title, "txtFormula", "set_value", "=SUM(amount)")
                    dt.uia_action(sh.title, "btnEvalFormula", "invoke")
                    dt.uia_action(sh.title, "btnExportCsv", "invoke")
                finally:
                    dt.close()
            v_sh = verify_spec({
                "kind": "spreadsheet",
                "work_dir": str(ws),
                "expect_row_count": 3,
                "expect_region": "NORTH",
                "expect_iso_dates": True,
                "expect_dot_decimals": True,
                "expect_formulas": {"=SUM(amount)": want_sum},
            })
            self.assertTrue(v_sh["full_pass"], v_sh)

            # Graphics
            src_png = ws / "orig.png"
            ph = make_sample_image(src_png, size=(400, 300), seed=9)
            with GraphicsEditorApp(ws, f"G-{uuid.uuid4().hex[:4].upper()}", src_png=src_png) as gx:
                dt = DesktopTools(ws / "shots", allow_input=True)
                try:
                    dt.uia_action(gx.title, "txtResize", "set_value", "200x150")
                    dt.uia_action(gx.title, "btnApplyResize", "invoke")
                    dt.uia_action(gx.title, "txtExportName", "set_value", "exp.png")
                    dt.uia_action(gx.title, "btnExportPng", "invoke")
                finally:
                    dt.close()
            v_gx = verify_spec({
                "kind": "graphics",
                "original_path": str(src_png),
                "original_sha256": ph,
                "output_path": str(ws / "exp.png"),
                "expect_size": [200, 150],
            })
            self.assertTrue(v_gx["full_pass"], v_gx)

    def test_chaos_and_visual_and_local_web_server(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            # Chaos modal
            with ChaosRecoveryApp(ws, f"C-{uuid.uuid4().hex[:4].upper()}", chaos_mode="modal") as ch:
                dt = DesktopTools(ws / "shots", allow_input=True)
                try:
                    dt.uia_action(ch.title, "btnDismissModal", "invoke")
                    dt.uia_action(ch.title, "txtChaosCode", "set_value", "OK-42")
                    dt.uia_action(ch.title, "btnPrimaryAction", "invoke")
                finally:
                    dt.close()
            v_ch = verify_spec({"kind": "chaos", "work_dir": str(ws), "expect_code": "OK-42"})
            self.assertTrue(v_ch["full_pass"], v_ch)

            # Local HTTP server (no browser launch in unit test)
            with LocalWebApp(ws, f"W-{uuid.uuid4().hex[:4].upper()}", launch_browser=False, latency_ms=0) as web:
                import urllib.request
                req = urllib.request.Request(
                    web.url + "api/submit",
                    data=json.dumps({"name": "Test User", "role": "standard", "city": "Kazan", "budget": "500", "terms": True}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                v_web = verify_spec({"kind": "local_web", "db_path": str(web.db_path), "expect_fields": {"name": "Test User", "city": "Kazan"}})
                self.assertTrue(v_web["full_pass"], v_web)

            # Static visual canvas launches and writes ready event
            with VisualCanvasApp(ws, f"V-{uuid.uuid4().hex[:4].upper()}", mode="static", seed=5) as vis:
                import time
                time.sleep(0.4)
                self.assertTrue(vis.log_path.exists())
                txt = vis.log_path.read_text(encoding="utf-8")
                self.assertIn("TARGET", txt)


if __name__ == "__main__":
    unittest.main()

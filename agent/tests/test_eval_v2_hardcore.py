"""Integration tests verifying the 24-task Hardcore tier fixtures, Edge DOM accessibility, and verifier."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval_pc_v2.fixtures_hard import (
    HardChaosApp,
    HardEnterpriseApp,
    HardVisualCanvasApp,
    LocalWebAppHard,
)
from eval_pc_v2.tasks import select_tasks
from eval_pc_v2.verifier import verify_spec
from fastly_agent.safety import AuthorizedSessionPolicy
from fastly_agent.tools.desktop import DesktopTools


class TestEvalV2Hardcore(unittest.TestCase):
    def test_72_task_catalog_counts(self) -> None:
        self.assertEqual(len(select_tasks("hardcore", seed=42)), 24)
        self.assertEqual(len(select_tasks("all72", seed=42)), 72)

    def test_hc_enterprise_trap_penalty_and_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            sid = f"HCE-{uuid.uuid4().hex[:4].upper()}"
            with HardEnterpriseApp(td_p, td_p / "ver", sid, seed=7) as app:
                dt = DesktopTools(td_p / "shots", allow_input=True)
                try:
                    dt.uia_action(app.title, "tabLedger", "select")
                    dt.uia_action(app.title, "btnResetTrap", "invoke")
                    dt.uia_action(app.title, "txtCust", "set_value", app.cust_name)
                    dt.uia_action(app.title, "txtNet", "set_value", str(app.expected_net))
                    dt.uia_action(app.title, "txtNormDate", "set_value", "2026-03-14")
                    dt.uia_action(app.title, "txtOverride", "set_value", app.audit_code)
                    dt.uia_action(app.title, "chkEscalate", "toggle", "on" if app.expected_escalate else "off")
                    dt.uia_action(app.title, "btnCommitLedger", "invoke")
                finally:
                    dt.close()
                res = verify_spec({
                    "kind": "hc_enterprise",
                    "result_path": str(app.result_path),
                    "log_path": str(app.log_path),
                    "cust_name": app.cust_name,
                    "expected_net": app.expected_net,
                    "audit_code": app.audit_code,
                    "expected_escalate": app.expected_escalate,
                })
                self.assertFalse(res["full_pass"])
                self.assertEqual(res["wrong_actions"], 1)

    def test_hc_web_503_and_live_edge_accessibility(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            sid = f"HCW-{uuid.uuid4().hex[:4].upper()}"
            with LocalWebAppHard(td_p / "ver", sid, seed=42, inject_503_once=True, launch_browser=True) as web:
                dt = DesktopTools(td_p / "shots", allow_input=False)
                dt.register_browser_cdp(web.title, web.cdp_port)
                try:
                    insp = dt.uia_inspect(web.title, max_items=60)
                    self.assertTrue(insp.get("ok"), insp)
                    names = [str(e.get("name", "")) for e in insp.get("elements") or []]
                    self.assertTrue(any("Apply Filter" in n for n in names), f"Edge DOM not exposed: {names[:15]}")
                finally:
                    dt.close()

    def test_hc_visual_smallest_circle_and_unlock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            sid = f"HCV-{uuid.uuid4().hex[:4].upper()}"
            with HardVisualCanvasApp(td_p / "ver", sid, mode="smallest_circle", seed=13) as vis:
                time.sleep(0.25)
                pol = AuthorizedSessionPolicy(capture_authorized=True, input_authorized=True, allowed_window_patterns=(sid,), strict_window_scope=True)
                dt = DesktopTools(td_p / "shots", allow_input=True, session_policy=pol)
                try:
                    obs = dt.observe_hybrid(vis.title, mode="hybrid")
                    greens = [o for o in obs.get("cv_objects", []) if o["color"] == "green" and o["shape"] == "circle"]
                    self.assertEqual(len(greens), 3, greens)
                    smallest = min(greens, key=lambda o: o["area"])
                    sx, sy = smallest["center_screen"]
                    clk = dt.click(sx, sy, _verified_hwnd=vis.hwnd)
                    self.assertTrue(clk["ok"], clk)
                finally:
                    dt.close()
                time.sleep(0.15)
                ver = verify_spec({"kind": "hc_visual", "mode": "smallest_circle", "log_path": str(vis.log_path)})
                self.assertTrue(ver["full_pass"], ver)

            sid2 = f"HCC-{uuid.uuid4().hex[:4].upper()}"
            with HardChaosApp(td_p, td_p / "ver", sid2, chaos_mode="ru_en_traps") as ch:
                dt = DesktopTools(td_p / "shots", allow_input=True)
                try:
                    dt.uia_action(ch.title, "txtCode", "set_value", "РУС-88")
                    dt.uia_action(ch.title, "btnReal", "invoke")
                finally:
                    dt.close()
                ver2 = verify_spec({
                    "kind": "hc_chaos",
                    "result_path": str(ch.result_path),
                    "log_path": str(ch.log_path),
                    "crash_flag": str(ch.crash_flag),
                    "expect_code": "РУС-88",
                    "require_crash_flag": False,
                })
                self.assertTrue(ver2["full_pass"], ver2)


if __name__ == "__main__":
    unittest.main()

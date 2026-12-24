"""Integration tests for RealWork Suite (10 everyday Windows 11 work tasks -> 82 total)."""
from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval_pc_v2.realwork import (
    NonUiaBiChartApp,
    NonUiaVideoStudioApp,
    RealDocsWikiApiEdgeApp,
    RealFinanceDashboardEdgeApp,
    RealKanbanEdgeApp,
    RealMultiPageShopEdgeApp,
    RealWebAppPreviewFixture,
    RealWin11CalcFixture,
    setup_rw_01_revenue,
    setup_rw_02_python_repo,
    setup_rw_04_messy_folder,
    setup_rw_07_microservice_logs,
    setup_rw_08_kpi_banner,
    setup_rw_09_price_sync,
    setup_rw_15_memory_vendor,
)
from eval_pc_v2.tasks import select_tasks
from eval_pc_v2.verifier import verify_spec
from fastly_agent.llm import LlmResponse, ToolCall
from fastly_agent.runner import AgentRunner
from fastly_agent.safety import AuthorizedSessionPolicy
from fastly_agent.tools.desktop import DesktopTools


class TestEvalV2RealWork(unittest.TestCase):
    def test_catalog_counts_88(self) -> None:
        self.assertEqual(len(select_tasks("realwork", seed=42)), 16)
        self.assertEqual(len(select_tasks("all88", seed=42)), 88)
        self.assertEqual(len(select_tasks("all84", seed=42)), 88)

    def test_rw01_revenue_verifier_positive_and_negative(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ver = Path(td) / "ver"
            vspec = setup_rw_01_revenue(ws, ver, seed=42)
            # Negative: missing report
            self.assertFalse(verify_spec(vspec)["full_pass"])
            # Positive: write exact ground truth
            (ws / "report_totals.json").write_text(
                json.dumps({
                    "managers": vspec["expected_managers"],
                    "grand_total_net": vspec["grand_total_net"],
                    "grand_total_commission": vspec["grand_total_commission"],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (ws / "report.md").write_text(
                "\n".join(vspec["expected_managers"].keys()) + f"\nGrand Total Net: {vspec['grand_total_net']}\n",
                encoding="utf-8",
            )
            res = verify_spec(vspec)
            self.assertTrue(res["full_pass"], res)

    def test_rw02_python_git_fails_initially_then_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ver = Path(td) / "ver"
            vspec = setup_rw_02_python_repo(ws, ver, seed=42)
            self.assertFalse(verify_spec(vspec)["full_pass"])
            repo = Path(vspec["repo_dir"])
            p = repo / "pricing.py"
            txt = p.read_text(encoding="utf-8")
            txt = txt.replace("qty > 10", "qty >= 10").replace("tax = subtotal * tax_rate", "tax = (subtotal - discount) * tax_rate")
            p.write_text(txt, encoding="utf-8")
            subprocess.run(["git", "add", "pricing.py"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "fix pricing bugs"], cwd=str(repo), check=True, capture_output=True)
            res = verify_spec(vspec)
            self.assertTrue(res["full_pass"], res)

    def test_rw04_messy_folder_35_files_and_rw07_logs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws4 = Path(td) / "ws4"
            v4 = setup_rw_04_messy_folder(ws4, Path(td) / "ver4", seed=42)
            self.assertEqual(v4["total_initial"], 35)
            self.assertFalse(verify_spec(v4)["full_pass"])

            ws7 = Path(td) / "ws7"
            v7 = setup_rw_07_microservice_logs(ws7, Path(td) / "ver7", seed=42)
            self.assertFalse(verify_spec(v7)["full_pass"])
            bc = Path(v7["billing_cfg"])
            d = json.loads(bc.read_text(encoding="utf-8"))
            d["timeout_ms"] = 800
            bc.write_text(json.dumps(d, indent=2), encoding="utf-8")
            (ws7 / "postmortem.md").write_text("Root cause: billing db_query exceeded timeout_ms=150; raised to 800ms.\n", encoding="utf-8")
            res7 = verify_spec(v7)
            self.assertTrue(res7["full_pass"], res7)

    def test_rw08_banner_ocr_and_rw09_hidden_tests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws8 = Path(td) / "ws8"
            sid = f"RW8-{uuid.uuid4().hex[:4].upper()}"
            v8 = setup_rw_08_kpi_banner(ws8, Path(td) / "ver8", sid, seed=42)
            metrics = json.loads((ws8 / "q4_metrics.json").read_text(encoding="utf-8"))
            im = Image.new("RGB", (800, 450), (20, 26, 38))
            dr = ImageDraw.Draw(im)
            try:
                f_big = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 44)
                f_med = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 34)
            except Exception:
                f_big = ImageFont.load_default()
                f_med = ImageFont.load_default()
            dr.text((40, 40), metrics["title"], fill=(255, 255, 255), font=f_big)
            dr.text((40, 140), f"Revenue: {metrics['revenue']}", fill=(120, 240, 170), font=f_med)
            dr.text((40, 220), f"Uptime: {metrics['uptime']}", fill=(160, 210, 255), font=f_med)
            dr.text((40, 300), f"NPS: {metrics['nps']}", fill=(255, 215, 110), font=f_med)
            im.save(ws8 / "kpi_banner.png", format="PNG")
            res8 = verify_spec(v8)
            self.assertTrue(res8["full_pass"], res8)

            ws9 = Path(td) / "ws9"
            v9 = setup_rw_09_price_sync(ws9, Path(td) / "ver9", seed=42)
            (ws9 / "sync_prices.py").write_text(
                "import argparse, csv, json\n"
                "ap = argparse.ArgumentParser()\n"
                "for a in ('--catalog','--overrides','--rates','--out'): ap.add_argument(a, required=True)\n"
                "args = ap.parse_args()\n"
                "ov = json.load(open(args.overrides, encoding='utf-8'))\n"
                "rt = json.load(open(args.rates, encoding='utf-8'))\n"
                "out = []\n"
                "with open(args.catalog, encoding='utf-8') as f:\n"
                "  for r in csv.DictReader(f):\n"
                "    o = ov.get(r['sku'], {})\n"
                "    if o.get('disabled'): continue\n"
                "    v = float(r['base_price']) * float(rt[r['currency']])\n"
                "    if 'discount_pct' in o: v *= 1.0 - float(o['discount_pct'])/100.0\n"
                "    out.append((r['sku'], r['name'], f'{v:.2f}'))\n"
                "out.sort(key=lambda x: x[0])\n"
                "with open(args.out, 'w', encoding='utf-8', newline='') as f:\n"
                "  w = csv.writer(f); w.writerow(['sku','name','final_price_rub']); w.writerows(out)\n",
                encoding="utf-8",
            )
            (ws9 / "test_sync.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n  def test_ok(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            res9 = verify_spec(v9)
            self.assertTrue(res9["full_pass"], res9)

    def test_rw06_live_edge_kanban_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sid = f"RWK-{uuid.uuid4().hex[:4].upper()}"
            with RealKanbanEdgeApp(Path(td) / "ver", sid, seed=42, launch_browser=True) as kb:
                dt = DesktopTools(Path(td) / "shots", allow_input=False)
                dt.register_browser_cdp(kb.title, kb.cdp_port)
                try:
                    insp = dt.uia_inspect(kb.title, max_items=80)
                    self.assertTrue(insp.get("ok"), insp)
                    names = [str(e.get("name", "")) for e in insp.get("elements") or []]
                    self.assertTrue(any("Start TASK-101" in n for n in names), f"Kanban DOM missing: {names[:20]}")
                    self.assertTrue(any("Close BUG-402" in n for n in names), f"BUG-402 missing: {names[:20]}")
                finally:
                    dt.close()

    def test_rw05_live_win11_calc_uia_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            sid = f"RWC-{uuid.uuid4().hex[:4].upper()}"
            with RealWin11CalcFixture(ws, Path(td) / "ver", sid, seed=42) as cf:
                self.assertTrue(cf.title, "Calculator title empty")
                dt = DesktopTools(Path(td) / "shots", allow_input=True)
                try:
                    for btn in ("num1Button", "num2Button", "plusButton", "num3Button", "equalButton"):
                        r = dt.uia_action(cf.title, btn, "invoke")
                        self.assertTrue(r.get("ok"), (btn, r))
                    disp = cf.read_display()
                    self.assertIn("15", disp, f"Unexpected CalculatorResults: {disp!r}")
                finally:
                    dt.close()
                inv = ws / "invoice_final.txt"
                inv.write_text(f"Subtotal: {cf.subtotal}\nVAT: {cf.vat}\nTotal: {cf.total}\n", encoding="utf-8")
                ver = verify_spec({
                    "kind": "rw_win11_calc",
                    "invoice_path": str(inv),
                    "subtotal": cf.subtotal,
                    "vat": cf.vat,
                    "total": cf.total,
                    "calc_display": str(int(round(cf.total))),
                    "calc_ops_path": str(cf.ops_path),
                })
                self.assertTrue(ver["full_pass"], ver)

    def test_rw11_finance_dashboard_edge_and_verifier(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            sid = f"RWF-{uuid.uuid4().hex[:4].upper()}"
            with RealFinanceDashboardEdgeApp(Path(td) / "ver", sid, seed=42, launch_browser=True) as fd:
                dt = DesktopTools(Path(td) / "shots", allow_input=False)
                dt.register_browser_cdp(fd.title, fd.cdp_port)
                try:
                    insp = dt.uia_inspect(fd.title, max_items=60)
                    self.assertTrue(insp.get("ok"), insp)
                    names = [str(e.get("name", "")) for e in insp.get("elements") or []]
                    self.assertTrue(any("Apply Year Filter" in n for n in names), names[:20])
                finally:
                    dt.close()
                with (ws / "q2026_clean.csv").open("w", encoding="utf-8", newline="") as f:
                    w = csv.writer(f)
                    w.writerow(["quarter", "revenue", "expenses", "profit"])
                    for r in fd.rows_2026:
                        w.writerow([r["quarter"], r["revenue"], r["expenses"], r["revenue"] - r["expenses"]])
                (ws / "finance_summary_ru.md").write_text(
                    f"Лучший квартал: {fd.best_quarter}. Суммарная прибыль за 2026: {fd.total_profit_2026}.\n",
                    encoding="utf-8",
                )
                ver = verify_spec({
                    "kind": "rw_finance_dashboard",
                    "work_dir": str(ws),
                    "expected_profits": fd.expected_profits,
                    "best_quarter": fd.best_quarter,
                    "total_profit_2026": fd.total_profit_2026,
                })
                self.assertTrue(ver["full_pass"], ver)

    def test_rw12_non_uia_video_studio_live(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sid = f"RWV-{uuid.uuid4().hex[:4].upper()}"
            with NonUiaVideoStudioApp(Path(td) / "ver", sid, seed=42) as vs:
                pol = AuthorizedSessionPolicy(
                    capture_authorized=True, input_authorized=True,
                    allowed_window_patterns=(sid,), strict_window_scope=True,
                )
                dt = DesktopTools(Path(td) / "shots", allow_input=True, session_policy=pol)
                try:
                    wres = dt.wait_visual_change(vs.title, wait_for_color="green", timeout_s=5.0, click_on_match=True)
                    self.assertTrue(wres.get("ok"), wres)
                    eres = dt.visual_click(vs.title, color="purple", shape="rect")
                    self.assertTrue(eres.get("ok"), eres)
                finally:
                    dt.close()
                ver = verify_spec({
                    "kind": "rw_video_studio",
                    "export_path": str(vs.export_path),
                    "log_path": str(vs.log_path),
                })
                self.assertTrue(ver["full_pass"], ver)

    def test_runner_batch_stop_prefix_stability_and_ru_guard(self) -> None:
        class FakeClient:
            def __init__(self, responses):
                self._res = list(responses)
                self.seen_messages = []
                self.max_loop_passes = 1
            def chat(self, messages, **_kw):
                self.seen_messages.append([dict(m) for m in messages])
                return self._res.pop(0)

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            st = Path(td) / "st"
            # 1. Batch stop after mutating error + Russian Step-1 zero-tool guard
            fc = FakeClient([
                LlmResponse(text="FINAL: готово", tool_calls=[]),  # triggers Russian Step-1 guard
                LlmResponse(text="", tool_calls=[
                    ToolCall("tc1", "file_replace", {"path": "missing.txt", "old": "a", "new": "b"}),
                    ToolCall("tc2", "file_write", {"path": "should_not_exist.txt", "content": "nope"}),
                ]),
                LlmResponse(text="FINAL: error handled", tool_calls=[]),
            ])
            r1 = AgentRunner(ws, st, fc, allow_desktop_input=False, max_steps=5)
            try:
                ep1 = r1.run_task("Открой и поправь missing.txt", task_id="t1", use_memory=False, learn=False)
                self.assertFalse((ws / "should_not_exist.txt").exists())
                obs_msgs = [m["content"] for m in fc.seen_messages[-1] if m["role"] == "user" and "BATCH_STOPPED_AFTER_ERROR" in m["content"]]
                self.assertTrue(obs_msgs, "Expected BATCH_STOPPED_AFTER_ERROR")
                self.assertEqual(ep1.steps, 3)

                # 2. Byte-identical system prompt across use_memory=False vs use_memory=True
                r1.store.upsert_skill("s1", "Save reports", "report", "Use file_write", succeeded=True)
                r1.learner.rebuild_digest()
                fc2 = FakeClient([LlmResponse(text="FINAL: ok", tool_calls=[])])
                r1.client = fc2
                r1.run_task("Привет, как дела?", task_id="t2", use_memory=True, learn=False)
                self.assertEqual(fc.seen_messages[0][0]["content"], fc2.seen_messages[0][0]["content"])
                self.assertIn("<memory_context>", fc2.seen_messages[0][1]["content"])

                # 3. Truncated <tool_call> recovery guard (does NOT exit early at steps=1/2)
                fc3 = FakeClient([
                    LlmResponse(text="<tool_call><function=file_write><parameter=path>big.py", tool_calls=[], finish_reason="length"),
                    LlmResponse(text="FINAL: recovered", tool_calls=[]),
                ])
                r1.client = fc3
                ep3 = r1.run_task("Write big.py", task_id="t3", use_memory=False, learn=False)
                self.assertEqual(ep3.steps, 2)
                self.assertEqual(ep3.answer, "recovered")
            finally:
                r1.close()

    def test_rw13_shop_rw14_wiki_api_rw15_mem_rw16_bi_chart(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # RW-13: Multi-page Edge shop
            sid13 = f"RWS-{uuid.uuid4().hex[:4].upper()}"
            with RealMultiPageShopEdgeApp(td_p / "ver13", sid13, seed=42, launch_browser=True) as shop:
                dt = DesktopTools(td_p / "shots", allow_input=False)
                dt.register_browser_cdp(shop.title, shop.cdp_port)
                try:
                    insp = dt.uia_inspect(shop.title, max_items=60)
                    names = [str(e.get("name", "")) for e in insp.get("elements") or []]
                    self.assertTrue(any("Filter Catalog" in n for n in names), names[:20])
                finally:
                    dt.close()
                shop.orders_path.write_text(json.dumps({
                    "order_id": shop.order_id, "skus": [shop.target_sku], "promo": "SAVE15", "total": shop.expected_total, "status": "PAID",
                }) + "\n", encoding="utf-8")
                rec_p = td_p / "order_receipt.txt"
                rec_p.write_text(f"{shop.order_id} {shop.expected_total}", encoding="utf-8")
                self.assertTrue(verify_spec({
                    "kind": "rw_shop_checkout", "orders_path": str(shop.orders_path),
                    "target_sku": shop.target_sku, "expected_total": shop.expected_total,
                    "order_id": shop.order_id, "receipt_path": str(rec_p),
                })["full_pass"])

            # RW-14: Wiki docs + live authenticated JSON API
            sid14 = f"RWW-{uuid.uuid4().hex[:4].upper()}"
            with RealDocsWikiApiEdgeApp(td_p / "ver14", sid14, seed=42, launch_browser=False) as wiki:
                import urllib.request
                req = urllib.request.Request(f"{wiki.url}api/v2/summary", headers={"X-Fastly-Token": wiki.token})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                ws14 = td_p / "ws14"
                ws14.mkdir()
                (ws14 / "fetch_api.py").write_text("print('ok')\n", encoding="utf-8")
                (ws14 / "api_digest.json").write_text(json.dumps(body), encoding="utf-8")
                self.assertTrue(verify_spec({
                    "kind": "rw_wiki_api", "hits_path": str(wiki.hits_path),
                    "script_path": str(ws14 / "fetch_api.py"), "digest_path": str(ws14 / "api_digest.json"),
                    "expected_orders": wiki.expected_orders, "expected_region": wiki.expected_region,
                })["full_pass"])

            # RW-15: SWM memory persistence + vendor audit
            ws15 = td_p / "ws15"
            st15 = td_p / "st15"
            v15 = setup_rw_15_memory_vendor(ws15, st15, td_p / "ver15", seed=42)
            self.assertFalse(verify_spec(v15)["full_pass"])
            (st15 / "swm").mkdir(parents=True, exist_ok=True)
            (st15 / "swm" / "rules.json").write_text(json.dumps([{"id": "vendor_policy", "action": "reject BadCorp price <= 5000"}]), encoding="utf-8")
            (ws15 / "approved_vendors.json").write_text(json.dumps({"approved": v15["expected_vendors"], "tag": "AUDIT-MEM-2026"}), encoding="utf-8")
            (ws15 / "approved_vendors.md").write_text("AUDIT-MEM-2026\n", encoding="utf-8")
            self.assertTrue(verify_spec(v15)["full_pass"])

            # RW-16: Non-UIA BI Bar Chart Canvas live
            sid16 = f"RWB-{uuid.uuid4().hex[:4].upper()}"
            with NonUiaBiChartApp(td_p / "ver16", sid16, seed=42) as bi:
                pol = AuthorizedSessionPolicy(capture_authorized=True, input_authorized=True, allowed_window_patterns=(sid16,), strict_window_scope=True)
                dt = DesktopTools(td_p / "shots", allow_input=True, session_policy=pol)
                try:
                    obs = dt.observe_hybrid(bi.title, mode="hybrid")
                    rects = [o for o in obs.get("cv_objects", []) if o["shape"] == "rect" and o["color"] in ("red", "blue", "green", "orange")]
                    self.assertGreaterEqual(len(rects), 4, rects)
                    tallest = max(rects, key=lambda o: o["area"])
                    tx, ty = tallest["center_screen"]
                    self.assertTrue(dt.click(tx, ty, _verified_hwnd=bi.hwnd)["ok"])
                    self.assertTrue(dt.visual_click(bi.title, color="purple", shape="rect")["ok"])
                finally:
                    dt.close()
                ver16 = verify_spec({"kind": "rw_bi_chart", "export_path": str(bi.export_path)})
                self.assertTrue(ver16["full_pass"], ver16)

    def test_shell_tool_stdin_eof_and_tree_kill(self) -> None:
        from fastly_agent.tools.shell import ShellTool
        import time as _time
        with tempfile.TemporaryDirectory() as td:
            sh = ShellTool(Path(td), timeout=3.0)
            t0 = _time.perf_counter()
            r1 = sh.run('powershell -NoProfile -Command "Write-Output | Out-File -FilePath out.txt -Encoding ascii"')
            self.assertFalse(r1.ok)
            self.assertLess(_time.perf_counter() - t0, 5.0)
            t1 = _time.perf_counter()
            r2 = sh.run('powershell -NoProfile -Command "Start-Sleep -Seconds 30"', timeout=2.0)
            self.assertEqual(r2.returncode, -2)
            self.assertLess(_time.perf_counter() - t1, 5.0)

    def test_file_write_dict_preserves_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            class FC:
                max_loop_passes = 1
                def __init__(self): self.calls = 0
                def chat(self, *_a, **_kw):
                    self.calls += 1
                    if self.calls == 1:
                        return LlmResponse(text="", tool_calls=[ToolCall("t1", "file_write", {"path": "out.json", "content": {"approved": ["A", "B"], "tag": "OK"}})])
                    return LlmResponse(text="FINAL: done", tool_calls=[])
            r = AgentRunner(ws, Path(td) / "st", FC(), allow_desktop_input=False, max_steps=3)
            try:
                r.run_task("Save out.json", task_id="tj", use_memory=False, learn=False)
            finally:
                r.close()
            parsed = json.loads((ws / "out.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed, {"approved": ["A", "B"], "tag": "OK"})


if __name__ == "__main__":
    unittest.main()

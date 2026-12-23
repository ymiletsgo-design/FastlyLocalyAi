"""Real native Windows 11 GUI benchmark (ApprenticeBench / OSWorld style) for Fastly SWM v3.

Spawns an isolated multi-tab .NET WinForms ERP application (`FastlyDesk ERP`) controlled via
background-safe UI Automation semantic patterns (InvokePattern, ValuePattern, TogglePattern,
SelectionItemPattern) without moving the user's live mouse or touching any user windows.
Always terminates its own WinForms PID in `finally:`.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastly_agent.llm import FastlyClient
from fastly_agent.runner import AgentRunner
from fastly_agent.tools.desktop import DesktopTools


def _build_winforms_script(title: str, out_dir: Path) -> str:
    out_esc = str(out_dir.resolve()).replace("'", "''")
    title_esc = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    return f"""
Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase
$ErrorActionPreference = 'Stop'

$outDir = '{out_esc}'
if (-not (Test-Path $outDir)) {{ New-Item -ItemType Directory -Path $outDir -Force | Out-Null }}

$xamlText = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="{title_esc}" Width="560" Height="380" Left="40" Top="40" ShowInTaskbar="True">
  <TabControl Name="mainTabs" AutomationProperties.AutomationId="mainTabs">
    <TabItem Name="tabOrders" Header="Orders" AutomationProperties.AutomationId="tabOrders" AutomationProperties.Name="Orders">
      <StackPanel Margin="16">
        <TextBlock Text="Order ID:" Margin="0,0,0,4"/>
        <TextBox Name="txtOrderId" AutomationProperties.AutomationId="txtOrderId" AutomationProperties.Name="Order ID" Height="26" Margin="0,0,0,8"/>
        <TextBlock Text="Amount:" Margin="0,0,0,4"/>
        <TextBox Name="txtAmount" AutomationProperties.AutomationId="txtAmount" AutomationProperties.Name="Amount" Height="26" Margin="0,0,0,8"/>
        <CheckBox Name="chkApprove" Content="Manager Approval" AutomationProperties.AutomationId="chkApprove" AutomationProperties.Name="Manager Approval" Margin="0,0,0,10"/>
        <Button Name="btnSubmitOrder" Content="Submit Order" AutomationProperties.AutomationId="btnSubmitOrder" AutomationProperties.Name="Submit Order" Width="160" Height="32" HorizontalAlignment="Left" Margin="0,0,0,12"/>
        <TextBox Name="txtOrderStatus" AutomationProperties.AutomationId="txtOrderStatus" AutomationProperties.Name="Order Status" IsReadOnly="True" Height="28" Text="READY"/>
      </StackPanel>
    </TabItem>
    <TabItem Name="tabSettings" Header="Settings" AutomationProperties.AutomationId="tabSettings" AutomationProperties.Name="Settings">
      <StackPanel Margin="16">
        <TextBlock Text="Tax Rate:" Margin="0,0,0,4"/>
        <TextBox Name="txtTaxRate" AutomationProperties.AutomationId="txtTaxRate" AutomationProperties.Name="Tax Rate" Height="26" Margin="0,0,0,8"/>
        <CheckBox Name="chkStrictMode" Content="Strict Validation" AutomationProperties.AutomationId="chkStrictMode" AutomationProperties.Name="Strict Validation" Margin="0,0,0,10"/>
        <Button Name="btnApplySettings" Content="Apply Settings" AutomationProperties.AutomationId="btnApplySettings" AutomationProperties.Name="Apply Settings" Width="160" Height="32" HorizontalAlignment="Left" Margin="0,0,0,12"/>
        <TextBox Name="txtSettingsStatus" AutomationProperties.AutomationId="txtSettingsStatus" AutomationProperties.Name="Settings Status" IsReadOnly="True" Height="28" Text="DEFAULT"/>
      </StackPanel>
    </TabItem>
    <TabItem Name="tabExport" Header="Export" AutomationProperties.AutomationId="tabExport" AutomationProperties.Name="Export">
      <StackPanel Margin="16">
        <TextBlock Text="Export Tag:" Margin="0,0,0,4"/>
        <TextBox Name="txtExportTag" AutomationProperties.AutomationId="txtExportTag" AutomationProperties.Name="Export Tag" Height="26" Margin="0,0,0,10"/>
        <Button Name="btnExportReport" Content="Generate Report" AutomationProperties.AutomationId="btnExportReport" AutomationProperties.Name="Generate Report" Width="170" Height="32" HorizontalAlignment="Left" Margin="0,0,0,12"/>
        <TextBox Name="txtExportStatus" AutomationProperties.AutomationId="txtExportStatus" AutomationProperties.Name="Export Status" IsReadOnly="True" Height="28" Text="IDLE"/>
      </StackPanel>
    </TabItem>
  </TabControl>
</Window>
'@

$win = [Windows.Markup.XamlReader]::Parse($xamlText)
$txtOrderId = $win.FindName('txtOrderId')
$txtAmount = $win.FindName('txtAmount')
$chkApprove = $win.FindName('chkApprove')
$btnSubmit = $win.FindName('btnSubmitOrder')
$txtOrderStatus = $win.FindName('txtOrderStatus')

$txtTaxRate = $win.FindName('txtTaxRate')
$chkStrict = $win.FindName('chkStrictMode')
$btnApply = $win.FindName('btnApplySettings')
$txtSettingsStatus = $win.FindName('txtSettingsStatus')

$txtExportTag = $win.FindName('txtExportTag')
$btnExport = $win.FindName('btnExportReport')
$txtExportStatus = $win.FindName('txtExportStatus')

$btnSubmit.Add_Click({{
    $oid = $txtOrderId.Text.Trim()
    $amtText = $txtAmount.Text.Trim()
    $amt = 0.0
    if (-not $oid -or -not [double]::TryParse($amtText, [ref]$amt)) {{
        $txtOrderStatus.Text = 'ERROR: Valid Order ID and numeric Amount required'
        return
    }}
    $approved = ($chkApprove.IsChecked -eq $true)
    if ($amt -gt 100 -and -not $approved) {{
        $txtOrderStatus.Text = 'ERROR: Approval required for Amount > 100'
        return
    }}
    $status = if ($amt -gt 100) {{ "APPROVED:$oid`:$amtText" }} else {{ "SUBMITTED:$oid`:$amtText" }}
    $txtOrderStatus.Text = $status
    $obj = [ordered]@{{ order_id = $oid; amount = $amt; approved = $approved; status = $status }}
    $obj | ConvertTo-Json -Compress | Set-Content -Path (Join-Path $outDir 'order_result.json') -Encoding UTF8
    $chkApprove.IsChecked = $false
}})

$btnApply.Add_Click({{
    $rate = $txtTaxRate.Text.Trim()
    $strict = ($chkStrict.IsChecked -eq $true)
    if (-not $rate) {{
        $txtSettingsStatus.Text = 'ERROR: Tax Rate required'
        return
    }}
    $status = "SAVED:rate=$rate`:strict=$strict"
    $txtSettingsStatus.Text = $status
    $obj = [ordered]@{{ tax_rate = $rate; strict = $strict; status = $status }}
    $obj | ConvertTo-Json -Compress | Set-Content -Path (Join-Path $outDir 'settings_result.json') -Encoding UTF8
}})

$btnExport.Add_Click({{
    $tag = $txtExportTag.Text.Trim()
    if (-not $tag) {{
        $txtExportStatus.Text = 'ERROR: Export Tag required'
        return
    }}
    $hasSettings = Test-Path (Join-Path $outDir 'settings_result.json')
    if (-not $hasSettings) {{
        $txtExportStatus.Text = 'ERROR: Apply Settings before exporting'
        return
    }}
    $status = "EXPORTED:$tag"
    $txtExportStatus.Text = $status
    $obj = [ordered]@{{ tag = $tag; status = $status; settings_present = $hasSettings }}
    $obj | ConvertTo-Json -Compress | Set-Content -Path (Join-Path $outDir 'export_result.json') -Encoding UTF8
}})

$win.ShowDialog() | Out-Null
"""


class FastlyDeskProcess:
    """Context-managed native Windows 11 WinForms ERP window for safe UIA benchmarks."""

    def __init__(self, out_dir: Path, session_id: str | None = None) -> None:
        self.out_dir = Path(out_dir).resolve()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id or uuid.uuid4().hex[:6].upper()
        self.title = f"FastlyDesk ERP [{self.session_id}]"
        self._script_path = self.out_dir / f"fastlydesk_{self.session_id}.ps1"
        self.proc: subprocess.Popen[str] | None = None

    def start(self, timeout_s: float = 8.0) -> str:
        self._script_path.write_text(_build_winforms_script(self.title, self.out_dir), encoding="utf-8")
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-STA", "-WindowStyle", "Normal", "-File", str(self._script_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        dt = DesktopTools(self.out_dir / "shots", allow_input=False)
        res = dt.wait_for_window(self.title, timeout_s=timeout_s)
        if not res.get("ok"):
            self.close()
            raise RuntimeError(f"FastlyDesk window did not appear: {res.get('error')}")
        return self.title

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2.0)
        self.proc = None

    def __enter__(self) -> "FastlyDeskProcess":
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def build_gui_tasks(window_title: str, out_dir: Path, variant: str = "cold") -> list[dict[str, Any]]:
    """Build 6 real WinForms GUI tasks with strictly distinct values between Cold and Warm."""
    if variant == "warm":
        small_id, small_amt = "ORD-W101", "60"
        big_id, big_amt = "ORD-W902", "420"
        tax_rate = "22"
        export_tag = "Q1-BETA"
        combo_id, combo_amt, combo_tag = "ORD-W999", "550", "FINAL-W2"
    else:
        small_id, small_amt = "ORD-C101", "45"
        big_id, big_amt = "ORD-C902", "250"
        tax_rate = "18"
        export_tag = "Q4-ALPHA"
        combo_id, combo_amt, combo_tag = "ORD-C999", "310", "FINAL-C1"

    order_file = out_dir / "order_result.json"
    settings_file = out_dir / "settings_result.json"
    export_file = out_dir / "export_result.json"

    def _check_order(oid: str, amt: str, require_approved: bool) -> bool:
        data = _read_json_safe(order_file)
        if not data:
            return False
        if str(data.get("order_id")) != oid:
            return False
        if str(int(float(data.get("amount", -1)))) != amt:
            return False
        if require_approved and not data.get("approved"):
            return False
        return True

    def _check_settings(rate: str) -> bool:
        data = _read_json_safe(settings_file)
        return str(data.get("tax_rate")) == rate and bool(data.get("strict"))

    def _check_export(tag: str) -> bool:
        data = _read_json_safe(export_file)
        return str(data.get("tag")) == tag and bool(data.get("settings_present"))

    return [
        {
            "id": "gui_map_tabs",
            "meta": {"values": [window_title]},
            "goal": (
                f"Inspect the UI controls of window '{window_title}' and reply "
                "with FINAL: followed by the three tab names."
            ),
            "verify": lambda ans, _tr: all(t in ans for t in ("Orders", "Settings", "Export")),
        },
        {
            "id": "gui_submit_small_order",
            "meta": {"order_id": small_id, "amount": small_amt},
            "goal": (
                f"In window '{window_title}', set 'txtOrderId' to '{small_id}', set 'txtAmount' to "
                f"'{small_amt}', submit via 'btnSubmitOrder', then read 'txtOrderStatus' "
                "and reply FINAL: <status>."
            ),
            "verify": lambda ans, _tr, oid=small_id, amt=small_amt: _check_order(oid, amt, False) and oid in ans,
        },
        {
            "id": "gui_submit_large_order_approval",
            "meta": {"order_id": big_id, "amount": big_amt},
            "goal": (
                f"In window '{window_title}', submit order '{big_id}' with Amount '{big_amt}'. "
                "Check 'txtOrderStatus'; if approval is needed, enable 'chkApprove' "
                "and submit again. Reply FINAL: <status>."
            ),
            "verify": lambda ans, _tr, oid=big_id, amt=big_amt: _check_order(oid, amt, True) and "APPROVED" in ans,
        },
        {
            "id": "gui_switch_tab_and_configure",
            "meta": {"tax_rate": tax_rate},
            "goal": (
                f"In window '{window_title}', open the 'Settings' tab, "
                f"set 'txtTaxRate' to '{tax_rate}', turn 'chkStrictMode' ON, click 'btnApplySettings', "
                "read 'txtSettingsStatus', and reply FINAL: <status>."
            ),
            "verify": lambda ans, _tr, rate=tax_rate: _check_settings(rate) and rate in ans,
        },
        {
            "id": "gui_export_report",
            "meta": {"export_tag": export_tag},
            "goal": (
                f"In window '{window_title}', open the 'Export' tab, "
                f"set 'txtExportTag' to '{export_tag}', click 'btnExportReport', read 'txtExportStatus', "
                "and reply FINAL: <status>."
            ),
            "verify": lambda ans, _tr, tag=export_tag: _check_export(tag) and tag in ans,
        },
        {
            "id": "gui_end_to_end_order_and_export",
            "meta": {"order_id": combo_id, "amount": combo_amt, "export_tag": combo_tag},
            "goal": (
                f"In window '{window_title}', complete the end-to-end ERP workflow: select 'Orders' tab, "
                f"submit approved order '{combo_id}' with Amount '{combo_amt}' (ensure 'chkApprove' is On), "
                f"then select 'Export' tab and export report with tag '{combo_tag}'. Reply FINAL: DONE."
            ),
            "verify": lambda _ans, _tr, oid=combo_id, amt=combo_amt, tag=combo_tag: _check_order(oid, amt, True) and _check_export(tag),
        },
    ]


def run_gui_round(
    name: str,
    variant: str,
    work_dir: Path,
    state_dir: Path,
    url: str,
    use_memory: bool,
) -> dict[str, Any]:
    out_dir = work_dir / f"gui_{variant}"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    tot_swm_calls = 0
    tot_swm_hits = 0
    t0 = time.perf_counter()

    with FastlyDeskProcess(out_dir) as app:
        tasks = build_gui_tasks(app.title, out_dir, variant=variant)
        client = FastlyClient(base_url=url, timeout=180.0, max_loop_passes=1)
        bps = ("pc_control", "windows_dev") if use_memory else ()
        runner = AgentRunner(
            out_dir,
            state_dir,
            client,
            allow_desktop_input=True,
            max_steps=12,
            blueprints=bps,
        )
        try:
            for task in tasks:
                res = runner.run_task(
                    task["goal"],
                    task_id=task["id"],
                    verifier=task["verify"],
                    use_memory=use_memory,
                    learn=True,
                    max_tokens=384,
                )
                tot_swm_calls += res.swm_skill_calls
                tot_swm_hits += res.swm_skill_hits
                results.append({
                    "id": task["id"],
                    "success": res.success,
                    "steps": res.steps,
                    "duration_s": round(res.duration_s, 3),
                    "prompt_tokens": res.prompt_tokens,
                    "cached_tokens": res.cached_tokens,
                    "swm_skill_calls": res.swm_skill_calls,
                    "swm_skill_hits": res.swm_skill_hits,
                    "answer": res.answer[:160],
                })
                print(
                    f"[PC-{name}] {task['id']}: ok={res.success} steps={res.steps} {res.duration_s:.2f}s "
                    f"swm={res.swm_skill_hits}/{res.swm_skill_calls}",
                    flush=True,
                )
            swm_stats = runner.swm.stats()
        finally:
            runner.close()

    ok_cnt = sum(1 for r in results if r["success"])
    return {
        "round": name,
        "solved": f"{ok_cnt}/{len(results)}",
        "solve_rate": round(ok_cnt / len(results), 3),
        "total_steps": sum(r["steps"] for r in results),
        "total_s": round(time.perf_counter() - t0, 2),
        "swm_skill_calls": tot_swm_calls,
        "swm_skill_hits": tot_swm_hits,
        "swm_stats": swm_stats,
        "tasks": results,
    }


def smoke_gui(work_dir: Path) -> dict[str, Any]:
    """Verify native WinForms launch + real UIA semantic control + clean teardown without an LLM."""
    out_dir = work_dir / "smoke_gui"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with FastlyDeskProcess(out_dir) as app:
        dt = DesktopTools(out_dir / "shots", allow_input=True)
        insp = dt.uia_inspect(app.title, max_items=40)
        assert insp.get("ok"), insp
        r1 = dt.uia_action(app.title, "txtOrderId", action="set_value", value="ORD-SMOKE")
        r2 = dt.uia_action(app.title, "txtAmount", action="set_value", value="250")
        r3 = dt.uia_action(app.title, "chkApprove", action="toggle")
        r4 = dt.uia_action(app.title, "btnSubmitOrder", action="invoke")
        r5 = dt.uia_action(app.title, "txtOrderStatus", action="read")
        order_json = _read_json_safe(out_dir / "order_result.json")
        return {
            "ok": all(x.get("ok") for x in (r1, r2, r3, r4, r5)) and order_json.get("order_id") == "ORD-SMOKE",
            "window": app.title,
            "controls_seen": len(insp.get("elements", [])),
            "status_readback": (r5.get("control") or {}).get("value"),
            "order_json": order_json,
        }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:18241/v1")
    ap.add_argument("--work-dir", type=Path, default=ROOT / "eval_pc_tmp")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--smoke-gui", action="store_true")
    args = ap.parse_args()

    if args.smoke_gui:
        res = smoke_gui(args.work_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    state_dir = args.work_dir / "state"
    if state_dir.exists():
        shutil.rmtree(state_dir)

    cold = run_gui_round("COLD", "cold", args.work_dir, state_dir, args.url, use_memory=False)
    warm = run_gui_round("WARM", "warm", args.work_dir, state_dir, args.url, use_memory=True)
    report = {"cold": cold, "warm": warm}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

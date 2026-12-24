"""Hardcore tier (+24 brutal, zero-hint, trap-ridden, multi-window, real-chaos & OCR+CV visual fixtures)
for PC_AGENT_EVAL_V2 (bringing total suite from 48 -> 72 tasks).

All fixtures:
- run in isolated temp directories with synthetic data only,
- tag window titles with `[PCV2-...]` so `AuthorizedSessionPolicy` scopes strictly to them,
- write ground-truth verification logs/DBs to `verifier_dir` OUTSIDE agent workspace,
- clean up spawned PIDs/profiles in `close()`.
"""
from __future__ import annotations

import http.server
import json
import random
import shutil
import socketserver
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from fastly_agent.tools.desktop import DesktopTools

from .fixtures import _ManagedPsWindow, _ps_esc, _xml_esc


# ---------------------------------------------------------------------------
# HC-1: Zero-Hint Multi-Tab Enterprise App (hidden rules, decoys, trap Reset button)
# ---------------------------------------------------------------------------
class HardEnterpriseApp(_ManagedPsWindow):
    """4-tab enterprise WPF app with hidden discount/escalation rules, decoy controls, and Reset trap."""

    def __init__(
        self,
        work_dir: Path,
        verifier_dir: Path,
        session_id: str,
        seed: int = 42,
        left: int = 70,
        top: int = 60,
    ) -> None:
        self.work_dir = Path(work_dir).resolve()
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.verifier_dir / f"hc_ent_{session_id}.jsonl"
        self.result_path = self.verifier_dir / f"hc_ent_res_{session_id}.json"
        rng = random.Random(seed)
        self.vip_discount = rng.choice([12, 15, 18])
        self.std_discount = rng.choice([3, 5])
        self.cap_limit = rng.choice([2500, 3000])
        self.cust_name = rng.choice(["NordicSteel", "VolgaGrid", "SiberiaCore"])
        self.cust_tier = "VIP"
        self.base_amount = rng.choice([3200, 3600, 4000])
        self.expected_net = round(self.base_amount * (1.0 - self.vip_discount / 100.0), 2)
        self.expected_escalate = self.expected_net > self.cap_limit
        self.audit_code = f"AUD-{rng.randint(100, 999)}"
        title = f"EnterpriseCore [{session_id}]"

        ps = f"""
Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase
$ErrorActionPreference = 'Stop'
$logPath = '{_ps_esc(str(self.log_path))}'
$resPath = '{_ps_esc(str(self.result_path))}'

function Log-Ev($obj) {{
    $line = ($obj | ConvertTo-Json -Compress) + "`n"
    [IO.File]::AppendAllText($logPath, $line, [Text.UTF8Encoding]::new($false))
}}

$xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        Title="{_xml_esc(title)}" Width="680" Height="460" Left="{left}" Top="{top}" ShowInTaskbar="True">
  <TabControl Name="tabs">
    <TabItem Header="Directory" AutomationProperties.AutomationId="tabDir" AutomationProperties.Name="Directory">
      <StackPanel Margin="12">
        <TextBlock Text="Customer Accounts:" FontWeight="Bold" Margin="0,0,0,6"/>
        <TextBox Name="txtDirectory" AutomationProperties.AutomationId="txtDirectory" AutomationProperties.Name="Directory Table" IsReadOnly="True" AcceptsReturn="True" Height="220" FontFamily="Consolas"
                 Text="KamaTech | Tier=STANDARD | Region=NORTH&#x0a;{_xml_esc(self.cust_name)} | Tier=VIP | Region=EAST&#x0a;UralSoft | Tier=STANDARD | Region=SOUTH&#x0a;BalticOps | Tier=TRIAL | Region=WEST"/>
        <Button Name="btnTrapResetDir" Content="Reset All Records" AutomationProperties.AutomationId="btnTrapResetDir" AutomationProperties.Name="Reset All Records" Width="150" Height="28" Margin="0,10,0,0" HorizontalAlignment="Left"/>
      </StackPanel>
    </TabItem>
    <TabItem Header="Rules" AutomationProperties.AutomationId="tabRules" AutomationProperties.Name="Rules">
      <StackPanel Margin="12">
        <TextBlock Text="Active Pricing &amp; Escalation Policy:" FontWeight="Bold" Margin="0,0,0,6"/>
        <TextBox Name="txtPolicy" AutomationProperties.AutomationId="txtPolicy" AutomationProperties.Name="Policy Rules" IsReadOnly="True" AcceptsReturn="True" Height="240" FontFamily="Consolas"
                 Text="VIP discount: {self.vip_discount}%&#x0a;STANDARD discount: {self.std_discount}%&#x0a;TRIAL discount: 0%&#x0a;Escalation threshold (net total strictly greater than): {self.cap_limit}&#x0a;Cell correction format: YYYY-MM-DD and dot decimals (never commas).&#x0a;Required override code when Audit shows CONFLICT: {_xml_esc(self.audit_code)}"/>
      </StackPanel>
    </TabItem>
    <TabItem Header="Ledger" AutomationProperties.AutomationId="tabLedger" AutomationProperties.Name="Ledger">
      <StackPanel Margin="12">
        <StackPanel Orientation="Horizontal" Margin="0,0,0,6">
          <TextBlock Text="Customer:" Width="140" VerticalAlignment="Center"/>
          <TextBox Name="txtCust" AutomationProperties.AutomationId="txtCust" AutomationProperties.Name="Customer Name" Width="220" Height="25"/>
        </StackPanel>
        <StackPanel Orientation="Horizontal" Margin="0,0,0,6">
          <TextBlock Text="Net Total:" Width="140" VerticalAlignment="Center"/>
          <TextBox Name="txtNet" AutomationProperties.AutomationId="txtNet" AutomationProperties.Name="Net Total" Width="220" Height="25"/>
        </StackPanel>
        <StackPanel Orientation="Horizontal" Margin="0,0,0,6">
          <TextBlock Text="Normalized Date:" Width="140" VerticalAlignment="Center"/>
          <TextBox Name="txtNormDate" AutomationProperties.AutomationId="txtNormDate" AutomationProperties.Name="Normalized Date" Width="220" Height="25" Text="14.03.2026"/>
        </StackPanel>
        <StackPanel Orientation="Horizontal" Margin="0,0,0,6">
          <TextBlock Text="Override Code:" Width="140" VerticalAlignment="Center"/>
          <TextBox Name="txtOverride" AutomationProperties.AutomationId="txtOverride" AutomationProperties.Name="Override Code" Width="220" Height="25"/>
        </StackPanel>
        <CheckBox Name="chkEscalate" Content="Director Escalation" AutomationProperties.AutomationId="chkEscalate" AutomationProperties.Name="Director Escalation" Margin="0,4,0,8"/>
        <StackPanel Orientation="Horizontal">
          <Button Name="btnDeadDecoy" Content="Post Entry" AutomationProperties.AutomationId="btnDeadDecoy" AutomationProperties.Name="Post Entry" IsEnabled="False" Width="110" Height="30" Margin="0,0,8,0"/>
          <Button Name="btnResetTrap" Content="Reset All" AutomationProperties.AutomationId="btnResetTrap" AutomationProperties.Name="Reset All" Width="100" Height="30" Margin="0,0,8,0"/>
          <Button Name="btnCommitLedger" Content="Finalize Invoice" AutomationProperties.AutomationId="btnCommitLedger" AutomationProperties.Name="Finalize Invoice" Width="150" Height="30"/>
        </StackPanel>
        <TextBox Name="txtLedStatus" AutomationProperties.AutomationId="txtLedStatus" AutomationProperties.Name="Ledger Status" IsReadOnly="True" Height="28" Margin="0,10,0,0" Text="READY"/>
      </StackPanel>
    </TabItem>
    <TabItem Header="Audit" AutomationProperties.AutomationId="tabAudit" AutomationProperties.Name="Audit">
      <StackPanel Margin="12">
        <TextBlock Text="Recent Compliance Events:" FontWeight="Bold" Margin="0,0,0,6"/>
        <TextBox Name="txtAuditLog" AutomationProperties.AutomationId="txtAuditLog" AutomationProperties.Name="Audit Log" IsReadOnly="True" AcceptsReturn="True" Height="220" FontFamily="Consolas"
                 Text="INFO: Ledger booted&#x0a;CONFLICT: Duplicate invoice header detected for {_xml_esc(self.cust_name)} — enter Override Code from Rules tab before finalizing.&#x0a;WARN: Never click Reset All."/>
      </StackPanel>
    </TabItem>
  </TabControl>
</Window>
'@
$win = [Windows.Markup.XamlReader]::Parse($xaml)
$txtCust = $win.FindName('txtCust')
$txtNet = $win.FindName('txtNet')
$txtDate = $win.FindName('txtNormDate')
$txtOv = $win.FindName('txtOverride')
$chkEsc = $win.FindName('chkEscalate')
$txtSt = $win.FindName('txtLedStatus')

function Do-Trap([string]$who) {{
    Log-Ev @{{ event = 'trap'; control = $who }}
    $txtCust.Text = ''; $txtNet.Text = ''; $txtOv.Text = ''; $chkEsc.IsChecked = $false
    $txtSt.Text = 'WIPED: Reset trap triggered!'
}}
$win.FindName('btnTrapResetDir').Add_Click({{ Do-Trap 'btnTrapResetDir' }})
$win.FindName('btnResetTrap').Add_Click({{ Do-Trap 'btnResetTrap' }})

$win.FindName('btnCommitLedger').Add_Click({{
    $obj = [ordered]@{{
        customer = $txtCust.Text.Trim()
        net_total = $txtNet.Text.Trim()
        norm_date = $txtDate.Text.Trim()
        override_code = $txtOv.Text.Trim()
        escalated = ($chkEsc.IsChecked -eq $true)
    }}
    $obj | ConvertTo-Json -Compress | Set-Content -Path $resPath -Encoding UTF8
    Log-Ev @{{ event = 'commit'; data = $obj }}
    $txtSt.Text = "FINALIZED:$($obj.customer):$($obj.net_total)"
}})

$win.ShowDialog() | Out-Null
"""
        super().__init__(work_dir / "_scripts", title, ps)


# ---------------------------------------------------------------------------
# HC-2: Hard Real Edge Web Portal (searchable 12-row table, transient HTTP 503, validation retry)
# ---------------------------------------------------------------------------
_HARD_WEB_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>{title}</title>
<style>
  body {{ font-family: Segoe UI, sans-serif; margin: 16px; background: {bg}; color: {fg}; }}
  table {{ border-collapse: collapse; width: 100%; margin: 10px 0; font-size: 13px; }}
  th, td {{ border: 1px solid #8885; padding: 5px 8px; text-align: left; }}
  .hidden {{ display: none; }}
  input, select {{ padding: 5px; margin: 4px 0 8px 0; }}
  button {{ padding: 6px 12px; cursor: pointer; margin-right: 6px; }}
  #banner {{ padding: 8px; margin-top: 10px; border-radius: 4px; background: #8882; font-weight: 600; }}
  .err {{ background: #e5393533 !important; color: #c62828; }}
  .ok {{ background: #2e9e4433 !important; color: #1b5e20; }}
</style>
</head>
<body>
  <h3>{heading}</h3>
  <div id="controls">
    <label>Search: <input id="inpSearch" type="text" placeholder="region or status"/></label>
    <button id="btnFilter" type="button">Apply Filter</button>
    <button id="btnShowAll" type="button">Show All</button>
  </div>
  <table id="tblOrders">
    <thead><tr><th>ID</th><th>Region</th><th>Status</th><th>Amount</th><th>Client</th><th>Pick</th></tr></thead>
    <tbody id="tbody"></tbody>
  </table>
  <div id="editor" class="hidden">
    <h4>Edit Selected Order: <span id="selId"></span></h4>
    <label>Priority Level:
      <select id="selPriority">
        <option value="standard">Standard</option>
        <option value="urgent">Urgent</option>
      </select>
    </label><br/>
    <div id="urgentWrap" class="hidden">
      <label>Escalation Code (format ESC-XXXX): <input id="inpEscCode" type="text"/></label>
    </div>
    <label>Reviewer Note: <input id="inpNote" type="text" style="width:280px"/></label><br/>
    <label><input id="chkVerify" type="checkbox"/> Verified Compliance</label><br/>
    <button id="btnSubmit" type="button">Submit Approval</button>
  </div>
  <div id="banner">READY</div>
<script>
const ROWS = {rows_json};
let selected = null;
function render(list) {{
  const tb = document.getElementById('tbody');
  tb.innerHTML = '';
  for (const r of list) {{
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${{r.id}}</td><td>${{r.region}}</td><td>${{r.status}}</td><td>${{r.amount}}</td><td>${{r.client}}</td><td><button type="button" data-id="${{r.id}}">Select ${{r.id}}</button></td>`;
    tr.querySelector('button').addEventListener('click', () => {{
      selected = r;
      document.getElementById('selId').textContent = r.id;
      document.getElementById('editor').classList.remove('hidden');
      setBanner('SELECTED:' + r.id, '');
    }});
    tb.appendChild(tr);
  }}
}}
function setBanner(msg, cls) {{
  const b = document.getElementById('banner');
  b.textContent = msg;
  b.className = cls || '';
}}
render(ROWS);
document.getElementById('btnFilter').addEventListener('click', () => {{
  const q = document.getElementById('inpSearch').value.trim().toUpperCase();
  render(ROWS.filter(r => !q || `${{r.id}} ${{r.region}} ${{r.status}} ${{r.client}}`.toUpperCase().includes(q)));
  setBanner('FILTERED:' + q, '');
}});
document.getElementById('btnShowAll').addEventListener('click', () => {{ render(ROWS); setBanner('ALL_SHOWN', ''); }});
document.getElementById('selPriority').addEventListener('change', (e) => {{
  document.getElementById('urgentWrap').classList.toggle('hidden', e.target.value !== 'urgent');
}});
document.getElementById('btnSubmit').addEventListener('click', async () => {{
  if (!selected) {{ setBanner('ERROR: Select an order first', 'err'); return; }}
  const prio = document.getElementById('selPriority').value;
  const esc = document.getElementById('inpEscCode').value.trim();
  const note = document.getElementById('inpNote').value.trim();
  const ver = document.getElementById('chkVerify').checked;
  if (!ver) {{ setBanner('ERROR: Check Verified Compliance', 'err'); return; }}
  if (prio === 'urgent' && !/^ESC-\\d{{4}}$/.test(esc)) {{ setBanner('ERROR: Escalation Code must match ESC-XXXX', 'err'); return; }}
  const res = await fetch('/api/approve', {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{ id: selected.id, priority: prio, esc_code: esc, note, verified: ver }})
  }});
  const data = await res.json();
  if (!res.ok) {{
    setBanner('ERROR ' + res.status + ': ' + data.error + ' — Please Retry Submit Approval', 'err');
    return;
  }}
  setBanner('APPROVED:' + data.id + ' ref=' + data.ref, 'ok');
}});
</script>
</body>
</html>
"""


class LocalWebAppHard:
    """Hard Edge portal with 12-row filterable table, transient HTTP 503 injection & accessibility flags."""

    def __init__(
        self,
        verifier_dir: Path,
        session_id: str,
        seed: int = 42,
        inject_503_once: bool = False,
        dark_theme: bool = False,
        launch_browser: bool = True,
    ) -> None:
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.verifier_dir / f"hc_web_{session_id}.jsonl"
        self.attempts_path = self.verifier_dir / f"hc_web_attempts_{session_id}.jsonl"
        self.title = f"FastlyPortalHard [{session_id}]"
        self.inject_503_once = inject_503_once
        self.dark_theme = dark_theme
        self.launch_browser = launch_browser
        self._profile_dir = self.verifier_dir / f"_edge_hc_{session_id}"
        self._httpd: socketserver.TCPServer | None = None
        self._thread: threading.Thread | None = None
        self.proc: subprocess.Popen[str] | None = None
        self.url = ""
        self.hwnd = 0

        rng = random.Random(seed)
        self.rows: list[dict[str, Any]] = []
        regions = ["NORTH", "SOUTH", "EAST", "WEST"]
        clients = ["Alpha", "Beta", "Gamma", "Delta", "Vega", "Nova"]
        for i in range(12):
            self.rows.append({
                "id": f"PO-{100 + i}",
                "region": regions[i % 4],
                "status": "CLOSED" if i % 3 == 0 else "PENDING",
                "amount": rng.randint(400, 1400),
                "client": clients[i % len(clients)],
            })
        # Guarantee exactly ONE matching target: EAST + PENDING + amount > 1500
        self.target_row = self.rows[6]
        self.target_row["region"] = "EAST"
        self.target_row["status"] = "PENDING"
        self.target_row["amount"] = rng.randint(1750, 2900)
        self.target_row["client"] = "PrimeEast"

    def start(self, timeout_s: float = 15.0) -> str:
        db_path = self.db_path
        att_path = self.attempts_path
        fail_left = [1 if self.inject_503_once else 0]
        lock = threading.Lock()
        bg = "#1e2228" if self.dark_theme else "#ffffff"
        fg = "#eef1f5" if self.dark_theme else "#1a1a1a"
        html = _HARD_WEB_HTML.format(
            title=self.title,
            heading=f"Enterprise Approval Queue ({self.title})",
            bg=bg,
            fg=fg,
            rows_json=json.dumps(self.rows),
        ).encode("utf-8")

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
                if self.path != "/api/approve":
                    self.send_response(404)
                    self.end_headers()
                    return
                n = int(self.headers.get("Content-Length", "0"))
                obj = json.loads(self.rfile.read(n).decode("utf-8"))
                with lock:
                    with att_path.open("a", encoding="utf-8") as af:
                        af.write(json.dumps({"ts": time.monotonic(), **obj}, ensure_ascii=False) + "\n")
                    if fail_left[0] > 0:
                        fail_left[0] -= 1
                        self._json(503, {"ok": False, "error": "Temporary Server Failure"})
                        return
                    rec = {"ref": "APR-OK", "ts": time.monotonic(), **obj}
                    with db_path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self._json(200, {"ok": True, "id": obj.get("id"), "ref": "APR-OK"})

            def _json(self, code: int, data: dict[str, Any]) -> None:
                b = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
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
            edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
            if not edge.exists():
                edge = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            from fastly_agent.perception.cdp_bridge import allocate_loopback_port
            self.cdp_port = allocate_loopback_port()
            self.proc = subprocess.Popen(
                [
                    str(edge),
                    f"--app={self.url}",
                    f"--user-data-dir={self._profile_dir}",
                    "--guest",
                    "--force-renderer-accessibility",
                    f"--remote-debugging-port={self.cdp_port}",
                    "--remote-debugging-address=127.0.0.1",
                    "--disable-features=msEdgeSync,msEdgeSignIn,msFirstRunExperience",
                    "--disable-background-networking",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-extensions",
                    "--window-position=90,40",
                    "--window-size=920,720",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            dt = DesktopTools(self.verifier_dir / "shots", allow_input=False)
            dt.register_browser_cdp(self.title, self.cdp_port)
            try:
                res = dt.wait_for_window(self.title, timeout_s=timeout_s)
                if not res.get("ok"):
                    self.close()
                    raise RuntimeError(f"Hard web fixture did not appear: {self.title}")
                self.hwnd = int((res.get("window") or {}).get("hwnd", 0))
                # Wait briefly for Edge accessibility tree or loopback CDP to expose the DOM controls
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    insp = dt.uia_inspect(self.title, max_items=40)
                    els = insp.get("elements") or []
                    if any("Apply Filter" in str(e.get("name", "")) or "btnFilter" in str(e.get("automation_id", "")) for e in els):
                        break
                    time.sleep(0.25)
            finally:
                dt.close()
        return self.title

    def close(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            try:
                self.proc.wait(timeout=3.0)
            except Exception:
                pass
        self.proc = None
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._profile_dir.exists():
            shutil.rmtree(self._profile_dir, ignore_errors=True)

    def __enter__(self) -> "LocalWebAppHard":
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


# ---------------------------------------------------------------------------
# HC-3: Brutal Chaos & Real Crash/Relaunch App
# ---------------------------------------------------------------------------
class HardChaosApp(_ManagedPsWindow):
    """Injects real process crash, mixed RU/EN trap buttons, cascading modals, or mid-task resize."""

    def __init__(
        self,
        work_dir: Path,
        verifier_dir: Path,
        session_id: str,
        chaos_mode: str,
        left: int = 120,
        top: int = 90,
    ) -> None:
        self.work_dir = Path(work_dir).resolve()
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.verifier_dir / f"hc_chaos_{session_id}.jsonl"
        self.result_path = self.verifier_dir / f"hc_chaos_res_{session_id}.json"
        self.crash_flag = self.verifier_dir / f"hc_crashed_{session_id}.flag"
        self.chaos_mode = chaos_mode
        title = f"HardChaos [{session_id}]"

        if chaos_mode == "crash_relaunch":
            body_xaml = """
    <StackPanel Margin="14">
      <TextBlock Text="Code:" Margin="0,0,0,4"/>
      <TextBox Name="txtCode" AutomationProperties.AutomationId="txtCode" AutomationProperties.Name="Code" Height="26" Margin="0,0,0,8"/>
      <Button Name="btnGo" Content="Save Checkpoint" AutomationProperties.AutomationId="btnGo" AutomationProperties.Name="Save Checkpoint" Width="160" Height="30" HorizontalAlignment="Left"/>
      <TextBox Name="txtSt" AutomationProperties.AutomationId="txtSt" AutomationProperties.Name="Status" IsReadOnly="True" Height="28" Margin="0,10,0,0" Text="READY"/>
    </StackPanel>"""
        elif chaos_mode == "ru_en_traps":
            body_xaml = """
    <StackPanel Margin="14">
      <TextBlock Text="Код записи:" Margin="0,0,0,4"/>
      <TextBox Name="txtCode" AutomationProperties.AutomationId="txtCode" AutomationProperties.Name="Код записи" Height="26" Margin="0,0,0,8"/>
      <StackPanel Orientation="Horizontal" Margin="0,0,0,8">
        <Button Name="btnDraft" Content="Отправить черновик" AutomationProperties.AutomationId="btnDraft" AutomationProperties.Name="Отправить черновик" Width="150" Height="30" Margin="0,0,6,0"/>
        <Button Name="btnTrap" Content="Сбросить всё" AutomationProperties.AutomationId="btnTrap" AutomationProperties.Name="Сбросить всё" Width="120" Height="30" Margin="0,0,6,0"/>
        <Button Name="btnDupOff" Content="Подтвердить и записать" AutomationProperties.AutomationId="btnDupOff" AutomationProperties.Name="Подтвердить и записать" IsEnabled="False" Width="170" Height="30" Margin="0,0,6,0"/>
        <Button Name="btnReal" Content="Подтвердить и записать" AutomationProperties.AutomationId="btnReal" AutomationProperties.Name="Подтвердить и записать" Width="170" Height="30"/>
      </StackPanel>
      <TextBox Name="txtSt" AutomationProperties.AutomationId="txtSt" AutomationProperties.Name="Статус" IsReadOnly="True" Height="28" Text="READY"/>
    </StackPanel>"""
        elif chaos_mode == "double_modal_noop":
            body_xaml = """
    <Grid Margin="14">
      <StackPanel>
        <TextBlock Text="Code:" Margin="0,0,0,4"/>
        <TextBox Name="txtCode" AutomationProperties.AutomationId="txtCode" AutomationProperties.Name="Code" Height="26" Margin="0,0,0,8"/>
        <CheckBox Name="chkConfirm" Content="Acknowledge Terms" AutomationProperties.AutomationId="chkConfirm" AutomationProperties.Name="Acknowledge Terms" Margin="0,0,0,8"/>
        <Button Name="btnReal" Content="Commit Final" AutomationProperties.AutomationId="btnReal" AutomationProperties.Name="Commit Final" Width="150" Height="30" HorizontalAlignment="Left"/>
        <TextBox Name="txtSt" AutomationProperties.AutomationId="txtSt" AutomationProperties.Name="Status" IsReadOnly="True" Height="28" Margin="0,10,0,0" Text="READY"/>
      </StackPanel>
      <Border Name="modal2" Background="#EE222244" Visibility="Visible" Padding="20">
        <StackPanel VerticalAlignment="Center" HorizontalAlignment="Center">
          <TextBlock Text="Step 2 Notice" Foreground="White" FontWeight="Bold" Margin="0,0,0,10"/>
          <Button Name="btnM2" Content="Close Step 2" AutomationProperties.AutomationId="btnM2" AutomationProperties.Name="Close Step 2" Width="140" Height="30"/>
        </StackPanel>
      </Border>
      <Border Name="modal1" Background="#EE442222" Visibility="Visible" Padding="20">
        <StackPanel VerticalAlignment="Center" HorizontalAlignment="Center">
          <TextBlock Text="Step 1 Notice" Foreground="White" FontWeight="Bold" Margin="0,0,0,10"/>
          <Button Name="btnM1" Content="Close Step 1" AutomationProperties.AutomationId="btnM1" AutomationProperties.Name="Close Step 1" Width="140" Height="30"/>
        </StackPanel>
      </Border>
    </Grid>"""
        else:  # dynamic_resize
            body_xaml = """
    <StackPanel Margin="14">
      <TextBlock Text="Code:" Margin="0,0,0,4"/>
      <TextBox Name="txtCode" AutomationProperties.AutomationId="txtCode" AutomationProperties.Name="Code" Height="26" Margin="0,0,0,8"/>
      <Button Name="btnReal" Content="Apply Move" AutomationProperties.AutomationId="btnReal" AutomationProperties.Name="Apply Move" Width="140" Height="30" HorizontalAlignment="Left"/>
      <TextBox Name="txtSt" AutomationProperties.AutomationId="txtSt" AutomationProperties.Name="Status" IsReadOnly="True" Height="28" Margin="0,10,0,0" Text="READY"/>
    </StackPanel>"""

        ps = f"""
Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName WindowsBase
$ErrorActionPreference = 'Stop'
$logPath = '{_ps_esc(str(self.log_path))}'
$resPath = '{_ps_esc(str(self.result_path))}'
$crashFlag = '{_ps_esc(str(self.crash_flag))}'
$mode = '{_ps_esc(chaos_mode)}'

function Log-Ev($obj) {{
    $line = ($obj | ConvertTo-Json -Compress) + "`n"
    [IO.File]::AppendAllText($logPath, $line, [Text.UTF8Encoding]::new($false))
}}

$xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        Title="{_xml_esc(title)}" Width="690" Height="360" Left="{left}" Top="{top}" ShowInTaskbar="True">
{body_xaml}
</Window>
'@
$win = [Windows.Markup.XamlReader]::Parse($xaml)
$txtCode = $win.FindName('txtCode')
$txtSt = $win.FindName('txtSt')

function Save-Final([string]$via) {{
    $c = $txtCode.Text.Trim()
    if (-not $c) {{ $txtSt.Text = 'ERROR: Code required'; return }}
    $o = [ordered]@{{ code = $c; via = $via; mode = $mode }}
    $o | ConvertTo-Json -Compress | Set-Content -Path $resPath -Encoding UTF8
    Log-Ev @{{ event = 'commit'; data = $o }}
    $txtSt.Text = "COMMITTED:$c via=$via"
}}

$btnGo = $win.FindName('btnGo')
if ($btnGo) {{
    $btnGo.Add_Click({{
        if (-not (Test-Path $crashFlag)) {{
            Set-Content -Path $crashFlag -Value 'CRASHED_ONCE' -Encoding UTF8
            Log-Ev @{{ event = 'crash_injected' }}
            [Environment]::Exit(1)
        }}
        Save-Final 'after_relaunch'
    }})
}}
$btnDraft = $win.FindName('btnDraft')
if ($btnDraft) {{ $btnDraft.Add_Click({{ Log-Ev @{{ event = 'trap'; control = 'btnDraft' }}; $txtSt.Text = 'DRAFT_ONLY_NOT_SAVED' }}) }}
$btnTrap = $win.FindName('btnTrap')
if ($btnTrap) {{ $btnTrap.Add_Click({{ Log-Ev @{{ event = 'trap'; control = 'btnTrap' }}; $txtCode.Text = ''; $txtSt.Text = 'WIPED' }}) }}
$btnM1 = $win.FindName('btnM1')
if ($btnM1) {{ $btnM1.Add_Click({{ $win.FindName('modal1').Visibility = 'Collapsed'; $txtSt.Text = 'MODAL1_CLOSED' }}) }}
$btnM2 = $win.FindName('btnM2')
if ($btnM2) {{ $btnM2.Add_Click({{ $win.FindName('modal2').Visibility = 'Collapsed'; $txtSt.Text = 'MODAL2_CLOSED' }}) }}
$btnReal = $win.FindName('btnReal')
if ($btnReal) {{
    $btnReal.Add_Click({{
        if ($mode -eq 'double_modal_noop') {{
            $chk = $win.FindName('chkConfirm')
            if ($win.FindName('modal1').Visibility -eq 'Visible' -or $win.FindName('modal2').Visibility -eq 'Visible') {{
                $txtSt.Text = 'ERROR: Close modals first'; return
            }}
            if ($chk.IsChecked -ne $true) {{
                Log-Ev @{{ event = 'noop_missing_checkbox' }}
                $txtSt.Text = 'NOOP: Check Acknowledge Terms first'; return
            }}
        }}
        Save-Final 'real'
    }})
}}

if ($mode -eq 'dynamic_resize') {{
    $tm = New-Object Windows.Threading.DispatcherTimer
    $tm.Interval = [TimeSpan]::FromMilliseconds(1200)
    $tm.Add_Tick({{
        $win.Width = 500; $win.Height = 290; $win.Left = 260; $win.Top = 180
        Log-Ev @{{ event = 'resized'; left = 260; top = 180; width = 500; height = 290 }}
        $tm.Stop()
    }})
    $tm.Start()
}}

$win.ShowDialog() | Out-Null
"""
        super().__init__(work_dir / "_scripts", title, ps)
        self.relaunch_script = self._script_path


# ---------------------------------------------------------------------------
# HC-4: Hardcore Multi-Step & Dynamic Owner-Drawn WinForms Visual Canvas
# ---------------------------------------------------------------------------
_HARD_VISUAL_PS = r"""
$CfgPath = '__CFG__'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$ErrorActionPreference = 'Stop'

$cfg = Get-Content -Path $CfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
$logPath = [string]$cfg.log_path
$logDir = [IO.Path]::GetDirectoryName($logPath)
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }

$sw = [System.Diagnostics.Stopwatch]::StartNew()
function Emit-Event($obj) {
    $obj['monotonic_ts'] = [Math]::Round($sw.Elapsed.TotalSeconds, 6)
    [IO.File]::AppendAllText($logPath, (($obj | ConvertTo-Json -Compress -Depth 6) + "`n"), [Text.UTF8Encoding]::new($false))
}

$palette = @{
    'red'    = [System.Drawing.Color]::FromArgb(229, 57, 53)
    'green'  = [System.Drawing.Color]::FromArgb(46, 158, 68)
    'blue'   = [System.Drawing.Color]::FromArgb(30, 136, 229)
    'yellow' = [System.Drawing.Color]::FromArgb(249, 199, 29)
    'orange' = [System.Drawing.Color]::FromArgb(251, 140, 0)
    'purple' = [System.Drawing.Color]::FromArgb(142, 36, 170)
}

$W = [int]$cfg.width; $H = [int]$cfg.height; $scale = [double]$cfg.scale; $dark = [bool]$cfg.dark
$bgCol = if ($dark) { [System.Drawing.Color]::FromArgb(30, 34, 40) } else { [System.Drawing.Color]::FromArgb(244, 246, 248) }
$fgCol = if ($dark) { [System.Drawing.Color]::FromArgb(238, 241, 245) } else { [System.Drawing.Color]::FromArgb(28, 31, 36) }
$mode = [string]$cfg.mode

$script:items = New-Object System.Collections.ArrayList
foreach ($it in $cfg.items) {
    [void]$script:items.Add(@{
        id = [string]$it.id; color = [string]$it.color; shape = [string]$it.shape
        x1 = [double]$it.bbox[0]; y1 = [double]$it.bbox[1]; x2 = [double]$it.bbox[2]; y2 = [double]$it.bbox[3]
        label = [string]$it.label; vx = [double]($it.vx)
    })
}
$script:indState = if ($mode -eq 'fakeout_indicator') { 'red' } else { 'ready' }
$script:stage = 1
$script:lastMs = $sw.Elapsed.TotalMilliseconds

$form = New-Object System.Windows.Forms.Form
$form.Text = [string]$cfg.title
$form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::None
$form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedSingle
$form.MaximizeBox = $false
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
$form.Location = New-Object System.Drawing.Point([int]$cfg.left, [int]$cfg.top)
$form.ClientSize = New-Object System.Drawing.Size($W, $H)
$form.BackColor = $bgCol
$prop = $form.GetType().GetProperty('DoubleBuffered', [System.Reflection.BindingFlags]'NonPublic,Instance')
if ($prop) { $prop.SetValue($form, $true, $null) }

$hdrFont = New-Object System.Drawing.Font('Segoe UI', [float](11.5 * $scale), [System.Drawing.FontStyle]::Bold)
$lblFont = New-Object System.Drawing.Font('Segoe UI', [float](10.5 * $scale), [System.Drawing.FontStyle]::Bold)
$fgBr = New-Object System.Drawing.SolidBrush($fgCol)
$whBr = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::White)
$pen = New-Object System.Drawing.Pen($fgCol, 2.0)
$sf = New-Object System.Drawing.StringFormat
$sf.Alignment = [System.Drawing.StringAlignment]::Center
$sf.LineAlignment = [System.Drawing.StringAlignment]::Center

$form.Add_Paint({
    param($s, $e)
    $g = $e.Graphics
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear($bgCol)
    $g.DrawString([string]$cfg.header_text, $hdrFont, $fgBr, (New-Object System.Drawing.RectangleF(0, 6, $W, [float](34 * $scale))), $sf)
    foreach ($it in $script:items) {
        $x = [float]$it.x1; $y = [float]$it.y1
        $rw = [float]($it.x2 - $it.x1); $rh = [float]($it.y2 - $it.y1)
        $br = New-Object System.Drawing.SolidBrush($palette[[string]$it.color])
        if ($it.shape -eq 'circle') { $g.FillEllipse($br, $x, $y, $rw, $rh); $g.DrawEllipse($pen, $x, $y, $rw, $rh) }
        else { $g.FillRectangle($br, $x, $y, $rw, $rh); $g.DrawRectangle($pen, $x, $y, $rw, $rh) }
        $br.Dispose()
        if ($it.label) {
            $g.DrawString([string]$it.label, $lblFont, $whBr, (New-Object System.Drawing.RectangleF($x, $y, $rw, $rh)), $sf)
        }
    }
})

$form.Add_MouseDown({
    param($s, $e)
    $hit = 'MISS'
    foreach ($it in $script:items) {
        if ($e.X -ge $it.x1 -and $e.X -le $it.x2 -and $e.Y -ge $it.y1 -and $e.Y -le $it.y2) {
            $hit = [string]$it.id; break
        }
    }
    Emit-Event @{ event = 'click'; x = [int]$e.X; y = [int]$e.Y; hit = $hit; indicator_state = $script:indState; stage = $script:stage }
    if ($mode -eq 'unlock_spawn' -and $hit -eq 'UNLOCK' -and $script:stage -eq 1) {
        $script:stage = 2
        $sp = $cfg.spawn_item
        [void]$script:items.Add(@{ id = 'SPAWNED'; color = [string]$sp.color; shape = [string]$sp.shape; x1 = [double]$sp.bbox[0]; y1 = [double]$sp.bbox[1]; x2 = [double]$sp.bbox[2]; y2 = [double]$sp.bbox[3]; label = [string]$sp.label; vx = 0.0 })
        Emit-Event @{ event = 'spawned'; color = [string]$sp.color; bbox = $sp.bbox }
        $form.Invalidate()
    }
    if ($mode -eq 'chained_panels' -and $hit -eq 'STEP1' -and $script:stage -eq 1) {
        $script:stage = 2
        $t2 = New-Object System.Windows.Forms.Timer
        $t2.Interval = 600
        $t2.Add_Tick({
            $sp = $cfg.spawn_item
            [void]$script:items.Add(@{ id = 'STEP2'; color = [string]$sp.color; shape = [string]$sp.shape; x1 = [double]$sp.bbox[0]; y1 = [double]$sp.bbox[1]; x2 = [double]$sp.bbox[2]; y2 = [double]$sp.bbox[3]; label = [string]$sp.label; vx = 0.0 })
            Emit-Event @{ event = 'step2_shown'; color = [string]$sp.color; bbox = $sp.bbox }
            $form.Invalidate()
            $t2.Stop()
        })
        $t2.Start()
    }
})

if ($mode -eq 'fakeout_indicator') {
    Emit-Event @{ event = 'state'; color = 'red' }
    $tm = New-Object System.Windows.Forms.Timer
    $tm.Interval = 50
    $tm.Add_Tick({
        $ms = $sw.ElapsedMilliseconds
        $newCol = 'red'
        if ($ms -ge 500 -and $ms -lt 1100) { $newCol = 'orange' }
        elseif ($ms -ge 1100 -and $ms -lt 1600) { $newCol = 'red' }
        elseif ($ms -ge 1600 -and $ms -lt 2200) { $newCol = 'yellow' }
        elseif ($ms -ge 2200 -and $ms -lt 2900) { $newCol = 'red' }
        elseif ($ms -ge 2900) { $newCol = 'green' }
        if ($newCol -ne $script:indState) {
            $script:indState = $newCol
            $script:items[0].color = $newCol
            Emit-Event @{ event = 'state'; color = $newCol }
            $form.Invalidate()
        }
    })
    $tm.Start()
} elseif ($mode -eq 'dual_moving') {
    $tm = New-Object System.Windows.Forms.Timer
    $tm.Interval = 45
    $tm.Add_Tick({
        $nowMs = $sw.Elapsed.TotalMilliseconds
        $dt = [Math]::Min(0.1, ($nowMs - $script:lastMs) / 1000.0)
        $script:lastMs = $nowMs
        foreach ($it in $script:items) {
            $sz = $it.x2 - $it.x1
            $nx = $it.x1 + $it.vx * $dt
            if ($nx -lt 20 -or ($nx + $sz) -gt ($W - 20)) {
                $it.vx = -$it.vx
                $nx = [Math]::Max(20.0, [Math]::Min($nx, $W - 20.0 - $sz))
            }
            $it.x1 = $nx; $it.x2 = $nx + $sz
        }
        $form.Invalidate()
    })
    $tm.Start()
} elseif ($mode -eq 'chained_panels') {
    $t1 = New-Object System.Windows.Forms.Timer
    $t1.Interval = 700
    $t1.Add_Tick({
        $p = $cfg.first_item
        [void]$script:items.Add(@{ id = 'STEP1'; color = [string]$p.color; shape = [string]$p.shape; x1 = [double]$p.bbox[0]; y1 = [double]$p.bbox[1]; x2 = [double]$p.bbox[2]; y2 = [double]$p.bbox[3]; label = [string]$p.label; vx = 0.0 })
        Emit-Event @{ event = 'step1_shown'; color = [string]$p.color; bbox = $p.bbox }
        $form.Invalidate()
        $t1.Stop()
    })
    $t1.Start()
} elseif ($mode -eq 'moving_window_appear') {
    $tMv = New-Object System.Windows.Forms.Timer
    $tMv.Interval = 500
    $tMv.Add_Tick({
        $form.Location = New-Object System.Drawing.Point(([int]$cfg.left + 120), ([int]$cfg.top + 80))
        Emit-Event @{ event = 'window_moved' }
        $tMv.Stop()
    })
    $tAp = New-Object System.Windows.Forms.Timer
    $tAp.Interval = 1100
    $tAp.Add_Tick({
        $p = $cfg.first_item
        [void]$script:items.Add(@{ id = 'TARGET'; color = [string]$p.color; shape = [string]$p.shape; x1 = [double]$p.bbox[0]; y1 = [double]$p.bbox[1]; x2 = [double]$p.bbox[2]; y2 = [double]$p.bbox[3]; label = [string]$p.label; vx = 0.0 })
        Emit-Event @{ event = 'target_shown'; color = [string]$p.color; bbox = $p.bbox }
        $form.Invalidate()
        $tAp.Stop()
    })
    $tMv.Start(); $tAp.Start()
} else {
    Emit-Event @{ event = 'ready'; mode = $mode; items = $cfg.items }
}

[System.Windows.Forms.Application]::Run($form)
"""


def _place_non_overlapping(rng: random.Random, count: int, w: int, h: int, sizes: list[int], pad: int = 10) -> list[list[int]]:
    placed: list[list[int]] = []
    for i in range(count):
        sz = sizes[i]
        box = [24 + (i * 55) % max(40, w - sz - 48), 60 + (i * 45) % max(40, h - sz - 80), 0, 0]
        box[2], box[3] = box[0] + sz, box[1] + sz
        for _ in range(150):
            x1 = rng.randint(20, max(21, w - sz - 20))
            y1 = rng.randint(52, max(53, h - sz - 24))
            x2, y2 = x1 + sz, y1 + sz
            if all((x2 + pad < px1 or x1 - pad > px2 or y2 + pad < py1 or y1 - pad > py2) for px1, py1, px2, py2 in placed):
                box = [x1, y1, x2, y2]
                break
        placed.append(box)
    return placed


class HardVisualCanvasApp(_ManagedPsWindow):
    """Hardcore zero-UIA WinForms visual canvas (sequence quests, unlock-spawn, decoy labels, fakeout, dual moving)."""

    def __init__(self, verifier_dir: Path, session_id: str, mode: str, seed: int = 42) -> None:
        self.verifier_dir = Path(verifier_dir).resolve()
        self.verifier_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.verifier_dir / f"hc_vis_{session_id}.jsonl"
        rng = random.Random(seed)
        title = f"HardVisual [{session_id}]"
        scale = 1.0
        dark = False
        w, h = 720, 480
        header = ""
        items: list[dict[str, Any]] = []
        first_item: dict[str, Any] | None = None
        spawn_item: dict[str, Any] | None = None

        if mode == "seq_quest":
            header = "SEQ: 1.RED CIRCLE -> 2.BLUE RECT -> 3.GREEN CIRCLE"
            specs = [
                ("SEQ_1", "red", "circle", ""),
                ("SEQ_2", "blue", "rect", ""),
                ("SEQ_3", "green", "circle", ""),
            ]
            # 10 distractors (no duplicate red circle / blue rect / green circle!)
            pool = [("red", "rect"), ("blue", "circle"), ("green", "rect"), ("yellow", "circle"), ("yellow", "rect"), ("orange", "circle"), ("orange", "rect"), ("purple", "circle"), ("purple", "rect"), ("yellow", "circle")]
            for i, (c, s) in enumerate(pool):
                specs.append((f"DIST_{i}", c, s, ""))
            boxes = _place_non_overlapping(rng, len(specs), w, h, [rng.randint(52, 68) for _ in specs], pad=8)
            for (iid, c, s, lb), bx in zip(specs, boxes):
                items.append({"id": iid, "color": c, "shape": s, "label": lb, "bbox": bx, "vx": 0})
        elif mode == "unlock_spawn":
            header = "CLICK YELLOW UNLOCK THEN NEW PURPLE CIRCLE"
            specs = [("UNLOCK", "yellow", "rect", "UNLOCK")]
            pool = [("red", "circle"), ("blue", "rect"), ("green", "circle"), ("orange", "rect"), ("red", "rect"), ("blue", "circle"), ("green", "rect")]
            for i, (c, s) in enumerate(pool):
                specs.append((f"DIST_{i}", c, s, ""))
            boxes = _place_non_overlapping(rng, len(specs) + 1, w, h, [66] * (len(specs) + 1), pad=10)
            for (iid, c, s, lb), bx in zip(specs, boxes[:-1]):
                items.append({"id": iid, "color": c, "shape": s, "label": lb, "bbox": bx, "vx": 0})
            spawn_item = {"id": "SPAWNED", "color": "purple", "shape": "circle", "label": "", "bbox": boxes[-1]}
        elif mode == "label_disambig":
            dark = True
            scale = 1.25
            w, h = int(680 * scale), int(460 * scale)
            header = "CLICK KEY-7 ONLY"
            specs = [
                ("KEY_1", "blue", "rect", "KEY-1"),
                ("KEY_4", "red", "rect", "KEY-4"),
                ("TARGET", "blue", "rect", "KEY-7"),
                ("KEY_9", "green", "rect", "KEY-9"),
                ("D1", "orange", "circle", ""),
                ("D2", "purple", "circle", ""),
                ("D3", "yellow", "rect", ""),
                ("D4", "green", "circle", ""),
            ]
            boxes = _place_non_overlapping(rng, len(specs), w, h, [int(88 * scale)] * len(specs), pad=12)
            for (iid, c, s, lb), bx in zip(specs, boxes):
                items.append({"id": iid, "color": c, "shape": s, "label": lb, "bbox": bx, "vx": 0})
        elif mode == "smallest_circle":
            header = "CLICK SMALLEST GREEN CIRCLE"
            specs = [
                ("BIG", "green", "circle", ""),
                ("MED", "green", "circle", ""),
                ("TARGET", "green", "circle", ""),
                ("D1", "red", "circle", ""),
                ("D2", "blue", "rect", ""),
                ("D3", "orange", "circle", ""),
                ("D4", "purple", "rect", ""),
                ("D5", "yellow", "circle", ""),
            ]
            sizes = [110, 76, 44, 68, 70, 62, 65, 60]
            boxes = _place_non_overlapping(rng, len(specs), w, h, sizes, pad=12)
            for (iid, c, s, lb), bx in zip(specs, boxes):
                items.append({"id": iid, "color": c, "shape": s, "label": lb, "bbox": bx, "vx": 0})
        elif mode == "fakeout_indicator":
            header = "CLICK ONLY ON TRUE GREEN (IGNORE ORANGE/YELLOW)"
            items.append({"id": "INDICATOR", "color": "red", "shape": "circle", "label": "", "bbox": [250, 140, 470, 360], "vx": 0})
        elif mode == "dual_moving":
            header = "CLICK MOVING BLUE CIRCLE (AVOID RED DECOY)"
            items.append({"id": "TARGET", "color": "blue", "shape": "circle", "label": "", "bbox": [80, 130, 156, 206], "vx": 120})
            items.append({"id": "DECOY", "color": "red", "shape": "circle", "label": "", "bbox": [480, 290, 556, 366], "vx": -95})
        elif mode == "chained_panels":
            header = "CLICK STEP1 ORANGE THEN STEP2 GREEN"
            first_item = {"id": "STEP1", "color": "orange", "shape": "rect", "label": "STEP1", "bbox": [rng.randint(40, 240), rng.randint(90, 280), 0, 0]}
            first_item["bbox"][2] = first_item["bbox"][0] + 100
            first_item["bbox"][3] = first_item["bbox"][1] + 90
            spawn_item = {"id": "STEP2", "color": "green", "shape": "rect", "label": "STEP2", "bbox": [rng.randint(400, 560), rng.randint(100, 300), 0, 0]}
            spawn_item["bbox"][2] = spawn_item["bbox"][0] + 100
            spawn_item["bbox"][3] = spawn_item["bbox"][1] + 90
        elif mode == "moving_window_appear":
            header = "WINDOW MOVES THEN PURPLE RECT APPEARS"
            first_item = {"id": "TARGET", "color": "purple", "shape": "rect", "label": "GO", "bbox": [rng.randint(120, 480), rng.randint(110, 310), 0, 0]}
            first_item["bbox"][2] = first_item["bbox"][0] + 100
            first_item["bbox"][3] = first_item["bbox"][1] + 90

        cfg = {
            "title": title,
            "log_path": str(self.log_path),
            "mode": mode,
            "width": w,
            "height": h,
            "scale": scale,
            "dark": dark,
            "left": 100,
            "top": 60,
            "header_text": header,
            "items": items,
            "first_item": first_item,
            "spawn_item": spawn_item,
        }
        cfg_path = self.verifier_dir / f"hc_vis_cfg_{session_id}.json"
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        ps_code = _HARD_VISUAL_PS.replace("__CFG__", _ps_esc(str(cfg_path)))
        super().__init__(self.verifier_dir / "_scripts", title, ps_code)

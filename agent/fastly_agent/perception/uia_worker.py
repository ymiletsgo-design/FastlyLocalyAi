"""Persistent background PowerShell UI Automation worker (eliminates cold PS startup per call)."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from typing import Any

_WORKER_PS = r"""
Add-Type -AssemblyName UIAutomationClient
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'Continue'

function Find-TargetWindow([string]$titleFilter, [long]$fgHwnd) {
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $target = $null
    if ($titleFilter) {
        $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
        foreach ($w in $wins) {
            if (([string]$w.Current.Name).IndexOf($titleFilter, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
                $target = $w; break
            }
        }
    } else {
        if ($fgHwnd -ne 0) {
            try { $target = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$fgHwnd) } catch {}
        }
        if (-not $target) { $target = [System.Windows.Automation.AutomationElement]::FocusedElement }
    }
    return $target
}

function Handle-Inspect($req) {
    $target = Find-TargetWindow ([string]$req.window_title) ([long]$req.fg_hwnd)
    if (-not $target) { return @{ ok = $false; error = 'window not found' } }
    $cap = [Math]::Max(1, [Math]::Min([int]$req.max_items, 120))
    $wb = $target.Current.BoundingRectangle
    $ww = if ($wb.Width -gt 0) { [double]$wb.Width } else { 1.0 }
    $wh = if ($wb.Height -gt 0) { [double]$wb.Height } else { 1.0 }
    $items = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    $out = @()
    foreach ($el in $items) {
        try {
            $c = $el.Current
            $ct = $c.ControlType.ProgrammaticName -replace '^ControlType\.',''
            $nm = [string]$c.Name; $aid = [string]$c.AutomationId
            if (-not $nm -and -not $aid) { continue }
            $r = $c.BoundingRectangle
            if ($r.IsEmpty -or $r.Width -le 0 -or $r.Height -le 0) { continue }
            $cx = [int]($r.Left + ($r.Width / 2.0))
            $cy = [int]($r.Top + ($r.Height / 2.0))
            $rx = [Math]::Round((($r.Left + ($r.Width / 2.0)) - $wb.Left) / $ww, 3)
            $ry = [Math]::Round((($r.Top + ($r.Height / 2.0)) - $wb.Top) / $wh, 3)
            $pats = @(); $val = $null; $tstate = $null; $sel = $null
            $pObj = $null
            if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pObj)) { $pats += 'Invoke' }
            $pObj = $null
            if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pObj)) {
                $pats += 'Value'
                if ($c.IsPassword) {
                    $val = '[REDACTED]'
                } else {
                    try { $v = [string]$pObj.Current.Value; $val = $v.Substring(0, [Math]::Min($v.Length, 160)) } catch {}
                }
            }
            $pObj = $null
            if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pObj)) {
                $pats += 'Toggle'
                try { $tstate = [string]$pObj.Current.ToggleState } catch {}
            }
            $pObj = $null
            if ($el.TryGetCurrentPattern([System.Windows.Automation.RangeValuePattern]::Pattern, [ref]$pObj)) {
                $pats += 'RangeValue'
                try { if ($null -eq $val) { $val = [string]$pObj.Current.Value } } catch {}
            }
            $pObj = $null
            if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pObj)) {
                $pats += 'SelectionItem'
                try { $sel = [bool]$pObj.Current.IsSelected } catch {}
            }
            $out += [ordered]@{
                name = $nm.Substring(0, [Math]::Min($nm.Length, 80))
                control_type = $ct
                automation_id = $aid.Substring(0, [Math]::Min($aid.Length, 64))
                rect = @([int]$r.Left, [int]$r.Top, [int]$r.Right, [int]$r.Bottom)
                center = @($cx, $cy)
                rel_pos = @($rx, $ry)
                enabled = [bool]$c.IsEnabled
                patterns = $pats
                value = $val
                toggle_state = $tstate
                selected = $sel
            }
            if ($out.Count -ge $cap) { break }
        } catch {}
    }
    return [ordered]@{
        ok = $true
        window_title = [string]$target.Current.Name
        window_bounds = @([int]$wb.Left, [int]$wb.Top, [int]$wb.Right, [int]$wb.Bottom)
        elements = $out
    }
}

function Handle-Action($req) {
    $target = Find-TargetWindow ([string]$req.window_title) ([long]$req.fg_hwnd)
    if (-not $target) { return @{ ok = $false; error = 'window not found' } }
    $items = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    $q = ([string]$req.query).Trim().ToLowerInvariant()
    $act = [string]$req.action
    $el = $null
    $bestScore = -1
    foreach ($cand in $items) {
        try {
            if (-not $cand.Current.IsEnabled) { continue }
            $nm = ([string]$cand.Current.Name).Trim().ToLowerInvariant()
            $aid = ([string]$cand.Current.AutomationId).Trim().ToLowerInvariant()
            $score = 0
            if ($aid -and $aid -eq $q) { $score = 100 }
            elseif ($nm -and $nm -eq $q) { $score = 80 }
            elseif (($aid -and $aid.Contains($q)) -or ($nm -and $nm.Contains($q))) { $score = 40 }
            else { continue }

            $ctName = $cand.Current.ControlType.ProgrammaticName -replace '^ControlType\.',''
            $tmpP = $null
            if ($act -eq 'invoke') {
                if ($cand.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$tmpP)) { $score += 50 }
                elseif ($cand.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$tmpP)) { $score += 45 }
                elseif ($cand.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$tmpP)) { $score += 45 }
                if ($ctName -in @('Button','Hyperlink','MenuItem','TabItem')) { $score += 15 }
            } elseif ($act -eq 'set_value') {
                if ($cand.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$tmpP)) { $score += 50 }
                if ($cand.TryGetCurrentPattern([System.Windows.Automation.RangeValuePattern]::Pattern, [ref]$tmpP)) { $score += 50 }
                if ($ctName -in @('Edit','ComboBox','Slider')) { $score += 15 }
            } elseif ($act -eq 'toggle') {
                if ($cand.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$tmpP)) { $score += 50 }
                if ($ctName -in @('CheckBox','RadioButton')) { $score += 15 }
            } elseif ($act -eq 'select') {
                if ($cand.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$tmpP)) { $score += 50 }
                if ($ctName -in @('TabItem','ListItem')) { $score += 15 }
            }
            if ($score -gt $bestScore) {
                $bestScore = $score
                $el = $cand
            }
        } catch {}
    }
    if (-not $el) {
        return @{ ok = $false; error = "control not found matching: $($req.query)"; window_title = [string]$target.Current.Name }
    }
    $valStr = [string]$req.value
    try {
        $pObj = $null
        if ($act -eq 'invoke') {
            if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pObj)) { $pObj.Invoke() }
            elseif ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pObj)) { $pObj.Select() }
            elseif ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pObj)) { $pObj.Toggle() }
            else { throw 'Element does not support Invoke/Select/Toggle pattern' }
        } elseif ($act -eq 'set_value') {
            $ecObj = $null
            $ctName = $el.Current.ControlType.ProgrammaticName -replace '^ControlType\.',''
            if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pObj) -and $ctName -ne 'ComboBox') {
                $pObj.SetValue($valStr)
            } elseif ($el.TryGetCurrentPattern([System.Windows.Automation.RangeValuePattern]::Pattern, [ref]$pObj)) {
                $pObj.SetValue([double]$valStr)
            } elseif ($ctName -eq 'ComboBox' -or $el.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$ecObj)) {
                $want = $valStr.Trim().ToLowerInvariant()
                if ($ecObj) { try { $ecObj.Expand(); Start-Sleep -Milliseconds 60 } catch {} }
                $opts = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
                $picked = $false
                foreach ($op in $opts) {
                    $onm = ([string]$op.Current.Name).Trim().ToLowerInvariant()
                    $oaid = ([string]$op.Current.AutomationId).Trim().ToLowerInvariant()
                    if ($onm -eq $want -or $oaid -eq $want -or ($want -and $onm.Contains($want))) {
                        $sp = $null
                        if ($op.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$sp)) {
                            $sp.Select(); $picked = $true; break
                        }
                        $ip = $null
                        if ($op.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
                            $ip.Invoke(); $picked = $true; break
                        }
                    }
                }
                if ($ecObj) { try { $ecObj.Collapse() } catch {} }
                if (-not $picked) {
                    if ($pObj) { $pObj.SetValue($valStr) }
                    else { throw "ComboBox option not found: $valStr" }
                }
            } else {
                $rb = $el.Current.BoundingRectangle
                if ($ctName -eq 'Slider' -and -not $rb.IsEmpty) {
                    throw "Slider does not support RangeValuePattern; use desktop_drag inside rect=[$([int]$rb.Left),$([int]$rb.Top),$([int]$rb.Right),$([int]$rb.Bottom)] instead of repeating LargeIncrement."
                }
                throw 'Element does not support ValuePattern or ComboBox selection'
            }
        } elseif ($act -eq 'toggle') {
            if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pObj)) {
                $want = $valStr.Trim().ToLowerInvariant()
                $cur = ([string]$pObj.Current.ToggleState).ToLowerInvariant()
                if ($want -eq 'on' -or $want -eq 'true' -or $want -eq '1') { if ($cur -ne 'on') { $pObj.Toggle() } }
                elseif ($want -eq 'off' -or $want -eq 'false' -or $want -eq '0') { if ($cur -ne 'off') { $pObj.Toggle() } }
                else { $pObj.Toggle() }
            } else { throw 'Element does not support TogglePattern' }
        } elseif ($act -eq 'select') {
            $ecObj = $null
            $ctName = $el.Current.ControlType.ProgrammaticName -replace '^ControlType\.',''
            if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pObj)) {
                $pObj.Select()
            } elseif (($ctName -eq 'ComboBox' -or $el.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$ecObj)) -and $valStr) {
                $want = $valStr.Trim().ToLowerInvariant()
                if ($ecObj) { try { $ecObj.Expand(); Start-Sleep -Milliseconds 60 } catch {} }
                $opts = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
                $picked = $false
                foreach ($op in $opts) {
                    $onm = ([string]$op.Current.Name).Trim().ToLowerInvariant()
                    if ($onm -eq $want -or $onm.Contains($want)) {
                        $sp = $null
                        if ($op.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$sp)) {
                            $sp.Select(); $picked = $true; break
                        }
                    }
                }
                if ($ecObj) { try { $ecObj.Collapse() } catch {} }
                if (-not $picked) { throw "ComboBox option not found: $valStr" }
            } else { throw 'Element does not support SelectionItemPattern' }
        }
        Start-Sleep -Milliseconds 30
        $pats = @(); $rval = $null; $rtoggle = $null; $rsel = $null
        $pObj = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pObj)) { $pats += 'Invoke' }
        $pObj = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pObj)) {
            $pats += 'Value'
            if ($el.Current.IsPassword) { $rval = '[REDACTED]' }
            else { try { $rval = [string]$pObj.Current.Value } catch {} }
        }
        $pObj = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pObj)) { $pats += 'Toggle'; try { $rtoggle = [string]$pObj.Current.ToggleState } catch {} }
        $pObj = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pObj)) { $pats += 'SelectionItem'; try { $rsel = [bool]$pObj.Current.IsSelected } catch {} }
        $ct = $el.Current.ControlType.ProgrammaticName -replace '^ControlType\.',''
        return [ordered]@{
            ok = $true
            window_title = [string]$target.Current.Name
            action = $act
            control = [ordered]@{
                name = [string]$el.Current.Name
                automation_id = [string]$el.Current.AutomationId
                control_type = $ct
                value = $rval
                toggle_state = $rtoggle
                selected = $rsel
                patterns = $pats
            }
        }
    } catch {
        return @{ ok = $false; error = $_.Exception.Message; window_title = [string]$target.Current.Name; action = $act }
    }
}

Write-Output '{"ready":true}'
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    try {
        $req = $line | ConvertFrom-Json
        if ($req.op -eq 'quit') { break }
        if ($req.op -eq 'inspect') { $res = Handle-Inspect $req }
        elseif ($req.op -eq 'action') { $res = Handle-Action $req }
        else { $res = @{ ok = $false; error = "unknown op: $($req.op)" } }
        $out = $res | ConvertTo-Json -Depth 6 -Compress
        Write-Output $out
    } catch {
        $err = @{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
        Write-Output $err
    }
    [Console]::Out.Flush()
}
"""


class PersistentUiaWorker:
    """Thread-safe persistent PowerShell UIA worker (~25-60ms/call vs ~335ms cold PS startup)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None

    def _ensure_started(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows only")
        if self._proc is not None and self._proc.poll() is None:
            return
        self.close()
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-STA", "-Command", _WORKER_PS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        assert self._proc.stdout is not None
        ready_line = self._proc.stdout.readline().strip()
        if '"ready":true' not in ready_line:
            self.close()
            raise RuntimeError(f"UIA worker failed to start: {ready_line[:160]}")

    def call(self, payload: dict[str, Any], timeout_s: float = 10.0) -> dict[str, Any]:
        with self._lock:
            self._ensure_started()
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
            result_box: list[str] = []

            def reader() -> None:
                assert self._proc is not None and self._proc.stdout is not None
                result_box.append(self._proc.stdout.readline())

            t = threading.Thread(target=reader, daemon=True)
            t.start()
            t.join(timeout=timeout_s)
            if t.is_alive() or not result_box:
                self.close()
                return {"ok": False, "error": "persistent UIA worker timed out"}
            raw = result_box[0].strip()
            if not raw:
                self.close()
                return {"ok": False, "error": "persistent UIA worker returned empty line"}
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("elements"), dict):
                parsed["elements"] = [parsed["elements"]]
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

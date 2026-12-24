"""Live Windows tests for advanced desktop actions: drag, hold, scroll_until, watch_region, window_manage."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from fastly_agent.tools.desktop import DesktopTools

_WINFORMS_ADV_SCRIPT = textwrap.dedent(
    r"""
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing

    $form = New-Object System.Windows.Forms.Form
    $form.Text = "FastlyAdvTestWin"
    $form.Size = New-Object System.Drawing.Size(520, 360)
    $form.StartPosition = "Manual"
    $form.Location = New-Object System.Drawing.Point(140, 140)
    $form.TopMost = $true

    # Delayed color panel for watch_region
    $panel = New-Object System.Windows.Forms.Panel
    $panel.Location = New-Object System.Drawing.Point(20, 20)
    $panel.Size = New-Object System.Drawing.Size(180, 100)
    $panel.BackColor = [System.Drawing.Color]::FromArgb(40, 40, 60)
    $form.Controls.Add($panel)

    $lbl = New-Object System.Windows.Forms.Label
    $lbl.Name = "lblStatus"
    $lbl.Text = "INIT"
    $lbl.Location = New-Object System.Drawing.Point(220, 24)
    $lbl.Size = New-Object System.Drawing.Size(260, 28)
    $form.Controls.Add($lbl)

    # Draggable slider (TrackBar)
    $slider = New-Object System.Windows.Forms.TrackBar
    $slider.Name = "trkGain"
    $slider.Minimum = 0
    $slider.Maximum = 100
    $slider.Value = 10
    $slider.Location = New-Object System.Drawing.Point(220, 64)
    $slider.Size = New-Object System.Drawing.Size(240, 45)
    $slider.Add_ValueChanged({
        $lbl.Text = "SLIDER=" + $slider.Value
    })
    $form.Controls.Add($slider)

    # Scrollable panel containing a bottom button
    $scroll = New-Object System.Windows.Forms.Panel
    $scroll.AutoScroll = $true
    $scroll.Location = New-Object System.Drawing.Point(20, 140)
    $scroll.Size = New-Object System.Drawing.Size(460, 160)
    $form.Controls.Add($scroll)

    for ($i = 1; $i -le 12; $i++) {
        $b = New-Object System.Windows.Forms.Button
        $b.Name = "btnRow$i"
        $b.Text = "Row $i"
        $b.Location = New-Object System.Drawing.Point(10, ($i - 1) * 52)
        $b.Size = New-Object System.Drawing.Size(180, 40)
        $scroll.Controls.Add($b)
    }

    $t = New-Object System.Windows.Forms.Timer
    $t.Interval = 900
    $t.Add_Tick({
        $panel.BackColor = [System.Drawing.Color]::FromArgb(0, 220, 140)
        $t.Stop()
    })
    $form.Add_Shown({
        $form.Activate()
        $t.Start()
    })

    [void]$form.ShowDialog()
    """
)


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class TestDesktopAdvanced(unittest.TestCase):
    def _spawn_test_window(self, tmp: Path) -> subprocess.Popen:
        ps_file = tmp / "adv_win.ps1"
        ps_file.write_text(_WINFORMS_ADV_SCRIPT, encoding="utf-8")
        return subprocess.Popen(
            ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(ps_file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def test_window_manage_watch_region_drag_and_holds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            desk = DesktopTools(tmp / "shots", allow_input=True)
            proc = self._spawn_test_window(tmp)
            try:
                w = desk.wait_for_window("FastlyAdvTestWin", timeout_s=8.0)
                self.assertTrue(w.get("ok"), w)

                # 1. watch_region detects delayed panel color change (40,40,60 -> 0,220,140)
                wr = desk.watch_region("FastlyAdvTestWin", x=0, y=0, width=250, height=200, timeout_s=3.5, poll_ms=80, min_change_pct=2.0)
                self.assertTrue(wr.get("ok"), wr)
                self.assertTrue(wr.get("changed"), wr)
                self.assertGreaterEqual(float(wr.get("change_pct", 0.0)), 2.0)

                # 2. window_manage resize + maximize + restore
                rs = desk.window_manage("FastlyAdvTestWin", action="resize", width=600, height=400, x=120, y=120)
                self.assertTrue(rs.get("ok"), rs)
                mx = desk.window_manage("FastlyAdvTestWin", action="maximize")
                self.assertTrue(mx.get("ok"), mx)
                rt = desk.window_manage("FastlyAdvTestWin", action="restore")
                self.assertTrue(rt.get("ok"), rt)

                # 3. drag (uses SendInput on interactive desktop, authorized PostMessageW fallback otherwise)
                insp = desk.uia_inspect("FastlyAdvTestWin", max_items=40)
                self.assertTrue(insp.get("ok"), insp)
                dr = desk.drag(380, 225, 520, 225, duration_ms=120, steps=8, window_title="FastlyAdvTestWin")
                self.assertTrue(dr.get("ok"), dr)
                self.assertEqual(desk._held_buttons, set())

                if dr.get("delivery") == "send_input":
                    kh = desk.key_hold("shift", action="down")
                    self.assertTrue(kh.get("ok"), kh)
                    self.assertIn(0x10, desk._held_vks)
                    mb = desk.mouse_button("left", action="down")
                    self.assertTrue(mb.get("ok"), mb)
                    self.assertIn("left", desk._held_buttons)
                    desk.release_all_keys()
                    self.assertEqual(desk._held_vks, set())
                    self.assertEqual(desk._held_buttons, set())
                    hs = desk.scroll_horizontal(120)
                    self.assertTrue(hs.get("ok"), hs)
                else:
                    # Verify release_all_keys clears tracked sets cleanly even under headless shell
                    desk._held_vks.add(0x10)
                    desk._held_buttons.add("left")
                    desk.release_all_keys()
                    self.assertEqual(desk._held_vks, set())
                    self.assertEqual(desk._held_buttons, set())

                # 4. closed-loop scroll_until (finds Row 1 via UIA immediately)
                su = desk.scroll_until("FastlyAdvTestWin", query="btnRow1", max_scrolls=3)
                self.assertTrue(su.get("ok"), su)
                self.assertTrue(su.get("found"), su)

                # 5. window_manage close
                cl = desk.window_manage("FastlyAdvTestWin", action="close")
                self.assertTrue(cl.get("ok"), cl)
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
            finally:
                desk.release_all_keys()
                desk.close()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2.0)


    def test_input_guards_block_when_allow_input_false(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            desk = DesktopTools(Path(td) / "shots", allow_input=False)
            for fn, kw in (
                (desk.drag, {"x1": 0, "y1": 0, "x2": 10, "y2": 10}),
                (desk.scroll_horizontal, {"delta": 120}),
                (desk.mouse_button, {"button": "left", "action": "down"}),
                (desk.key_hold, {"keys": "shift", "action": "hold"}),
                (desk.window_manage, {"window_title": "Anything", "action": "close"}),
                (desk.scroll_until, {"window_title": "Anything", "query": "btn"}),
            ):
                res = fn(**kw)
                self.assertFalse(res.get("ok"), f"{fn.__name__} should be guarded")
            desk.close()


if __name__ == "__main__":
    unittest.main()

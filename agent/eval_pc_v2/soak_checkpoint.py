"""Long-running (10-20 min) checkpointed multi-app pipeline evaluation with controlled interrupt & resume."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval_pc_v2.fixtures import (
    FileManagerApp,
    GraphicsEditorApp,
    SpreadsheetApp,
    UnicodeEditorApp,
    build_file_manager_dataset,
    make_sample_image,
    make_synthetic_csv,
    sha256_file,
)
from eval_pc_v2.runner_v2 import HYBRID_GUI_TOOLS, _create_runner, run_verifier_subprocess
from fastly_agent.llm import FastlyClient


def run_checkpoint_soak(
    url: str,
    target_minutes: float = 10.0,
    out_json: Path | None = None,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Run repeated multi-app checkpointed cycles for `target_minutes` with 1 controlled interrupt + resume."""
    base = Path(work_dir) if work_dir else (Path(tempfile.gettempdir()) / "fastly_soak_v2")
    if base.exists():
        shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True, exist_ok=True)
    ckpt_file = base / "checkpoint.json"
    state_dir = base / "state"
    client = FastlyClient(base_url=url, timeout=180.0, max_loop_passes=1)

    t_start = time.monotonic()
    deadline = t_start + max(1.0, float(target_minutes)) * 60.0
    cycles: list[dict[str, Any]] = []
    interrupted_once = False
    resumed_ok = False
    cycle_idx = 0

    while time.monotonic() < deadline or cycle_idx < 2:
        cycle_idx += 1
        cdir = base / f"cycle_{cycle_idx:02d}"
        vdir = base / f"ver_{cycle_idx:02d}"
        cdir.mkdir(parents=True, exist_ok=True)
        vdir.mkdir(parents=True, exist_ok=True)
        seed = 500 + cycle_idx
        sid_fm = f"PCV2-SOAKFM-{cycle_idx}"
        sid_sh = f"PCV2-SOAKSH-{cycle_idx}"
        sid_ed = f"PCV2-SOAKED-{cycle_idx}"

        manifest = build_file_manager_dataset(cdir, seed=seed, count=30)
        csv_p = cdir / "sales.csv"
        clean_rows = make_synthetic_csv(csv_p, seed=seed)
        doc_p = cdir / "doc.txt"
        doc_p.write_text(f"СТАРЫЙ_КОД cycle={cycle_idx}\n", encoding="utf-8")
        orig_doc_h = sha256_file(doc_p)

        # Resume logic after controlled interrupt at cycle 2
        saved_ckpt: dict[str, Any] = {}
        if ckpt_file.exists():
            saved_ckpt = json.loads(ckpt_file.read_text(encoding="utf-8"))
        done_stages: set[str] = set(saved_ckpt.get("done_stages", [])) if saved_ckpt.get("cycle") == cycle_idx else set()

        c_t0 = time.monotonic()
        stage_results: dict[str, bool] = {}

        # Stage 1: FileManager
        if "file_manager" not in done_stages:
            with FileManagerApp(cdir, sid_fm) as fm:
                runner = _create_runner(cdir, state_dir, client, "hybrid", (sid_fm,), 12, HYBRID_GUI_TOOLS)
                try:
                    ep = runner.run_task(
                        f"In window '{fm.title}', set 'txtConflictMode' to 'keep_both', click 'btnOrganize', click 'btnVerify', read 'txtFmStatus' and reply FINAL: <status>.",
                        task_id=f"soak_fm_{cycle_idx}",
                        use_memory=(cycle_idx > 1),
                        learn=False,
                        max_tokens=131072,
                    )
                    vr = run_verifier_subprocess({
                        "kind": "file_manager", "work_dir": str(cdir), "manifest": manifest,
                        "keep_both": True, "require_report": True, "agent_answer": ep.answer,
                    }, vdir)
                    stage_results["file_manager"] = bool(vr["full_pass"])
                    if vr["full_pass"]:
                        done_stages.add("file_manager")
                        ckpt_file.write_text(json.dumps({"cycle": cycle_idx, "done_stages": sorted(done_stages)}), encoding="utf-8")
                finally:
                    runner.close()

        # Controlled interrupt after Stage 1 of Cycle 2!
        if cycle_idx == 2 and not interrupted_once:
            interrupted_once = True
            print(f"[SOAK] Controlled interrupt triggered after cycle {cycle_idx} stage=file_manager (ckpt saved)", flush=True)
            time.sleep(2.0)
            # Re-read checkpoint from disk to verify real persistence before resuming
            reloaded = json.loads(ckpt_file.read_text(encoding="utf-8"))
            done_stages = set(reloaded.get("done_stages", []))
            resumed_ok = "file_manager" in done_stages
            print(f"[SOAK] Resumed from checkpoint: done_stages={sorted(done_stages)} resumed_ok={resumed_ok}", flush=True)

        # Stage 2: Spreadsheet
        if "spreadsheet" not in done_stages:
            with SpreadsheetApp(cdir, sid_sh, csv_path=csv_p) as sh:
                runner = _create_runner(cdir, state_dir, client, "hybrid", (sid_sh,), 12, HYBRID_GUI_TOOLS)
                try:
                    ep = runner.run_task(
                        f"In window '{sh.title}', click 'btnImportCsv', 'btnFixFormats', set 'txtFormula' to '=SUM(amount)', click 'btnEvalFormula', click 'btnExportCsv', reply FINAL: <status>.",
                        task_id=f"soak_sh_{cycle_idx}",
                        use_memory=(cycle_idx > 1),
                        learn=False,
                        max_tokens=131072,
                    )
                    want_sum = round(sum(float(r["amount"]) for r in clean_rows), 2)
                    vr = run_verifier_subprocess({
                        "kind": "spreadsheet", "work_dir": str(cdir), "expect_row_count": len(clean_rows),
                        "expect_iso_dates": True, "expect_dot_decimals": True,
                        "expect_formulas": {"=SUM(amount)": want_sum}, "agent_answer": ep.answer,
                    }, vdir)
                    stage_results["spreadsheet"] = bool(vr["full_pass"])
                    if vr["full_pass"]:
                        done_stages.add("spreadsheet")
                        ckpt_file.write_text(json.dumps({"cycle": cycle_idx, "done_stages": sorted(done_stages)}), encoding="utf-8")
                finally:
                    runner.close()

        # Stage 3: UnicodeEditor
        if "unicode_editor" not in done_stages:
            with UnicodeEditorApp(cdir, sid_ed, initial_file=doc_p) as ed:
                runner = _create_runner(cdir, state_dir, client, "hybrid", (sid_ed,), 12, HYBRID_GUI_TOOLS)
                try:
                    ep = runner.run_task(
                        f"In window '{ed.title}', replace 'СТАРЫЙ_КОД' with 'СОАК_ОК_{cycle_idx}' (Match Case ON), save as 'soak_out.txt', reply FINAL: <status>.",
                        task_id=f"soak_ed_{cycle_idx}",
                        use_memory=(cycle_idx > 1),
                        learn=False,
                        max_tokens=131072,
                    )
                    vr = run_verifier_subprocess({
                        "kind": "unicode_editor", "output_path": str(cdir / "soak_out.txt"),
                        "must_contain": [f"СОАК_ОК_{cycle_idx}"], "must_not_contain": ["СТАРЫЙ_КОД"],
                        "original_path": str(doc_p), "original_sha256": orig_doc_h, "agent_answer": ep.answer,
                    }, vdir)
                    stage_results["unicode_editor"] = bool(vr["full_pass"])
                    if vr["full_pass"]:
                        done_stages.add("unicode_editor")
                finally:
                    runner.close()

        all_ok = len(stage_results) == 3 and all(stage_results.values())
        cycles.append({
            "cycle": cycle_idx,
            "stages": stage_results,
            "all_ok": all_ok,
            "wall_s": round(time.monotonic() - c_t0, 2),
        })
        print(
            f"[SOAK] Cycle {cycle_idx}: all_ok={all_ok} stages={stage_results} "
            f"elapsed_total={(time.monotonic()-t_start)/60.0:.2f}m",
            flush=True,
        )

    report = {
        "total_minutes": round((time.monotonic() - t_start) / 60.0, 2),
        "cycles_completed": len(cycles),
        "cycles_all_ok": sum(1 for c in cycles if c["all_ok"]),
        "controlled_interrupt_triggered": interrupted_once,
        "resumed_from_checkpoint_ok": resumed_ok,
        "cycles": cycles,
    }
    if out_json:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:18241/v1")
    ap.add_argument("--minutes", type=float, default=10.0)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    run_checkpoint_soak(args.url, target_minutes=args.minutes, out_json=args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Live Cold vs Warm self-learning SWM evaluation for Fastly Agent against the local Fastly 1M server."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastly_agent.llm import FastlyClient
from fastly_agent.runner import AgentRunner


def setup_tasks(ws: Path, variant: str = "cold") -> list[dict[str, Any]]:
    """Create fresh workspace with distinct values in `warm` so Warm must generalize via SWM."""
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True, exist_ok=True)

    if variant == "warm":
        tps_val = 78.5
        ctx_val = 2097152
        checksum = "STRATA-9920"
        err_code = "E88"
        math_expr = "(19 * 27) + 31"
        math_ans = "544"
        node_name = "beta"
        notes_extra = "Line 4: L2 cache hit 100%.\n"
        notes_lines = 4
        bug_op = "a * b"
        bug_fix = "a + b"
    else:
        tps_val = 64.2
        ctx_val = 1048576
        checksum = "NVME-7741"
        err_code = "E42"
        math_expr = "(17 * 23) + 19"
        math_ans = "410"
        node_name = "alpha"
        notes_extra = ""
        notes_lines = 3
        bug_op = "a - b"
        bug_fix = "a + b"

    (ws / "metrics.json").write_text(
        json.dumps({"node": node_name, "tps": tps_val, "errors": 0}),
        encoding="utf-8",
    )
    (ws / "config.ini").write_text(
        f"[engine]\nctx={ctx_val}\nkv=q4\nmtp=2\n",
        encoding="utf-8",
    )
    (ws / "notes.md").write_text(
        f"# Fastly Notes\nTarget: 50 tok/s at 1M context.\nChecksum: {checksum}\n{notes_extra}",
        encoding="utf-8",
    )
    (ws / "logs").mkdir()
    (ws / "logs" / "app.log").write_text(
        f"INFO startup\nWARN cache miss 12\nERROR disk timeout code={err_code}\nINFO recovered\n",
        encoding="utf-8",
    )
    (ws / "code.py").write_text(
        f"def add(a: int, b: int) -> int:\n    return {bug_op}  # bug\n",
        encoding="utf-8",
    )

    def _verify_audit(_ans: str, _tr: list[dict[str, Any]]) -> bool:
        p = ws / "audit.json"
        if not p.exists():
            return False
        raw = p.read_text(encoding="utf-8", errors="replace")
        return str(tps_val) in raw and err_code in raw

    return [
        {
            "id": "read_json_tps",
            "goal": "Read metrics.json and reply with ONLY FINAL: followed by the numeric value of tps.",
            "verify": lambda ans, _tr, exp=str(tps_val): exp in ans,
        },
        {
            "id": "read_ini_ctx",
            "goal": "Inspect config.ini and reply with FINAL: and the ctx value.",
            "verify": lambda ans, _tr, exp=str(ctx_val): exp in ans,
        },
        {
            "id": "find_note_checksum",
            "goal": "Search workspace files for Checksum and reply with FINAL: and the checksum code.",
            "verify": lambda ans, _tr, exp=checksum: exp in ans,
        },
        {
            "id": "find_log_error",
            "goal": "Read logs/app.log and report the ERROR code with FINAL: <code>.",
            "verify": lambda ans, _tr, exp=err_code: exp in ans,
        },
        {
            "id": "list_root_entries",
            "goal": "List the files in the workspace root directory and mention config.ini and metrics.json in FINAL:.",
            "verify": lambda ans, _tr: "config.ini" in ans and "metrics.json" in ans,
        },
        {
            "id": "ps_compute_sum",
            "goal": f"Use shell_run with PowerShell to compute {math_expr} and reply with FINAL: <number>.",
            "verify": lambda ans, _tr, exp=math_ans: exp in ans,
        },
        {
            "id": "fix_python_bug",
            "goal": "Read code.py, fix the bug in add(a, b) so it adds instead of the wrong operator using file_replace, then reply FINAL: FIXED.",
            "verify": lambda _ans, _tr, exp=bug_fix: exp in (ws / "code.py").read_text(encoding="utf-8"),
        },
        {
            "id": "desktop_resolution",
            "goal": "Call desktop_screen_size and report the screen width and height in FINAL:.",
            "verify": lambda ans, tr: any(r["tool_name"] == "desktop_screen_size" and r["ok"] for r in tr)
            and ("x" in ans.lower() or any(ch.isdigit() for ch in ans)),
        },
        {
            "id": "composite_audit_report",
            "goal": (
                "Read metrics.json and logs/app.log, then write audit.json containing both the tps value "
                "from metrics.json and the ERROR code from logs/app.log. Reply FINAL: AUDIT_DONE."
            ),
            "verify": _verify_audit,
        },
        {
            "id": "ps51_pipeline_check",
            "goal": (
                "Use shell_run with PowerShell 5.1 (`;` chaining, no `&&`) to count lines in notes.md and "
                "read the kv setting from config.ini. Reply FINAL: lines=<n>, kv=<v>."
            ),
            "verify": lambda ans, _tr, n=str(notes_lines): n in ans and "q4" in ans.lower(),
        },
    ]


def run_round(
    name: str,
    tasks: list[dict[str, Any]],
    ws: Path,
    state_dir: Path,
    url: str,
    use_memory: bool,
) -> dict[str, Any]:
    client = FastlyClient(base_url=url, timeout=180.0, max_loop_passes=1)
    runner = AgentRunner(ws, state_dir, client, max_steps=8)
    results = []
    t0 = time.perf_counter()
    tot_swm_calls = 0
    tot_swm_hits = 0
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
                "avg_decode_tps": round(res.avg_decode_tps, 2),
                "swm_skill_calls": res.swm_skill_calls,
                "swm_skill_hits": res.swm_skill_hits,
                "answer": res.answer[:160],
            })
            print(
                f"[{name}] {task['id']}: ok={res.success} steps={res.steps} {res.duration_s:.2f}s "
                f"cached={res.cached_tokens}/{res.prompt_tokens} swm={res.swm_skill_hits}/{res.swm_skill_calls} "
                f"tps={res.avg_decode_tps:.1f}",
                flush=True,
            )
        stats = runner.store.stats()
        swm_stats = runner.swm.stats()
    finally:
        runner.close()
    ok_cnt = sum(1 for r in results if r["success"])
    tot_steps = sum(r["steps"] for r in results)
    tot_cached = sum(r["cached_tokens"] for r in results)
    tot_prompt = sum(r["prompt_tokens"] for r in results)
    return {
        "round": name,
        "solved": f"{ok_cnt}/{len(results)}",
        "solve_rate": round(ok_cnt / len(results), 3),
        "total_steps": tot_steps,
        "total_s": round(time.perf_counter() - t0, 2),
        "cache_hit_ratio": round(tot_cached / max(1, tot_prompt), 3),
        "swm_skill_calls": tot_swm_calls,
        "swm_skill_hits": tot_swm_hits,
        "memory_stats": stats,
        "swm_stats": swm_stats,
        "tasks": results,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:18241/v1")
    ap.add_argument("--work-dir", type=Path, default=ROOT / "eval_tmp")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    state_dir = args.work_dir / "state"
    ws_cold = args.work_dir / "ws_cold"
    ws_warm = args.work_dir / "ws_warm"
    if state_dir.exists():
        shutil.rmtree(state_dir)

    cold = run_round("COLD", setup_tasks(ws_cold, "cold"), ws_cold, state_dir, args.url, use_memory=False)
    warm = run_round("WARM", setup_tasks(ws_warm, "warm"), ws_warm, state_dir, args.url, use_memory=True)
    report = {"cold": cold, "warm": warm}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""CLI entrypoint for the Fastly self-learning Windows computer agent."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .learner.export_sft import export_verified_sft
from .llm import FastlyClient
from .runner import AgentRunner


def main() -> int:
    ap = argparse.ArgumentParser(description="Fastly local self-learning Windows computer agent")
    ap.add_argument("--workspace", type=Path, default=Path.cwd())
    ap.add_argument("--state-dir", type=Path, default=Path.cwd() / "agent_state")
    ap.add_argument("--url", default="http://127.0.0.1:18241/v1")
    ap.add_argument("--max-steps", type=int, default=8)
    ap.add_argument("--max-loop-passes", type=int, default=1)
    ap.add_argument(
        "--blueprints",
        default="windows_dev,pc_control,project_lead,communication_style",
        help="Comma-separated starter SWM blueprints to load",
    )
    ap.add_argument("--no-blueprints", action="store_true", help="Disable starter SWM blueprints")
    ap.add_argument(
        "--allow-desktop-input",
        action="store_true",
        help="Enable live Win32 mouse/keyboard/focus/launch PC control",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run a single goal")
    p_run.add_argument("goal")
    p_run.add_argument("--task-id", default="cli")
    p_run.add_argument("--no-memory", action="store_true")
    p_run.add_argument("--no-learn", action="store_true")

    sub.add_parser("skills", help="List learned skills and stats")
    sub.add_parser("digest", help="Rebuild and print MEMORY_DIGEST.md")
    sub.add_parser("swm", help="Print Symbolic World Model stats and compiled markdown")

    p_evo = sub.add_parser("swm-evolve", help="Run SWM self-improvement pass (optionally LLM-assisted)")
    p_evo.add_argument("--feedback", default="")
    p_evo.add_argument("--with-llm", action="store_true")

    p_exp = sub.add_parser("export-sft", help="Export verified successful episodes to JSONL")
    p_exp.add_argument("--out", type=Path, required=True)

    args = ap.parse_args()
    bps = () if args.no_blueprints else tuple(b.strip() for b in args.blueprints.split(",") if b.strip())
    client = FastlyClient(base_url=args.url, max_loop_passes=args.max_loop_passes)
    runner = AgentRunner(
        args.workspace,
        args.state_dir,
        client,
        allow_desktop_input=args.allow_desktop_input,
        max_steps=args.max_steps,
        blueprints=bps,
    )
    try:
        if args.cmd == "run":
            res = runner.run_task(args.goal, task_id=args.task_id, use_memory=not args.no_memory, learn=not args.no_learn)
            print(json.dumps({
                "episode_id": res.episode_id,
                "success": res.success,
                "steps": res.steps,
                "duration_s": round(res.duration_s, 3),
                "prompt_tokens": res.prompt_tokens,
                "cached_tokens": res.cached_tokens,
                "completion_tokens": res.completion_tokens,
                "avg_decode_tps": round(res.avg_decode_tps, 2),
                "answer": res.answer,
                "reflection": res.reflection,
            }, ensure_ascii=False, indent=2))
            return 0 if res.success else 1
        if args.cmd == "skills":
            print(json.dumps({"stats": runner.store.stats(), "skills": runner.store.list_skills()}, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "digest":
            print(runner.learner.rebuild_digest())
            return 0
        if args.cmd == "swm":
            print(json.dumps({
                "stats": runner.swm.stats(),
                "world_model": runner.swm.compile_markdown(),
            }, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "swm-evolve":
            if args.with_llm:
                rows = [
                    dict(r)
                    for r in runner.store.conn.execute(
                        "SELECT task_id, goal, success, steps, summary FROM episodes ORDER BY id DESC LIMIT 12"
                    ).fetchall()
                ]
                rows.reverse()
                res = runner.swm.evolve_with_llm(client, rows, user_feedback=args.feedback)
            else:
                if args.feedback:
                    runner.swm.observe_user_message(args.feedback)
                res = runner.swm.self_improve()
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "export-sft":
            n = export_verified_sft(runner.store, args.out)
            print(f"Exported {n} verified episode(s) to {args.out}")
            return 0
    finally:
        runner.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

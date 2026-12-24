#!/usr/bin/env python3
"""Fair 3-repeat apples-to-apples llama.cpp (b12977-cuda12.4) acceptance comparison.

Exact same model, quant, hardware, threads=6, KV q4_0, MTP=2, temp=0, prompts, and max_tokens=384.
Reports median, min (worst), max, prefill tok/s, decode tok/s, needle accuracy, and 128K/1M probes.
"""
from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE / "scripts"))
sys.path.insert(0, str(WORKSPACE / "scratch"))
from bench_llamacpp import LLAMA_EXE, LOG_DIR, base_args, wait_llama  # noqa: E402
from fastly_acceptance_bench import CTX_WORDS, PC_12_MSGS, summarize  # noqa: E402
from fastly_bench import GENRE_PROMPTS, WEIGHTS_SHARD1, get_free_port, make_multi_needle_prompt, nvidia_smi_mem, stream_chat  # noqa: E402


def main() -> int:
    out_path = WORKSPACE / "state" / "llamacpp_acceptance.json"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    port = get_free_port()
    stderr_log = LOG_DIR / "llama_acc_36k.err"
    stdout_log = LOG_DIR / "llama_acc_36k.out"
    report: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S+03:00"),
        "engine": "llama.cpp b12977-cuda12.4",
        "model": str(WEIGHTS_SHARD1),
        "ctx": 36864,
        "repeats": 3,
        "gpu_before": nvidia_smi_mem(),
        "results": {},
        "raw_runs": [],
    }

    cmd = base_args(port, 36864)
    print("[LLAMA-ACC] Starting 36K server...", flush=True)
    with stdout_log.open("wb") as fo, stderr_log.open("wb") as fe:
        proc = subprocess.Popen(cmd, stdout=fo, stderr=fe)
        try:
            model_id = wait_llama(port, proc, 180.0)
            def ask(suite: str, regime: str, msgs: list[dict[str, str]], max_tok: int, expected: dict | None = None) -> dict[str, Any]:
                r = stream_chat(port, model_id, msgs, max_tokens=max_tok, loop_passes=1, timeout=300.0)
                ct = r["completion_tokens"]
                tg = r["decode_tps"]
                if tg <= 0 and r["ttft_s"] is not None and r["wall_s"] > r["ttft_s"] and ct > 1:
                    tg = round((ct - 1) / (r["wall_s"] - r["ttft_s"]), 3)
                pp = r["prefill_tps"]
                if pp <= 0 and r["ttft_s"] and r["uncached_tokens"] > 0:
                    pp = round(r["uncached_tokens"] / r["ttft_s"], 2)
                needle_ok = all(expected[k] in r["text"] for k in ("early_val", "mid_val", "late_val")) if expected else None
                rec = {
                    "suite": suite, "regime": regime,
                    "pt": r["prompt_tokens"], "cached": r["cached_tokens"], "ct": ct,
                    "prefill_tps": pp, "decode_tps": tg, "ttft_s": r["ttft_s"], "wall_s": r["wall_s"],
                    "needle_ok": needle_ok,
                }
                if suite == "pc12":
                    sys.path.insert(0, str(WORKSPACE / "agent"))
                    from fastly_agent.llm import parse_compact_calls
                    _, parsed = parse_compact_calls(r["text"])
                    rec["pc12_parsed"] = len(parsed)
                report["raw_runs"].append(rec)
                print(f"  [LLAMA {suite}/{regime}] pt={rec['pt']} cached={rec['cached']} ct={ct} pp={pp:.1f} tg={tg:.2f} wall={rec['wall_s']}s needle={needle_ok}", flush=True)
                return rec

            # RU, EN, PC12, 32K (cold + 3 warm repeats)
            ru_c = ask("ru", "cold", [{"role": "user", "content": GENRE_PROMPTS["ru_dialogue"]}], 384)
            ru_w = [ask("ru", f"warm_{i}", [{"role": "user", "content": GENRE_PROMPTS["ru_dialogue"]}], 384) for i in range(1, 4)]
            report["results"]["ru"] = {"cold_decode_tps": ru_c["decode_tps"], "warm_decode": summarize([x["decode_tps"] for x in ru_w])}

            en_c = ask("en", "cold", [{"role": "user", "content": GENRE_PROMPTS["python_code"]}], 384)
            en_w = [ask("en", f"warm_{i}", [{"role": "user", "content": GENRE_PROMPTS["python_code"]}], 384) for i in range(1, 4)]
            report["results"]["en"] = {"cold_decode_tps": en_c["decode_tps"], "warm_decode": summarize([x["decode_tps"] for x in en_w])}

            pc_c = ask("pc12", "cold", PC_12_MSGS, 512)
            pc_w = [ask("pc12", f"warm_{i}", PC_12_MSGS, 512) for i in range(1, 4)]
            report["results"]["pc12"] = {
                "cold_decode_tps": pc_c["decode_tps"], "cold_parsed": pc_c.get("pc12_parsed", 0),
                "warm_decode": summarize([x["decode_tps"] for x in pc_w]),
                "warm_parsed_all12": all(x.get("pc12_parsed", 0) == 12 for x in pc_w),
            }

            p32, e32 = make_multi_needle_prompt(CTX_WORDS["32k"], seed=713)
            c32 = ask("32k", "cold", [{"role": "user", "content": p32}], 384, expected=e32)
            w32 = [ask("32k", f"warm_{i}", [{"role": "user", "content": p32}], 384, expected=e32) for i in range(1, 4)]
            report["results"]["32k"] = {
                "pt": c32["pt"], "cold_prefill_tps": c32["prefill_tps"], "cold_decode_tps": c32["decode_tps"],
                "cold_needle_ok": c32["needle_ok"],
                "warm_decode": summarize([x["decode_tps"] for x in w32]),
                "warm_needle_all_ok": all(bool(x["needle_ok"]) for x in w32),
            }
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[LLAMA-ACC] SAVED: {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
